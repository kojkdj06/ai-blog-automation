"""Tavily HTTP error diagnosis: separate 401/403 wording, redacted body excerpt, User-Agent. No network."""
import hashlib
import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from uuid import uuid4

import tavily_provider
from search_budget import CreditLedger
from tavily_provider import TavilyError, TavilyProvider

PERIOD = tavily_provider.datetime.now(tavily_provider.ZoneInfo('Asia/Seoul')).strftime('%Y-%m')
KEY = 'tvly-synthetic-0123456789abcdef0123456789'
OK = {'results': [], 'usage': {'credits': 1}}


class FakeOpener:
    def __init__(self, outcome):
        self.outcome, self.requests = outcome, []

    def open(self, request, timeout=None):
        self.requests.append(request)
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return io.BytesIO(json.dumps(self.outcome).encode())


class DiagnosisTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.ledger = CreditLedger.initialize(root / 'l.sqlite3', PERIOD, 125)
        env = {'TAVILY_API_KEY': KEY, 'TAVILY_ENABLE_NETWORK': '1',
               'TAVILY_FREE_KEY_SHA256': hashlib.sha256(KEY.encode()).hexdigest(),
               'TAVILY_FREE_CONFIRMED_PERIOD': PERIOD}
        self.enterContext(patch.dict(os.environ, env))

    def search(self, outcome):
        opener = FakeOpener(outcome)
        provider = TavilyProvider(enabled=True, ledger=CreditLedger(self.ledger.path, PERIOD))
        approval = str(uuid4())
        with patch('tavily_provider.request.build_opener', return_value=opener):
            provider.approve('가상 주제', work_id='w', approval_id=approval, work_version='1')
            try:
                provider.search('가상 주제', work_id='w', approval_id=approval, work_version='1')
            except TavilyError as error:
                return error, opener
        return None, opener

    def fail(self, status, body=b''):
        return self.search(HTTPError('https://api.tavily.com/search', status, 'x', {}, io.BytesIO(body)))[0]

    def test_401_and_403_have_different_wording(self):
        first, second = self.fail(401), self.fail(403)
        self.assertEqual(first.code, 'authentication')
        self.assertEqual(second.code, 'authentication')
        self.assertIn('Tavily 키가 거부되었습니다(401). 대시보드에서 키를 확인하세요.', str(first))
        self.assertIn('Tavily 서버가 요청을 거부했습니다(403).', str(second))
        self.assertNotIn('(403)', str(first))
        self.assertNotIn('(401)', str(second))

    def test_body_excerpt_is_shown_up_to_200_characters(self):
        error = self.fail(403, ('Forbidden by edge ' + 'a b ' * 100).encode())
        detail = str(error).split(' 응답: ', 1)[1]
        self.assertTrue(detail.startswith('Forbidden by edge'))
        self.assertLessEqual(len(detail), 200)

    def test_key_and_tokens_are_hidden_in_the_excerpt(self):
        body = (f'{{"detail":"bad key {KEY}","auth":"Bearer {KEY}","other":"tvly-abcdef123456",'
                f'"id":"{"Z9" * 20}"}}').encode()
        for status in (401, 403):
            text = str(self.fail(status, body))
            self.assertNotIn(KEY, text)
            self.assertNotIn(KEY[:20], text)
            self.assertNotIn('tvly-abcdef123456', text)
            self.assertNotIn('Z9' * 20, text)
            self.assertIn('[REDACTED]', text)

    def test_empty_or_unreadable_body_adds_no_excerpt(self):
        self.assertNotIn('응답:', str(self.fail(401)))
        error, _ = self.search(HTTPError('u', 401, 'x', {}, None))
        self.assertNotIn('응답:', str(error))

    def test_user_agent_header_is_sent_and_auth_is_unchanged(self):
        error, opener = self.search(OK)
        self.assertIsNone(error)
        request = opener.requests[0]
        self.assertEqual(request.get_header('User-agent'), 'AIBlogAutomation/3.1')
        self.assertEqual(request.get_header('Authorization'), 'Bearer ' + KEY)
        self.assertEqual(request.get_header('Content-type'), 'application/json')
        self.assertEqual(request.full_url, 'https://api.tavily.com/search')
        self.assertEqual(json.loads(request.data), tavily_provider.search_payload('가상 주제'))

    def test_no_retry_and_reservation_kept_after_an_http_error(self):
        error, opener = self.search(HTTPError('u', 403, 'x', {}, io.BytesIO(b'no')))
        self.assertEqual(len(opener.requests), 1)
        self.assertEqual(self.ledger.stats()['reserved_credits'], 1)


if __name__ == '__main__':
    unittest.main()
