"""Virtual source sidecars, no network or real user documents."""
from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from html_extraction import EXTRACTION_VERSION, LEGACY_EXTRACTION_VERSION
from manual_sources import make_source, text_hash
from source_provenance import save_provenance, lookup_provenance, ProvenanceError
from web_import import collect_preview, confirmed_source
from test_web_import import FakeFetcher, URL
import test_web_import as web_tests


class ProvenanceTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        with patch('web_import.get_document_fetcher',return_value=FakeFetcher(self.root/'data/private/documents')):
            self.preview=collect_preview(URL,self.root,enabled=True)
        self.row=confirmed_source(self.preview,URL,self.preview.title,'가상 기관',self.preview.text,True)
        self.meta=self.root/'data/private/source_provenance'/(self.row['source_id']+'.json')
    def test_restart_lookup_hashes_and_registration_edit(self):
        save_provenance(self.root,self.preview,self.row)
        # Reconstruct registration JSON and use fresh lookup, no preview object.
        row=json.loads(json.dumps(self.row))
        result=lookup_provenance(Path(str(self.root)),row)
        self.assertEqual(result['status'],'unchanged')
        self.assertEqual(result['metadata']['extraction_version'], EXTRACTION_VERSION)
        self.assertEqual(result['metadata']['raw_sha256'],self.preview.raw_sha256)
        self.assertEqual(result['metadata']['extracted_text_sha256'],self.preview.text_sha256)
        self.assertEqual(result['metadata']['registered_text_sha256'],row['sha256'])
        self.assertFalse(Path(result['metadata']['raw_path']).is_absolute())
        changed=make_source(row['title'],row['publisher'],url=row['url'],text='가상 수정된 자료',previous=row)
        self.assertEqual(lookup_provenance(self.root,changed)['status'],'modified_since_registration')

    def test_legacy_provenance_replays_original_extraction_without_changing_sidecar(self):
        raw = b'<html><body><div>Site information</div><main><p>Dataset details.</p></main></body></html>'
        with patch('web_import.get_document_fetcher',
                   return_value=FakeFetcher(self.root/'data/private/documents', raw)):
            preview = collect_preview(URL, self.root, enabled=True)
        legacy_text = 'Site information\n\nDataset details.'
        self.assertNotEqual(preview.text_sha256, text_hash(legacy_text))
        legacy = replace(preview, text=legacy_text, text_sha256=text_hash(legacy_text),
                         extraction_version=LEGACY_EXTRACTION_VERSION)
        row = confirmed_source(legacy, URL, 'Dataset', 'Test agency', legacy.text, True)
        save_provenance(self.root, legacy, row)
        sidecar = self.meta.with_name(row['source_id'] + '.json')
        before = sidecar.read_bytes()
        result = lookup_provenance(self.root, row)
        self.assertEqual(result['status'], 'unchanged')
        self.assertEqual(result['metadata']['extraction_version'], LEGACY_EXTRACTION_VERSION)
        self.assertEqual(sidecar.read_bytes(), before)
    def test_missing_and_altered_original_are_errors(self):
        save_provenance(self.root,self.preview,self.row)
        path=Path(self.preview.storage_path)
        before=path.read_bytes()
        path.unlink()
        self.assertEqual(lookup_provenance(self.root,self.row)['code'],'missing_file')
        path.write_bytes(before+b'changed')
        self.assertEqual(lookup_provenance(self.root,self.row)['code'],'raw_hash_mismatch')
    def test_traversal_and_outside_paths_rejected(self):
        save_provenance(self.root,self.preview,self.row)
        data=json.loads(self.meta.read_text())
        for value in ('../outside.bin',str(self.root/'outside.bin'),'sub/file.bin'):
            data['raw_path']=value;self.meta.write_text(json.dumps(data))
            self.assertEqual(lookup_provenance(self.root,self.row)['code'],'unsafe_path')
        with self.assertRaises(ProvenanceError):
            save_provenance(self.root,replace(self.preview,storage_path=str(self.root/'outside.bin')),self.row)
    def test_manual_without_metadata_is_normal(self):
        self.assertEqual(lookup_provenance(self.root,self.row),{'status':'not_available'})
        manual=make_source('가상 수동','기관',text='가상 수동 원문')
        self.assertEqual(lookup_provenance(self.root,manual),{'status':'not_available'})
    def test_immutable_retry_and_changed_retry_conflict(self):
        save_provenance(self.root,self.preview,self.row)
        before=self.meta.read_bytes()
        save_provenance(self.root,self.preview,self.row)
        self.assertEqual(self.meta.read_bytes(),before)
        edited=make_source(self.row['title'],self.row['publisher'],url=self.row['url'],text='가상 다른 등록문',previous=self.row)
        with self.assertRaises(ProvenanceError):save_provenance(self.root,self.preview,edited)
        self.assertEqual(self.meta.read_bytes(),before)
    def test_original_symlink_is_not_followed(self):
        save_provenance(self.root,self.preview,self.row)
        path=Path(self.preview.storage_path);other=self.root/'other.bin';other.write_bytes(path.read_bytes());path.unlink()
        try:path.symlink_to(other)
        except (OSError,NotImplementedError):self.skipTest('symlink unavailable')
        self.assertEqual(lookup_provenance(self.root,self.row)['code'],'unsafe_path')


class ProvenanceUITests(unittest.TestCase):
    setUp=web_tests.WebImportUITests.setUp
    click=web_tests.WebImportUITests.click
    collect=web_tests.WebImportUITests.collect
    assert_editor=web_tests.WebImportUITests.assert_editor
    def test_metadata_failure_prevents_registration_and_success_notice(self):
        self.collect()
        self.app.text_input(key='web_publisher').set_value('가상 출처').run()
        self.app.checkbox(key='web_confirm').check().run()
        with patch('source_provenance.os.link',side_effect=OSError('FAKE-PRIVATE')):
            self.click('확인한 웹 본문 등록')
        self.assert_editor()
        self.assertTrue(any('저장 위치와 쓰기 권한' in warning.value for warning in self.app.warning))
        self.assertNotIn('FAKE-PRIVATE', str([warning.value for warning in self.app.warning]))
        self.assertFalse(self.app.session_state['manual_sources'] if 'manual_sources' in self.app.session_state else [])
        self.assertFalse(any('등록했습니다' in m.value for m in self.app.info))
        self.assertFalse(list((self.root/'data/private/source_provenance').glob('*.json')))
    def test_registration_has_persisted_lookup_after_session_discard(self):
        self.collect()
        self.app.text_input(key='web_publisher').set_value('가상 출처').run()
        self.app.checkbox(key='web_confirm').check().run()
        self.click('확인한 웹 본문 등록')
        row=deepcopy(self.app.session_state['manual_sources'][0])
        result=lookup_provenance(self.root,json.loads(json.dumps(row)))
        self.assertEqual(result['status'],'unchanged')
        self.assertEqual(result['metadata']['source_id'],row['source_id'])
    def test_session_failure_keeps_retryable_sidecar_without_registration(self):
        self.collect()
        self.app.text_input(key='web_publisher').set_value('가상 출처').run()
        self.app.checkbox(key='web_confirm').check().run()
        from streamlit.runtime.state.session_state_proxy import SessionStateProxy
        setter=SessionStateProxy.__setitem__
        fired=False
        def fail_once(proxy,key,value):
            nonlocal fired
            if key=='manual_sources' and not fired:
                fired=True
                raise ValueError('synthetic')
            return setter(proxy,key,value)
        with patch.object(SessionStateProxy,'__setitem__',fail_once):
            self.click('확인한 웹 본문 등록')
        self.assertTrue(fired)
        self.assert_editor()
        self.assertFalse(self.app.session_state['manual_sources'] if 'manual_sources' in self.app.session_state else [])
        self.assertEqual(len(list((self.root/'data/private/source_provenance').glob('*.json'))),1)
        self.assertFalse(any('등록했습니다' in m.value for m in self.app.info))
        self.click('확인한 웹 본문 등록')
        self.assertEqual(len(self.app.session_state['manual_sources']),1)
