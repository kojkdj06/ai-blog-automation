from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from gemini_fixture import SEND, draft_answer, use_gemini
from unittest.mock import Mock, patch
from uuid import uuid4

import streamlit as st
from streamlit.testing.v1 import AppTest

from app_test_support import app_source, without_file_autosave
from manual_sources import make_source
from work_topic import TOPIC_BLOCKED, TOPIC_CHOICES
from recovery import RecoveryStore
from research import SCENARIOS, search_for_app
from search_budget import CreditLedger
from search_types import SearchResult
from storage import read_work_json
from tavily_provider import TavilyProvider
from work_topic import REVIEW, item_key


OLD = '이전 복지 사업'
NEW = '신규 도서관 지원'
DRAFT = '이전 주제 원고'
HIGH = make_source(NEW + ' 공고', '가상 기관', text=NEW + ' 자료의 상세 요건입니다.')
UNKNOWN = make_source('이전 공고', '가상 기관', text='다른 문서입니다.')
RESULT = SearchResult('fake-result', '가상 검색', 'tavily', url='https://example.invalid',
                      metadata={'summary': '가상 요약'})
UNVERIFIED = {'results': [], 'usage': {'credits': 1}}


class TopicTransitionTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))

    def make(self, *, root=None, **inputs):
        app = AppTest.from_string(app_source(root or self.root, routed=True))
        app.session_state['topic'] = OLD
        for key, value in inputs.items():
            app.session_state[key] = value
        return app.run()

    def go(self, app, page):
        app.sidebar.radio(key='workspace_page').set_value(page).run()
        self.assertFalse(app.exception)

    def click(self, app, label):
        next(w for w in app.button if w.label == label).click().run()
        self.assertFalse(app.exception)

    def topic(self, app, value):
        next(w for w in app.text_input if w.label == '블로그 주제').set_value(value).run()
        self.assertFalse(app.exception)

    def test_empty_work_is_freely_editable_and_rebinds(self):
        app = self.make()
        owner = app.session_state['active_work_id'], app.session_state['topic_epoch']
        self.topic(app, NEW)
        self.assertEqual(app.session_state['active_work_id'], owner[0])
        self.assertNotEqual(app.session_state['topic_epoch'], owner[1])
        self.assertEqual(app.session_state['topic'], NEW)
        self.assertNotIn('topic_pending', app.session_state)
        app.session_state[REVIEW] = dict(manual_sources=[], sources=[], common_search_results=[],
                                         references=[], draft_pending=False, excluded=[])
        app.run()
        self.topic(app, OLD)
        self.assertNotIn(REVIEW, app.session_state)
        self.assertNotIn('topic_pending', app.session_state)
        self.assertEqual(app.session_state['topic'], OLD)

    def test_pending_blocks_three_action_screens_and_cancel_preserves_material(self):
        app = self.make(draft=DRAFT, manual_sources=[HIGH])
        original = app.session_state['active_work_id']
        self.topic(app, NEW)
        self.assertEqual(app.session_state['topic'], OLD)
        self.assertEqual(app.session_state['topic_pending'], NEW)
        for page, label in (('sources', 'Tavily 검색 1회 승인'), ('draft', '예시 원고 생성'),
                            ('blogger', 'Blogger 비공개 초안 저장')):
            self.go(app, page)
            self.assertFalse(any(w.label == label for w in app.button))
            self.assertTrue(any('주제 변경을 먼저' in w.value for w in app.warning))
        self.go(app, 'home')
        for label in TOPIC_CHOICES:  # the warning names exactly the buttons shown on home
            self.assertIn(label, TOPIC_BLOCKED)
            self.assertTrue(any(w.label == label for w in app.button), label)
        self.assertIn('섞이지 않게', TOPIC_BLOCKED)  # the reason, not only the instruction
        self.click(app, '변경 취소')
        self.assertNotIn('topic_pending', app.session_state)
        self.assertEqual(app.session_state['active_work_id'], original)
        self.assertEqual(app.session_state['manual_sources'], [HIGH])
        self.assertEqual(app.session_state['draft'], DRAFT)

    def test_new_work_saves_old_data_and_has_no_carried_content(self):
        app = self.make(draft=DRAFT, manual_sources=[HIGH], references='이전 메모')
        active = app.session_state['active_work_id']
        self.topic(app, NEW)
        self.click(app, '기존 작업 저장 후 새 작업 시작')
        self.assertEqual(app.session_state['topic'], NEW)
        self.assertNotEqual(app.session_state['active_work_id'], active)
        for key in ('sources', 'manual_sources', 'common_search_results', 'draft', 'references'):
            self.assertFalse(app.session_state[key])
        self.assertNotIn(REVIEW, app.session_state)
        first, second = sorted((self.root/'data').glob('*.json'))  # one file per work, no extra copy of the old one
        self.assertEqual(app.session_state['editing_work'][0], second.name)
        self.assertEqual(read_work_json(second)['블로그 주제'], NEW)
        self.assertEqual(read_work_json(second)['원고'], '')
        snapshot = read_work_json(first)
        self.assertEqual(snapshot['블로그 주제'], OLD)
        self.assertEqual(snapshot['원고'], DRAFT)
        self.assertEqual(snapshot['v0.2']['manual_sources'], [HIGH])

    def test_save_failure_stops_work_switch(self):
        without_file_autosave(self)
        app = self.make(draft=DRAFT, manual_sources=[HIGH])
        active = app.session_state['active_work_id']
        self.topic(app, NEW)
        with patch('storage.os.rename', side_effect=OSError('fake write failure')):
            self.click(app, '기존 작업 저장 후 새 작업 시작')
        self.assertEqual(app.session_state['active_work_id'], active)
        self.assertEqual(app.session_state['topic_pending'], NEW)
        self.assertEqual(app.session_state['draft'], DRAFT)
        self.assertTrue(any('전환을 중단' in w.value for w in app.error))

    def test_same_work_review_batch_and_generation_only_use_active_material(self):
        old_mock = search_for_app(OLD, SCENARIOS[1])
        app = self.make(draft=DRAFT, manual_sources=[HIGH, UNKNOWN], references='이전 메모',
                        sources=old_mock, common_search_results=[RESULT.to_dict()])
        active = app.session_state['active_work_id']
        self.topic(app, NEW)
        self.click(app, '동일 작업의 주제 수정')
        self.assertEqual(app.session_state['active_work_id'], active)
        held = app.session_state[REVIEW]
        self.assertEqual(held['manual_sources'], [HIGH, UNKNOWN])
        self.assertEqual(held['sources'], old_mock)
        self.assertEqual(held['common_search_results'], [RESULT.to_dict()])
        self.assertTrue(held['draft_pending'])
        self.assertFalse(app.session_state['approval'])
        self.assertFalse(app.session_state['manual_sources'])
        self.assertFalse(app.session_state['references'])
        self.click(app, '관련성 높은 자료 일괄 확인')
        self.click(app, '관련성 낮음으로 제외')
        self.assertEqual(app.session_state['manual_sources'], [HIGH])
        self.assertEqual(app.session_state[REVIEW]['excluded'], [item_key('manual_sources', UNKNOWN)])
        self.go(app, 'draft')
        with patch('writer.generate_draft', return_value='새 미검증 원고') as writer:
            self.click(app, '예시 원고 생성')
        self.assertEqual(writer.call_args.kwargs['manual_sources'], [HIGH])
        self.assertEqual(writer.call_args.args[1:], ('', []))
        self.assertFalse(app.session_state[REVIEW]['draft_pending'])

    def test_pending_draft_and_quarantined_material_survive_manual_and_recovery_load(self):
        without_file_autosave(self)
        app = self.make(draft=DRAFT, manual_sources=[UNKNOWN])
        self.topic(app, NEW)
        self.click(app, '동일 작업의 주제 수정')
        context = app.session_state['recovery_contexts'].active
        snapshot = RecoveryStore(self.root).load(context.recovery_work_id)
        self.assertTrue(snapshot.work['v0.2'][REVIEW]['draft_pending'])
        restored = self.make()
        # The recovery panel opens in a different session without the original approvals.
        self.click(restored, '복구 후보 다시 확인')
        self.click(restored, '선택한 후보를 새 미저장 작업으로 복구')
        self.assertEqual(restored.session_state[REVIEW]['manual_sources'], [UNKNOWN])
        self.assertTrue(restored.session_state[REVIEW]['draft_pending'])
        self.assertFalse(restored.session_state['approval'])
        self.click(restored, '새 작업 저장')
        self.click(restored, '불러오기')
        self.assertTrue(restored.session_state[REVIEW]['draft_pending'])
        self.assertFalse(restored.session_state['manual_sources'])
        self.assertFalse(restored.session_state['approval'])

    def tavily(self, app):
        self.go(app, 'sources')
        next(w for w in app.selectbox if w.label == '검색 공급자').select('tavily').run()

    def test_delayed_tavily_result_cannot_land_after_epoch_changes_but_charge_is_kept(self):
        app = self.make()
        self.enterContext(patch.dict('os.environ', {'TAVILY_API_KEY': 'synthetic-only'}))
        self.tavily(app)
        ledger = CreditLedger.initialize(self.root/'fake.sqlite3', 'test', 100, used=5, reserved=2)

        def delayed(*_):
            st.session_state['topic_epoch'] = str(uuid4())
            return {'results': [{'title':'가상','url':'https://example.invalid','content':'본문'}],
                    'usage': {'credits': 1}}
        provider = TavilyProvider(enabled=True, ledger=ledger, transport=delayed)
        with patch('research.get_search_provider', return_value=provider):
            self.click(app, 'Tavily 검색 1회 승인')
            self.click(app, 'Tavily 검색 실행')
        self.assertFalse(app.session_state.get('common_search_results'))
        self.assertEqual(ledger.stats(), dict(free_total=100, used_credits=6, reserved_credits=2, call_attempts=1))

    def test_two_sessions_keep_search_results_and_transitions_separate(self):
        one = self.make(draft=DRAFT, manual_sources=[HIGH])
        two = self.make()
        self.tavily(two)
        with patch('research.get_search_provider', return_value=Mock(search=Mock(return_value=[RESULT]))):
            self.click(two, 'Tavily 검색 1회 승인')
            self.click(two, 'Tavily 검색 실행')
        self.topic(one, NEW)
        self.click(one, '기존 작업 저장 후 새 작업 시작')
        self.assertFalse(one.session_state['common_search_results'])
        self.assertEqual(two.session_state['topic'], OLD)
        self.assertEqual(two.session_state['common_search_results'][0]['source_id'], RESULT.source_id)

    def test_tavily_version_binding_rejects_old_approval_even_for_same_topic_and_id(self):
        ledger = CreditLedger.initialize(self.root/'bound.sqlite3', 'test', 100)
        transport = Mock(return_value=UNVERIFIED)
        self.enterContext(patch.dict('os.environ', {'TAVILY_API_KEY': 'synthetic-only'}))
        provider = TavilyProvider(enabled=True, ledger=ledger, transport=transport)
        provider.approve(OLD, work_id='same', work_version='one', approval_id='approval')
        with self.assertRaisesRegex(ValueError, '새 승인'):
            provider.search(OLD, work_id='same', work_version='two', approval_id='approval')
        transport.assert_not_called()


    def test_generation_blocks_quarantined_sources_and_discards_late_response(self):
        use_gemini(self)
        related = make_source(HIGH['title'], HIGH['publisher'], url='https://www.example.org/notice', text=HIGH['text'])
        app = self.make(draft=DRAFT, manual_sources=[related, UNKNOWN])
        self.topic(app, NEW)
        self.click(app, '동일 작업의 주제 수정')
        self.go(app, 'draft')
        with patch(SEND) as post:
            self.click(app, 'AI 원고 생성 요청 다시 준비')
            self.assertIsNone(app.session_state.get('ai_generation_prepared'))
            post.assert_not_called()
        self.go(app, 'home')
        self.click(app, '관련성 높은 자료 일괄 확인')
        self.go(app, 'draft')
        next(w for w in app.multiselect if w.label == 'AI 원고 생성에 사용할 등록 자료').select(related['source_id']).run()

        def delayed(*args, **kwargs):
            st.session_state['topic_epoch'] = str(uuid4())
            return draft_answer('늦게 도착한 초안 [자료 ID: ' + related['source_id'] + ']', related['source_id'])

        with patch(SEND, side_effect=delayed) as post:
            self.click(app, '동의하고 원고 생성')
        post.assert_called_once()
        self.assertEqual(app.session_state['draft'], DRAFT)
        self.assertTrue(app.session_state[REVIEW]['draft_pending'])
        self.assertFalse(app.session_state['approval'])
