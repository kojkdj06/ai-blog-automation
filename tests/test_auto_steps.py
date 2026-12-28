"""하루 1편 자동 초안 3단계: 주 1회 허용과 실제 단계 연결(외부 호출은 전부 가짜로 바꿔 확인)."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

import auto_daily as ad
import auto_steps
import gemini_operating
import gemini_usage
import subscription_review
from tests.test_auto_daily import Counting
from gemini_fixture import SEND, draft_answer, use_gemini

NOW = datetime(2026, 12, 14, 10, 0, tzinfo=timezone.utc)
G, T = 'a' * 64, 'b' * 64
ENV = dict(AIBLOG_AUTO_DAILY='1', GEMINI_FREE_KEY_SHA256=G, TAVILY_FREE_KEY_SHA256=T)


class PermitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, **changes):
        data = dict(version=1, confirmed_at=(NOW - timedelta(days=1)).isoformat(), days=7,
                    gemini_key_sha256=G, tavily_key_sha256=T)
        data.update(changes)
        (self.folder / ad.PERMIT_FILE).write_text(json.dumps(data), encoding='utf-8')

    def test_valid_permit(self):
        self.write()
        self.assertEqual(ad.permit_problem(self.folder, ENV, NOW), '')

    def test_missing_expired_future_or_other_key_is_refused(self):
        self.assertIn('없습니다', ad.permit_problem(self.folder, ENV, NOW))
        cases = [dict(confirmed_at=(NOW - timedelta(days=7, seconds=1)).isoformat()),
                 dict(confirmed_at=(NOW + timedelta(minutes=1)).isoformat()),
                 dict(confirmed_at='2026-12-13T10:00:00'),  # 시간대 없음
                 dict(days=30), dict(gemini_key_sha256='c' * 64), dict(tavily_key_sha256='')]
        for case in cases:
            self.write(**case)
            self.assertNotEqual(ad.permit_problem(self.folder, ENV, NOW), '', case)
        (self.folder / ad.PERMIT_FILE).write_text('{broken', encoding='utf-8')
        self.assertNotEqual(ad.permit_problem(self.folder, ENV, NOW), '')


class RunFromEnvironmentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = ad.Store(self.tmp.name)
        self.store.set_queue(['가상 청년수당 정리'])
        self.built = []

    def tearDown(self):
        self.tmp.cleanup()

    def build(self, root, environ=None):
        steps = Counting()
        self.built.append(steps)
        return steps

    def permit(self):
        (Path(self.tmp.name) / ad.PERMIT_FILE).write_text(json.dumps(dict(
            version=1, confirmed_at=(NOW - timedelta(hours=1)).isoformat(), days=7,
            gemini_key_sha256=G, tavily_key_sha256=T)), encoding='utf-8')

    def test_only_the_auto_launcher_can_run(self):
        self.permit()
        self.assertEqual(ad.run_from_environment(self.store, environ={}, now=NOW, build=self.build), 2)
        self.assertEqual(self.built, [])

    def test_without_permission_no_step_is_built_and_the_day_is_not_used(self):
        self.assertEqual(ad.run_from_environment(self.store, environ=ENV, now=NOW, build=self.build,
                                                 root=self.tmp.name), 0)
        self.assertEqual(self.built, [])
        self.assertEqual(self.store.history(), [])
        self.assertEqual(self.store.queue(), ['가상 청년수당 정리'])
        summary = (Path(self.tmp.name) / '오늘의-자동-초안.txt').read_text(encoding='utf-8')
        self.assertIn('허용', summary)

    def test_with_permission_runs_once_with_blocked_words_from_this_pc(self):
        self.permit()
        (Path(self.tmp.name) / ad.BLOCKED_WORDS_FILE).write_text('# 설명 줄\n가상청년수당\n', encoding='utf-8')
        self.assertEqual(ad.run_from_environment(self.store, environ=ENV, now=NOW, build=self.build,
                                                 root=self.tmp.name), 0)
        self.assertEqual(self.built[0].calls['generate'], 1)
        run, = self.store.history()
        self.assertEqual(run['status'], 'needs_review')
        self.assertTrue(any('금지 단어' in reason for reason in run['reasons']))

    def test_launchers_pass_the_current_app_limits(self):
        # 앱 상한이 바뀌었는데 자동 실행 파일만 옛 값이면, 화면에서는 되는 원고가 무인 실행에서만 거부된다.
        scripts = Path(__file__).parents[1] / 'scripts'
        for name in ('Start-AIBlog-AutoDaily.ps1', 'Start-AIBlog-GeminiFree-Prompt.ps1'):
            text = (scripts / name).read_text(encoding='utf-8-sig')
            found, = re.findall(r"GEMINI_FREE_LIMITS'?\]? = '(\{[^']+\})'", text)
            self.assertEqual(json.loads(found), gemini_usage.APP_LIMITS, name)


class RealStepsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.steps = auto_steps.RealSteps(Path(self.tmp.name), environ={})
        self.sources = ad.DemoSteps().collect(['https://www.example.go.kr/1', 'https://www.example.go.kr/2'])

    def tearDown(self):
        self.tmp.cleanup()

    def test_nothing_configured_means_nothing_left(self):
        with patch.dict('os.environ', {}, clear=True):
            self.assertEqual(self.steps.remaining(NOW), dict(search=100, generate=0))
            self.assertNotEqual(ad.quota_problem(self.steps), '')

    def test_an_unconfirmed_request_counts_as_used_but_does_not_stop_later_days(self):
        ledger = use_gemini(self)
        self.enterContext(patch('gemini_usage.ledger_path', return_value=ledger))
        with patch('tavily_free.usage', return_value=(0, 100)):
            before = self.steps.remaining()['generate']
            with patch(SEND, side_effect=TimeoutError):
                with self.assertRaises(ad.AutoDailyError):
                    self.steps.generate('가상청년수당 안내', self.sources)
            self.assertEqual(gemini_usage.snapshot(ledger)[2], 1)
            self.assertEqual(self.steps.remaining()['generate'], before - 1)
            self.assertEqual(ad.quota_problem(self.steps), '')

    def test_a_day_that_gemini_would_refuse_stops_before_the_search(self):
        for case in ('rate_limited', 'output tokens'):
            with self.subTest(case):
                ledger = use_gemini(self)
                limits = dict(gemini_usage.APP_LIMITS)
                if case == 'output tokens':
                    limits['output_tpd'] = 4096 * 2 + 100
                with patch('gemini_usage.ledger_path', return_value=ledger), \
                        patch.dict(gemini_usage.APP_LIMITS, limits), patch('tavily_free.usage', return_value=(0, 100)):
                    self.assertEqual(ad.quota_problem(self.steps), '')
                    gemini_usage.reserve(ledger, gemini_usage.configuration(), purpose='generation', request_id='r',
                                         digest='d', input_reserve=1, output_reserve=4096)
                    gemini_usage.settle(ledger, 'r', 'rate_limited' if case == 'rate_limited' else 'succeeded')
                    self.assertIn('generate', ad.quota_problem(self.steps))

    def test_search_off_makes_no_provider_call(self):
        with patch('tavily_free.availability', return_value=(False, '꺼짐')), \
                patch('research.get_search_provider') as provider:
            with self.assertRaises(ad.AutoDailyError) as caught:
                self.steps.search('주제')
        self.assertEqual(caught.exception.code, 'SEARCH_OFF')
        provider.assert_not_called()

    def test_generation_uses_one_consent_and_one_send(self):
        ids = [row['source_id'] for row in self.sources]
        with patch.object(gemini_operating, 'default_generation_sources', return_value=ids), \
                patch.object(gemini_operating, 'prepare_generation', return_value='BODY') as prepare, \
                patch.object(gemini_operating, 'approve', return_value='CONSENT') as approve, \
                patch.object(gemini_operating, 'send_generation', return_value='원고') as send:
            self.assertEqual(self.steps.generate('주제', self.sources), '원고')
        prepare.assert_called_once()
        self.assertEqual(prepare.call_args.args[1], '')  # 참고 메모는 보내지 않음
        approve.assert_called_once()
        self.assertIs(approve.call_args.kwargs['public_confirmed'], True)
        send.assert_called_once_with('BODY', 'CONSENT')

    def test_a_run_reaches_gemini_once_through_the_app_request_path(self):
        # 앱의 실제 요청 만들기·승인·원장·응답 검사를 지나 네트워크로 나가는 한 곳만 가짜로 바꾼다.
        ledger = use_gemini(self)
        self.enterContext(patch('gemini_usage.ledger_path', return_value=ledger))
        self.steps.search = lambda topic: [dict(url='https://www.example.go.kr/1', official=True)]
        self.steps.collect = lambda urls: self.sources
        store = ad.Store(Path(self.tmp.name) / 'auto')
        store.set_queue(['가상청년수당 안내'])
        draft = ad.DemoSteps().generate('', self.sources)
        with patch('tavily_free.usage', return_value=(0, 100)), \
                patch(SEND, return_value=draft_answer(draft, self.sources[0]['source_id'])) as send:
            record = ad.run_once(store, self.steps, work_dir=Path(self.tmp.name) / 'data')
        send.assert_called_once()
        self.assertEqual(record['status'], 'passed', record['reasons'])
        self.assertEqual(record['used'], dict(search=1, generate=1))
        self.assertTrue((Path(self.tmp.name) / 'data' / record['work_file']).is_file())

    def test_gemini_refusal_becomes_a_stop_without_retry(self):
        ids = [row['source_id'] for row in self.sources]
        with patch.object(gemini_operating, 'default_generation_sources', return_value=ids), \
                patch.object(gemini_operating, 'prepare_generation', return_value='BODY'), \
                patch.object(gemini_operating, 'approve',
                             side_effect=gemini_operating.GeminiError('확인 만료')) as approve, \
                patch.object(gemini_operating, 'send_generation') as send:
            with self.assertRaises(ad.AutoDailyError):
                self.steps.generate('주제', self.sources)
        approve.assert_called_once()
        send.assert_not_called()

    def test_no_public_source_is_not_sent(self):
        with patch.object(gemini_operating, 'default_generation_sources', return_value=[]), \
                patch.object(gemini_operating, 'send_generation') as send:
            with self.assertRaises(ad.AutoDailyError):
                self.steps.generate('주제', self.sources)
        send.assert_not_called()

    def test_real_steps_never_call_the_subscription_review(self):
        # Claude 구독 대조는 사람이 앱 버튼으로만. 무인 실행 단계에는 대조가 없고, 구독 스위치가 켜져 있어도 부르지 않는다.
        self.assertFalse(hasattr(auto_steps.RealSteps, 'review'))
        steps = auto_steps.RealSteps(Path(self.tmp.name), environ=dict(AIBLOG_SUBSCRIPTION_REVIEW='claude_cli'))
        with patch.object(subscription_review, 'prepare') as prepare, \
                patch.object(subscription_review, 'execute') as execute, patch.dict('os.environ', {}, clear=True):
            self.assertEqual(set(steps.remaining(NOW)), {'search', 'generate'})
        prepare.assert_not_called()
        execute.assert_not_called()

if __name__ == '__main__':
    unittest.main()
