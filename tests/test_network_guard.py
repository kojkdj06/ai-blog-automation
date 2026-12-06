"""런처 네트워크 방어 검증. 가짜 DNS·가짜 connect만 사용하며 실제 외부 접속은 없습니다."""
import socket
import unittest
from pathlib import Path
from unittest.mock import patch

import network_guard
from fetch_policy import BLOCKED_API_HOSTS, FetchPolicyError, validate_url

ROOT = Path(__file__).resolve().parents[1]
PUBLIC, PRIVATE, LOOP, LINK, RESERVED = '93.184.216.34', '10.0.0.5', '127.0.0.1', '169.254.169.254', '240.0.0.1'
FAKE_DNS = {
    'public.example.com': [PUBLIC], 'internal.example.com': [PRIVATE],
    'mixed.example.com': [PUBLIC, PRIVATE], 'loop.example.com': [LOOP],
    'link.example.com': [LINK], 'reserved.example.com': [RESERVED],
    'localhost.localdomain': [LOOP], 'api.openai.com': [PUBLIC], 'generativelanguage.googleapis.com': [PUBLIC],
    'api.tavily.com': [PUBLIC], 'blogger.googleapis.com': [PUBLIC], 'oauth2.googleapis.com': [PUBLIC],
    'accounts.google.com': [PUBLIC], 'www.googleapis.com': [PUBLIC],
}


def fake_getaddrinfo(host, port, *args, **kwargs):
    name = host.decode() if isinstance(host, bytes) else host
    if name in ('localhost', '127.0.0.1'):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('127.0.0.1', port))]
    if name not in FAKE_DNS:
        raise socket.gaierror('fake: unknown host')
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', (ip, port)) for ip in FAKE_DNS[name]]


class GuardCase(unittest.TestCase):
    def setUp(self):
        self.connected = []
        record = lambda sock, address: self.connected.append(address) or 0
        for target, value in (('getaddrinfo', fake_getaddrinfo),):
            patcher = patch.object(socket, target, value); patcher.start(); self.addCleanup(patcher.stop)
        for name in ('connect', 'connect_ex', 'sendto'):
            patcher = patch.object(socket.socket, name, record if name != 'sendto' else (lambda s, data, addr: self.connected.append(addr) or 0))
            patcher.start(); self.addCleanup(patcher.stop)

    def install(self, public_https):
        network_guard.install(public_https=public_https)
        self.sock = socket.socket.__new__(socket.socket)

    def allowed(self, host, port=443):
        try:
            socket.getaddrinfo(host, port)
        except OSError as error:
            if str(error) != network_guard.DENIED:
                raise
            return False
        return True

    def connectable(self, address):
        before = len(self.connected)
        try:
            self.sock.connect(address)
        except OSError:
            return False
        return len(self.connected) == before + 1


class PublicHttpsMode(GuardCase):
    def setUp(self):
        super().setUp(); self.install(True)

    def test_public_host_allowed(self):
        self.assertTrue(self.allowed('public.example.com'))
        self.assertTrue(self.allowed('generativelanguage.googleapis.com'))
        self.assertTrue(self.allowed(b'public.example.com', 'https'))
        self.assertTrue(self.connectable((PUBLIC, 443)))
        self.assertTrue(self.connectable(('2606:2800:220:1:248:1893:25c8:1946', 443, 0, 0)))

    def test_hostname_resolving_to_internal_ip_blocked(self):
        for name in ('internal.example.com', 'mixed.example.com', 'loop.example.com',
                     'link.example.com', 'reserved.example.com'):
            self.assertFalse(self.allowed(name), name)

    def test_internal_ip_connect_blocked(self):
        for ip in (PRIVATE, LINK, RESERVED, '192.168.1.1', '100.64.0.1', 'fd00::1', 'fe80::1'):
            self.assertFalse(self.connectable((ip, 443)), ip)

    def test_non_443_port_blocked(self):
        for port in (80, 8080, 22, 8501):
            self.assertFalse(self.allowed('public.example.com', port))
            self.assertFalse(self.connectable((PUBLIC, port)))

    def test_blocked_api_hosts_blocked_in_every_layer(self):
        self.assertEqual(BLOCKED_API_HOSTS, {
            'api.openai.com', 'api.tavily.com', 'oauth2.googleapis.com', 'accounts.google.com',
            'www.googleapis.com', 'blogger.googleapis.com'})
        for host in BLOCKED_API_HOSTS:
            for variant in (host, host.upper(), host + '.'):
                self.assertFalse(self.allowed(variant), variant)           # 런처 이름 확인
            with self.assertRaises(FetchPolicyError) as raised:             # 수집 정책
                validate_url(f'https://{host}/x')
            self.assertEqual(raised.exception.code, 'blocked_host')

    def test_internal_names_and_local_traffic(self):
        for name in ('localhost.localdomain', 'metadata.google.internal', 'router.local', 'intranet'):
            self.assertFalse(self.allowed(name), name)
        self.assertTrue(self.connectable((LOOP, 8501)))
        self.assertTrue(self.connectable(('::1', 8501, 0, 0)))
        self.assertFalse(self.connectable('/tmp/x.sock'))

    def test_udp_follows_same_rule(self):
        self.sock.sendto(b'x', (LOOP, 9)); self.assertEqual(self.connected[-1], (LOOP, 9))
        for address in ((PUBLIC, 53), (PRIVATE, 443)):
            with self.assertRaises(OSError):
                self.sock.sendto(b'x', address)


class TavilyMode(GuardCase):
    """api.tavily.com is the one extra host; everything else stays as in public HTTPS mode."""

    def setUp(self):
        super().setUp()
        network_guard.install(public_https=True, tavily=True)
        self.sock = socket.socket.__new__(socket.socket)

    def test_only_api_tavily_com_is_added(self):
        self.assertTrue(self.allowed('api.tavily.com'))
        self.assertTrue(self.allowed('public.example.com'))
        for host in sorted(BLOCKED_API_HOSTS - {'api.tavily.com'}):
            self.assertFalse(self.allowed(host), host)  # Blogger, OAuth and OpenAI hosts stay closed

    def test_tavily_host_still_needs_port_443_and_a_public_address(self):
        self.assertFalse(self.allowed('api.tavily.com', 80))
        self.assertFalse(self.connectable((PRIVATE, 443)))
        FAKE_DNS['api.tavily.com'] = [PRIVATE]
        try:
            self.assertFalse(self.allowed('api.tavily.com'))
        finally:
            FAKE_DNS['api.tavily.com'] = [PUBLIC]

    def test_collection_policy_still_refuses_the_tavily_host(self):
        with self.assertRaises(FetchPolicyError):
            validate_url('https://api.tavily.com/search')

    def test_public_mode_without_the_flag_keeps_tavily_closed(self):
        network_guard.install(public_https=True)
        self.assertFalse(self.allowed('api.tavily.com'))


class OfflineMode(GuardCase):
    def setUp(self):
        super().setUp(); self.install(False)

    def test_no_external_connection_at_all(self):
        for name in ('public.example.com', 'generativelanguage.googleapis.com'):
            self.assertFalse(self.allowed(name), name)
        self.assertFalse(self.connectable((PUBLIC, 443)))
        self.assertFalse(self.connectable((PRIVATE, 443)))

    def test_loopback_still_works(self):
        self.assertTrue(self.allowed('localhost', 8501))
        self.assertTrue(self.connectable((LOOP, 8501)))


class LauncherWiring(unittest.TestCase):
    def test_launcher_uses_shared_guard_and_mode(self):
        script = (ROOT / 'scripts' / 'Start-AIBlog.ps1').read_text(encoding='utf-8')
        self.assertIn('network_guard', script)
        self.assertIn("$networkMode = if ($Tavily) { 'public-https-tavily' } elseif ($GeminiFree) { 'public-https' } else { '-' }", script)
        self.assertIn('tavily=(sys.argv[2] == "public-https-tavily")', script)
        self.assertNotIn('ALLOWED_HOSTS', script)
        self.assertNotIn('generativelanguage', script)
        self.assertIn('& $python -I -B - $app $networkMode $root', script)


if __name__ == '__main__':
    unittest.main()
