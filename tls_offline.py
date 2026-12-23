"""연결 없이 로컬 CA 비교 및 이미 존재하는 TLS 객체의 체인 진단.

인증서 원문/이름/지문은 메모리 내부에서만 다룹니다. 설치·체인 자동 검색·검증 우회 없음.
"""
from dataclasses import dataclass
import ctypes
from ctypes import wintypes
import hashlib
import json
import os
import ssl
import warnings

MAX_CERT_BYTES=128*1024
MAX_CHAIN_BYTES=2*1024*1024
MAX_CHAIN_COUNT=32
SAFE_ERRORS={'certificate_parse_unavailable','certificate_parse_failed','certificate_name_invalid',
             'keylog_configuration_present','windows_store_unavailable','local_certificate_invalid',
             'unsafe_tls_context','python_store_invalid','local_store_comparison_failed',
             'chain_unavailable','chain_size_or_format_invalid','chain_parse_failed'}


def safe_error(exc):
    code=str(exc)
    return code if code in SAFE_ERRORS else 'offline_diagnostic_failed'


class OfflineDiagnosticError(ValueError):
    pass


@dataclass(frozen=True, repr=False)
class CertificateIdentity:
    fingerprint: str
    subject_key: str
    issuer_key: str

    @property
    def self_issued(self):
        # 이름의 동일성일 뿐 자체 서명 검증이 아닙니다.
        return self.subject_key == self.issuer_key


@dataclass(repr=False)
class LocalTrustSnapshot:
    windows: list
    python_ca: list
    python_fingerprints: set
    summary: dict


def parse_certificate(der):
    """Crypt32의 메모리 파싱만 사용. CertGetCertificateChain 등 검색 API는 호출하지 않습니다."""
    if os.name != 'nt' or type(der) is not bytes or not 0 < len(der) <= MAX_CERT_BYTES:
        raise OfflineDiagnosticError('certificate_parse_unavailable')
    class Blob(ctypes.Structure):
        _fields_=[('size',wintypes.DWORD),('data',ctypes.POINTER(ctypes.c_ubyte))]
    class Algorithm(ctypes.Structure):
        _fields_=[('oid',ctypes.c_char_p),('parameters',Blob)]
    class InfoPrefix(ctypes.Structure):
        _fields_=[('version',wintypes.DWORD),('serial',Blob),('signature',Algorithm),
                  ('issuer',Blob),('not_before',wintypes.FILETIME),('not_after',wintypes.FILETIME),('subject',Blob)]
    class Context(ctypes.Structure):
        _fields_=[('encoding',wintypes.DWORD),('encoded',ctypes.POINTER(ctypes.c_ubyte)),
                  ('size',wintypes.DWORD),('info',ctypes.POINTER(InfoPrefix)),('store',ctypes.c_void_p)]
    crypto=ctypes.WinDLL('crypt32.dll',use_last_error=True)
    crypto.CertCreateCertificateContext.argtypes=[wintypes.DWORD,ctypes.POINTER(ctypes.c_ubyte),wintypes.DWORD]
    crypto.CertCreateCertificateContext.restype=ctypes.POINTER(Context)
    crypto.CertFreeCertificateContext.argtypes=[ctypes.POINTER(Context)]
    crypto.CertFreeCertificateContext.restype=wintypes.BOOL
    buffer=(ctypes.c_ubyte*len(der)).from_buffer_copy(der)
    certificate=crypto.CertCreateCertificateContext(1,buffer,len(der))
    if not certificate:
        raise OfflineDiagnosticError('certificate_parse_failed')
    try:
        info=certificate.contents.info.contents
        def name_key(blob):
            if not blob.data or not 0 < blob.size <= MAX_CERT_BYTES:
                raise OfflineDiagnosticError('certificate_name_invalid')
            return hashlib.sha256(ctypes.string_at(blob.data,blob.size)).hexdigest()
        return CertificateIdentity(hashlib.sha256(der).hexdigest(),name_key(info.subject),name_key(info.issuer))
    finally:
        crypto.CertFreeCertificateContext(certificate)


def collect_local_trust(*, enumerate_store=None, context_factory=None, parser=None):
    """공개 진단 결과에는 개수만 보관. context의 외부 keylog 설정은 파일 생성을 막기 위해 차단."""
    if os.environ.get('SSLKEYLOGFILE'):
        raise OfflineDiagnosticError('keylog_configuration_present')
    enumerate_store=enumerate_store or getattr(ssl,'enum_certificates',None)
    context_factory=context_factory or ssl.create_default_context
    parser=parser or parse_certificate
    if enumerate_store is None:
        raise OfflineDiagnosticError('windows_store_unavailable')
    try:
        windows_der={}
        seen=0; accepted=0
        for name in ('CA','ROOT'):
            entries=enumerate_store(name)
            for der,encoding,trust in entries:
                seen+=1
                if encoding!='x509_asn' or not (trust is True or ssl.Purpose.SERVER_AUTH.oid in trust):
                    continue
                if type(der) is not bytes or not 0 < len(der) <= MAX_CERT_BYTES:
                    raise OfflineDiagnosticError('local_certificate_invalid')
                accepted+=1
                windows_der[hashlib.sha256(der).hexdigest()]=der
        with warnings.catch_warnings(record=True) as captured:
            warnings.simplefilter('always')
            context=context_factory()
        if context.verify_mode != ssl.CERT_REQUIRED or context.check_hostname is not True:
            raise OfflineDiagnosticError('unsafe_tls_context')
        python_der=context.get_ca_certs(binary_form=True)
        if type(python_der) is not list or any(type(der) is not bytes or not 0 < len(der) <= MAX_CERT_BYTES for der in python_der):
            raise OfflineDiagnosticError('python_store_invalid')
        python_map={hashlib.sha256(der).hexdigest():der for der in python_der}
        windows=[parser(der) for der in windows_der.values()]
        python_ca=[parser(der) for der in python_map.values()]
        w=set(windows_der); p=set(python_map)
        summary={'status':'ok','windows_entries_seen':seen,'windows_server_auth_entries':accepted,
                 'windows_unique_certificates':len(w),'python_enumerable_ca_count':len(p),
                 'exact_der_overlap_count':len(w&p),'windows_not_in_python_ca_count':len(w-p),
                 'python_ca_not_in_windows_count':len(p-w),'context_load_warning_count':len(captured),
                 'certificate_verification_required':True,'hostname_verification_required':True,
                 'interpretation':'서로 다른 열거 범위의 인증서 개수입니다. 불일치만으로 신뢰 설정 오류를 확정하지 않습니다.',
                 'network_performed':False}
        return LocalTrustSnapshot(windows,python_ca,p,summary)
    except OfflineDiagnosticError:
        raise
    except Exception:
        raise OfflineDiagnosticError('local_store_comparison_failed') from None


def compare_local_stores():
    try:
        return collect_local_trust().summary
    except OfflineDiagnosticError as exc:
        # 예외 메시지는 내부 고정 코드만 허용합니다.
        return {'status':'unavailable','error_type':safe_error(exc),'network_performed':False}


def analyze_presented_chain(chain, snapshot, *, parser=None):
    """체인 이름 후보 그래프만 비교. 서명·EKU·제약·유효기간을 검증한 것으로 해석하지 않습니다."""
    parser=parser or parse_certificate
    if type(chain) is not list or not chain or len(chain)>MAX_CHAIN_COUNT:
        raise OfflineDiagnosticError('chain_unavailable')
    if any(type(der) is not bytes or not 0 < len(der) <= MAX_CERT_BYTES for der in chain) or sum(map(len,chain))>MAX_CHAIN_BYTES:
        raise OfflineDiagnosticError('chain_size_or_format_invalid')
    try:
        records=[parser(der) for der in chain]
    except Exception:
        raise OfflineDiagnosticError('chain_parse_failed') from None
    all_records=records+snapshot.windows+snapshot.python_ca
    subjects={}
    for record in all_records:
        subjects.setdefault(record.subject_key,[]).append(record)
    presented_subjects={r.subject_key for r in records}
    missing_server=0; missing_all=0; nonself_issuer_candidates=0
    for record in records:
        if record.self_issued or record.fingerprint in snapshot.python_fingerprints:
            continue
        if record.issuer_key not in presented_subjects:
            missing_server+=1
            candidates=subjects.get(record.issuer_key,[])
            if not candidates: missing_all+=1
            if any(not c.self_issued and c.fingerprint not in snapshot.python_fingerprints for c in candidates):
                nonself_issuer_candidates+=1
    def reaches_anchor():
        queue=[(records[0],0)]; seen=set(); operations=0
        while queue:
            record,depth=queue.pop()
            if record.fingerprint in snapshot.python_fingerprints: return True
            if depth>=16 or record.fingerprint in seen: continue
            seen.add(record.fingerprint)
            for parent in subjects.get(record.issuer_key,[]):
                operations+=1
                if operations>50000: return None
                queue.append((parent,depth+1))
        return False
    return {'status':'candidate_analysis_only','presented_certificate_count':len(records),
            'server_missing_issuer_name_count':missing_server,'issuer_candidate_absent_everywhere_count':missing_all,
            'local_nonself_issued_issuer_candidate_count':nonself_issuer_candidates,
            'presented_exact_python_trust_member_count':sum(r.fingerprint in snapshot.python_fingerprints for r in records),
            'leaf_to_python_trust_name_path_candidate':reaches_anchor(),
            'fact_verification_status':'insufficient','network_performed':False,
            'interpretation':'이름 인코딩과 DER 동일성에 기반한 후보 비교입니다. 루트 미전송은 정상일 수 있고, 이름 일치는 서명 검증이 아닙니다.'}


def inspect_tls_object(tls_object, snapshot, *, parser=None):
    """연결/handshake/read를 호출하지 않습니다. 소유권을 받아 성공/실패 모두 객체를 닫습니다."""
    report={'status':'chain_unavailable','network_performed':False,'object_closed':False}
    try:
        context=tls_object.context
        if context.verify_mode!=ssl.CERT_REQUIRED or context.check_hostname is not True:
            raise OfflineDiagnosticError('unsafe_tls_context')
        chain=tls_object.get_unverified_chain()
        report=analyze_presented_chain(chain,snapshot,parser=parser)
    except OfflineDiagnosticError as exc:
        report={'status':'chain_unavailable','error_type':safe_error(exc),'network_performed':False}
    except Exception:
        report={'status':'chain_unavailable','error_type':'chain_query_failed','network_performed':False}
    finally:
        try:
            tls_object.close()
            report['object_closed']=True
        except Exception:
            report['object_closed']=False
            report['status']='cleanup_failed'
    return report


if __name__=='__main__':
    # 이 모듈에는 URL 입력이나 연결 활성화 옵션이 없습니다.
    print(json.dumps(compare_local_stores(),ensure_ascii=False,indent=2))
