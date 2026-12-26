"""런처 네트워크 방어 검증. 가짜 DNS·가짜 connect만 사용하며 실제 외부 접속은 없습니다."""
import socket
import sys
import types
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


GOOGLE_TOKEN_IP, GOOGLE_API_IP = '142.250.0.10', '142.250.0.20'


class BloggerOfflineMode(GuardCase):
    """오프라인 + Blogger: Python이 쓰는 Google 호스트 2개와 그 해석 IP의 443만 열린다."""

    def setUp(self):
        super().setUp()
        for host, ip in (('oauth2.googleapis.com', GOOGLE_TOKEN_IP), ('www.googleapis.com', GOOGLE_API_IP)):
            patcher = patch.dict(FAKE_DNS, {host: [ip]}); patcher.start(); self.addCleanup(patcher.stop)
        network_guard.install(public_https=False, blogger=True)
        self.sock = socket.socket.__new__(socket.socket)

    def test_exactly_the_two_blogger_hosts_are_opened(self):
        self.assertEqual(network_guard.BLOGGER_HOSTS, {'oauth2.googleapis.com', 'www.googleapis.com'})
        for host in ('oauth2.googleapis.com', 'www.googleapis.com', b'oauth2.googleapis.com'):
            self.assertTrue(self.allowed(host), host)
        # 로그인 화면은 브라우저가 연다. 쓰지 않는 Blogger 호스트·다른 API·일반 웹은 계속 닫힌다.
        for host in ('accounts.google.com', 'blogger.googleapis.com', 'api.openai.com', 'api.tavily.com',
                     'generativelanguage.googleapis.com', 'public.example.com'):
            self.assertFalse(self.allowed(host), host)

    def test_connect_only_to_addresses_the_blogger_hosts_resolved(self):
        self.assertFalse(self.connectable((GOOGLE_API_IP, 443)))  # not resolved yet
        socket.getaddrinfo('www.googleapis.com', 443)
        self.assertTrue(self.connectable((GOOGLE_API_IP, 443)))
        self.assertFalse(self.connectable((GOOGLE_API_IP, 80)))
        self.assertFalse(self.connectable((GOOGLE_TOKEN_IP, 443)))  # other host not resolved
        self.assertFalse(self.connectable((PUBLIC, 443)))
        self.assertFalse(self.connectable((PRIVATE, 443)))
        self.assertTrue(self.connectable((LOOP, 8501)))  # OAuth callback listener stays local

    def test_blogger_hosts_still_need_port_443_and_public_addresses(self):
        self.assertFalse(self.allowed('www.googleapis.com', 80))
        FAKE_DNS['oauth2.googleapis.com'] = [PRIVATE]
        self.assertFalse(self.allowed('oauth2.googleapis.com'))
        self.assertFalse(self.connectable((PRIVATE, 443)))
        FAKE_DNS['www.googleapis.com'] = [GOOGLE_API_IP, LINK]
        self.assertFalse(self.allowed('www.googleapis.com'))
        self.assertFalse(self.connectable((GOOGLE_API_IP, 443)))  # rejected answer adds nothing

    def test_udp_stays_closed(self):
        socket.getaddrinfo('www.googleapis.com', 443)
        with self.assertRaises(OSError):
            self.sock.sendto(b'x', (GOOGLE_API_IP, 53))

    def test_collection_policy_still_refuses_every_google_api_host(self):
        for host in network_guard.BLOGGER_HOSTS | {'accounts.google.com', 'blogger.googleapis.com'}:
            with self.assertRaises(FetchPolicyError):
                validate_url(f'https://{host}/x')


class BloggerWithOtherModes(GuardCase):
    def test_public_https_plus_blogger_adds_only_the_two_hosts(self):
        network_guard.install(public_https=True, blogger=True)
        for host in network_guard.BLOGGER_HOSTS:
            self.assertTrue(self.allowed(host), host)
        self.assertTrue(self.allowed('public.example.com'))
        for host in sorted(BLOCKED_API_HOSTS - network_guard.BLOGGER_HOSTS):
            self.assertFalse(self.allowed(host), host)

    def test_tavily_plus_blogger(self):
        network_guard.install(public_https=True, tavily=True, blogger=True)
        for host in network_guard.BLOGGER_HOSTS | {'api.tavily.com'}:
            self.assertTrue(self.allowed(host), host)
        for host in ('api.openai.com', 'accounts.google.com', 'blogger.googleapis.com'):
            self.assertFalse(self.allowed(host), host)

    def test_without_the_flag_blogger_hosts_stay_closed(self):
        for public in (False, True):
            network_guard.install(public_https=public)
            for host in network_guard.BLOGGER_HOSTS:
                self.assertFalse(self.allowed(host), (public, host))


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
        self.assertIn('mode, _, extra = sys.argv[2].partition("+")', script)
        self.assertIn('tavily=(mode == "public-https-tavily")', script)
        self.assertIn('blogger=(extra == "blogger")', script)
        self.assertNotIn('ALLOWED_HOSTS', script)
        self.assertNotIn('generativelanguage', script)
        self.assertIn('& $python -I -B - $app $networkMode $root', script)

    def test_blogger_switch_adds_mode_suffix_and_imports_no_google_variables(self):
        script = (ROOT / 'scripts' / 'Start-AIBlog.ps1').read_text(encoding='utf-8')
        self.assertIn('[switch]$Blogger', script)
        self.assertIn("if ($Blogger) { $networkMode = $networkMode + '+blogger' }", script)
        self.assertIn('raise SystemExit("Unknown network mode.")', script)
        # GOOGLE_*/BLOGGER_* are always removed; the only exemptions are the Gemini and Tavily ones.
        self.assertIn("'^(TAVILY_|OPENAI_|GOOGLE_|GEMINI_|BLOGGER_|PYTHON|AIBLOG_)'", script)
        removal = script[script.index('$remove = @('):script.index('$set = @{')]
        self.assertNotIn('$Blogger', removal)

    def test_prompt_launcher_and_shortcut_pass_the_blogger_switch(self):
        prompt = (ROOT / 'scripts' / 'Start-AIBlog-GeminiFree-Prompt.ps1').read_text(encoding='utf-8-sig')
        self.assertIn('param([switch]$Blogger, [switch]$ClaudeReview)', prompt)
        self.assertIn("-GeminiFree -Tavily -Blogger:$Blogger", prompt)
        self.assertIn("-GeminiFree -Blogger:$Blogger", prompt)
        shortcut = (ROOT / 'AI블로그-Gemini무료-Blogger초안-실행.cmd').read_bytes().decode('ascii')
        self.assertIn('Start-AIBlog-GeminiFree-Prompt.ps1" -Blogger', shortcut)
        offline = (ROOT / 'AI블로그-오프라인-실행.cmd').read_text(encoding='ascii')
        self.assertNotIn('Blogger', offline)  # existing shortcuts keep Blogger closed
        gemini = (ROOT / 'AI블로그-Gemini무료-실행.cmd').read_text(encoding='ascii')
        self.assertIn('Start-AIBlog-GeminiFree-Prompt.ps1"', gemini)
        self.assertNotIn('Blogger', gemini)  # the plain Gemini-free shortcut keeps Blogger closed


class BootstrapModeParsing(unittest.TestCase):
    """Start-AIBlog.ps1 안의 부트스트랩 Python을 실제로 실행해, 모드 문자열이 install()에 어떻게 전달되는지 확인한다.
    network_guard·streamlit은 가짜 모듈로 바꿔 소켓·앱은 건드리지 않는다."""

    @classmethod
    def setUpClass(cls):
        script = (ROOT / 'scripts' / 'Start-AIBlog.ps1').read_text(encoding='utf-8')
        start = script.index("$bootstrap = @'") + len("$bootstrap = @'")
        cls.code = script[start:script.index("\n'@", start)].strip('\r\n')

    def run_bootstrap(self, mode):
        calls, launched = [], []
        guard = types.ModuleType('network_guard')
        guard.install = lambda **kwargs: calls.append(kwargs)
        cli = types.ModuleType('streamlit.web.cli')
        cli.main = lambda: launched.append(list(sys.argv))
        fakes = {'network_guard': guard, 'streamlit': types.ModuleType('streamlit'),
                 'streamlit.web': types.ModuleType('streamlit.web'), 'streamlit.web.cli': cli}
        saved_path = list(sys.path)
        try:
            with patch.dict(sys.modules, fakes), patch.object(sys, 'argv', ['-', 'app.py', mode, 'ROOT_DIR']):
                exec(compile(self.code, 'bootstrap', 'exec'), {'__name__': '__main__'})
        finally:
            sys.path[:] = saved_path
        return calls, launched

    def test_each_mode_maps_to_install_arguments(self):
        cases = {
            '-': dict(public_https=False, tavily=False, blogger=False),
            'public-https': dict(public_https=True, tavily=False, blogger=False),
            'public-https-tavily': dict(public_https=True, tavily=True, blogger=False),
            '-+blogger': dict(public_https=False, tavily=False, blogger=True),
            'public-https+blogger': dict(public_https=True, tavily=False, blogger=True),
            'public-https-tavily+blogger': dict(public_https=True, tavily=True, blogger=True),
        }
        for mode, expected in cases.items():
            calls, launched = self.run_bootstrap(mode)
            self.assertEqual(calls, [expected], mode)
            self.assertEqual(len(launched), 1, mode)
            self.assertIn('--server.address=127.0.0.1', launched[0])

    def test_unknown_suffix_stops_before_guard_or_app(self):
        for mode in ('-+google', 'public-https+blogger+tavily', 'public-https+Blogger'):
            with self.assertRaises(SystemExit, msg=mode):
                self.run_bootstrap(mode)

    def test_unknown_suffix_installs_nothing(self):
        calls = []
        guard = types.ModuleType('network_guard')
        guard.install = lambda **kwargs: calls.append(kwargs)
        with patch.dict(sys.modules, {'network_guard': guard}), patch.object(sys, 'argv', ['-', 'a', '-+x', 'R']):
            saved_path = list(sys.path)
            try:
                with self.assertRaises(SystemExit):
                    exec(compile(self.code, 'bootstrap', 'exec'), {'__name__': '__main__'})
            finally:
                sys.path[:] = saved_path
        self.assertEqual(calls, [])


if __name__ == '__main__':
    unittest.main()
