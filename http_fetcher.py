"""실제 원문 수집 파이프라인. 명시적 enabled=True 없이는 DNS도 실행하지 않습니다."""
import base64
from datetime import datetime
import hashlib
import http.client
import ipaddress
import os
from pathlib import Path
import ssl
import tempfile
import time
from urllib.parse import urlsplit, urljoin
import uuid
import zlib
from zoneinfo import ZoneInfo
from document_fetcher import FetchedDocument, FAILURE_STAGES
from fetch_policy import FetchPolicy, FetchPolicyError, validate_url, authorize_destination
from http_transport import PinnedHTTPTransport, resolve_bounded, remaining


def tls_diagnostics(exc):
    """검증 메시지·인증서·원본 예외를 사용하지 않고 숫자 코드만 분류합니다."""
    if isinstance(exc,ssl.SSLCertVerificationError):
        value=getattr(exc,'verify_code',None)
        code=value if type(value) is int and value >= 0 else None
        categories={2:'untrusted_chain',20:'untrusted_chain',21:'untrusted_chain',
                    18:'self_signed',19:'self_signed',9:'not_yet_valid',10:'expired',
                    23:'revoked',62:'hostname_mismatch',64:'hostname_mismatch'}
        return code,categories.get(code,'other_certificate_error')
    if isinstance(exc,ssl.SSLError):
        return None,'protocol_error'
    return None,None


class DocumentStore:
    """신뢰된 설정 경로만 사용. 파일명은 서버가 생성하고 원문을 .bin으로 보관합니다."""
    def __init__(self, root):
        self.root=Path(root).absolute()
    def save(self, body):
        # 심볼릭 링크/Windows junction 경로는 거부합니다.
        for path in (self.root, *self.root.parents):
            if path.is_symlink() or (hasattr(path,'is_junction') and path.is_junction()):
                raise OSError('unsafe storage directory')
        self.root.mkdir(parents=True,exist_ok=True)
        temporary=None
        published=False
        final=self.root/(uuid.uuid4().hex+'.bin')
        try:
            with tempfile.NamedTemporaryFile(dir=self.root,prefix='.fetch_',suffix='.tmp',delete=False) as file:
                temporary=Path(file.name)
                file.write(body); file.flush(); os.fsync(file.fileno())
            # 동일 파일 시스템에서 완성 파일을 원자적으로 공개하며 기존 파일을 덮어쓰지 않습니다.
            os.link(temporary,final)
            published=True
            temporary.unlink(); temporary=None
            return final
        except BaseException:
            if published and final.exists(): final.unlink()
            raise
        finally:
            if temporary is not None and temporary.exists(): temporary.unlink()


class HTTPDocumentFetcher:
    def __init__(self, *, enabled=False, policy=None, connect_timeout=5, read_timeout=5,
                 resolver=None, transport=None, storage_root=None, clock=time.monotonic):
        self.enabled=enabled; self.policy=policy or FetchPolicy()
        if any(type(v) not in (int,float) or not 0 < v <= self.policy.timeout_seconds for v in (connect_timeout,read_timeout)):
            raise ValueError('연결·읽기 제한은 전체 제한 이하의 양수여야 합니다.')
        self.connect_timeout=connect_timeout; self.read_timeout=read_timeout; self.clock=clock
        self.resolver=resolver or resolve_bounded
        self.transport=transport or PinnedHTTPTransport(enabled=enabled,clock=clock)
        self.store=DocumentStore(storage_root or Path(__file__).resolve().parent/'data'/'private'/'documents')

    def destination(self,url,deadline):
        validate_url(url)
        parsed=urlsplit(url); host=parsed.hostname.rstrip('.')
        try: ipaddress.ip_address(host)
        except ValueError:
            ips=self.resolver(host,parsed.port or (443 if parsed.scheme=='https' else 80),deadline)
        else: ips=[host]
        remaining(deadline,self.clock)
        return authorize_destination(url,ips)

    def body(self,response,deadline):
        headers=response.headers
        media=headers.get('content-type')
        if not isinstance(media,str) or media.split(';',1)[0].strip().lower() not in ('text/html','application/pdf'):
            raise FetchPolicyError('unsupported_content','HTML/PDF만 허용합니다.')
        encoding=headers.get('content-encoding','identity').lower().strip()
        if encoding not in ('identity','gzip'):
            raise FetchPolicyError('unsupported_encoding','identity/gzip 압축만 지원합니다.')
        length=headers.get('content-length')
        if length is not None:
            if not isinstance(length,str) or not length.isascii() or not length.isdigit():
                raise FetchPolicyError('invalid_length','Content-Length가 올바르지 않습니다.')
            length=int(length)
            if length>self.policy.max_bytes: raise FetchPolicyError('size_limit','전송 크기 제한 초과')
        if headers.get('transfer-encoding') and (length is not None or headers['transfer-encoding'].lower()!='chunked'):
            raise FetchPolicyError('invalid_framing','모호한 HTTP 응답 프레이밍을 거부합니다.')
        if 'content-range' in headers:
            raise FetchPolicyError('partial_response','일부 원문 응답은 성공으로 처리하지 않습니다.')
        decoder=zlib.decompressobj(16+zlib.MAX_WBITS) if encoding=='gzip' else None
        result=bytearray(); received=0
        while True:
            remaining(deadline,self.clock)
            chunk=response.read(min(16384,self.policy.max_bytes-received+1))
            remaining(deadline,self.clock)
            if not chunk: break
            if not isinstance(chunk,bytes): raise FetchPolicyError('invalid_body','원문 바이트가 아닙니다.')
            received+=len(chunk)
            if received>self.policy.max_bytes: raise FetchPolicyError('size_limit','전송 바이트 제한 초과')
            if decoder:
                chunk=decoder.decompress(chunk,self.policy.max_bytes-len(result)+1)
                if decoder.unconsumed_tail or decoder.unused_data:
                    raise FetchPolicyError('decompressed_limit','압축 해제 크기 초과 또는 추가 압축 스트림입니다.')
            result.extend(chunk)
            if len(result)>self.policy.max_bytes:
                raise FetchPolicyError('decompressed_limit' if decoder else 'size_limit','원문 크기 제한 초과')
        if length is not None and received!=length:
            raise FetchPolicyError('incomplete_download','응답 길이가 일치하지 않습니다.')
        if decoder and not decoder.eof:
            raise FetchPolicyError('incomplete_download','압축 스트림이 완성되지 않았습니다.')
        body=bytes(result)
        self.policy.check_response(media,body,0)
        return body,media

    def fetch(self,source):
        source.to_dict()
        info=dict(source_id=source.source_id,original_url=source.url,method='real')
        if not self.enabled:
            return FetchedDocument(**info,access_status='blocked',error_type='disabled',error_reason='실제 수집은 기본 비활성입니다.')
        deadline=self.clock()+self.policy.timeout_seconds
        current=source.url; response=None; saved=None; stage='dns'
        try:
            for hop in range(self.policy.max_redirects+1):
                stage='dns'
                allowed=self.destination(current,deadline)
                stage='tcp_connect'
                response=self.transport.open(current,allowed[0],deadline,self.connect_timeout,self.read_timeout)
                try:
                    # 전송 계층이 보고한 실제 peer도 호출 계층에서 재확인합니다.
                    peer=str(ipaddress.ip_address(response.peer_ip))
                    if peer not in allowed or peer!=allowed[0]:
                        raise FetchPolicyError('peer_mismatch','실제 연결 IP가 고정 IP와 다릅니다.')
                    remaining(deadline,self.clock)
                    stage='http_headers'
                    info.update(final_url=current,http_status=response.status)
                    if response.status in (301,302,303,307,308):
                        location=response.headers.get('location')
                        if hop>=self.policy.max_redirects: raise FetchPolicyError('redirect_limit','리디렉션 한도 초과')
                        # 결합 전에 제어 문자·역슬래시를 검사합니다.
                        if not isinstance(location,str) or not location or any(c.isspace() or ord(c)<32 or ord(c)==127 for c in location) or '\\' in location:
                            raise FetchPolicyError('invalid_redirect','리디렉션 위치가 올바르지 않습니다.')
                        target=urljoin(current,location)
                        validate_url(target)
                        current=target
                        continue
                    if response.status!=200:
                        raise FetchPolicyError('http_error','HTTP 200 이외 응답은 원문 성공으로 처리하지 않습니다.')
                    stage='http_body'
                    body,media=self.body(response,deadline)
                    remaining(deadline,self.clock)
                    # 연결 정리 오류를 파일 저장 오류로 오분류하지 않도록 저장 전에 닫습니다.
                    response.close()
                    response=None
                    doc=FetchedDocument(**info,content_type=media,collected_at=datetime.now(ZoneInfo('Asia/Seoul')).isoformat(),
                        access_status='fetched',content_base64=base64.b64encode(body).decode('ascii'),sha256=hashlib.sha256(body).hexdigest())
                    stage='file_storage'
                    saved=self.store.save(body)
                    remaining(deadline,self.clock)
                    doc.storage_path=str(saved)
                    doc.to_dict()
                    return doc
                finally:
                    if response is not None:
                        try:
                            response.close()
                        except OSError:
                            # 이미 발생한 검증/수신 오류를 정리 오류로 덮어쓰지 않습니다.
                            pass
                        response=None
            raise FetchPolicyError('redirect_limit','리디렉션 한도 초과')
        except Exception as exc:
            if saved is not None and saved.exists(): saved.unlink()
            tagged=getattr(exc,'fetch_stage',None)
            if isinstance(tagged,str) and tagged in FAILURE_STAGES:
                stage=tagged
            elif isinstance(exc,ssl.SSLError) and stage=='tcp_connect':
                stage='tls_handshake'
            verify_code,category=tls_diagnostics(exc)
            if isinstance(exc,TimeoutError) or self.clock()>=deadline: code='timeout'
            elif isinstance(exc,FetchPolicyError): code=exc.code
            elif isinstance(exc,ssl.SSLCertVerificationError): code='tls_validation_failed'
            elif isinstance(exc,ssl.SSLError): code='tls_protocol_error'
            elif stage=='file_storage': code='storage_error'
            elif isinstance(exc,(http.client.HTTPException,OSError,zlib.error)): code='download_failed'
            else: code='invalid_response'
            reason={
                'tls_validation_failed':'TLS 인증서 검증이 실패했습니다. 검증 코드와 정규화된 범주를 확인하세요.',
                'tls_protocol_error':'TLS 프로토콜 또는 암호화 연결 오류입니다. 인증서 검증 실패와 구분됩니다.',
                'timeout':'연결·읽기 또는 전체 제한 시간이 만료됐습니다.',
            }.get(code,'원문 수집에 실패했습니다. 안전 제한과 오류 유형을 확인하세요. 일부 원문은 보관하지 않습니다.')
            return FetchedDocument(**info,access_status='failed',error_type=code,
                                   error_reason=reason,failure_stage=stage,
                                   tls_verify_code=verify_code,tls_error_category=category)
