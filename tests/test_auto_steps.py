"""하루 1편 자동 초안 3단계: 주 1회 허용과 실제 단계 연결(외부 호출은 전부 가짜로 바꿔 확인)."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import auto_daily as ad
import auto_steps
import gemini_operating
import subscription_review
from tests.test_auto_daily import Counting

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
        self.assertEqual(ad.run_from_environment(self.store, environ=ENV, now=NOW, build=self.build), 0)
        self.assertEqual(self.built, [])
        self.assertEqual(self.store.history(), [])
        self.assertEqual(self.store.queue(), ['가상 청년수당 정리'])
        summary = (Path(self.tmp.name) / '오늘의-자동-초안.txt').read_text(encoding='utf-8')
        self.assertIn('허용', summary)

    def test_with_permission_runs_once_with_blocked_words_from_this_pc(self):
        self.permit()
        (Path(self.tmp.name) / ad.BLOCKED_WORDS_FILE).write_text('# 설명 줄\n가상청년수당\n', encoding='utf-8')
        self.assertEqual(ad.run_from_environment(self.store, environ=ENV, now=NOW, build=self.build), 0)
        self.assertEqual(self.built[0].calls['generate'], 1)
        run, = self.store.history()
        self.assertEqual(run['status'], 'needs_review')
        self.assertTrue(any('금지 단어' in reason for reason in run['reasons']))

    def test_review_failure_keeps_the_draft_for_a_person(self):
        steps = Counting()

        def broken(*args):
            steps.calls['review'] += 1
            raise ad.AutoDailyError('REVIEW', '사용량 한도')
        steps.review = broken
        record = ad.run_once(self.store, steps, now=NOW)
        self.assertEqual(record['status'], 'needs_review')
        self.assertEqual(steps.calls['review'], 1)
        self.assertIn('AI 대조가 중간에 멈췄습니다', record['reasons'][0])
        self.assertEqual(len(list((Path(self.tmp.name) / 'results').glob('*-원고.txt'))), 1)


class RealStepsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.steps = auto_steps.RealSteps(Path(self.tmp.name), environ={})
        self.sources = ad.DemoSteps().collect(['https://www.example.go.kr/1', 'https://www.example.go.kr/2'])

    def tearDown(self):
        self.tmp.cleanup()

    def test_nothing_configured_means_nothing_left(self):
        with patch.dict('os.environ', {}, clear=True):
            self.assertEqual(self.steps.remaining(NOW), dict(search=100, generate=0, review=0))
            self.assertNotEqual(ad.quota_problem(self.steps), '')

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

    def test_review_needs_the_subscription_switch(self):
        with self.assertRaises(ad.AutoDailyError) as caught:
            self.steps.review('주제', '원고', self.sources, dict(sentences=[]), [])
        self.assertEqual(caught.exception.code, 'REVIEW_OFF')

    def test_review_runs_the_existing_cli_path_once_per_call(self):
        steps = auto_steps.RealSteps(Path(self.tmp.name), environ=dict(AIBLOG_SUBSCRIPTION_REVIEW='claude_cli'))
        book = dict(sentences=[dict(sentence_id='s1', text='문장', candidates=[])])
        item = dict(entries=[], conflicts=[], at='')

        def store(state, provider, job, result):
            subscription_review.opinions(state, provider)['items']['s1'] = item
        with patch.object(subscription_review, 'prepare', return_value=({'job': 1}, {})) as prepare, \
                patch.object(subscription_review, 'execute', return_value={'ok': 1}) as execute, \
                patch.object(subscription_review, 'store', side_effect=store):
            self.assertEqual(steps.review('주제', '원고', self.sources, book, ['s1']), {'s1': item})
        self.assertEqual(prepare.call_args.args[1], [dict(sentence=book['sentences'][0])])
        execute.assert_called_once()
        with patch.object(subscription_review, 'prepare', return_value=({'job': 1}, {})), \
                patch.object(subscription_review, 'execute',
                             side_effect=subscription_review.SubscriptionReviewError('USAGE', '한도')):
            with self.assertRaises(ad.AutoDailyError):
                steps.review('주제', '원고', self.sources, book, ['s1'])


if __name__ == '__main__':
    unittest.main()
