"""런처 소켓 방어. 오프라인: 루프백만. 공개 HTTPS 모드: 공개 IP의 443 포트만.

Tavily 모드(tavily=True)는 공개 HTTPS 모드에 api.tavily.com 하나만 추가로 허용한다. 다른 API 호스트(OpenAI·Blogger·OAuth)는
계속 차단하며, 수집 정책(fetch_policy)은 api.tavily.com을 수집 대상으로 허용하지 않는다.

Blogger 모드(blogger=True)는 어느 모드에든 Python이 직접 쓰는 Google 호스트 2개(BLOGGER_HOSTS)만 추가로 연다:
oauth2.googleapis.com(토큰 교환·갱신), www.googleapis.com(Blogger API v3). accounts.google.com 로그인 화면은 사용자의
브라우저가 열기 때문에 Python 프로세스에는 열지 않고, blogger.googleapis.com은 코드가 쓰지 않아 계속 막는다.
오프라인 모드와 함께 쓰면 이 두 호스트가 해석한 공개 IP의 443 포트 외에는 여전히 아무 외부 연결도 없다.
수집 정책(fetch_policy)은 이 호스트들을 계속 수집 대상에서 거부한다.

수집 정책(fetch_policy)의 IP·호스트 검사를 재사용하며 별도 규칙을 만들지 않습니다.
"""
import ipaddress
import socket

from fetch_policy import BLOCKED_API_HOSTS, FetchPolicyError, public_ip, validate_url

DENIED = 'External network is disabled in this launcher.'


def _local(host):
    if host in (None, '', 'localhost', b'localhost'):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _public_ip(host):
    try:
        public_ip(host)
    except FetchPolicyError:
        return False
    return True


TAVILY_HOST = 'api.tavily.com'
BLOGGER_HOSTS = frozenset({'oauth2.googleapis.com', 'www.googleapis.com'})


def _ip_key(value):
    try:
        return ipaddress.ip_address(value)
    except (ValueError, TypeError):
        return None


def install(public_https=False, tavily=False, blogger=False):
    """소켓 모듈에 방어를 설치합니다. public_https와 blogger가 모두 False면 외부 연결은 전혀 없습니다."""
    real_getaddrinfo = socket.getaddrinfo
    blogger_ips = set()  # IPs that BLOGGER_HOSTS resolved to; only these may be reached without public_https

    def checked(address):
        if type(address) is not tuple or not address:
            raise OSError(DENIED)
        host, port = address[0], address[1]
        if _local(host):
            return
        if public_https and port == 443 and _public_ip(host):
            return
        if blogger and port == 443 and _ip_key(host) in blogger_ips and _public_ip(host):
            return
        raise OSError(DENIED)

    def guard(method, select_address):
        def invoke(sock, *args, **kwargs):
            checked(select_address(*args, **kwargs))
            return method(sock, *args, **kwargs)
        return invoke

    for name in ('connect', 'connect_ex'):
        setattr(socket.socket, name, guard(getattr(socket.socket, name), lambda address: address))
    socket.socket.sendto = guard(socket.socket.sendto, lambda *args: args[-1])

    def resolve_guarded(host, port=None, *args, **kwargs):
        if _local(host):
            return real_getaddrinfo(host, port, *args, **kwargs)
        if str(port) not in ('443', 'https'):
            raise OSError(DENIED)
        name = host.decode('ascii', 'replace') if isinstance(host, bytes) else host
        name = str(name).rstrip('.').lower()
        opened_for_blogger = blogger and name in BLOGGER_HOSTS
        if not public_https and not opened_for_blogger:
            raise OSError(DENIED)
        if opened_for_blogger:
            pass  # Blogger 모드가 여는 Google 호스트 2개; 아래 공개 IP 검사는 그대로 적용
        elif tavily and name == TAVILY_HOST:
            pass  # the one API host opened for 자료 찾기; the IP check below still applies
        else:
            if name in BLOCKED_API_HOSTS:
                raise OSError(DENIED)
            try:
                validate_url('https://' + name)
            except FetchPolicyError:
                raise OSError(DENIED) from None
        infos = real_getaddrinfo(host, port, *args, **kwargs)
        # 이름이 하나라도 사설·루프백·링크로컬·예약 IP로 해석되면 전부 거부(DNS 내부망 우회 방지)
        if not infos or not all(_public_ip(info[4][0]) for info in infos):
            raise OSError(DENIED)
        if opened_for_blogger:
            blogger_ips.update(ip for ip in (_ip_key(info[4][0]) for info in infos) if ip is not None)
        return infos

    socket.getaddrinfo = resolve_guarded
