"""Fake HTML fetcher using real temporary DocumentStore; never external requests."""
import base64
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from streamlit.testing.v1 import AppTest
from app_test_support import app_source, choose_mock_search
from document_fetcher import FetchedDocument
from http_fetcher import DocumentStore
from manual_sources import text_hash
from search_types import SearchResult
from web_import import collect_preview, confirmed_source, WebImportError

URL='https://example.com/article'
RAW='<html><head><title>가상 제목</title></head><body><script>bad()</script><p>가상 원문 본문입니다.</p></body></html>'.encode()


class FakeFetcher:
    def __init__(self, root, raw=RAW):self.store=DocumentStore(root);self.raw=raw
    def fetch(self, source):
        import hashlib
        path=self.store.save(self.raw)
        return FetchedDocument(source_id=source.source_id,original_url=source.url,
            final_url=URL+'/final',http_status=200,content_type='text/html',
            method='real',access_status='fetched',collected_at='2026-11-13T13:00:00+09:00',content_base64=base64.b64encode(self.raw).decode(),
            sha256=hashlib.sha256(self.raw).hexdigest(),storage_path=str(path))


class WebImportTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
    def test_default_disabled_does_not_construct_or_fetch(self):
        with patch('web_import.get_document_fetcher') as factory:
            with self.assertRaises(WebImportError):collect_preview(URL,self.root)
        factory.assert_not_called()
    def test_confirmed_text_has_same_id_and_text_hash_not_raw_hash(self):
        with patch('web_import.get_document_fetcher',return_value=FakeFetcher(self.root/'docs')):
            preview=collect_preview(URL,self.root,enabled=True)
        row=confirmed_source(preview,URL,preview.title,'가상 출처',preview.text,True)
        self.assertEqual(row['source_id'],preview.source_id)
        self.assertEqual(row['sha256'],preview.text_sha256)
        self.assertNotEqual(row['sha256'],preview.raw_sha256)
        self.assertEqual(row['verification_status'],'unverified')
        for url,confirmed in ((URL,False),(URL+'/changed',True)):
            with self.assertRaises(WebImportError):confirmed_source(preview,url,preview.title,'출처',preview.text,confirmed)
    def test_extraction_failure_is_not_preview_or_registration(self):
        with patch('web_import.get_document_fetcher',return_value=FakeFetcher(self.root/'docs',b'<script>only</script>')):
            with self.assertRaises(WebImportError):collect_preview(URL,self.root,enabled=True)

    def test_mismatched_original_url_is_rejected(self):
        from dataclasses import replace
        fake=FakeFetcher(self.root/'docs')
        original=fake.fetch
        def mismatched(source):
            return replace(original(source), original_url=URL+'/different-request')
        fake.fetch=mismatched
        with patch('web_import.get_document_fetcher',return_value=fake):
            with self.assertRaises(WebImportError):collect_preview(URL,self.root,enabled=True)


class WebImportUITests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.app=AppTest.from_string(app_source(self.root)).run()
        self.app.text_input(key='topic').set_value('가상 주제').run()
        from evidence_candidates import build_candidates
        from draft_revisions import edit_sentence
        original='기존 가상 원고입니다.'
        book=build_candidates(original,[],method='lexical_v5')
        changed,entry=edit_sentence(original,book['sentences'][0],'수정 이력이 있는 가상 원고입니다.',book['context_revision'])
        self.app.session_state['draft_revision_history']=[entry]
        self.app.text_area(key='draft').set_value(changed).run()
        self.app.checkbox(key='approval').check().run()
        self.before={k:deepcopy(self.app.session_state[k]) for k in ('draft','draft_revision_history','approval','approved_version','checked')}
    def click(self,label):
        next(b for b in self.app.button if b.label==label).click().run()
        self.assertFalse(self.app.exception)
    def collect(self):
        self.app.checkbox(key='web_enabled').check().run()
        self.app.text_input(key='web_url').set_value(URL).run()
        with patch('web_import.get_document_fetcher',return_value=FakeFetcher(self.root/'data/private/documents')) as factory:
            self.click('HTML 원문 수집')
        self.assertEqual(factory.call_count,1)
    def assert_editor(self):
        self.assertEqual({k:self.app.session_state[k] for k in self.before},self.before)
    def test_normal_preview_confirm_register_then_generation_input(self):
        self.collect();self.assert_editor()
        preview=self.app.session_state['web_preview']
        self.assertEqual(self.app.text_area(key='web_text').value,preview.text)
        self.assertFalse(self.app.session_state['manual_sources'] if 'manual_sources' in self.app.session_state else [])
        self.app.text_input(key='web_publisher').set_value('확인한 가상 출처').run()
        self.app.checkbox(key='web_confirm').check().run()
        self.click('확인한 웹 본문 등록')
        row=self.app.session_state['manual_sources'][0]
        self.assertEqual(row['source_id'],preview.source_id)
        self.assertEqual(row['sha256'],preview.text_sha256)
        self.assertFalse(self.app.session_state['approval'])
        self.assertIsNone(self.app.session_state['checked'])
        self.assertFalse(self.app.session_state['publication_ready'])
        self.assertEqual(self.app.text_area(key='draft').value,self.before['draft'])
        self.click('확인한 웹 본문 등록')
        self.assertEqual(len(self.app.session_state['manual_sources']),1)
        self.assertTrue(any('이미 등록한 수집 결과' in warning.value for warning in self.app.warning))
        self.assertFalse(any('확인한 본문을 미검증' in message.value for message in self.app.info))
        self.click('예시 원고 생성')
        self.assertIn(preview.source_id,self.app.text_area(key='draft').value)
    def test_no_fetch_on_rerun_input_or_disabled_button(self):
        with patch('web_import.get_document_fetcher') as factory:
            self.app.text_input(key='web_url').set_value(URL).run();self.app.run()
            self.click('HTML 원문 수집')
        factory.assert_not_called();self.assert_editor()
    def test_unconfirmed_and_missing_publisher_do_not_register(self):
        self.collect()
        self.click('확인한 웹 본문 등록');self.assert_editor()
        self.assertTrue(any('현재 내용을 다시 확인' in warning.value for warning in self.app.warning))
        self.app.checkbox(key='web_confirm').check().run()
        self.click('확인한 웹 본문 등록');self.assert_editor()
        self.assertTrue(any('입력 형식과 길이' in warning.value for warning in self.app.warning))
        self.assertFalse(self.app.session_state['manual_sources'] if 'manual_sources' in self.app.session_state else [])
    def test_url_and_text_edits_require_new_confirmation(self):
        self.collect()
        self.assertTrue(any('본문 영역을 특정하지 못했습니다' in warning.value for warning in self.app.warning))
        self.assertFalse(self.app.session_state.get('manual_sources', []))
        self.app.text_input(key='web_publisher').set_value('출처').run()
        self.app.checkbox(key='web_confirm').check().run()
        self.app.text_area(key='web_text').set_value('사용자가 수정한 가상 본문').run()
        self.assertFalse(self.app.checkbox(key='web_confirm').value)
        self.click('확인한 웹 본문 등록');self.assert_editor()
        self.app.checkbox(key='web_confirm').check().run()
        self.click('확인한 웹 본문 등록')
        row = self.app.session_state['manual_sources'][0]
        self.assertEqual(row['sha256'],text_hash('사용자가 수정한 가상 본문'))
        self.assertEqual(row['verification_status'], 'unverified')
        self.app.text_input(key='web_url').set_value(URL+'/other').run()
        self.assertFalse(self.app.session_state['web_confirm'])
        self.assertFalse(any(b.label=='확인한 웹 본문 등록' for b in self.app.button))
    def test_fetch_extract_and_storage_failures_preserve_editor(self):
        self.collect()
        self.app.checkbox(key='web_confirm').check().run()
        shell = b'<html><body><div>Site information</div><main></main><script src="/app.js"></script></body></html>'
        fetcher = FakeFetcher(self.root/'data/private/documents', shell)
        with patch('web_import.get_document_fetcher',return_value=fetcher):
            self.click('HTML 원문 수집')
        self.assertIsNone(self.app.session_state['web_preview']);self.assert_editor()
        self.assertFalse(self.app.session_state['web_confirm'])
        self.assertFalse(any(button.key == 'web_register' for button in self.app.button))
        self.assertFalse(self.app.session_state.get('manual_sources', []))
        self.assertTrue(any(warning.value.startswith('수집 실패 — 이번에 등록할 본문이 없습니다.')
                            and '초기 HTML에서 본문을 확보하지 못했습니다' in warning.value
                            for warning in self.app.warning))
        self.assertIn(shell, [file.read_bytes() for file in (self.root/'data/private/documents').glob('*.bin')])
        with patch('web_import.get_document_fetcher',side_effect=OSError('FAKE-PRIVATE')):
            self.click('HTML 원문 수집')
        self.assertIsNone(self.app.session_state['web_preview']);self.assert_editor()
        self.assertNotIn('FAKE-PRIVATE',str([w.value for w in self.app.warning]))

    def test_document_store_failure_leaves_no_partial_registration(self):
        self.app.checkbox(key='web_enabled').check().run()
        self.app.text_input(key='web_url').set_value(URL).run()
        with patch('web_import.get_document_fetcher',return_value=FakeFetcher(self.root/'data/private/documents')), \
                patch('http_fetcher.os.link',side_effect=OSError('FAKE-STORAGE-ERROR')):
            self.click('HTML 원문 수집')
        self.assert_editor()
        self.assertIsNone(self.app.session_state['web_preview'])
        self.assertFalse(list((self.root/'data/private/documents').glob('*.bin')))
        self.assertFalse(list((self.root/'data/private/documents').glob('*.tmp')))

    def test_changed_original_is_reported_without_registering(self):
        self.collect()
        self.app.text_input(key='web_publisher').set_value('가상 출처').run()
        self.app.checkbox(key='web_confirm').check().run()
        original = Path(self.app.session_state['web_preview'].storage_path)
        original.write_bytes(original.read_bytes() + b'fake modification')
        self.click('확인한 웹 본문 등록')
        self.assertTrue(any('미리보기와 대조하지 못했습니다' in warning.value for warning in self.app.warning))
        self.assertFalse(self.app.session_state.get('manual_sources', []))
        self.assert_editor()


class TavilyWebImportUITests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.app = AppTest.from_string(app_source(self.root)).run()

    def click(self, label):
        next(button for button in self.app.button if button.label == label).click().run()
        self.assertFalse(self.app.exception)

    def search(self):
        rows = [
            SearchResult('web', '검색 제목', 'tavily', url=URL, metadata={'summary': '검색 요약만'}),
            SearchResult('missing', 'URL 없음', 'tavily'),
            SearchResult('blocked', '허용되지 않는 URL', 'tavily', url='http://127.0.0.1/'),
        ]
        with patch('research.get_search_provider', return_value=Mock(search=Mock(return_value=rows))):
            self.click('Tavily 검색 1회 승인')
            self.click('Tavily 검색 실행')

    def test_tavily_selection_fetch_and_confirm_are_separate(self):
        choose_mock_search(self.app)
        self.click('Mock 검색 실행')
        self.assertFalse(any(b.label == '원문 수집 URL로 선택' for b in self.app.button))
        next(w for w in self.app.selectbox if w.label == '검색 공급자').select('tavily').run()
        with patch('web_import.get_document_fetcher',
                   return_value=FakeFetcher(self.root / 'data/private/documents')) as factory:
            self.search()
            self.assertEqual(sum(b.label == '원문 수집 URL로 선택' for b in self.app.button), 1)
            self.app.checkbox(key='web_enabled').check().run()
            self.click('원문 수집 URL로 선택')
            self.assertEqual(self.app.text_input(key='web_url').value, URL)
            self.assertIsNone(self.app.session_state['web_preview'])
            factory.assert_not_called()
            self.click('HTML 원문 수집')
            factory.assert_called_once()
        self.assertEqual(self.app.text_input(key='web_title').value, '가상 제목')
        self.assertNotIn('검색 요약만', self.app.text_area(key='web_text').value)
        self.assertFalse(self.app.session_state.get('manual_sources', []))
        self.app.text_input(key='web_publisher').set_value('가상 출처').run()
        self.app.checkbox(key='web_confirm').check().run()
        self.click('확인한 웹 본문 등록')
        row, = self.app.session_state['manual_sources']
        self.assertEqual(row['url'], URL + '/final')
        self.assertEqual(row['title'], '가상 제목')

    def test_new_search_and_url_edits_discard_preview_and_failed_fetch_registers_nothing(self):
        next(w for w in self.app.selectbox if w.label == '검색 공급자').select('tavily').run()
        self.search()
        self.click('원문 수집 URL로 선택')
        self.app.checkbox(key='web_enabled').check().run()
        with patch('web_import.get_document_fetcher',
                   return_value=FakeFetcher(self.root / 'data/private/documents')) as factory:
            self.click('HTML 원문 수집')
            self.app.checkbox(key='web_confirm').check().run()
            self.search()
            self.assertIsNone(self.app.session_state['web_preview'])
            self.assertFalse(self.app.session_state.get('web_confirm', False))
            self.assertEqual(factory.call_count, 1)
            self.click('HTML 원문 수집')
            for url in (URL + '/other', URL):
                self.app.text_input(key='web_url').set_value(url).run()
                self.assertIsNone(self.app.session_state['web_preview'])
                self.assertFalse(any(b.key == 'web_register' for b in self.app.button))
        with patch('web_import.get_document_fetcher', side_effect=OSError('fixture failure')):
            self.click('HTML 원문 수집')
        self.assertIsNone(self.app.session_state['web_preview'])
        self.assertFalse(any(b.key == 'web_register' for b in self.app.button))
        self.assertFalse(self.app.session_state.get('manual_sources', []))
