"""하루 1편 자동 초안을 앱에서 여는 흐름: 작업 파일, 1단계 '이어서 하기', 주제 목록. 외부 호출은 가상 단계만."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

import auto_daily as ad
from storage import read_work_json
from tests.app_test_support import app_source
from tests.test_auto_daily import Counting, FixtureSteps, NOON

TOPIC = '가상 청년수당 정리'


class AutoDraftInAppTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.store = ad.Store(self.root / 'auto')
        self.store.set_queue([TOPIC, '가상 주거 지원 정리'])

    def run_once(self, steps):
        return ad.run_once(self.store, steps, now=NOON, work_dir=self.root / 'data')

    def open_app(self):
        self.enterContext(patch('auto_daily.default_folder', return_value=self.store.folder))
        app = AppTest.from_string(app_source(self.root, routed=True, advanced=False), default_timeout=30).run()
        self.assertFalse(app.exception)
        return app

    def button(self, app, label):
        return next(b for b in app.button if b.label == label)

    def test_resume_opens_the_draft_with_its_sources_and_no_review(self):
        record = self.run_once(FixtureSteps())
        saved = read_work_json(self.root / 'data' / record['work_file'])
        app = self.open_app()
        self.assertTrue(any('자동 초안 · 아직 검수 전' in text.value and TOPIC in text.value for text in app.text))
        self.button(app, '이어서 하기').click().run()
        self.assertFalse(app.exception)
        self.assertEqual([e.value for e in app.error], [])
        state = app.session_state
        self.assertEqual((state['topic'], state['draft'], state['draft_title']), (TOPIC, saved['원고'], TOPIC))
        self.assertEqual(state['manual_sources'], saved['v0.2']['manual_sources'])
        self.assertEqual(state['evidence_candidates']['selections'],
                         saved['v0.2']['evidence_candidates']['selections'])
        self.assertTrue(state['evidence_candidates']['selections'])
        self.assertFalse(state['approval'])
        self.assertNotIn('final_review_record', saved['v0.2'])

    def test_a_draft_survives_a_later_error_as_a_work_file(self):
        with patch('auto_daily.build_candidates', side_effect=KeyError('x')):
            record = self.run_once(Counting())
        self.assertEqual(record['status'], 'failed')
        saved = read_work_json(self.root / 'data' / record['work_file'])
        self.assertTrue(saved['원고'])
        self.assertEqual(len(saved['v0.2']['manual_sources']), 2)

    def test_no_draft_means_no_work_file_and_a_failed_write_keeps_the_draft(self):
        self.run_once(Counting(fail='generate'))
        self.assertFalse((self.root / 'data').exists())
        self.store.set_history([])
        with patch('auto_daily.atomic_write', side_effect=OSError):
            record = self.run_once(Counting())
        self.assertNotIn('work_file', record)
        self.assertTrue(any('결과 폴더' in reason for reason in record['reasons']))
        self.assertTrue(list((self.store.folder / 'results').glob('*-원고.txt')))

    def test_topics_are_edited_on_screen_but_not_during_a_run(self):
        app = self.open_app()
        area = next(a for a in app.text_area if a.label.startswith('쓸 주제'))
        area.set_value('새 주제 하나\n\n  새 주제   둘 ')
        self.button(app, '주제 목록 저장').click().run()
        self.assertFalse(app.exception)
        self.assertEqual(self.store.queue(), ['새 주제 하나', '새 주제 둘'])
        self.assertTrue(self.store.acquire())
        next(a for a in app.text_area if a.label.startswith('쓸 주제')).set_value('바뀌면 안 됨')
        self.button(app, '주제 목록 저장').click().run()
        self.assertEqual(self.store.queue(), ['새 주제 하나', '새 주제 둘'])
        self.assertTrue(any('실행 중' in info.value for info in app.info))

    def test_nothing_is_shown_before_the_feature_is_used(self):
        self.store = ad.Store(self.root / 'never-used')
        app = self.open_app()
        self.assertFalse(any(b.label == '주제 목록 저장' for b in app.button))


if __name__ == '__main__':
    unittest.main()
