import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest
from app_test_support import app_source, choose_mock_search
from manual_sources import make_source, validate_sources, revision
from storage import validate_work


TEXT = '  제공 원문\n<script>alert("x")</script>\n__import__("os").system("invalid")\n'


class ManualContractTests(unittest.TestCase):
    def make(self, **overrides):
        values = dict(title=' 원제목 ', publisher=' 제공 기관 ', text=TEXT,
                      url='https://example.org/source', published_at='2026-11-08')
        values.update(overrides)
        return make_source(**values)

    def test_original_inputs_hash_and_unverified_status(self):
        row = self.make()
        self.assertEqual(row['title'], ' 원제목 ')
        self.assertEqual(row['publisher'], ' 제공 기관 ')
        self.assertEqual(row['text'], TEXT)
        self.assertEqual(row['sha256'], hashlib.sha256(TEXT.encode('utf-8')).hexdigest())
        self.assertEqual(row['provider'], 'user_manual')
        self.assertEqual(row['url_status'], 'unconfirmed')
        self.assertEqual(row['verification_status'], 'unverified')
        self.assertEqual(validate_sources([row]), [row])

    def test_required_fields(self):
        for key in ('title', 'publisher', 'text'):
            for value in ('', ' \n\t', None):
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    self.make(**{key: value})

    def test_optional_fields(self):
        row = self.make(url='', published_at='')
        self.assertEqual(row['url_status'], 'not_provided')
        validate_sources([row])

    def test_invalid_url_and_date_rejected_without_lookup(self):
        with patch('socket.getaddrinfo', side_effect=AssertionError('DNS forbidden')):
            for url in ('javascript:alert(1)', 'file:///C:/secret', 'https://user:secret@example.org',
                        'https://example.org/ bad', 'https://[broken', 'https://example.org:invalid'):
                with self.subTest(url=url), self.assertRaises(ValueError):
                    self.make(url=url)
            for published_at in ('2026-02-30', '20261108', 'yesterday', ' 2026-11-08'):
                with self.subTest(date=published_at), self.assertRaises(ValueError):
                    self.make(published_at=published_at)
            self.make()

    def test_edit_preserves_identity_registration_and_updates_revision(self):
        old = self.make()
        new = self.make(text='수정 원문', previous=old)
        self.assertEqual(old['source_id'], new['source_id'])
        self.assertEqual(old['registered_at'], new['registered_at'])
        self.assertNotEqual(revision([old]), revision([new]))
        self.assertNotEqual(old['sha256'], new['sha256'])

    def test_saved_corruption_and_status_promotion_rejected(self):
        row = self.make()
        for field, value in [('sha256', '0' * 64), ('provider', 'mock'),
                             ('verification_status', 'verified'), ('url_status', 'verified'),
                             ('registered_at', '2026-11-08'), ('updated_at', 'bad'),
                             ('source_id', ''), ('version', True), ('text', '')]:
            bad = copy.deepcopy(row)
            bad[field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                validate_sources([bad])
        for bad in ([row, row], None, [{}], ['bad']):
            with self.assertRaises(ValueError):
                validate_sources(bad)

    def test_legacy_and_additive_storage_contract(self):
        data = {'블로그 주제': 'a', '참고자료': 'b', '저장한 날짜와 시간': 'c'}
        validate_work(data)
        data['v0.2'] = {'manual_sources': [self.make()]}
        validate_work(data)
        data['v0.2']['manual_sources_revision'] = 'wrong'
        with self.assertRaises(ValueError):
            validate_work(data)


class ManualAppTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        source = app_source(self.tmp.name)
        self.app = AppTest.from_string(source).run()
        self.assertFalse(self.app.exception)

    def click(self, label):
        next(b for b in self.app.button if b.label == label).click().run()
        self.assertFalse(self.app.exception)

    def fill(self, prefix='manual_new_', text=TEXT):
        for key, value in [('title', ' 제공 제목 '), ('publisher', ' 제공 출처 '),
                           ('url', 'https://example.org/original'), ('published_at', '2026-11-08')]:
            self.app.text_input(key=prefix + key).set_value(value)
        self.app.text_area(key=prefix + 'text').set_value(text)

    def register(self):
        self.fill()
        self.click('자료 등록')
        self.assertFalse(self.app.error)
        return self.app.session_state['manual_sources'][0]

    def save(self):
        self.click('새 작업 저장')
        return self.root / 'data' / self.app.selectbox(key='selected_file').value

    def approve(self):
        self.click('원고 재검증')
        self.app.checkbox(key='approval').check().run()
        self.assertTrue(self.app.session_state['approval'])

    def assert_invalidated(self):
        self.assertFalse(self.app.session_state['approval'])
        self.assertIsNone(self.app.session_state['checked'])
        self.assertEqual(self.app.session_state['verification'], [])
        self.assertTrue(any('재검증 필요' in w.value for w in self.app.warning))
        self.assertFalse(self.app.session_state['publication_ready'])

    def test_normal_register_display_and_no_execution(self):
        row = self.register()
        self.assertEqual(row['text'], TEXT)
        # Streamlit trims display whitespace; the stored text above remains byte-exact.
        self.assertTrue(any(t.value.strip() == TEXT.strip() for t in self.app.text))
        self.assertTrue(any(i.value == '등록 원문 — 사실 검증 전' for i in self.app.info))
        self.assertTrue(any(t.value.startswith('원문 URL: http') for t in self.app.text))
        self.assertFalse(self.app.session_state['publication_ready'])

    def test_missing_each_required_field_does_not_mutate_state(self):
        self.click('자료 등록')
        self.assertTrue(self.app.error)
        for key in ('title', 'publisher', 'text'):
            self.fill()
            widget = self.app.text_area if key == 'text' else self.app.text_input
            widget(key='manual_new_' + key).set_value(' ')
            self.click('자료 등록')
            self.assertTrue(self.app.error)
            self.assertNotIn('manual_sources', self.app.session_state)

    def test_mock_and_manual_remain_separate_during_search_and_generation(self):
        row = self.register()
        choose_mock_search(self.app)
        self.click('Mock 검색 실행')
        self.click('예시 원고 생성')
        self.assertEqual(self.app.session_state['manual_sources'], [row])
        self.assertTrue(all(s['mock'] for s in self.app.session_state['sources']))
        self.assertNotIn('user_manual', json.dumps(self.app.session_state['sources']))
        self.assertTrue(any('연습용 자료 — 실제 원문 아님' in w.value for w in self.app.warning))

    def test_save_load_exact_data_and_approval_compatibility(self):
        row = self.register()
        self.approve()
        target = self.save()
        stored = json.loads(target.read_text(encoding='utf-8'))
        self.assertEqual(stored['v0.2']['manual_sources'], [row])
        self.assertFalse(stored['v0.2']['publication_ready'])
        self.click('불러오기')
        self.assertEqual(self.app.session_state['manual_sources'], [row])
        self.assertTrue(self.app.session_state['approval'])
        self.assertFalse(self.app.session_state['publication_ready'])

    def test_edit_invalidates_and_survives_save_reload(self):
        old = self.register()
        self.save()
        self.approve()
        prefix = 'manual_edit_' + old['source_id'] + '_' + revision([old]) + '_'
        self.fill(prefix, ' 수정 원문\n')
        self.click('자료 수정 반영')
        self.assert_invalidated()
        edited = self.app.session_state['manual_sources'][0]
        self.assertEqual(edited['source_id'], old['source_id'])
        self.assertEqual(edited['registered_at'], old['registered_at'])
        self.assertEqual(edited['text'], ' 수정 원문\n')
        self.click('기존 작업 변경사항 저장')
        self.assertFalse(self.app.error)
        self.click('불러오기')
        self.assertEqual(self.app.session_state['manual_sources'], [edited])
        self.assert_invalidated()

    def test_delete_invalidates_and_stays_deleted_after_reload(self):
        self.register()
        self.save()
        self.approve()
        self.click('자료 삭제')
        self.assert_invalidated()
        self.assertEqual(self.app.session_state['manual_sources'], [])
        self.click('기존 작업 변경사항 저장')
        self.click('불러오기')
        self.assertEqual(self.app.session_state['manual_sources'], [])
        self.assert_invalidated()

    def test_registration_revokes_existing_approval(self):
        self.approve()
        self.register()
        self.assert_invalidated()

    def test_old_file_load_clears_manual_state_without_writing(self):
        self.register()
        target = self.root / 'data' / 'legacy.json'
        target.parent.mkdir(exist_ok=True)
        target.write_text(json.dumps({'블로그 주제': 'old', '참고자료': 'refs',
                                     '저장한 날짜와 시간': 'old'}), encoding='utf-8')
        before = target.read_bytes()
        self.app.run()
        self.app.selectbox(key='selected_file').select('legacy.json').run()
        self.click('불러오기')
        self.assertEqual(self.app.session_state['manual_sources'], [])
        self.assertEqual(target.read_bytes(), before)

    def test_tampered_text_prevents_load_without_replacing_session(self):
        row = self.register()
        target = self.save()
        data = json.loads(target.read_text(encoding='utf-8'))
        data['v0.2']['manual_sources'][0]['text'] = 'tampered'
        target.write_text(json.dumps(data), encoding='utf-8')
        self.click('불러오기')
        self.assertTrue(self.app.error)
        self.assertEqual(self.app.session_state['manual_sources'], [row])

    def test_recomputed_hash_cannot_reuse_old_approval(self):
        self.register()
        self.approve()
        target = self.save()
        data = json.loads(target.read_text(encoding='utf-8'))
        row = data['v0.2']['manual_sources'][0]
        row['publisher'] = '변경 출처'
        data['v0.2']['manual_sources_revision'] = revision([row])
        target.write_text(json.dumps(data), encoding='utf-8')
        self.click('불러오기')
        self.assertFalse(self.app.error)
        self.assertFalse(self.app.session_state['approval'])
        self.assertTrue(any('재검증 필요' in w.value for w in self.app.warning))
        self.assertFalse(self.app.session_state['publication_ready'])

    def test_invalid_edit_preserves_registered_data_and_approval(self):
        row = self.register()
        self.approve()
        prefix = 'manual_edit_' + row['source_id'] + '_' + revision([row]) + '_'
        self.app.text_input(key=prefix + 'title').set_value('')
        self.click('자료 수정 반영')
        self.assertTrue(self.app.error)
        self.assertEqual(self.app.session_state['manual_sources'], [row])
        self.assertTrue(self.app.session_state['approval'])


if __name__ == '__main__':
    unittest.main()
