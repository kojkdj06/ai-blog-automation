"""Synthetic generation boundary and UI save/recovery compatibility."""
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from streamlit.testing.v1 import AppTest
from app_test_support import app_source
from manual_sources import make_source
from writer import build_generation_input, generate_draft
from storage import validate_work
import json


class GenerationInputTests(unittest.TestCase):
    def test_input_windows_ids_and_immutability(self):
        source = make_source('가상 자료', '가상 기관', text='앞'*900+'가상 주제'+'뒤'*1600)
        before = deepcopy(source)
        work = build_generation_input('가상 주제', '미확인 참고 메모', [source])
        row = work['evidence_excerpts'][0]
        self.assertEqual(row['source_id'], source['source_id'])
        self.assertEqual(row['source_sha256'], source['sha256'])
        self.assertEqual(row['excerpt'], source['text'][row['start']:row['end']])
        self.assertLessEqual(len(row['excerpt']),600)
        self.assertLessEqual(len(row['context_before']),100)
        self.assertLessEqual(len(row['context_after']),100)
        self.assertNotIn('text',row)
        self.assertNotIn(source['text'],str(work))
        self.assertFalse(work['references_verified'])
        self.assertEqual(source,before)
        self.assertEqual(build_generation_input('가상 주제','미확인 참고 메모',[source]),work)

    def test_a_text_that_fits_is_whole_and_a_late_topic_still_fills_the_window(self):
        text='앞'*500+'가상 주제'+'뒤'*50
        source=make_source('가상 자료','가상 기관',text=text)
        whole=build_generation_input('가상 주제','',[source])['evidence_excerpts'][0]
        self.assertEqual((whole['excerpt'],whole['context_before'],whole['context_after']),(text,'',''))
        part=build_generation_input('가상 주제','',[source],max_chars=200)['evidence_excerpts'][0]
        self.assertEqual(part['excerpt'],text[-200:])

    def test_generator_receives_notes_and_only_projected_source_windows(self):
        source=make_source('가상 제목','가상 기관',text='가상 원문'*500)
        with patch('writer.generate_mock_draft',return_value='가상 생성 원고') as generator:
            result=generate_draft('가상 주제','가상 메모',[],manual_sources=[source])
        self.assertEqual(result,'가상 생성 원고')
        request=generator.call_args.args[0]
        self.assertEqual(request['reference_notes'],'가상 메모')
        self.assertEqual(request['evidence_excerpts'][0]['source_id'],source['source_id'])
        self.assertNotIn(source['text'],str(request))

    def test_missing_invalid_and_too_many_sources_rejected(self):
        source=make_source('가상 제목','가상 기관',text='가상 원문')
        for topic,notes,rows in (('', '',[source]),(None,'',[source]),('주제',None,[source]),
                                 ('주제','URL만 있음',[]),('주제','',None),('주제','',[{}]),
                                 ('주제','',[source,source])):
            with self.assertRaises(ValueError):
                build_generation_input(topic,notes,rows)
        rows=[make_source('가상','기관',text='원문') for _ in range(9)]
        with self.assertRaises(ValueError): build_generation_input('주제','',rows)


class GenerationUITests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.app=AppTest.from_string(app_source(self.root)).run()
    def click(self,label):
        next(b for b in self.app.button if b.label==label).click().run()
        self.assertFalse(self.app.exception)
    def test_registered_source_generation_save_load_and_autosave(self):
        self.app.text_input(key='topic').set_value('가상 생성 주제').run()
        self.app.text_area(key='references').set_value('확인하지 않은 가상 메모').run()
        self.app.text_input(key='manual_new_title').set_value('가상 제공 자료')
        self.app.text_input(key='manual_new_publisher').set_value('가상 기관')
        self.app.text_area(key='manual_new_text').set_value('가상 생성 주제의 검토용 원문입니다.')
        self.click('자료 등록')
        source_id=self.app.session_state['manual_sources'][0]['source_id']
        self.click('예시 원고 생성')
        draft=self.app.text_area(key='draft').value
        self.assertIn('확인하지 않은 가상 메모',draft)
        self.assertIn(source_id,draft)
        self.assertIn('검토용 원문입니다.',draft)
        self.assertFalse(self.app.session_state['approval'])
        self.assertIsNone(self.app.session_state['checked'])
        self.assertEqual(self.app.session_state['verification'],[])
        self.assertFalse(self.app.session_state['publication_ready'])
        autosaved=self.root/'data'/self.app.session_state['editing_work'][0]
        self.assertEqual(json.loads(autosaved.read_text(encoding='utf8'))['원고'],draft)
        self.click('새 작업 저장')
        path=self.root/'data'/self.app.selectbox(key='selected_file').value
        self.assertEqual(path,autosaved)
        saved=validate_work(json.loads(path.read_text(encoding='utf8')))
        self.assertEqual(saved['원고'],draft)
        self.click('불러오기')
        self.assertEqual(self.app.text_area(key='draft').value,draft)
    def test_no_material_fallback_is_explicit_and_invalid_topic_keeps_draft(self):
        self.click('예시 원고 생성')
        self.assertTrue(self.app.error)
        self.assertEqual(self.app.text_area(key='draft').value,'')
        self.app.text_input(key='topic').set_value('가상 주제').run()
        self.click('예시 원고 생성')
        self.assertTrue(any('등록된 사용자 원문이 없어' in i.value for i in self.app.info))
        self.assertIn('Mock',self.app.text_area(key='draft').value)

    def test_text_limits_are_inclusive_for_both_generation_paths(self):
        for registered in (False, True):
            with self.subTest(registered=registered):
                self.app = AppTest.from_string(app_source(self.root)).run()
                self.app.text_input(key='topic').set_value('가'*500).run()
                self.app.session_state['manual_sources'] = ([make_source('가상 자료','가상 기관',text='가상 원문')] if registered else [])
                self.app.text_area(key='references').set_value('나'*10000).run()
                self.click('예시 원고 생성')
                self.assertFalse(self.app.error)
                self.assertIn('가'*500, self.app.text_area(key='draft').value)

    def test_excess_text_preserves_existing_draft_history_and_current_approval(self):
        from evidence_candidates import build_candidates
        from draft_revisions import edit_sentence
        original = '가상 수정 전 문장입니다.'
        book = build_candidates(original, [], method='lexical_v5')
        draft, entry = edit_sentence(original, book['sentences'][0], '가상 수정 후 문장입니다.', book['context_revision'])
        for registered in (False, True):
            for topic, notes in (('가'*501, '메모'), ('주제', '나'*10001)):
                with self.subTest(registered=registered, topic_length=len(topic), notes_length=len(notes)):
                    self.app = AppTest.from_string(app_source(self.root)).run()
                    self.app.text_input(key='topic').set_value(topic).run()
                    self.app.session_state['manual_sources'] = ([make_source('가상 자료','가상 기관',text='가상 원문')] if registered else [])
                    self.app.session_state['draft'] = draft
                    self.app.session_state['draft_revision_history'] = [deepcopy(entry)]
                    self.app.text_area(key='references').set_value(notes).run()
                    # Input edits still invalidate old approval. A failed generate
                    # must not additionally clear a current user approval.
                    self.assertFalse(self.app.session_state['approval'])
                    self.app.checkbox(key='approval').check().run()
                    keys=('draft','draft_revision_history','approval','approved_version','checked','manual_checked_revision')
                    before={k:(k in self.app.session_state, deepcopy(self.app.session_state[k]) if k in self.app.session_state else None) for k in keys}
                    with patch('writer.generate_draft', side_effect=AssertionError('invalid input must never reach generator')):
                        self.click('예시 원고 생성')
                    self.assertTrue(self.app.error)
                    self.assertEqual({k:(k in self.app.session_state, self.app.session_state[k] if k in self.app.session_state else None) for k in keys}, before)
