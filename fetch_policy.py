"""네트워크 없이 적용하는 URL·리디렉션·응답 제한 정책.

호스트 이름의 실제 접속 승인은 외부에서 전달한 전체 DNS 결과가 필요합니다.
이 모듈은 DNS 조회 또는 HTTP 요청을 하지 않습니다.
"""
from dataclasses import dataclass
import ipaddress
import math
import re
from urllib.parse import urlsplit, urljoin


class FetchPolicyError(ValueError):
    def __init__(self, code, reason):
        self.code = code
        super().__init__(reason)


# 키가 없어도 접근하지 않을 API 호스트(다층 방어). 실행기·런처 모두 이 목록을 재사용합니다.
BLOCKED_API_HOSTS = frozenset({
    'api.openai.com', 'api.tavily.com', 'oauth2.googleapis.com',
    'accounts.google.com', 'www.googleapis.com', 'blogger.googleapis.com',
})


def public_ip(value):
    try:
        ip = ipaddress.ip_address(value)
    except (ValueError, TypeError):
        raise FetchPolicyError('invalid_address', '목적지 IP 형식이 올바르지 않습니다.') from None
    effective = ip.ipv4_mapped if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped else ip
    # 일부 클라우드 플랫폼 주소는 공인 대역에 있어도 내부 서비스에 사용됩니다.
    special = effective == ipaddress.ip_address('168.63.129.16')
    transition = isinstance(ip, ipaddress.IPv6Address) and any(
        ip in ipaddress.ip_network(network) for network in ('64:ff9b::/96', '64:ff9b:1::/48', '2002::/16', '2001::/32')
    )
    if special or transition or not effective.is_global or effective.is_multicast or effective.is_reserved or effective.is_unspecified:
        raise FetchPolicyError('blocked_address', '내부망·특수 목적 IP에는 접근할 수 없습니다.')
    return ip


def validate_url(url):
    """문자열 수준 검사만 수행합니다. DNS 기반 접속 허용을 뜻하지 않습니다."""
    if type(url) is not str or not url or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in url) or '\\' in url:
        raise FetchPolicyError('invalid_url', '공백·제어 문자·역슬래시가 없는 URL이 필요합니다.')
    try:
        parsed = urlsplit(url)
        host = parsed.hostname
        port = parsed.port
    except ValueError:
        raise FetchPolicyError('invalid_url', 'URL 구조가 올바르지 않습니다.') from None
    if parsed.scheme not in ('http', 'https') or not host or parsed.username is not None or parsed.password is not None:
        raise FetchPolicyError('invalid_url', '인증 정보가 없는 HTTP(S) URL만 허용합니다.')
    if port not in (None, 80, 443) or '%' in host:
        raise FetchPolicyError('invalid_url', '기본 웹 포트만 허용하며 인코딩된 호스트·IPv6 영역 ID는 허용하지 않습니다.')
    host = host.rstrip('.').lower()
    if host in ('localhost', 'metadata.google.internal', 'metadata', 'instance-data') or host.endswith(('.localhost', '.local', '.internal', '.lan', '.home', '.test', '.invalid')):
        raise FetchPolicyError('blocked_host', '로컬·내부망·메타데이터 호스트는 허용하지 않습니다.')
    if host in BLOCKED_API_HOSTS:
        raise FetchPolicyError('blocked_host', '수집 대상이 될 수 없는 API 호스트입니다.')
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if '.' not in host or re.fullmatch(r'[0-9.]+', host) or any(label.startswith('0x') for label in host.split('.')):
            raise FetchPolicyError('invalid_host', '축약 IP·정수 IP 또는 내부 단일 호스트 이름은 허용하지 않습니다.')
        if any(not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', label) for label in host.split('.')):
            raise FetchPolicyError('invalid_host', '정규화된 ASCII 호스트 이름이 필요합니다.')
    else:
        public_ip(host)
    return url


def authorize_destination(url, resolved_ips=None):
    """실제 연결 전 검사. DNS 결과는 해당 URL 호스트에 대해 수집기가 제공해야 합니다."""
    validate_url(url)
    host = urlsplit(url).hostname.rstrip('.').lower()
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        if type(resolved_ips) not in (list, tuple) or not resolved_ips:
            raise FetchPolicyError('dns_required', '전체 DNS 응답을 확인하기 전에는 접속할 수 없습니다.')
        return tuple(str(public_ip(ip)) for ip in resolved_ips)
    return (str(public_ip(str(literal))),)


@dataclass(frozen=True)
class FetchPolicy:
    max_bytes: int = 2 * 1024 * 1024
    timeout_seconds: float = 10
    max_redirects: int = 3

    def __post_init__(self):
        if type(self.max_bytes) is not int or self.max_bytes < 1 or type(self.max_redirects) is not int or self.max_redirects < 0:
            raise ValueError('크기·리디렉션 제한은 올바른 정수여야 합니다.')
        if type(self.timeout_seconds) not in (int, float) or not math.isfinite(self.timeout_seconds) or self.timeout_seconds <= 0:
            raise ValueError('시간 제한은 양수여야 합니다.')

    def redirect(self, current_url, location, resolved_ips=None, *, hop=1):
        validate_url(current_url)
        if type(hop) is not int or hop < 1 or hop > self.max_redirects:
            raise FetchPolicyError('redirect_limit', '리디렉션 횟수 제한을 초과했습니다.')
        if type(location) is not str or not location:
            raise FetchPolicyError('invalid_redirect', '리디렉션 위치가 없습니다.')
        # urljoin이 제어 문자를 정규화하기 전에 거부합니다.
        if any(c.isspace() or ord(c) < 32 for c in location) or '\\' in location:
            raise FetchPolicyError('invalid_redirect', '리디렉션 위치에 허용되지 않는 문자가 있습니다.')
        target = urljoin(current_url, location)
        authorize_destination(target, resolved_ips)
        return target

    def check_response(self, content_type, body, elapsed_seconds):
        if type(body) is not bytes:
            raise FetchPolicyError('invalid_body', '원문 바이트가 필요합니다.')
        if type(elapsed_seconds) not in (int, float) or not math.isfinite(elapsed_seconds) or elapsed_seconds < 0:
            raise FetchPolicyError('invalid_elapsed', '경과 시간이 올바르지 않습니다.')
        if elapsed_seconds > self.timeout_seconds:
            raise FetchPolicyError('timeout', '원문 수집 시간 제한을 초과했습니다.')
        if len(body) > self.max_bytes:
            raise FetchPolicyError('size_limit', '원문 응답 크기 제한을 초과했습니다.')
        if type(content_type) is not str:
            raise FetchPolicyError('unsupported_content', '콘텐츠 유형을 확인할 수 없습니다.')
        media = content_type.split(';', 1)[0].strip().lower()
        if media == 'application/pdf' and body.startswith(b'%PDF-'):
            return 'pdf'
        if media == 'text/html' and body.lstrip().lower().startswith((b'<!doctype html', b'<html')):
            return 'html'
        raise FetchPolicyError('unsupported_content', 'HTML·PDF 유형 또는 파일 시그니처가 일치하지 않습니다.')
