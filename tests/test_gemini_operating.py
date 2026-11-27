"""Offline free-mode tests using only synthetic inputs and simulated transports."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, nullcontext
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from uuid import uuid4

from app_test_support import app_source, prepared_app
from manual_sources import make_source
import gemini_operating as gemini
import gemini_usage as usage
from gemini_wire import ENDPOINT, encoded
from openai_transport import OpenAITransportError, post_response
from openai_writer import OpenAIWriterError, send_draft_request
from recovery import RecoveryStore
import semantic_session as session
from tavily_provider import TavilyError, live_search
from test_semantic_review import DRAFT, response_data

KEY = 'fake_gemini_key_only_for_offline_tests'


def response(value, *, finish='STOP', input_count=80, output_count=100, thoughts=7):
    return encoded(dict(candidates=[dict(finishReason=finish, content=dict(
        role='model', parts=[dict(text=encoded(value).decode('utf-8'))]))],
        usageMetadata=dict(promptTokenCount=input_count, candidatesTokenCount=output_count,
                           thoughtsTokenCount=thoughts)))


class FreeGeminiTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root / 'AIBlogAutomation' / 'gemini-free-v1' / 'usage.sqlite3'
        usage.initialize(self.path)
        self.env = dict(AIBLOG_AI_MODE='free', GEMINI_FREE_ENABLE='1', GEMINI_API_KEY=KEY,
                        GEMINI_FREE_KEY_SHA256=sha256(KEY.encode()).hexdigest(),
                        GEMINI_FREE_CONFIRMED_AT=(datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(),
                        GEMINI_FREE_LIMITS=json.dumps(usage.APP_LIMITS))
        self.enterContext(patch.dict(os.environ, self.env))
        self.enterContext(patch('gemini_operating.ledger_path', return_value=self.path))
        self.provenance = self.enterContext(patch('gemini_operating.check_web_provenance',
                                                   return_value={'status': 'unchanged'}))
        self.source = make_source('가상 공개 안내', '가상 기관', url='https://www.example.org/notice', text=DRAFT)
        self.draft = '가상 정책을 안내합니다. [자료 ID: ' + self.source['source_id'] + ']'
        self.value = dict(draft=self.draft, source_ids=[self.source['source_id']])

    def body(self, topic='가상 정책 안내'):
        return gemini.prepare_generation(topic, '', [self.source], root=self.root)

    def approval(self, body):
        return gemini.approve(body, str(uuid4()), public_confirmed=True)

    def rows(self):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute('SELECT purpose,status,input,output,thoughts FROM attempts ORDER BY rowid').fetchall()

    def test_generation_keeps_korean_citations_usage_and_blocks_replay(self):
        body = self.body()
        with patch('gemini_operating.post_gemini', return_value=response(self.value)) as post:
            draft = gemini.send_generation(body, self.approval(body))
            with self.assertRaisesRegex(gemini.GeminiError, '같은 Gemini 요청'):
                gemini.send_generation(body, self.approval(body))
        self.assertEqual(draft, self.draft)
        self.assertEqual(post.call_count, 1)
        self.assertEqual(self.rows(), [('generation', 'completed', 80, 100, 7)])
        self.assertEqual(usage.snapshot(self.path), (1, 1, 0))

    def test_unconfirmed_config_scope_or_payload_never_reserves(self):
        body = self.body()
        consent = self.approval(body)
        with patch('gemini_operating.post_gemini') as post:
            for values in ({'GEMINI_FREE_ENABLE': '0'}, {'GEMINI_FREE_KEY_SHA256': '0' * 64},
                           {'GEMINI_FREE_CONFIRMED_AT': '2020-01-01T00:00:00+00:00'}):
                with patch.dict(os.environ, values), self.assertRaises(gemini.GeminiError):
                    gemini.send_generation(body, consent)
            with self.assertRaises(gemini.GeminiError):
                gemini.approve(body, 'never', public_confirmed=False)
            with self.assertRaises(gemini.GeminiError):
                gemini.send_generation(self.body('달라진 공개 주제'), consent)
            with self.assertRaises(gemini.GeminiError):
                gemini.send_generation(body, consent, dispatch_guard=lambda: nullcontext(False))
            post.assert_not_called()
        self.assertEqual(self.rows(), [])

    def test_wrong_model_config_cannot_redirect_paid_fallback(self):
        body = self.body()
        self.assertTrue(ENDPOINT.endswith('/gemini-3.5-flash-lite:generateContent'))
        self.assertNotIn('tools', json.loads(body))
        with patch.dict(os.environ, {'GEMINI_MODEL': 'paid', 'GEMINI_BASE_URL': 'https://other.invalid'}):
            self.assertEqual(body, self.body())
        with (patch('openai_transport.request.build_opener') as opener,
              self.assertRaises(OpenAITransportError)):
            post_response(b'{}', KEY)
        opener.assert_not_called()
        with patch('openai_writer.metered_post') as paid, self.assertRaises(OpenAIWriterError):
            send_draft_request(b'{}', allow_network=True)
        paid.assert_not_called()
        with (patch.dict(os.environ, {'TAVILY_ENABLE_NETWORK': '1'}),
              patch('tavily_provider.request.build_opener') as tavily, self.assertRaises(TavilyError)):
            live_search({}, KEY, allow_network=True)
        tavily.assert_not_called()

    def test_sensitive_unknown_and_long_inputs_are_blocked(self):
        for topic in ('연락처 010-1234-5678', '담당자 person@example.org', '시청 내부 문서', KEY):
            with self.subTest(topic=topic), self.assertRaises(gemini.GeminiError):
                self.body(topic)
        with self.assertRaises(gemini.GeminiError):
            gemini.prepare_generation('주제', '업무 메모', [self.source], root=self.root)
        rows = [make_source('가상 공개 원문', '기관', url='https://www.example.org/a',
                            text='가' * 800) for _ in range(8)]
        with self.assertRaisesRegex(gemini.GeminiError, '입력 상한'):
            gemini.prepare_generation('가상 주제', '', rows, root=self.root)
        with patch.object(self.provenance, 'return_value', {'status': 'not_available'}):
            with self.assertRaisesRegex(gemini.GeminiError, 'HTTPS 공개 자료'):
                self.body()
        self.assertEqual(self.rows(), [])

    def test_invalid_schema_citation_and_truncated_results_fail_closed(self):
        invalid = [
            response(dict(draft='인용 없음', source_ids=['unknown'])),
            response(dict(self.value, extra=True)),
            response(self.value, finish='MAX_TOKENS'),
        ]
        for index, raw in enumerate(invalid):
            body = self.body(f'가상 주제 {index}')
            with patch('gemini_operating.post_gemini', return_value=raw), self.assertRaises(gemini.GeminiError):
                gemini.send_generation(body, self.approval(body))
            # Each case has an independent token rate window.
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute('UPDATE attempts SET started=started-61')
        self.assertEqual([row[1] for row in self.rows()], ['invalid_result'] * 3)

    def test_timeout_is_reserved_across_restart_and_secret_is_not_reported(self):
        body = self.body()
        with patch('gemini_operating.post_gemini', side_effect=TimeoutError(KEY)) as post:
            with self.assertRaisesRegex(gemini.GeminiError, '예약은 유지') as failure:
                gemini.send_generation(body, self.approval(body))
            self.assertNotIn(KEY, str(failure.exception))
            self.assertNotIn(KEY, repr(usage.configuration()))
            self.assertEqual(usage.snapshot(self.path), (1, 1, 1))
            with self.assertRaises(gemini.GeminiError):
                gemini.send_generation(body, self.approval(body))
        self.assertEqual(post.call_count, 1)
        self.assertEqual(self.rows(), [('generation', 'uncertain', None, None, None)])

    def test_quota_error_halts_distinct_requests_on_same_day(self):
        problem = HTTPError(ENDPOINT, 429, KEY, {}, io.BytesIO(KEY.encode()))
        with patch('gemini_operating.post_gemini', side_effect=problem) as post:
            for topic in ('공개 주제 하나', '공개 주제 둘'):
                body = self.body(topic)
                with self.assertRaises(gemini.GeminiError) as failure:
                    gemini.send_generation(body, self.approval(body))
                self.assertNotIn(KEY, str(failure.exception))
        self.assertEqual(post.call_count, 1)
        self.assertEqual(self.rows()[0][1], 'rate_limited')

    def test_reported_usage_above_reservation_freezes_day(self):
        body = self.body()
        with patch('gemini_operating.post_gemini', return_value=response(self.value, output_count=2100)) as post:
            with self.assertRaisesRegex(gemini.GeminiError, '예약을 초과'):
                gemini.send_generation(body, self.approval(body))
            new = self.body('가상 추가 주제')
            with self.assertRaisesRegex(gemini.GeminiError, '사용량 제한이 기록'):
                gemini.send_generation(new, self.approval(new))
        self.assertEqual(post.call_count, 1)
        self.assertEqual(self.rows(), [('generation', 'over_limit', 80, 2100, 7)])

    def test_monthly_cap_counts_pending_prior_days(self):
        with patch.dict(os.environ, {'GEMINI_FREE_LIMITS': json.dumps(dict(usage.APP_LIMITS, requests_month=1))}):
            confirmed = usage.configuration()
        usage.reserve(self.path, confirmed, purpose='generation', request_id='one', digest='one',
                      input_reserve=100, output_reserve=2000)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE attempts SET day=substr(day,1,7)||'-00', started=started-90")
        with self.assertRaisesRegex(usage.GeminiError, '앱 사용 상한'):
            usage.reserve(self.path, confirmed, purpose='generation', request_id='two', digest='two',
                          input_reserve=100, output_reserve=2000)

    def test_app_caps_and_atomic_reservation_survive_an_unfinished_attempt(self):
        limit = dict(usage.APP_LIMITS, rpd=1)
        with patch.dict(os.environ, {'GEMINI_FREE_LIMITS': json.dumps(limit)}):
            confirmed = usage.configuration()
            def reserve_one(n):
                try:
                    usage.reserve(self.path, confirmed, purpose='review', request_id=str(n), digest=str(n),
                                  input_reserve=1000, output_reserve=4000)
                    return 'reserved'
                except usage.GeminiError:
                    return 'blocked'

            with ThreadPoolExecutor(2) as workers:
                self.assertCountEqual(workers.map(reserve_one, (1, 2)), ['reserved', 'blocked'])
        self.assertEqual(usage.snapshot(self.path), (1, 1, 1))
        self.assertEqual(self.rows(), [('review', 'reserved', None, None, None)])
        body = self.body()
        with patch.dict(os.environ, {'GEMINI_FREE_LIMITS': json.dumps(dict(usage.APP_LIMITS, input_tpm=100))}):
            with patch('gemini_operating.post_gemini') as post, self.assertRaisesRegex(gemini.GeminiError, '토큰'):
                gemini.send_generation(body, self.approval(body))
            post.assert_not_called()

    def test_review_callback_requires_consent_and_revalidates_citations(self):
        state = dict(active_work_id='free', draft=DRAFT, draft_title='가상 제목', manual_sources=[self.source])
        session.synchronize(state)
        session.action(state, self.root, 'local')
        epoch = state['semantic_epoch']
        sentence = state['semantic_review']['sentences'][0]
        sid = sentence['sentence_id']
        state['semantic_mode_' + epoch] = gemini.REVIEW_MODE
        state['semantic_claims_' + epoch] = [sid]
        state['semantic_candidates_' + epoch + '_' + sid] = [sentence['candidates'][0]['candidate']['candidate_id']]
        with patch('gemini_operating.post_gemini') as post:
            session.action(state, self.root, 'execute')
            post.assert_not_called()
            session.action(state, self.root, 'preview')
            current = state['semantic_preview']
            self.assertEqual(json.loads(current['body'])['model'], gemini.MODEL)
            self.assertIn('generationConfig', json.loads(current['wire']))
            post.return_value = response(response_data(current))
            state['semantic_consent_' + state['semantic_consent_epoch']] = True
            session.action(state, self.root, 'consent')
            session.action(state, self.root, 'execute')
            session.action(state, self.root, 'execute')
        post.assert_called_once()
        self.assertEqual(state['semantic_result']['model'], gemini.MODEL)
        self.assertFalse(state['semantic_result']['publication_ready'])
        self.assertEqual(state['draft'], DRAFT)
        self.assertEqual(self.rows()[0][:2], ('review', 'completed'))

    def test_generation_ui_blocks_old_approval_after_draft_change(self):
        app = prepared_app(app_source(self.root), topic='가상 주제')
        app.session_state['manual_sources'] = [self.source]
        app.run()
        app.selectbox(key='generation_mode').select(gemini.GENERATION_MODE).run()
        app.multiselect(key='ai_generation_source_ids').select(self.source['source_id']).run()

        def button(label):
            return next(item for item in app.button if item.label == label)

        def consent():
            button('AI 원고 생성 요청 준비').click().run()
            next(x for x in app.checkbox if (x.key or '').startswith('ai_generation_consent_')).check().run()

        consent()
        self.assertFalse(button('실제 AI 원고 생성').disabled)
        app.session_state['draft'] = '편집한 원고'
        app.run()
        self.assertTrue(button('실제 AI 원고 생성').disabled)
        consent()
        with patch('gemini_operating.post_gemini', return_value=response(self.value)) as post:
            button('실제 AI 원고 생성').click().run()
        post.assert_called_once()
        self.assertFalse(app.exception)
        self.assertEqual(app.session_state['draft'], self.draft)
        self.assertFalse(app.session_state['approval'])

    def test_stopped_workflow_snapshot_keeps_manual_save_untouched(self):
        probe = """
if st.button('가상 중단 복구 저장'):
    st.session_state['test_saved_after_halt'] = preserve_failed_workflow()
"""
        app = prepared_app(app_source(self.root) + probe, topic='가상 주제', draft='기존 원고')
        next(item for item in app.button if item.label == '새 작업 저장').click().run()
        file = self.root / 'data' / app.selectbox(key='selected_file').value
        previous = file.read_bytes()
        app.session_state['draft'] = '중단 시점의 편집 내용'
        app.run()
        next(item for item in app.button if item.label == '가상 중단 복구 저장').click().run()
        self.assertFalse(app.exception)
        self.assertTrue(app.session_state['test_saved_after_halt'])
        self.assertEqual(file.read_bytes(), previous)
        store = RecoveryStore(self.root)
        self.assertIn('중단 시점의 편집 내용', [
            store.load(candidate.work_id).work['원고'] for candidate in store.discover().candidates])
