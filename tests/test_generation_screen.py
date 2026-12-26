"""The generation screen: only what is shown is sent, once, and only on a click. Invented answers, no network."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import URLError

from streamlit.runtime.scriptrunner_utils.exceptions import StopException

from app_test_support import app_source, choose_mock_search, prepared_app
from draft_revisions import edit_sentence
from evidence_candidates import build_candidates
import gemini_operating as gemini
from gemini_fixture import KEY, SEND, draft_answer, use_gemini
from gemini_wire import request_hash
from manual_sources import make_source, revision
from recovery import RecoveryStore
from test_gemini_operating import PUBLIC_TEXT
from test_recovery import OTHER_ID, fake_work
from writer import validate_generation_text

REVIEW_NOTICE = '현재 원고는 이전 자료를 바탕으로 작성됐을 수 있습니다.'
GENERATE = '동의하고 원고 생성'
PREPARE_AGAIN = 'AI 원고 생성 요청 다시 준비'
REPLAY = """
if 'test_generation_replay' in st.session_state:
    st.button('가상 이전 실행 콜백', on_click=approve_and_generate,
              args=(st.session_state['test_generation_replay'],))
"""


def sent_excerpts(post):
    request = json.loads(post.call_args.args[0])
    return json.loads(request['contents'][0]['parts'][0]['text'])['evidence_excerpts']


class GenerationScreenTests(unittest.TestCase):
    def setUp(self):
        use_gemini(self)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.source = make_source('가상 자료', '가상 기관', url='https://www.example.org/notice', text=PUBLIC_TEXT)
        self.answer = '가상 AI 초안입니다. [자료 ID: ' + self.source['source_id'] + ']'
        self.start([self.source])

    def start(self, sources):
        """A work with an edited draft and its edit history; the app selects the sources and prepares the request."""
        draft = '가상 기존 원고입니다.'
        book = build_candidates(draft, [], method='lexical_v5')
        after, entry = edit_sentence(draft, book['sentences'][0], '가상 수정 이력이 있는 원고입니다.',
                                     book['context_revision'])
        self.app = prepared_app(app_source(self.root) + REPLAY, topic='가상 주제')
        self.app.session_state['manual_sources'] = sources
        self.app.session_state['draft'] = after
        self.app.session_state['draft_revision_history'] = [entry]
        self.app.run()
        self.assertFalse(self.app.exception)

    def button(self, label):
        return next((b for b in self.app.button if b.label == label), None)

    def click(self, label):
        self.button(label).click().run()
        self.assertFalse(self.app.exception)

    def state(self, *keys):
        return {key: deepcopy(self.app.session_state[key]) for key in keys}

    def prepared(self):
        return self.app.session_state.get('ai_generation_prepared')

    def sources_box(self):
        return self.app.multiselect(key='ai_generation_source_ids')

    def assert_nothing_to_send(self):
        self.assertIsNone(self.prepared())
        self.assertTrue(self.button(GENERATE).disabled)

    def assert_no_review_notice(self):
        self.assertFalse(any(REVIEW_NOTICE in warning.value for warning in self.app.warning))

    def test_only_selected_registered_sources_are_sent(self):
        rows = [make_source(f'자료 {i}', f'기관 {i}', published_at='2026-11-17', url=f'https://www.example.org/{i}',
                            text=f'가상 자료 본문 {i}. ' + PUBLIC_TEXT) for i in range(3)]
        self.start(rows)
        choose_mock_search(self.app)
        self.click('Mock 검색 실행')
        self.assertTrue(self.app.session_state['sources'])
        picker = self.sources_box()
        self.assertEqual(len(picker.options), 3)  # search results are not offered
        for row, option in zip(rows, picker.options):
            for field in ('title', 'publisher', 'published_at'):
                self.assertIn(row[field], option)
            self.assertNotIn(row['source_id'], option)
        picker.set_value([rows[0]['source_id'], rows[2]['source_id']]).run()
        with patch(SEND, return_value=draft_answer('가상 초안 [자료 ID: ' + rows[0]['source_id'] + ']',
                                                   rows[0]['source_id'])) as post:
            self.click(GENERATE)
        post.assert_called_once()
        self.assertEqual([(row['source_id'], row['excerpt']) for row in sent_excerpts(post)],
                         [(rows[i]['source_id'], rows[i]['text']) for i in (0, 2)])

    def test_nothing_can_be_sent_without_a_selected_source(self):
        with patch(SEND) as post:
            self.sources_box().set_value([]).run()
            self.click(PREPARE_AGAIN)
        post.assert_not_called()
        self.assert_nothing_to_send()
        self.assertTrue(any('한 건 이상 선택' in error.value for error in self.app.error))

    def test_selection_change_revokes_review_and_approval_without_deleting_draft(self):
        self.click('원고 재검증')
        self.app.checkbox(key='approval').check().run()
        draft = self.app.session_state['draft']
        self.assertTrue(self.app.session_state['approval'])
        self.assertIsNotNone(self.app.session_state['checked'])
        self.sources_box().set_value([]).run()
        self.assertFalse(self.app.exception)
        self.assertEqual(self.state('approval', 'approved_version', 'checked'),
                         dict(approval=False, approved_version='', checked=None))
        self.assert_nothing_to_send()
        self.assertEqual(self.app.session_state['draft'], draft)
        self.assertTrue(any(REVIEW_NOTICE in warning.value for warning in self.app.warning))

    def test_an_edited_source_replaces_the_prepared_request(self):
        edits = (('text_area', 'text', '수정된 원문. ' + PUBLIC_TEXT), ('text_input', 'title', '수정된 자료 제목'),
                 ('text_input', 'publisher', '수정된 발행기관'), ('text_input', 'published_at', '2026-11-17'))
        with patch(SEND, return_value=draft_answer(self.answer, self.source['source_id'])) as post:
            for kind, field, value in edits:
                with self.subTest(field=field):
                    before = self.prepared()
                    next(w for w in getattr(self.app, kind) if (w.key or '').startswith('manual_edit_')
                         and w.key.endswith('_' + field)).set_value(value)
                    self.click('자료 수정 반영')
                    self.assertEqual(self.sources_box().value, [self.source['source_id']])
                    self.assertNotEqual(self.prepared()[0], before[0])
                    self.app.session_state['test_generation_replay'] = before
                    self.app.run()
                    self.click('가상 이전 실행 콜백')
                    post.assert_not_called()
            self.click(GENERATE)
        post.assert_called_once()
        excerpt, = sent_excerpts(post)
        self.assertEqual((excerpt['source_id'], excerpt['title'], excerpt['excerpt']),
                         (self.source['source_id'], '수정된 자료 제목', '수정된 원문. ' + PUBLIC_TEXT))
        self.assert_no_review_notice()

    def test_unchanged_rerun_keeps_the_request_and_one_click_sends_once(self):
        before = self.prepared()
        self.assertIsNotNone(before)
        with patch(SEND, return_value=draft_answer(self.answer, self.source['source_id'])) as post:
            self.app.run()
            self.assertEqual(self.prepared(), before)
            self.click(GENERATE)
            self.app.run()
        post.assert_called_once()
        self.assert_nothing_to_send()
        self.assert_no_review_notice()

    def test_request_checks_current_sources_even_after_render(self):
        import streamlit as st

        before = self.prepared()
        changed = make_source(self.source['title'], self.source['publisher'], text='렌더 직후 변경',
                              url=self.source['url'], previous=self.source)

        def edit_before_request(topic, references):
            validate_generation_text(topic, references)
            st.session_state['manual_sources'] = [changed]

        with patch('writer.validate_generation_text', side_effect=edit_before_request), patch(SEND) as post:
            self.click(GENERATE)
        post.assert_not_called()
        self.assertNotEqual(self.prepared()[0], before[0])  # what is offered next is the changed source

    def test_topic_notes_and_source_changes_drop_the_prepared_request(self):
        before = self.prepared()
        with patch(SEND) as post:
            self.app.text_input(key='topic').set_value('변경 주제').run()
            self.assertIsNone(self.button(GENERATE))
            self.click('변경 취소')
            self.assertNotEqual(self.prepared()[0], before[0])
            self.app.text_area(key='references').set_value('변경 참고 메모').run()
            self.assert_nothing_to_send()
            self.app.text_area(key='references').set_value('').run()
            self.click(PREPARE_AGAIN)
            self.assertIsNotNone(self.prepared())
            self.sources_box().set_value([]).run()
            self.assert_nothing_to_send()
        post.assert_not_called()

    def test_changed_instructions_are_not_sent_under_the_earlier_request(self):
        with patch(SEND) as post, patch.object(gemini, 'DRAFT_RULES', '변경 시스템 지시문 '):
            self.click(GENERATE)
        post.assert_not_called()
        self.assertTrue(any('전송할 내용이 바뀌었습니다' in error.value for error in self.app.error))

    def test_timeout_uses_the_request_up_and_the_same_content_is_not_sent_again(self):
        self.click('새 작업 저장')
        path = self.root / 'data' / self.app.selectbox(key='selected_file').value
        before_file = path.read_bytes()
        self.app.checkbox(key='approval').check().run()
        keys = ('draft', 'draft_revision_history', 'approval', 'approved_version', 'checked', 'editing_work')
        before, prepared = self.state(*keys), self.prepared()
        with patch(SEND, side_effect=TimeoutError) as post:
            self.click(GENERATE)
            self.assertEqual(request_hash(post.call_args.args[0]), prepared[1][0])
            self.app.run()
            self.assertTrue(any('서버에서 처리됐을 수 있습니다' in warning.value for warning in self.app.warning))
            self.assert_nothing_to_send()
            self.app.session_state['test_generation_replay'] = prepared
            self.app.run()
            self.click('가상 이전 실행 콜백')
            post.assert_called_once()
        self.assertEqual(self.state(*keys), before)
        self.assertEqual(json.loads(path.read_text(encoding='utf-8'))['원고'], before['draft'])
        with patch(SEND, return_value=draft_answer(self.answer, self.source['source_id'])) as post:
            self.click(PREPARE_AGAIN)
            self.assertNotEqual(self.prepared()[0], prepared[0])
            self.assertTrue(self.button(GENERATE).disabled)
            self.assertIn(gemini.SAME_REQUEST, [warning.value for warning in self.app.warning])
            other = make_source('다른 자료', '가상 기관', url='https://www.example.org/other', text=PUBLIC_TEXT)
            self.app.session_state['manual_sources'] = [self.source, other]
            self.app.run()
            self.sources_box().set_value([self.source['source_id'], other['source_id']]).run()
            self.click(PREPARE_AGAIN)
            post.assert_not_called()
            self.click(GENERATE)
            post.assert_called_once()
        self.assertEqual(self.app.text_area(key='draft').value, self.answer)
        self.assertEqual(json.loads(path.read_text(encoding='utf-8'))['원고'], self.answer)
        kept = sorted((self.root / 'data/private/autosave-previous' / path.stem).glob('*.json'))
        self.assertEqual(kept[0].read_bytes(), before_file)  # the state saved with the button stays available

    def test_interruption_and_exception_do_not_retry_on_rerun(self):
        for failure in (StopException(), RuntimeError('가상 전송 예외')):
            with self.subTest(kind=type(failure).__name__):
                self.start([make_source('가상 자료 ' + type(failure).__name__, '가상 기관',
                                        url='https://www.example.org/notice', text=PUBLIC_TEXT)])
                before = self.app.session_state['draft']
                with patch(SEND, side_effect=failure) as post:
                    self.click(GENERATE)
                    self.app.run()
                    self.assertEqual(self.app.session_state['ai_generation_attempt']['phase'], 'uncertain')
                    self.assert_nothing_to_send()
                    post.assert_called_once()
                self.assertEqual(self.app.session_state['draft'], before)

    def test_load_and_recovery_do_not_bring_a_prepared_request_back(self):
        before = self.prepared()
        self.click('새 작업 저장')
        path = self.root / 'data' / self.app.selectbox(key='selected_file').value
        self.assertNotIn('ai_generation_', path.read_text(encoding='utf-8'))
        with patch(SEND) as post:
            self.click('불러오기')
            loaded = self.prepared()
            self.assertNotEqual(loaded and loaded[0], before[0])
            self.assert_no_review_notice()

            work = fake_work(OTHER_ID)
            rows = self.app.session_state['manual_sources']
            work['v0.2'].update(manual_sources=rows, manual_sources_revision=revision(rows), evidence_candidates=None)
            RecoveryStore(self.root).save(work, expected_sha256=None)
            self.click('복구 후보 다시 확인')
            self.app.selectbox(key='recovery_candidate_selection').select(OTHER_ID).run()
            self.app.button(key='recovery_apply').click().run()
            self.assertFalse(self.app.exception)
            self.assertEqual(self.app.session_state['draft'], work['원고'])
            restored = self.prepared()
            self.assertNotIn(restored and restored[0], (before[0], loaded and loaded[0]))
            self.assert_no_review_notice()
        post.assert_not_called()

    def test_an_offline_run_never_sends_even_when_asked(self):
        with patch.dict('os.environ', {'GEMINI_FREE_ENABLE': '0'}), patch(SEND) as post:
            self.start([self.source])
            self.assertEqual(self.app.selectbox(key='generation_mode').value, 'Mock (기본)')
            self.click('예시 원고 생성')
            self.app.selectbox(key='generation_mode').select(gemini.GENERATION_MODE).run()
            self.sources_box().select(self.source['source_id']).run()
            self.click('AI 원고 생성 요청 준비')
            self.assertTrue(self.button(GENERATE).disabled)
            self.app.session_state['test_generation_replay'] = self.prepared()
            self.app.run()
            self.click('가상 이전 실행 콜백')
            self.assertTrue(any('비활성' in error.value for error in self.app.error))
        post.assert_not_called()

    def test_failure_preserves_editor_history_and_current_approval(self):
        keys = ('draft', 'draft_revision_history', 'approval', 'approved_version', 'checked')
        refused = json.loads(draft_answer(self.answer, self.source['source_id']))
        refused['candidates'][0]['finishReason'] = 'SAFETY'
        failures = (dict(side_effect=TimeoutError(KEY)), dict(side_effect=URLError(KEY)),
                    dict(return_value=json.dumps(refused).encode()), dict(return_value=b'{"candidates":null}'))
        for number, failure in enumerate(failures):
            with self.subTest(number):
                self.start([make_source(f'가상 자료 {number}', '가상 기관', url='https://www.example.org/notice',
                                        text=PUBLIC_TEXT)])
                self.app.checkbox(key='approval').check().run()
                before = self.state(*keys)
                with patch(SEND, **failure) as post:
                    self.click(GENERATE)
                post.assert_called_once()
                self.assertTrue(self.app.error)
                self.assertEqual(self.state(*keys), before)
                self.assertNotIn(KEY, str([error.value for error in self.app.error]))

    def test_success_invalidates_review_and_preserves_history_and_local_save(self):
        self.app.checkbox(key='approval').check().run()
        history = deepcopy(self.app.session_state['draft_revision_history'])
        with patch(SEND, return_value=draft_answer(self.answer, self.source['source_id'])):
            self.click(GENERATE)
        self.assertEqual(self.app.text_area(key='draft').value, self.answer)
        self.assertEqual(self.app.session_state['draft_revision_history'], history)
        self.assertEqual(self.state('approval', 'approved_version', 'checked', 'verification', 'publication_ready'),
                         dict(approval=False, approved_version='', checked=None, verification=[],
                              publication_ready=False))
        autosaved = self.root / 'data' / self.app.session_state['editing_work'][0]
        self.assertIn(self.answer.splitlines()[0], autosaved.read_text(encoding='utf-8'))
        self.assertNotIn(KEY, autosaved.read_text(encoding='utf-8'))
        self.click('새 작업 저장')
        path = self.root / 'data' / self.app.selectbox(key='selected_file').value
        self.assertNotIn(KEY, path.read_text(encoding='utf-8'))
        self.click('불러오기')
        self.assertEqual(self.app.text_area(key='draft').value, self.answer)


if __name__ == '__main__':
    unittest.main()
