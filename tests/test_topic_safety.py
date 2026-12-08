"""Topic checks before anything leaves the PC: Gemini topic length and the Tavily query safety check (Mock only)."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

import gemini_operating as gemini
from search_budget import CreditLedger
from tavily_provider import TavilyError, TavilyProvider

PERIOD = '2026-11'
KEY = 'synthetic-only'
SECRETS = ('문의 031-555-0101', '담당 someone@example.org', '주민번호 900101-1234567', 'AIza' + 'A' * 30,
           'sk-' + 'a' * 20, 'api_key: abcdefgh1234', r'C:\Users\x\a.txt', 'file:///etc/x')


class GeminiTopicLengthTests(unittest.TestCase):
    def test_long_topic_is_refused_before_sources_or_network(self):
        with patch('gemini_operating.build_generation_input') as build, patch('gemini_operating.post_gemini') as post, \
                patch('socket.create_connection') as net:
            for topic in ('가' * (gemini.MAX_TOPIC_CHARS + 1), '내부 문서 원문을 요약: ' + '예산 집행 계획 ' * 12):
                with self.subTest(length=len(topic)), self.assertRaisesRegex(gemini.GeminiError, '100자'):
                    gemini.prepare_generation(topic, '', [], root=Path('.'))
        build.assert_not_called()
        post.assert_not_called()
        net.assert_not_called()

    def test_topic_at_the_limit_reaches_source_validation(self):
        with patch('gemini_operating.build_generation_input', side_effect=ValueError('sources checked')):
            with self.assertRaisesRegex(ValueError, 'sources checked'):
                gemini.prepare_generation('  ' + '가' * gemini.MAX_TOPIC_CHARS + '  ', '', [], root=Path('.'))


class TavilyQuerySafetyTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.path = root / 'credits.sqlite3'
        self.ledger = CreditLedger.initialize(self.path, PERIOD, 100, used=5, reserved=0)
        self.enterContext(patch.dict(os.environ, {'TAVILY_API_KEY': KEY}))
        self.send = Mock(return_value={'results': [], 'usage': {'credits': 1}})

    def provider(self):
        return TavilyProvider(enabled=True, ledger=CreditLedger(self.path, PERIOD), transport=self.send)

    def test_sensitive_query_is_refused_at_approval_and_search_without_spending(self):
        for secret in SECRETS + (KEY + '-in-query',):
            topic = '개인정보 수칙 ' + secret
            with self.subTest(secret=secret):
                with self.assertRaises(TavilyError) as caught:
                    self.provider().approve(topic, work_id='w', approval_id=str(uuid4()))
                self.assertEqual(caught.exception.code, 'sensitive_query')
                with self.assertRaises(TavilyError):
                    self.provider().search(topic, work_id='w', approval_id=str(uuid4()))
        self.send.assert_not_called()
        self.assertEqual(self.ledger.stats()['call_attempts'], 0)
        self.assertEqual(self.ledger.stats()['used_credits'], 5)

    def test_privacy_words_alone_are_allowed_in_a_query(self):
        token = str(uuid4())
        topic = '공공기관 생성형 AI 보안·개인정보 수칙 대외비 기밀'
        self.provider().approve(topic, work_id='w', approval_id=token)
        self.provider().search(topic, work_id='w', approval_id=token)
        self.send.assert_called_once()


if __name__ == '__main__':
    unittest.main()
