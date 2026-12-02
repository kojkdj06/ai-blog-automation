from pathlib import Path
import json
import multiprocessing
import os
import tempfile
import sqlite3
from contextlib import closing
import unittest
from unittest.mock import Mock, patch

from streamlit.testing.v1 import AppTest
from app_test_support import app_source
import test_search_to_blogger_draft as e2e
from conditional_run import STEPS, STOPPED, STOPPED_AFTER_DISPATCH, advance, start, status, stop
from test_web_import import FakeFetcher, URL
from tavily_provider import TavilyProvider
from search_budget import ApprovalError, CreditLedger
from openai_budget import metered_post

LINK = URL + '/final'
STATE = dict(active_work_id='work', topic='가상 청년월세 지원사업', topic_epoch='one')


def compete(path, run, gate):
    def search(_result_guard):
        with path.with_suffix('.events').open('a') as out:
            out.write('search\n')
        return {}
    gate.wait()
    advance(path, STATE.copy(), LINK, run, 0, {'search': search, 'collect': lambda _: None})


def compete_stop(path, started, run):
    started.set()
    stop(path, STATE['active_work_id'], run)


class WorkflowTests(unittest.TestCase):
    go = e2e.SearchToBloggerDraftTests.go
    control = e2e.SearchToBloggerDraftTests.control
    click = e2e.SearchToBloggerDraftTests.click
    widget = e2e.SearchToBloggerDraftTests.widget

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root / 'run.sqlite3'

    def test_processes_claim_same_event_once(self):
        run = start(self.path, STATE, LINK)
        ctx = multiprocessing.get_context('spawn')
        gate = ctx.Event()
        workers = [ctx.Process(target=compete, args=(self.path, run, gate)) for _ in range(2)]
        for worker in workers:
            worker.start()
        gate.set()
        for worker in workers:
            worker.join(20)
            self.assertEqual(worker.exitcode, 0)
        self.assertEqual(self.path.with_suffix('.events').read_text(), 'search\n')

    def test_late_response_and_interrupted_stage_never_replay(self):
        state = STATE.copy()
        run = start(self.path, state, LINK)
        def late(_result_guard):
            state['topic_epoch'] = 'changed'
            return {'draft': 'stale'}
        advance(self.path, state, LINK, run, 0, dict(search=late))
        self.assertNotIn('draft', state)
        self.assertEqual(status(self.path, 'work')[2], 'stopped')
        run = start(self.path, state, LINK)
        with self.assertRaises(KeyboardInterrupt):
            advance(self.path, state, LINK, run, 0, dict(search=Mock(side_effect=KeyboardInterrupt)))
        callback = Mock()
        advance(self.path, state, LINK, run, 0, dict(search=callback))
        callback.assert_not_called()
        self.assertEqual(status(self.path, 'work')[2], 'running')

    def test_result_publication_wins_when_stop_waits_for_commit(self):
        state = STATE.copy()
        run = start(self.path, state, LINK)
        ctx = multiprocessing.get_context('spawn')
        started = ctx.Event()
        worker = ctx.Process(target=compete_stop, args=(self.path, started, run))

        def publish(result_guard):
            with result_guard() as active:
                self.assertTrue(active)
                worker.start()
                self.assertTrue(started.wait(5))
                state['draft'] = 'committed draft'
            worker.join(10)
            self.assertEqual(worker.exitcode, 0)
            return {}

        try:
            advance(self.path, state, LINK, run, 0, {'search': publish})
            self.assertEqual(status(self.path, STATE['active_work_id'])[2], 'stopped')
            self.assertEqual(state['draft'], 'committed draft')
        finally:
            if worker.is_alive():
                worker.terminate()
                worker.join()

    def test_dispatch_commit_wins_when_stop_competes_and_precedes_fake_post(self):
        state = STATE.copy()
        run = start(self.path, state, LINK)
        ctx = multiprocessing.get_context('spawn')
        started = ctx.Event()
        worker = ctx.Process(target=compete_stop, args=(self.path, started, run))
        post = Mock()

        def search(guard):
            with guard(dispatch=True) as allowed:
                self.assertTrue(allowed)
                worker.start()
                self.assertTrue(started.wait(5))
            worker.join(10)
            self.assertEqual(worker.exitcode, 0)
            self.assertEqual(status(self.path, 'work')[2:], ('stopped', STOPPED_AFTER_DISPATCH))
            post()
            return {'result': 'discard this response'}

        try:
            advance(self.path, state, LINK, run, 0, {'search': search})
            post.assert_called_once_with()
            self.assertNotIn('result', state)
        finally:
            if worker.pid is not None and worker.is_alive():
                worker.terminate()
                worker.join()

    def test_approved_workflow_stops_at_human_review(self):
        self.workflow('success')

    def test_stopped_generation_response_does_not_change_draft_or_review(self):
        self.workflow('stop_generation')

    def test_stopped_semantic_response_does_not_change_review(self):
        self.workflow('stop_review')

    def test_stop_before_search_dispatch(self):
        self.workflow('before_search')

    def test_stop_before_generation_dispatch(self):
        self.workflow('before_generation')

    def test_stop_before_review_dispatch(self):
        self.workflow('before_review')

    def test_started_search_timeout_after_stop_keeps_reserved_credit(self):
        self.workflow('stop_search_timeout')

    def test_started_generation_timeout_after_stop_keeps_reserved_cost(self):
        self.workflow('stop_generation_timeout')

    def test_search_lacks_official_url(self):
        self.workflow('empty')

    def test_collection_failure(self):
        self.workflow('fetch')

    def test_cost_limit_before_generation(self):
        self.workflow('budget')

    def test_numeric_mismatch_blocks_before_paid_review(self):
        self.workflow('numeric')

    def test_conflicting_semantic_assessment(self):
        self.workflow('conflict')

    def workflow(self, scenario):
        budget_path = e2e.use_budget(self)
        topic = STATE['topic']
        draft = topic + ' 지원금은 월 20만원입니다.'
        raw = f'<html><title>{topic} 공고</title><body><main><p>{draft}</p></main></body></html>'.encode()
        fake = FakeFetcher(self.root/'data/private/documents', raw=raw)
        search = Mock(return_value={'results':[{'url':LINK,'title':topic,'content':'검색 요약'}],'usage':{'credits':1}})
        if scenario == 'empty':
            search.return_value['results'] = []
        if scenario == 'fetch':
            fake.fetch = Mock(side_effect=OSError)
        if scenario == 'budget':
            self.enterContext(patch.dict(os.environ, {'OPENAI_BUDGET_CALL_MICROUSD':'1'}))
        provider = TavilyProvider(enabled=True, ledger=CreditLedger.initialize(self.path, '2026-11', 100), transport=search)
        self.enterContext(patch.dict(os.environ, dict(e2e.ENV, OPENAI_REVIEW_MODEL=e2e.MODEL, TAVILY_API_KEY='fake-only')))
        self.enterContext(patch('research.get_search_provider', return_value=provider))
        self.enterContext(patch('web_import.get_document_fetcher', return_value=fake))
        gen = self.enterContext(patch('openai_writer._post', return_value=e2e.openai_response(draft.replace('20만원', '35만원') if scenario == 'numeric' else draft)))
        blogger = self.enterContext(patch('blogger_transport.request.build_opener'))
        def stop_other_process():
            state = self.app.session_state
            path = self.root / 'data/private/workflow-v30.sqlite3'
            worker = multiprocessing.get_context('spawn').Process(
                target=stop, args=(path, state['active_work_id'], state['workflow_run']))
            worker.start()
            try:
                worker.join(10)
                self.assertEqual(worker.exitcode, 0)
            finally:
                if worker.is_alive():
                    worker.terminate()
                    worker.join()

        self.app = AppTest.from_string(app_source(self.root, routed=True)).run()
        self.control('text_input','topic').set_value(topic).run()
        self.app.text_input(key='workflow_url_input').set_value(LINK).run()
        self.click('위 계획으로 통합 실행 시작')
        self.click('승인된 단계 진행')
        search.assert_not_called()
        self.go('sources')
        self.control('selectbox','search_mode').select('tavily').run()
        self.click('Tavily 검색 1회 승인')
        self.go('home')
        def stopped(stage):
            record = status(self.root/'data/private/workflow-v30.sqlite3', self.app.session_state['active_work_id'])
            self.assertEqual(record[1:3], (stage, 'stopped'))
            self.assertTrue(record[3])
            blogger.assert_not_called()
            return record[3]
        if scenario == 'before_search':
            approved = self.app.session_state['tavily_approval']
            def delayed_search(*args, **kwargs):
                stop_other_process()
                return original_search(*args, **kwargs)
            original_search = provider.search
            with patch.object(provider, 'search', side_effect=delayed_search):
                self.click('승인된 단계 진행')
            search.assert_not_called()
            self.assertEqual(stopped(0), STOPPED)
            self.assertEqual(provider.ledger.stats()['used_credits'], 0)
            self.assertEqual(provider.ledger.stats()['reserved_credits'], 0)
            with self.assertRaises(ApprovalError):
                original_search(topic, work_id=self.app.session_state['active_work_id'],
                                work_version=self.app.session_state['topic_epoch'], approval_id=approved)
            search.assert_not_called()
            return
        if scenario == 'stop_search_timeout':
            approved = self.app.session_state['tavily_approval']
            def delayed_timeout(*args):
                stop_other_process()
                raise TimeoutError('synthetic timeout')
            search.side_effect = delayed_timeout
            self.click('승인된 단계 진행')
            self.assertEqual(stopped(0), STOPPED_AFTER_DISPATCH)
            self.assertEqual(provider.ledger.stats()['used_credits'], 0)
            self.assertEqual(provider.ledger.stats()['reserved_credits'], 1)
            with self.assertRaises(ApprovalError):
                provider.search(topic, work_id=self.app.session_state['active_work_id'],
                                work_version=self.app.session_state['topic_epoch'], approval_id=approved)
            search.assert_called_once()
            return
        self.click('승인된 단계 진행')
        search.assert_called_once()
        if scenario in ('empty', 'fetch'):
            stopped(0 if scenario == 'empty' else 1)
            gen.assert_not_called()
            return
        self.assertEqual(status(self.root/"data/private/workflow-v30.sqlite3", self.app.session_state["active_work_id"])[1:3], (2,"ready"), self.app.info.values)
        self.go('sources')
        self.control('text_input','web_publisher').set_value('가상 기관').run()
        self.control('checkbox','web_confirm').check().run()
        self.click('확인한 웹 본문 등록')
        self.go('home')
        self.click('승인된 단계 진행')
        gen.assert_not_called()
        self.go('draft')
        self.control('selectbox','generation_mode').select('OpenAI (실제 API)').run()
        self.control('multiselect','ai_generation_source_ids').select(self.app.session_state['workflow_source']).run()
        self.click('AI 원고 생성 요청 준비')
        self.widget('checkbox','ai_generation_consent_').check().run()
        self.go('home')
        def billable_response(raw):
            result = json.loads(raw)
            result.update(model=e2e.MODEL, service_tier='default',
                          usage={'input_tokens': 180, 'output_tokens': 10, 'total_tokens': 190})
            return json.dumps(result).encode()

        def assert_charged_once(kind):
            with closing(sqlite3.connect(budget_path)) as conn:
                rows = conn.execute('SELECT settled FROM attempts WHERE kind=?', (kind,)).fetchall()
            self.assertEqual(len(rows), 1)
            self.assertIsNotNone(rows[0][0])

        def delayed_metered_post(*args, **kwargs):
            stop_other_process()
            return metered_post(*args, **kwargs)

        if scenario == 'before_generation':
            with patch('openai_writer.metered_post', side_effect=delayed_metered_post):
                self.click('승인된 단계 진행')
            gen.assert_not_called()
            stopped(3)
            with closing(sqlite3.connect(budget_path)) as db:
                self.assertEqual(db.execute('SELECT COUNT(*) FROM attempts').fetchone(), (0,))
                self.assertEqual(db.execute('SELECT revoked FROM grants').fetchall(), [(1,)])
            return
        if scenario in ('stop_generation', 'stop_generation_timeout'):
            state = self.app.session_state
            before = tuple(state[key] for key in ('draft', 'draft_title', 'approval', 'approved_version'))
            def delayed_generation(*args):
                stop_other_process()
                if scenario == 'stop_generation_timeout':
                    raise TimeoutError('synthetic timeout')
                return billable_response(e2e.openai_response(draft))
            gen.side_effect = delayed_generation
            self.click('승인된 단계 진행')
            gen.assert_called_once()
            self.assertEqual(stopped(3), STOPPED_AFTER_DISPATCH)
            if scenario == 'stop_generation_timeout':
                with closing(sqlite3.connect(budget_path)) as db:
                    attempts = db.execute("SELECT held, settled FROM attempts WHERE kind='generation'").fetchall()
                self.assertEqual(len(attempts), 1)
                self.assertGreater(attempts[0][0], 0)
                self.assertIsNone(attempts[0][1])
            else:
                assert_charged_once('generation')
            self.assertEqual(tuple(state[key] for key in ('draft', 'draft_title', 'approval', 'approved_version')), before)
            return
        self.click('승인된 단계 진행')
        if scenario == 'budget':
            stopped(3)
            gen.assert_not_called()
            return
        gen.assert_called_once()
        if scenario == 'numeric':
            stopped(4)
            return
        self.go('facts')
        state = self.app.session_state
        epoch = state['semantic_epoch']
        self.control('radio','semantic_mode_'+epoch).set_value('OpenAI 실제 외부 전송').run()
        row = state['semantic_review']['sentences'][0]
        sid = row['sentence_id']
        self.control('multiselect','semantic_claims_'+epoch).set_value([sid]).run()
        self.control('multiselect','semantic_candidates_'+epoch+'_'+sid).set_value(
            [row['candidates'][0]['candidate']['candidate_id']]).run()
        self.click('실제 전송 미리보기 생성')
        preview = state['semantic_preview']
        self.control('checkbox','semantic_consent_'+state['semantic_consent_epoch']).check().run()
        self.go('home')
        with patch('openai_review.post_response', return_value=e2e.envelope(e2e.response_data(preview, 'contradicts_in_context' if scenario == 'conflict' else 'supports_in_context'))) as review:
            if scenario == 'before_review':
                with patch('openai_review.metered_post', side_effect=delayed_metered_post):
                    self.click('승인된 단계 진행')
                review.assert_not_called()
                stopped(5)
                with closing(sqlite3.connect(budget_path)) as db:
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM attempts WHERE kind='review'").fetchone(), (0,))
                    self.assertEqual(db.execute('SELECT revoked FROM grants').fetchall(), [(1,)])
                return
            if scenario == 'stop_review':
                def delayed_review(*args, **kwargs):
                    stop_other_process()
                    return billable_response(review.return_value)
                review.side_effect = delayed_review
            self.click('승인된 단계 진행')
            self.app.run()
            review.assert_called_once()
        if scenario == 'stop_review':
            self.assertEqual(stopped(5), STOPPED_AFTER_DISPATCH)
            assert_charged_once('review')
            self.assertNotIn('semantic_result', state)
            self.assertEqual(state['semantic_attempt']['phase'], 'discarded')
            self.assertEqual(state['draft'], draft)
            return
        if scenario == 'conflict':
            stopped(5)
            self.assertEqual(state['draft'], draft)
            return
        self.assertEqual(status(self.root/'data/private/workflow-v30.sqlite3',state['active_work_id'])[1:3],
                         (len(STEPS),'done'))
        self.assertFalse(state['publication_ready'])
        self.assertFalse(state.get('approval',False))
        blogger.assert_not_called()
