"""Exercise the search-to-draft handoffs in one offline Streamlit session."""
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from openai_budget_fixture import use_budget
from openai_work import APPROVAL_KEY
from unittest.mock import MagicMock, Mock, patch

from streamlit.testing.v1 import AppTest

from app_test_support import app_source, choose_mock_search
from blogger_attempt_store import BloggerAttemptStore
from blogger_oauth import BloggerConnection
from final_review import EVIDENCE_ITEMS, ITEMS, STATE
from recovery import RecoveryError, RecoveryStore
from search_types import SearchResult
from source_provenance import lookup_provenance
from test_blogger_draft import response as blogger_response
from test_blogger_oauth import CONFIG, FakeBlogs, FakeCredentials, FakeFlow
from test_openai_writer import ENV, response as openai_response
from test_semantic_review import MODEL, envelope, response_data
from test_web_import import FakeFetcher, URL
from workspace_ui import PAGE, widget_key


class SearchToBloggerDraftTests(unittest.TestCase):
    def test_registered_web_source_reaches_review_and_private_draft(self):
        use_budget(self)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name) / 'project'
        root.mkdir()
        config = root.parent / 'desktop.json'
        config.write_text(json.dumps(CONFIG), encoding='utf-8')

        topic = '가상 청년월세 지원사업'
        fact = f'{topic} 지원금은 월 20만원이며 신청 마감은 5월 31일입니다.'
        summary_only = '검색요약_전용_문구'
        raw_html = f'<html><title>{topic} 공고</title><body><p>{fact}</p></body></html>'.encode()
        search_result = SearchResult('tavily-fixture', '검색 결과 제목', 'tavily', url=URL,
                                     original_access_status='not_fetched',
                                     metadata={'summary': summary_only})
        tavily = Mock()
        tavily.search.return_value = [search_result]
        fetcher = FakeFetcher(root / 'data/private/documents', raw=raw_html)

        def new_connection():
            return BloggerConnection(flow_factory=lambda _: FakeFlow(FakeCredentials()),
                                     blogs_transport=FakeBlogs())

        ledger_path = root.parent / 'ledger' / 'attempts.sqlite3'
        BloggerAttemptStore(ledger_path).initialize()

        def ledger_states():
            with closing(sqlite3.connect(ledger_path)) as db:
                return [state for state, in db.execute('SELECT state FROM attempts')]

        # Use the real Blogger client and HTTP request builder. Only the opener is fake.
        opener = MagicMock()
        stream = opener.open.return_value.__enter__.return_value
        stream.status, stream.read.return_value = 201, blogger_response().body

        def fake_post(request, **_):
            # A separate connection must be able to read the committed claim at POST.
            self.assertEqual(ledger_states(), ['in_flight'])
            return opener.open.return_value

        opener.open.side_effect = fake_post

        with (
            patch('web_import.get_document_fetcher', return_value=fetcher) as fetch_factory,
            patch.dict(os.environ, dict(ENV, OPENAI_REVIEW_MODEL=MODEL)),
            patch('openai_writer._post') as ai_post,
            patch('blogger_ui.BloggerConnection', side_effect=new_connection),
            patch('blogger_draft.BloggerAttemptStore', side_effect=lambda: BloggerAttemptStore(ledger_path)),
            patch('blogger_transport.request.build_opener', return_value=opener),
        ):
            self.app = AppTest.from_string(app_source(root, routed=True)).run()
            self.control('text_input', 'topic').set_value(topic).run()
            self.go('sources')
            choose_mock_search(self.app)
            self.click('Mock 검색 실행')
            self.assertTrue(self.app.session_state['sources'])
            self.widget('selectbox', '검색 공급자', by_label=True).select('tavily').run()
            with patch('research.get_search_provider', return_value=tavily):
                self.click('Tavily 검색 1회 승인')
                self.click('Tavily 검색 실행')
            tavily.search.assert_called_once()
            self.assertEqual(self.app.session_state['sources'], [])
            self.click('원문 수집 URL로 선택')
            self.assertEqual(self.control('text_input', 'web_url').value, URL)
            fetch_factory.assert_not_called()

            self.control('checkbox', 'web_enabled').check().run()
            self.click('HTML 원문 수집')
            fetch_factory.assert_called_once()
            self.assertFalse(self.app.session_state.get('manual_sources', []))
            preview = self.app.session_state['web_preview']
            self.assertEqual(self.control('text_area', 'web_text').value, fact)
            self.control('text_input', 'web_publisher').set_value('가상 발행기관').run()
            self.click('확인한 웹 본문 등록')
            self.assertFalse(self.app.session_state.get('manual_sources', []))
            self.control('checkbox', 'web_confirm').check().run()
            self.click('확인한 웹 본문 등록')
            row, = self.app.session_state['manual_sources']
            source_id, final_url, text_hash = (row[key] for key in ('source_id', 'url', 'sha256'))
            self.assertEqual(source_id, preview.source_id)
            self.assertEqual(final_url, URL + '/final')
            self.assertEqual(text_hash, sha256(row['text'].encode()).hexdigest())
            provenance = lookup_provenance(root, row)
            self.assertEqual(provenance['status'], 'unchanged')
            self.assertEqual(provenance['metadata']['raw_sha256'], sha256(raw_html).hexdigest())
            self.assertEqual(provenance['metadata']['registered_text_sha256'], text_hash)

            draft = f'{fact[:-1]} [자료 ID: {source_id}].'  # the AI cites the registered source as instructed
            ai_post.return_value = openai_response(draft)
            self.go('draft')
            self.control('selectbox', 'generation_mode').select('OpenAI (실제 API)').run()
            self.control('multiselect', 'ai_generation_source_ids').select(source_id).run()
            self.click('AI 원고 생성 요청 준비')
            self.widget('checkbox', 'ai_generation_consent_').check().run()
            self.click('실제 AI 원고 생성')
            ai_post.assert_called_once()
            request = json.loads(ai_post.call_args.args[0])
            user_input = request['input'][0]['content'][0]['text']
            excerpt, = json.loads(user_input)['evidence_excerpts']
            self.assertEqual((excerpt['source_id'], excerpt['source_sha256']), (source_id, text_hash))
            self.assertEqual(excerpt['excerpt'], row['text'][excerpt['start']:excerpt['end']])
            self.assertNotIn(summary_only, user_input)
            self.assertEqual(self.control('text_area', 'draft').value, draft)
            self.review_draft(row)
            paid_work = self.app.session_state[APPROVAL_KEY].id
            self.semantic_review(expected_approval=paid_work)
            self.assertEqual(self.app.session_state[APPROVAL_KEY].id, paid_work)
            self.complete_final_review()
            self.connect_blogger(config)
            self.approve_blogger()

            # Returning to A must not restore any of the approvals consumed by B.
            self.go('home')
            self.assertEqual(self.app.session_state['semantic_result']['status'], 'needs_review')
            self.assertIn('**Blogger 비공개 초안** 전송 가능', ' '.join(item.value for item in self.app.markdown))
            self.go('blogger')
            self.assertFalse(self.control('button', 'blogger_send').disabled)
            self.assertTrue(self.widget('checkbox', 'blogger_transfer_').value)
            self.go('final')
            self.assert_final_status('검수 완료')
            opener.open.assert_not_called()
            for revised in (draft.replace('20만원', '30만원').replace('5월 31일', '6월 1일'), draft):
                self.go('draft')
                self.control('text_area', 'draft').set_value(revised).run()
                self.go('facts')
                self.assert_grants_cleared()
                self.go('facts')
                self.assertFalse(self.control('checkbox', 'approval').value)
                self.assertNotIn('semantic_result', self.app.session_state)
                self.assert_blogger_summary('최종 검수 필요')
            opener.open.assert_not_called()

            self.review_draft(row)
            self.complete_final_review()
            self.approve_blogger()
            self.go('sources')
            self.widget('text_input', 'manual_edit_', suffix='_publisher').set_value('가상 변경 기관')
            self.click('자료 수정 반영')
            self.assert_grants_cleared()
            self.go('sources')
            self.widget('text_input', 'manual_edit_', suffix='_publisher').set_value(row['publisher'])
            self.click('자료 수정 반영')
            self.assert_grants_cleared()

            self.review_draft(row)
            self.complete_final_review()
            self.go('blogger')
            self.widget('selectbox', 'blogger_target_').select('12345').run()
            self.approve_blogger()
            self.go('facts')
            choice = self.widget('selectbox', 'candidate_choice_')
            original = choice.value
            choice.select('').run()
            self.assert_grants_cleared()
            self.go('facts')
            self.widget('selectbox', 'candidate_choice_').select(original).run()
            self.assert_grants_cleared()

            self.assert_final_status('보류')
            self.go('blogger')
            self.assertTrue(self.control('button', 'blogger_send').disabled)
            self.record_review('source', 'issue', '가상 공고를 대조해 오류를 확인함')
            self.assert_final_status('반려')
            self.go('blogger')
            self.assertTrue(self.control('button', 'blogger_send').disabled)
            opener.open.assert_not_called()
            self.record_review('source', 'clear')
            self.semantic_review()
            self.complete_final_review()

            self.go('blogger')
            preview_json, = [code.value for code in self.app.code if final_url in code.value]
            preview_content = json.loads(preview_json)['content']
            self.assertIn(f'<p>{fact} [1]</p>', preview_content)
            self.assertIn(f'<li>[1] <a href="{final_url}"', preview_content)
            self.assertNotIn(source_id, preview_content)  # internal IDs are for the app, not for readers
            self.approve_blogger()
            self.click('Blogger 비공개 초안 1건 임시저장')
            opener.open.assert_called_once()
            sent = opener.open.call_args.args[0]
            self.assertEqual(sent.get_method(), 'POST')
            self.assertEqual(sent.full_url, 'https://www.googleapis.com/blogger/v3/blogs/12345/posts?isDraft=true')
            self.assertEqual(sent.data, preview_json.encode())
            self.assertTrue(any('67890' in item.value and 'DRAFT' in item.value
                                for item in self.app.success))
            self.assert_blogger_summary('초안 응답 확인')
            self.assertFalse(self.app.session_state['publication_ready'])
            self.assertEqual(ledger_states(), ['succeeded'])

            # Save existing approvals only through the established work format.
            self.go('facts')
            self.control('checkbox', 'approval').check().run()
            self.go('home')
            # A matching snapshot is normally archived on save; keep one through the
            # cleanup-failure path so restore without approvals is still exercised.
            with patch.object(RecoveryStore, 'archive', side_effect=RecoveryError('synthetic')):
                self.click('새 작업 저장')
            self.assertFalse(self.app.error, [item.value for item in self.app.error])
            self.assertTrue(any('자동 저장본을 정리하지 못했습니다' in item.value for item in self.app.warning))
            saved_work = self.app.session_state['active_work_id']
            snapshot_store = RecoveryStore(root)
            context = self.app.session_state['recovery_contexts'].active
            snapshot_id = context.recovery_work_id
            snapshot = snapshot_store.load(snapshot_id)
            self.assertIsNotNone(snapshot)
            self.assertEqual(snapshot.work['원고'], draft)
            snapshot_path = snapshot_store.path_for(snapshot_id)
            before_restore = snapshot_path.read_bytes()

            self.app = AppTest.from_string(app_source(root, routed=True)).run()
            self.assertNotIn('blogger_runtime', self.app.session_state)
            self.click('불러오기')
            self.assertEqual(self.app.session_state['active_work_id'], saved_work)
            self.go('facts')
            self.assertTrue(self.control('checkbox', 'approval').value)
            self.assert_no_transfer_grants()
            # The unchanged file brings its review back; transfer consents and AI results never come back.
            self.assert_final_status('검수 완료')
            self.assertNotIn('semantic_result', self.app.session_state)
            self.connect_blogger(config)
            self.go('blogger')
            self.assertTrue(self.control('button', 'blogger_send').disabled)
            self.assertEqual(ledger_states(), ['succeeded'])
            self.assertTrue(any('이 요청은 이미 시도했습니다' in item.value for item in self.app.warning))
            opener.open.assert_called_once()

            self.go('home')
            self.control('selectbox', 'recovery_candidate_selection').select(snapshot_id).run()
            self.click('선택한 후보를 새 미저장 작업으로 복구')
            self.assertNotIn(self.app.session_state['active_work_id'], (saved_work, snapshot_id))
            self.go('draft')
            self.assertEqual(self.control('text_area', 'draft').value, snapshot.work['원고'])
            self.go('facts')
            self.assertFalse(self.control('checkbox', 'approval').value)
            self.assert_no_transfer_grants()
            self.assert_final_status('보류')
            self.assertEqual(snapshot_path.read_bytes(), before_restore)
            self.assertEqual(ledger_states(), ['succeeded'])
            opener.open.assert_called_once()

    def go(self, page):
        menu = self.app.sidebar.radio(key=PAGE)
        if menu.value != page:
            menu.set_value(page).run()
            self.assertFalse(self.app.exception)

    def control(self, kind, key):
        controls = getattr(self.app, kind)
        physical = widget_key(self.app.session_state, key)
        return controls(key=physical if any(item.key == physical for item in controls) else key)

    def click(self, label):
        next(button for button in self.app.button if button.label == label).click().run()
        self.assertFalse(self.app.exception)

    def widget(self, kind, value, *, by_label=False, suffix=''):
        prefix = widget_key(self.app.session_state, value)
        return next(item for item in getattr(self.app, kind)
                    if (item.label == value if by_label else (item.key or '').startswith((prefix, value))
                        and (item.key or '').endswith(suffix)))

    def review_draft(self, row):
        self.go('facts')
        self.click('근거 후보 탐색')
        book = self.app.session_state['evidence_candidates']
        sentence = book['sentences'][0]
        self.assertEqual(len(sentence['candidates']), 1)
        candidate, = sentence['candidates']
        self.assertEqual((candidate['source_id'], candidate['source_sha256']),
                         (row['source_id'], row['sha256']))
        self.assertEqual(candidate['excerpt'], row['text'][candidate['start']:candidate['end']])
        self.widget('selectbox', 'candidate_choice_').select(candidate['candidate_id']).run()
        self.assertEqual(self.app.session_state['evidence_candidates']['selections'],
                         {sentence['sentence_id']: candidate['candidate_id']})
        self.click('원고 재검증')
        self.control('checkbox', 'approval').check().run()
        self.assertTrue(self.app.session_state['approval'])
        self.assertTrue(self.app.session_state['approved_version'])
        self.assertIsNotNone(self.app.session_state['checked'])

    def semantic_review(self, *, expected_approval=None):
        self.go('facts')
        self.click('4A 로컬 검토 실행')
        state = self.app.session_state
        epoch = state['semantic_epoch']
        self.control('radio', 'semantic_mode_' + epoch).set_value('OpenAI 실제 외부 전송').run()
        row = state['semantic_review']['sentences'][0]
        sid = row['sentence_id']
        self.control('multiselect', 'semantic_claims_' + epoch).set_value([sid]).run()
        cid = row['candidates'][0]['candidate']['candidate_id']
        self.control('multiselect', 'semantic_candidates_' + epoch + '_' + sid).set_value([cid]).run()
        self.click('실제 전송 미리보기 생성')
        preview = state['semantic_preview']
        if expected_approval is not None:
            self.assertTrue(state['semantic_budget_preview'].reuse)
            self.assertEqual(state['semantic_budget_preview'].approval.id, expected_approval)
        self.control('checkbox', 'semantic_consent_' + state['semantic_consent_epoch']).check().run()
        with patch('openai_review.post_response', return_value=envelope(response_data(preview))) as post:
            self.click('AI 의미 대조 실행')
        post.assert_called_once()
        self.assertEqual(state['semantic_result']['status'], 'needs_review')
        self.click('이 결과를 사람이 확인함 (승인 아님)')

    def assert_blogger_summary(self, expected):
        self.go('home')
        self.assertTrue(any(item.value.endswith('**Blogger 비공개 초안** ' + expected)
                            for item in self.app.markdown))

    def assert_final_status(self, expected):
        self.go('final')
        self.assertIn('최종 검수 상태: ' + expected, [item.value for item in self.app.markdown])
        self.assertFalse(self.app.session_state['publication_ready'])

    def record_review(self, item, outcome='confirmed', basis=''):
        self.go('final')
        if outcome == 'confirmed':
            epoch = self.app.session_state[STATE].epoch
            box = self.widget('checkbox', f'final_review_check_{epoch}_{item}_')
            # The cited sentence is not letter-for-letter the notice, so its evidence needs a written comparison.
            if box.disabled and item in EVIDENCE_ITEMS:
                self.record_review(item, 'manual', '가상 공고에서 적용 범위 및 자료의 한계를 확인함')
                return
            self.assertFalse(box.disabled)
            box.check().run()
            self.assertFalse(self.app.exception)
            return
        prefix = 'final_review_' + self.app.session_state[STATE].epoch
        self.control('selectbox', prefix + '_item').select(item)
        self.control('selectbox', prefix + '_outcome').select(outcome)
        self.control('text_input', prefix + '_basis').set_value(basis)
        self.click('항목 검토 기록')

    def complete_final_review(self):
        for item in ITEMS:
            self.record_review(item)
        self.assert_final_status('검수 완료')

    def assert_no_transfer_grants(self):
        for key in ('blogger_reviewed', 'blogger_approved'):
            if key in self.app.session_state:
                self.assertFalse(self.app.session_state[key])

    def assert_grants_cleared(self):
        self.assert_final_status('보류')
        self.assert_no_transfer_grants()
        self.go('blogger')
        key = widget_key(self.app.session_state, 'blogger_send')
        self.assertFalse(any(item.key == key and not item.disabled for item in self.app.button))

    def connect_blogger(self, config):
        self.go('blogger')
        self.control('text_input', 'blogger_config_path').set_value(str(config)).run()
        self.click('OAuth 설정 불러오기')
        self.widget('checkbox', 'blogger_connect_allow_').check().run()
        self.click('Google 계정 연결')
        self.widget('checkbox', 'blogger_list_allow_').check().run()
        self.click('Blogger 블로그 목록 조회')
        self.widget('selectbox', 'blogger_target_').select('12345').run()

    def approve_blogger(self, *, send_enabled=True):
        self.go('blogger')
        self.widget('checkbox', 'blogger_human_').check().run()
        self.widget('checkbox', 'blogger_transfer_').check().run()
        self.assertEqual(self.control('button', 'blogger_send').disabled, not send_enabled)
