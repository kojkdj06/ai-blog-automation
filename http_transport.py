"""IP 고정 HTTP 전송. 기본 차단. 프록시·쿠키·인증·자동 재시도 없음."""
import http.client
import ipaddress
import multiprocessing
import socket
import ssl
import threading
import time
from urllib.parse import urlsplit, quote
from fetch_policy import FetchPolicyError, public_ip


def remaining(deadline, clock=time.monotonic):
    value=deadline-clock()
    if value <= 0:
        raise TimeoutError('전체 시간 제한')
    return value


def _dns_worker(host, port, sender):
    try:
        addresses=list(dict.fromkeys(row[4][0] for row in socket.getaddrinfo(host,port,type=socket.SOCK_STREAM)))
        sender.send(addresses)
    except Exception:
        sender.send(None)
    finally:
        sender.close()


def resolve_bounded(host, port, deadline):
    """OS DNS 조회를 종료 가능한 별도 프로세스에서 수행합니다."""
    context=multiprocessing.get_context('spawn')
    receiver,sender=context.Pipe(duplex=False)
    process=context.Process(target=_dns_worker,args=(host,port,sender),daemon=True)
    try:
        process.start()
        sender.close()
        if not receiver.poll(remaining(deadline)):
            raise TimeoutError('DNS 시간 제한')
        result=receiver.recv()
        remaining(deadline)
        if not result:
            raise FetchPolicyError('dns_failed','DNS 주소를 확보하지 못했습니다.')
        return result
    finally:
        receiver.close(); sender.close()
        if process.pid is not None:
            if process.is_alive(): process.terminate()
            process.join(timeout=1)


class PinnedResponse:
    def __init__(self, response, sock, timer, deadline, read_timeout, clock):
        self.response=response; self.sock=sock; self.timer=timer
        self.deadline=deadline; self.read_timeout=read_timeout; self.clock=clock
        self.status=response.status
        self.peer_ip=sock.getpeername()[0]
        self.headers={}
        for key,value in response.getheaders():
            name=key.lower()
            if name in self.headers:
                self.close()
                raise FetchPolicyError('duplicate_header','중복 HTTP 헤더는 허용하지 않습니다.')
            self.headers[name]=value
    def read(self, size):
        self.sock.settimeout(min(self.read_timeout,remaining(self.deadline,self.clock)))
        data=self.response.read1(size)
        remaining(self.deadline,self.clock)
        return data
    def close(self):
        self.timer.cancel()
        try: self.response.close()
        finally: self.sock.close()


class PinnedHTTPTransport:
    def __init__(self, *, enabled=False, clock=time.monotonic):
        self.enabled=enabled; self.clock=clock

    def open(self, url, ip, deadline, connect_timeout, read_timeout):
        if not self.enabled:
            raise FetchPolicyError('disabled','실제 HTTP 전송이 비활성입니다.')
        parsed=urlsplit(url)
        host=parsed.hostname.rstrip('.')
        port=parsed.port or (443 if parsed.scheme=='https' else 80)
        public_ip(ip)
        address=ipaddress.ip_address(ip)
        remaining(deadline,self.clock)
        sock=socket.socket(socket.AF_INET6 if address.version==6 else socket.AF_INET,socket.SOCK_STREAM)
        holder=[sock]
        def expire():
            try: holder[0].shutdown(socket.SHUT_RDWR)
            except OSError: pass
            holder[0].close()
        timer=threading.Timer(max(0,deadline-self.clock()),expire)
        timer.daemon=True
        response=None
        stage='tcp_connect'
        try:
            timer.start()
            sock.settimeout(min(connect_timeout,remaining(deadline,self.clock)))
            # hostname으로 다시 연결하지 않습니다. 이미 검증한 숫자 IP로 직접 연결합니다.
            sock.connect((str(address),port))
            if ipaddress.ip_address(sock.getpeername()[0]) != address:
                raise FetchPolicyError('peer_mismatch','연결 IP가 허용된 IP와 다릅니다.')
            if parsed.scheme=='https':
                stage='tls_handshake'
                context=ssl.create_default_context()
                # SNI 및 인증서 hostname 검증은 URL의 원래 호스트를 사용합니다.
                sock=context.wrap_socket(sock,server_hostname=host,do_handshake_on_connect=False)
                holder[0]=sock
                sock.settimeout(min(connect_timeout,remaining(deadline,self.clock)))
                sock.do_handshake()
                if ipaddress.ip_address(sock.getpeername()[0]) != address:
                    raise FetchPolicyError('peer_mismatch','TLS 연결 IP가 허용된 IP와 다릅니다.')
            stage='http_headers'
            sock.settimeout(min(read_timeout,remaining(deadline,self.clock)))
            path=quote(parsed.path or '/',safe="/%:@!$&'()*+,;=-._~")
            if parsed.query: path+='?'+quote(parsed.query,safe="%=&/:?@!$'()*+,;~-._")
            header_host='['+host+']' if ':' in host else host
            if parsed.port is not None: header_host+=':'+str(port)
            message=f'GET {path} HTTP/1.1\r\nHost: {header_host}\r\nAccept: text/html, application/pdf\r\nAccept-Encoding: gzip, identity\r\nConnection: close\r\nUser-Agent: AIBlogDocumentFetcher/0.3\r\n\r\n'
            sock.sendall(message.encode('ascii'))
            response=http.client.HTTPResponse(sock)
            response.begin()
            remaining(deadline,self.clock)
            return PinnedResponse(response,sock,timer,deadline,read_timeout,self.clock)
        except BaseException as exc:
            # 예외 유형을 보존하면서 고정된 단계 이름만 상위 수집기에 전달합니다.
            exc.fetch_stage=stage
            timer.cancel()
            try:
                if response is not None: response.close()
            except OSError:
                pass
            try:
                holder[0].close()
            except OSError:
                pass
            raise
