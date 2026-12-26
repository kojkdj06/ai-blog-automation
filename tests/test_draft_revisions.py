import copy
import json
from pathlib import Path
import tempfile
import unittest

from streamlit.testing.v1 import AppTest
from app_test_support import app_source, prepared_app
from evidence_candidates import build_candidates, select_candidate
from draft_revisions import edit_sentence, sentence_review, validate_history
from manual_sources import make_source
from storage import validate_work

DRAFT = '지원 금액은 100만원입니다.\n  이 문장은 그대로 둡니다.\n지원 금액은 100만원입니다.'


class RevisionContractTests(unittest.TestCase):
    def setUp(self):
        self.book = build_candidates(DRAFT, [make_source('지원 안내', '제공 기관', text='지원 금액은 50만원입니다.')])
        self.sentence = self.book['sentences'][0]
        self.context = self.book['context_revision']

    def edit(self, replacement='지원 금액은 추가 확인이 필요합니다.'):
        return edit_sentence(DRAFT, self.sentence, replacement, self.context,
                             self.sentence['candidates'][0]['candidate_id'])

    def test_three_sentence_states_and_selected_candidate(self):
        self.assertEqual(sentence_review(self.sentence)['label'], '수치 불일치 의심')
        self.assertEqual(sentence_review(self.book['sentences'][1])['label'], '근거 후보 없음')
        book = build_candidates('지원 금액은 50만원입니다.', [make_source('자료', '기관', text='지원 금액은 50만원입니다.')])
        row = book['sentences'][0]
        self.assertEqual(sentence_review(row, row['candidates'][0]['candidate_id'])['label'], '추가 확인 필요')

    def test_edit_preserves_rest_and_snapshot(self):
        replacement = ' 사용자 직접 입력 문장\n'
        after, entry = self.edit(replacement)
        self.assertEqual(after, replacement + DRAFT[self.sentence['end']:])
        self.assertEqual(entry['before_draft'], DRAFT)
        self.assertEqual(entry['after_draft'], after)
        self.assertEqual(entry['before_sentence'], self.sentence['text'])
        self.assertEqual(entry['after_sentence'], replacement)
        self.assertEqual(entry['selected_candidate_id'], self.sentence['candidates'][0]['candidate_id'])
        validate_history([entry])

    def test_duplicate_sentence_edits_only_chosen_occurrence(self):
        sentence = self.book['sentences'][2]
        after, entry = edit_sentence(DRAFT, sentence, '마지막 문장 수정.', self.context)
        self.assertTrue(after.startswith('지원 금액은 100만원입니다.'))
        self.assertEqual(after[:sentence['start']], DRAFT[:sentence['start']])
        validate_history([entry])

    def test_empty_unchanged_and_stale_edits_rejected(self):
        for text in ('', ' \n ', self.sentence['text']):
            with self.assertRaises(ValueError):
                self.edit(text)
        with self.assertRaises(ValueError):
            edit_sentence('새 원고', self.sentence, '사용자 수정', self.context)
        bad = copy.deepcopy(self.sentence)
        bad['sentence_id'] = 'stale'
        with self.assertRaises(ValueError):
            edit_sentence(DRAFT, bad, '사용자 수정', self.context)

    def test_history_corruption_is_rejected(self):
        _, entry = self.edit()
        for key, value in [('after_draft', '변조'), ('before_sha256', '0' * 64),
                           ('before_sentence', '변조'), ('start', True), ('end', -1),
                           ('changed_at', '2026-11-08'), ('selected_candidate_id', 'not-related'),
                           ('candidate_refs', None), ('version', True), ('context_revision', '')]:
            bad = copy.deepcopy(entry)
            bad[key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                validate_history([bad])
        with self.assertRaises(ValueError):
            validate_history([entry, entry])

    def test_history_survives_deleted_source_and_unrelated_later_draft(self):
        _, entry = self.edit()
        data = {'블로그 주제': '', '참고자료': '', '저장한 날짜와 시간': 'old', '원고': '다른 원고',
                'v0.2': {'manual_sources': [], 'draft_revision_history': [entry]}}
        validate_work(data)
        self.assertEqual(data['v0.2']['draft_revision_history'][0]['before_draft'], DRAFT)

    def test_legacy_json_and_multiple_independent_edits(self):
        validate_work({'블로그 주제': '', '참고자료': '', '저장한 날짜와 시간': 'old'})
        after, first = self.edit()
        book = build_candidates(after, [])
        _, second = edit_sentence(after, book['sentences'][1], '두 번째 문장 수정.', book['context_revision'])
        validate_history([first, second])
        self.assertEqual(second['before_draft'], first['after_draft'])


class RevisionAppTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.code = app_source(self.root)
        self.app = prepared_app(self.code, manual_new_title='푸른꿈사업', manual_new_publisher='제공 기관', manual_new_text='지원 금액은 50만원입니다.', draft_title='푸른꿈사업', draft=DRAFT)
        self.click('자료 등록')
        self.click('근거 후보 탐색')

    def click(self, label):
        next(b for b in self.app.button if b.label == label).click().run()
        self.assertFalse(self.app.exception)

    def choose_approve(self):
        book = self.app.session_state['evidence_candidates']
        cid = book['sentences'][0]['candidates'][0]['candidate_id']
        next(w for w in self.app.selectbox if w.label == '근거 후보 선택 (사실 검증 아님)').select(cid).run()
        self.click('원고 재검증')
        self.app.checkbox(key='approval').check().run()
        self.assertTrue(self.app.session_state['approval'])
        return cid

    def edit(self, replacement, index=0):
        book = self.app.session_state['evidence_candidates']
        row = book['sentences'][index]
        key = 'sentence_revision_' + self.app.session_state['candidate_widget_epoch'] + '_' + row['sentence_id']
        self.app.text_area(key=key).set_value(replacement)
        self.app.button(key='FormSubmitter:' + key + '_form-문장 수정 반영').click().run()
        self.assertFalse(self.app.exception)

    def history(self):
        return self.app.session_state['draft_revision_history']

    def test_editor_guidance_and_distinct_edit_history_behaviors(self):
        section = next(c for c in self.app.main.children.values()
                       if c.type == 'flex_container' and any(
                           h.value == '3. 원고 만들기' for h in c.get('header')))
        self.assertIn(
            "전체 원고 입력창에서 직접 수정한 내용은 문장 수정 이력에 기록되지 않습니다. 수정 이력을 남기려면 4. 검수·게시용 원고 화면의 문장별 '이 문장 고치기'를 이용하세요.",
            [c.value for c in section.get('caption')])
        self.choose_approve()
        direct_draft = DRAFT.replace('100만원', '90만원')
        self.app.text_area(key='draft').set_value(direct_draft).run()
        self.assertFalse(self.app.exception)
        self.assertEqual(self.app.session_state['draft'], direct_draft)
        self.assertEqual(self.app.session_state.get('draft_revision_history', []), [])
        self.assertFalse(self.app.session_state['approval'])
        self.assertEqual(self.app.session_state['approved_version'], '')
        self.assertIsNone(self.app.session_state['checked'])
        self.assertIsNone(self.app.session_state['evidence_candidates'])
        self.assertFalse(self.app.session_state['publication_ready'])

        self.click('근거 후보 탐색')
        self.edit('지원 금액은 기관에 확인해야 합니다.')
        self.assertEqual(len(self.history()), 1)
        self.assertEqual(self.history()[0]['before_draft'], direct_draft)
        self.assertEqual(self.history()[0]['after_draft'], self.app.session_state['draft'])
        validate_history(self.history())
        self.assertFalse(self.app.session_state['publication_ready'])

    def test_warning_selected_excerpt_and_no_automatic_edit(self):
        self.choose_approve()
        self.assertTrue(any(w.value.startswith('문장 상태: 수치 불일치 의심') for w in self.app.warning))
        self.assertTrue(any('1000000' in w.value and '500000' in w.value for w in self.app.warning))
        self.assertTrue(any(t.value.startswith('선택한 원문 발췌: 지원 금액은 50만원') for t in self.app.text))
        self.assertEqual(self.app.session_state['draft'], DRAFT)
        self.assertFalse(self.app.session_state['publication_ready'])

    def test_direct_edit_invalidates_and_preserves_untouched_sentences(self):
        cid = self.choose_approve()
        self.edit('지원 금액은 기관에 확인해야 합니다.')
        entry = self.history()[0]
        self.assertEqual(entry['selected_candidate_id'], cid)
        self.assertEqual(entry['before_draft'], DRAFT)
        self.assertEqual(self.app.session_state['draft'], entry['after_draft'])
        self.assertTrue(entry['after_draft'].endswith('\n  이 문장은 그대로 둡니다.\n지원 금액은 100만원입니다.'))
        self.assertIsNone(self.app.session_state['evidence_candidates'])
        self.assertFalse(self.app.session_state['approval'])
        self.assertEqual(self.app.session_state['approved_version'], '')
        self.assertIsNone(self.app.session_state['checked'])
        self.assertEqual(self.app.session_state['verification'], [])
        self.assertTrue(any('재탐색' in s.value for s in self.app.success))
        self.assertTrue(any('재검증 필요' in w.value for w in self.app.warning))
        self.assertFalse(self.app.session_state['publication_ready'])

    def test_json_roundtrip_and_previous_draft_visible(self):
        self.choose_approve()
        self.edit('사용자가 판단하여 바꾼 문장입니다.')
        before = copy.deepcopy(self.history())
        self.click('새 작업 저장')
        target = self.root / 'data' / self.app.selectbox(key='selected_file').value
        self.assertEqual(json.loads(target.read_text(encoding='utf-8'))['v0.2']['draft_revision_history'], before)
        self.app = AppTest.from_string(self.code).run()
        self.click('불러오기')
        self.assertEqual(self.history(), before)
        self.assertTrue(any(t.value == DRAFT for t in self.app.text))
        self.assertFalse(self.app.session_state['approval'])
        self.assertFalse(self.app.session_state['publication_ready'])

    def test_no_candidate_sentence_can_be_edited(self):
        self.edit('사용자가 새로 쓴 근거 없는 문장입니다.', 1)
        entry = self.history()[0]
        self.assertEqual(entry['candidate_refs'], [])
        self.assertEqual(entry['selected_candidate_id'], '')
        self.assertTrue(entry['after_draft'].startswith('지원 금액은 100만원입니다.\n  '))

    def test_invalid_or_unchanged_edit_preserves_approval_and_history(self):
        self.choose_approve()
        for replacement in ('', '지원 금액은 100만원입니다.'):
            self.edit(replacement)
            self.assertTrue(self.app.error)
            self.assertEqual(self.app.session_state['draft'], DRAFT)
            self.assertTrue(self.app.session_state['approval'])
            self.assertNotIn('draft_revision_history', self.app.session_state)

    def test_stale_form_cannot_overwrite_new_draft(self):
        self.app.text_area(key='draft').set_value('새로운 전체 원고입니다.')
        self.edit('이전 화면에서 쓴 문장')
        self.assertTrue(self.app.error)
        self.assertEqual(self.app.session_state['draft'], '새로운 전체 원고입니다.')
        self.assertNotIn('draft_revision_history', self.app.session_state)

    def test_multiple_edits_keep_all_snapshots(self):
        self.edit('첫 문장 수정.')
        self.click('근거 후보 탐색')
        self.edit('마지막 문장 수정.', 2)
        self.assertEqual(len(self.history()), 2)
        self.assertEqual(self.history()[1]['before_draft'], self.history()[0]['after_draft'])
        self.assertEqual(self.history()[0]['before_draft'], DRAFT)
        self.assertTrue(self.app.session_state['draft'].startswith('첫 문장 수정.'))

    def test_old_work_load_does_not_leak_revision_history(self):
        self.edit('수정 문장.')
        target = self.root / 'data' / 'legacy.json'
        target.parent.mkdir(exist_ok=True)
        target.write_text(json.dumps({'블로그 주제': 'old', '참고자료': '', '저장한 날짜와 시간': 'old'}), encoding='utf-8')
        original = target.read_bytes()
        self.app.run()
        self.app.selectbox(key='selected_file').select('legacy.json').run()
        self.click('불러오기')
        self.assertEqual(self.history(), [])
        self.assertEqual(target.read_bytes(), original)


if __name__ == '__main__':
    unittest.main()
