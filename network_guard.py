"""런처 소켓 방어. 오프라인: 루프백만. 공개 HTTPS 모드: 공개 IP의 443 포트만.

Tavily 모드(tavily=True)는 공개 HTTPS 모드에 api.tavily.com 하나만 추가로 허용한다. 다른 API 호스트(OpenAI·Blogger·OAuth)는
계속 차단하며, 수집 정책(fetch_policy)은 api.tavily.com을 수집 대상으로 허용하지 않는다.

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


def install(public_https=False, tavily=False):
    """소켓 모듈에 방어를 설치합니다. public_https가 False면 외부 연결은 전혀 없습니다."""
    real_getaddrinfo = socket.getaddrinfo

    def checked(address):
        if type(address) is not tuple or not address:
            raise OSError(DENIED)
        host, port = address[0], address[1]
        if _local(host):
            return
        if public_https and port == 443 and _public_ip(host):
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
        if not public_https or str(port) not in ('443', 'https'):
            raise OSError(DENIED)
        name = host.decode('ascii', 'replace') if isinstance(host, bytes) else host
        name = str(name).rstrip('.').lower()
        if tavily and name == TAVILY_HOST:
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
        return infos

    socket.getaddrinfo = resolve_guarded
