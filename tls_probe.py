"""example.com:443 전용 TLS 진단. 기본 차단, HTTP 및 재시도 경로 없음."""
import argparse
import ipaddress
import json
import math
import multiprocessing
import os
import socket
import ssl
import threading
import time
import warnings

from fetch_policy import authorize_destination, FetchPolicyError
from http_transport import remaining, resolve_bounded
from http_fetcher import tls_diagnostics
from tls_offline import collect_local_trust, inspect_tls_object, OfflineDiagnosticError, safe_error

HOST='example.com'
PORT=443


class SafeArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        # 잘못 전달한 URL/비밀 값이 argparse 오류에 반사되지 않게 합니다.
        self.exit(2,'지원하지 않거나 올바르지 않은 옵션입니다. --help로 사용법을 확인하세요.\n')


class TLSProbe:
    def __init__(self, *, enabled=False, approved=False, total_timeout=10, connect_timeout=5, handshake_timeout=5,
                 resolver=None, socket_factory=None, context_factory=None, trust_collector=None,
                 chain_inspector=None, timer_factory=None, clock=time.monotonic):
        if any(type(v) not in (int,float) or not math.isfinite(v) or v<=0 for v in (total_timeout,connect_timeout,handshake_timeout)):
            raise ValueError('시간 제한은 양수여야 합니다.')
        self.enabled=enabled; self.approved=approved; self.used=False
        self._claim_lock=threading.Lock()
        self.total_timeout=total_timeout; self.connect_timeout=connect_timeout; self.handshake_timeout=handshake_timeout
        self.resolver=resolver or resolve_bounded
        self.socket_factory=socket_factory or socket.socket
        self.context_factory=context_factory or ssl.create_default_context
        self.trust_collector=trust_collector or collect_local_trust
        self.chain_inspector=chain_inspector or inspect_tls_object
        self.timer_factory=timer_factory or threading.Timer
        self.clock=clock

    def run(self):
        report={'status':'disabled','host':HOST,'port':PORT,'dns_attempts':0,'connection_attempts':0,
                'handshake_succeeded':False,'peer_ip_verified':False,'failure_stage':None,
                'error_type':None,'tls_verify_code':None,'tls_error_category':None,
                'chain_status':'not_requested','chain_analysis':None,'http_requests':0,
                'cleanup_complete':True,'probe_disabled_after':True,
                'limits':{'total_seconds':self.total_timeout,'connect_seconds':self.connect_timeout,
                          'handshake_seconds':self.handshake_timeout,'max_tcp_tls_attempts':1}}
        raw=None; tls=None; timer=None; closed_by_inspector=False
        stage='preflight'; deadline=self.clock()+self.total_timeout
        try:
            if not self.enabled: return report
            if not self.approved:
                report.update(status='blocked',error_type='approval_required'); return report
            with self._claim_lock:
                if self.used:
                    report.update(status='blocked',error_type='probe_already_used'); return report
                self.used=True
            if os.environ.get('SSLKEYLOGFILE'):
                raise OfflineDiagnosticError('keylog_configuration_present')
            snapshot=self.trust_collector()
            allowed_counts=('windows_unique_certificates','python_enumerable_ca_count','exact_der_overlap_count',
                            'windows_not_in_python_ca_count','python_ca_not_in_windows_count','context_load_warning_count')
            report['local_trust_counts']={key:value for key,value in snapshot.summary.items()
                                          if key in allowed_counts and type(value) is int and value>=0}
            with warnings.catch_warnings(record=True) as captured:
                warnings.simplefilter('always')
                context=self.context_factory()
            report['probe_context_warning_count']=len(captured)
            if context.verify_mode!=ssl.CERT_REQUIRED or context.check_hostname is not True:
                raise OfflineDiagnosticError('unsafe_tls_context')
            remaining(deadline,self.clock)
            stage='dns'; report['dns_attempts']=1
            addresses=self.resolver(HOST,PORT,deadline)
            remaining(deadline,self.clock)
            allowed=authorize_destination('https://'+HOST+'/',addresses)
            selected=allowed[0]
            address=ipaddress.ip_address(selected)
            stage='tcp_connect'
            raw=self.socket_factory(socket.AF_INET6 if address.version==6 else socket.AF_INET,socket.SOCK_STREAM)
            holder=[raw]
            def expire():
                try: holder[0].shutdown(socket.SHUT_RDWR)
                except OSError: pass
                try: holder[0].close()
                except OSError: pass
            timer=self.timer_factory(max(0,deadline-self.clock()),expire)
            timer.daemon=True; timer.start()
            raw.settimeout(min(self.connect_timeout,remaining(deadline,self.clock)))
            report['connection_attempts']=1
            raw.connect((selected,PORT))
            if str(ipaddress.ip_address(raw.getpeername()[0]))!=selected:
                raise FetchPolicyError('peer_mismatch','연결 주소 불일치')
            report['peer_ip_verified']=True
            stage='tls_handshake'
            tls=context.wrap_socket(raw,server_hostname=HOST,do_handshake_on_connect=False)
            holder[0]=tls
            tls.settimeout(min(self.handshake_timeout,remaining(deadline,self.clock)))
            handshake_error=None
            try:
                tls.do_handshake()
                report['handshake_succeeded']=True
            except ssl.SSLError as exc:
                handshake_error=exc
                code,category=tls_diagnostics(exc)
                report.update(tls_verify_code=code,tls_error_category=category,
                              error_type='tls_validation_failed' if isinstance(exc,ssl.SSLCertVerificationError) else 'tls_protocol_error',
                              failure_stage=stage)
            remaining(deadline,self.clock)
            if str(ipaddress.ip_address(tls.getpeername()[0]))!=selected:
                raise FetchPolicyError('peer_mismatch','TLS 연결 주소 불일치')
            stage='chain_query'
            report['chain_status']='chain_unavailable'
            analysis=self.chain_inspector(tls,snapshot)
            closed_by_inspector=analysis.get('object_closed') is True
            remaining(deadline,self.clock)
            report['chain_status']=analysis.get('status','chain_unavailable')
            report['chain_analysis']=analysis
            if report['chain_status']!='candidate_analysis_only':
                report['status']='chain_unavailable'
                if report['error_type'] is None: report['error_type']='chain_unavailable'
                if report['failure_stage'] is None: report['failure_stage']=stage
            else:
                report['status']='handshake_failed' if handshake_error else 'handshake_succeeded'
        except Exception as exc:
            report['status']='failed'
            report['failure_stage']=stage
            if isinstance(exc,TimeoutError) or self.clock()>=deadline:
                report['error_type']='timeout'
            elif isinstance(exc,OfflineDiagnosticError): report['error_type']=safe_error(exc)
            elif isinstance(exc,FetchPolicyError):
                allowed_errors={'blocked_address','blocked_host','dns_required','invalid_address','invalid_url','invalid_host','peer_mismatch','dns_failed'}
                report['error_type']=exc.code if exc.code in allowed_errors else 'destination_rejected'
            elif isinstance(exc,ssl.SSLError):
                report['tls_verify_code'],report['tls_error_category']=tls_diagnostics(exc)
                report['error_type']='tls_validation_failed' if isinstance(exc,ssl.SSLCertVerificationError) else 'tls_protocol_error'
            else: report['error_type']='diagnostic_failed'
            if report['connection_attempts']:
                report['chain_status']='chain_unavailable'
        finally:
            if timer is not None: timer.cancel()
            for item in ([tls] if tls is not None and not closed_by_inspector else [])+([raw] if raw is not None else []):
                try: item.close()
                except Exception: report['cleanup_complete']=False
            if report.get('chain_analysis',{}):
                if report['chain_analysis'].get('object_closed') is not True:
                    report['cleanup_complete']=False
            self.enabled=False; self.approved=False
            report['probe_disabled_after']=not self.enabled
        return report


def main(argv=None, *, probe_factory=None, output=None):
    parser=SafeArgumentParser(description=__doc__)
    parser.add_argument('--execute',action='store_true',help='고정 대상에 실제 연결 실행')
    parser.add_argument('--approve-tls-connect',action='store_true',help='별도 사용자 승인 후 1회 DNS/TCP/TLS 진단 허용')
    args=parser.parse_args(argv)
    factory=probe_factory or TLSProbe
    probe=factory(enabled=args.execute,approved=args.approve_tls_connect)
    report=probe.run()
    sink=output or (lambda value:print(json.dumps(value,ensure_ascii=False,indent=2)))
    sink(report)
    return 0 if report['status'] in ('disabled','handshake_succeeded') else 1


if __name__=='__main__':
    multiprocessing.freeze_support()
    raise SystemExit(main())
