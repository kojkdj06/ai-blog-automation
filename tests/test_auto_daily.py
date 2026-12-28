"""하루 1편 자동 초안 실행기(2단계, auto_daily): 외부 호출은 전부 가상 단계(Mock)로만 확인한다.

Claude 구독 대조는 무인 실행에 쓰지 않는다(사람이 앱의 'AI 의견 받기' 버튼으로만). 가상 단계에 review를
일부러 두고, 실행기가 그것을 한 번도 부르지 않는지 센다."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import auto_daily as ad

FIXTURE = json.loads((Path(__file__).parent / 'fixtures' / 'repro_case_post.json').read_text(encoding='utf-8'))
NOON = datetime(2026, 12, 14, 3, 0, tzinfo=timezone.utc)  # 한국시간 12:00


class Counting(ad.DemoSteps):
    """가상 단계 + 호출 횟수. fail='generate'면 그 단계에서 예외."""

    def __init__(self, fail=None, attention=False, left=None):
        super().__init__()
        self.calls = dict(search=0, collect=0, generate=0, review=0)
        self.fail, self.attention, self.left = fail, attention, left
        if left is not None:
            self.remaining = lambda: dict(left)

    def _count(self, name):
        self.calls[name] += 1
        if self.fail == name:
            raise RuntimeError('mock failure')

    def search(self, topic):
        self._count('search')
        return super().search(topic)

    def collect(self, urls):
        self._count('collect')
        return super().collect(urls)

    def generate(self, topic, sources):
        self._count('generate')
        return super().generate(topic, sources)

    def review(self, topic, draft, sources, book, sentence_ids):
        # 무인 실행에서는 불리면 안 된다(불리면 횟수로 드러난다).
        self._count('review')
        outcome = 'insufficient_evidence' if self.attention else 'supports_in_context'
        return {sid: dict(entries=[dict(outcome=outcome, reason='', missing=[], source_title='', quotes=[])],
                          conflicts=[]) for sid in sentence_ids}


class FixtureSteps(Counting):
    """실제 공개 보도자료 고정본(사실 문장 10개)으로 원고·자료를 돌려준다."""

    def collect(self, urls):
        self._count('collect')
        return deepcopy(FIXTURE['sources'])

    def generate(self, topic, sources):
        self._count('generate')
        return FIXTURE['draft_body']


class AutoDailyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = ad.Store(self.tmp.name)
        self.store.set_queue(['가상 청년수당 정리', '가상 주거 지원 정리'])

    def tearDown(self):
        self.tmp.cleanup()

    def run_once(self, steps, now=NOON, **kwargs):
        return ad.run_once(self.store, steps, now=now, **kwargs)

    def test_a_topic_that_never_became_a_draft_can_be_queued_again(self):
        self.assertEqual(self.run_once(Counting(fail='search'))['status'], 'failed')
        self.store.set_queue(['가상 청년수당 정리'])
        again = self.run_once(Counting(), now=NOON + timedelta(days=1))
        self.assertEqual((again['status'], again['skipped']), ('passed', []))
        self.store.set_queue(['가상 청년수당 정리'])
        self.assertEqual(self.run_once(Counting(), now=NOON + timedelta(days=2))['status'], 'no_topic')

    def test_one_topic_runs_through_and_passes_within_budget(self):
        steps = Counting()
        record = self.run_once(steps)
        self.assertEqual(record['status'], 'passed', record['reasons'])
        self.assertEqual(record['topic'], '가상 청년수당 정리')
        self.assertEqual(steps.calls, dict(search=1, collect=1, generate=1, review=0))
        self.assertEqual(self.store.queue(), ['가상 주거 지원 정리'])
        self.assertEqual([run['status'] for run in self.store.history()], ['passed'])
        results = list((Path(self.tmp.name) / 'results').iterdir())
        self.assertEqual(len(results), 2)  # 결과 기록 + 원고
        summary = (Path(self.tmp.name) / '오늘의-자동-초안.txt').read_text(encoding='utf-8')
        self.assertIn('공개 게시는 사람이 합니다', summary)
        self.assertIn('AI에 검수 맡기기', summary)
        self.assertFalse((Path(self.tmp.name) / 'run.lock').exists())

    def test_same_korean_day_runs_only_once_and_missed_days_are_not_caught_up(self):
        self.run_once(Counting())
        again = Counting()
        self.assertEqual(self.run_once(again, now=NOON + timedelta(hours=10))['status'], 'already_done')  # 22:00
        self.assertEqual(sum(again.calls.values()), 0)
        later = Counting()
        record = self.run_once(later, now=NOON + timedelta(days=3))
        self.assertEqual(record['topic'], '가상 주거 지원 정리')
        self.assertEqual(later.calls['generate'], 1)
        self.assertEqual(len(self.store.history()), 2)

    def test_leftover_lock_blocks_without_any_call_and_is_kept(self):
        self.assertTrue(self.store.acquire())
        steps = Counting()
        record = self.run_once(steps)
        self.assertEqual(record['status'], 'blocked')
        self.assertEqual(sum(steps.calls.values()), 0)
        self.assertTrue((Path(self.tmp.name) / 'run.lock').exists())
        self.assertEqual(self.store.queue(), ['가상 청년수당 정리', '가상 주거 지원 정리'])

    def test_unfinished_previous_run_blocks_without_any_call(self):
        self.store.set_history([dict(date='2026-12-13', topic='옛 주제', status='running')])
        steps = Counting()
        self.assertEqual(self.run_once(steps)['status'], 'blocked')
        self.assertEqual(sum(steps.calls.values()), 0)

    def test_failure_stops_without_retry_and_the_day_is_used(self):
        steps = Counting(fail='generate')
        record = self.run_once(steps)
        self.assertEqual(record['status'], 'failed')
        self.assertEqual(steps.calls['generate'], 1)
        self.assertEqual(steps.calls['review'], 0)
        self.assertEqual(self.store.queue(), ['가상 주거 지원 정리'])
        retry = Counting()
        self.assertEqual(self.run_once(retry)['status'], 'already_done')
        self.assertEqual(sum(retry.calls.values()), 0)

    def test_too_few_usable_sources_stop_before_generation(self):
        steps = Counting()
        steps.collect = lambda urls: [ad.DemoSteps().collect(urls)[0]]
        record = self.run_once(steps)
        self.assertEqual((record['status'], record['code']), ('failed', 'FEW_SOURCES'))
        self.assertEqual(steps.calls['generate'], 0)

    def test_claude_review_is_never_called_even_with_many_fact_sentences(self):
        steps = FixtureSteps(attention=True)
        record = self.run_once(steps)
        self.assertEqual(record['facts'], 10)
        self.assertEqual(steps.calls['review'], 0)
        self.assertEqual(record['used'], dict(search=1, generate=1))
        self.assertFalse(any('AI' in reason for reason in record['reasons']), record['reasons'])

    def test_unexpected_error_after_generation_keeps_the_draft(self):
        steps = Counting()
        with patch.object(ad, 'auto_link', side_effect=KeyError('broken')):
            record = self.run_once(steps)
        self.assertEqual((record['status'], record['code']), ('failed', 'UNKNOWN'))
        self.assertEqual(steps.calls['generate'], 1)
        drafts = list((Path(self.tmp.name) / 'results').glob('*-원고.txt'))
        self.assertEqual(len(drafts), 1)
        self.assertIn('가상청년수당', drafts[0].read_text(encoding='utf-8'))
        self.assertTrue(any('원고는 만들어져' in reason for reason in record['reasons']))

    def test_forged_number_is_not_linked_and_fails_the_gate(self):
        steps = Counting()
        steps.generate = lambda topic, sources: ad.DemoSteps.generate(steps, topic, sources).replace('10만 원', '20만 원')
        record = self.run_once(steps)
        self.assertEqual(record['status'], 'needs_review')
        self.assertTrue(any('자동 연결되지 않은' in reason for reason in record['reasons']))

    def test_bad_duplicate_and_blocked_topics_are_skipped_locally(self):
        self.store.set_history([dict(date='2026-12-01', topic='가상 청년수당 정리 안내', status='passed', drafted=True)])
        self.store.set_queue(['가상 청년수당 정리', '연락처 010-1234-5678 정리', '근무지명 업무 정리', '가상 주거 지원 정리'])
        steps = Counting()
        record = self.run_once(steps, blocked_words=('근무지명',))
        self.assertEqual(record['topic'], '가상 주거 지원 정리')
        self.assertEqual([row['topic'] for row in record['skipped']],
                         ['가상 청년수당 정리', '연락처 010-1234-5678 정리', '근무지명 업무 정리'])
        self.assertEqual(steps.calls['search'], 1)

    def test_blocked_word_in_draft_fails_the_gate(self):
        record = self.run_once(Counting(), blocked_words=('가상청년수당',))
        self.assertEqual(record['status'], 'needs_review')
        self.assertTrue(any('금지 단어' in reason for reason in record['reasons']))

    def test_low_remaining_quota_stops_before_any_call(self):
        steps = Counting(left=dict(search=100, generate=1))
        record = self.run_once(steps)
        self.assertEqual(record['status'], 'quota_low')
        self.assertEqual(sum(steps.calls.values()), 0)
        self.assertEqual(self.store.history(), [])

    def test_empty_queue_does_not_use_the_day(self):
        self.store.set_queue([])
        steps = Counting()
        self.assertEqual(self.run_once(steps)['status'], 'no_topic')
        self.store.set_queue(['가상 청년수당 정리'])
        self.assertEqual(self.run_once(steps)['status'], 'passed')

    def test_damaged_history_is_not_rewritten(self):
        path = Path(self.tmp.name) / 'history.json'
        path.write_text('{broken', encoding='utf-8')
        steps = Counting()
        with self.assertRaises(ad.AutoDailyError):
            self.run_once(steps)
        self.assertEqual(path.read_text(encoding='utf-8'), '{broken')
        self.assertEqual(sum(steps.calls.values()), 0)
        self.assertFalse((Path(self.tmp.name) / 'run.lock').exists())

    def test_resolve_running_marks_the_record_interrupted_without_any_call(self):
        self.store.set_history([dict(date='2026-12-13', topic='옛 주제', status='running'),
                                dict(date='2026-12-12', topic='그 전 주제', status='passed')])
        self.assertEqual(ad.main(['--dir', self.tmp.name, '--resolve-running']), 0)
        runs = self.store.history()
        self.assertEqual([run['status'] for run in runs], ['interrupted', 'passed'])
        self.assertEqual(runs[0]['date'], '2026-12-13')
        self.assertEqual(ad.resolve_running(self.store), 0)
        steps = Counting()
        self.assertEqual(self.run_once(steps)['status'], 'passed')  # 다음 날(12/14)은 다시 실행
        self.assertEqual(steps.calls['generate'], 1)

    def test_resolve_running_refuses_while_the_lock_exists(self):
        self.store.set_history([dict(date='2026-12-13', topic='옛 주제', status='running')])
        self.assertTrue(self.store.acquire())
        with self.assertRaises(ad.AutoDailyError):
            ad.resolve_running(self.store)
        self.assertEqual(self.store.history()[0]['status'], 'running')

    def test_resolved_run_still_uses_its_day(self):
        self.store.set_history([dict(date='2026-12-14', topic='옛 주제', status='running')])
        ad.resolve_running(self.store)
        steps = Counting()
        self.assertEqual(self.run_once(steps)['status'], 'already_done')
        self.assertEqual(sum(steps.calls.values()), 0)

    def test_command_line_has_no_real_connection_yet(self):
        self.assertEqual(ad.main(['--dir', self.tmp.name]), 2)
        self.assertEqual(ad.main(['--dir', self.tmp.name, '--add-topic', '새 주제']), 0)
        self.assertEqual(self.store.queue()[-1], '새 주제')


if __name__ == '__main__':
    unittest.main()
