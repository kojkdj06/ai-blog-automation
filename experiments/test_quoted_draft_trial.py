"""비교 시험 도구의 오프라인 검사. 실제 호출 없음(전송 함수는 가짜).

실행: python experiments/test_quoted_draft_trial.py
"""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import URLError

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE.parent / 'tests'), str(HERE)]

from streamlit.testing.v1 import AppTest

import gemini_usage as usage
from manual_sources import revision
import quoted_draft_trial as trial
from app_test_support import saved_work_fixture
from test_gemini_operating import KEY, response

POST = json.loads((HERE.parent / 'tests' / 'fixtures' / 'repro_case_post.json').read_text(encoding='utf-8'))
ROWS = POST['sources']


def quote(row, length=60):
    """A real sentence part of the source, copied as the model is asked to copy it."""
    line = next(line for line in (row.get('clean_text') or row['text']).splitlines()
                if len(line) > length + 40 and line in row['text'])
    return line[20:20 + length].strip()


def answer(*evidence, text='가상 정리 문장입니다.'):
    return dict(blocks=[dict(heading='## 가상 소제목', sentences=[
        dict(text=text, evidence=[dict(source=s, quote=q) for s, q in evidence]),
        dict(text='이런 흐름은 앞으로도 이어질 수 있습니다.', evidence=[])])])


class ParseTests(unittest.TestCase):
    def test_quotes_become_the_citations_the_app_already_reads(self):
        good = quote(ROWS[0])
        draft, sentences = trial.parse_quoted(json.dumps(answer(('S1', good), ('S2', '자료에 없는 구절입니다'))), ROWS)
        first, second = ROWS[0]['source_id'], ROWS[1]['source_id']
        self.assertEqual(draft, f'## 가상 소제목\n\n가상 정리 문장입니다 [자료 ID: {first}][자료 ID: {second}]. '
                                '이런 흐름은 앞으로도 이어질 수 있습니다.')
        found, missing = sentences[0]['evidence']
        self.assertEqual((found['match'], missing['match'], missing['span']), ('exact', 'missing', None))
        self.assertEqual(ROWS[0]['text'][slice(*found['span'])].split(), good.split())

    def test_two_sentences_in_one_text_both_keep_the_evidence(self):
        part = quote(ROWS[0])
        draft, sentences = trial.parse_quoted(json.dumps(answer(('S1', part), text=f'{part}입니다. {part}라고 합니다.')), ROWS)
        self.assertEqual(draft.count('[자료 ID: ' + ROWS[0]['source_id'] + ']'), 2)
        measured = trial.measure(draft, POST['draft_title'], ROWS, sentences)
        self.assertEqual((measured['구절위치를아는문장'], measured['검수첫화면이그구절과겹침']), (2, 2))

    def test_only_spacing_may_differ_and_changed_marks_are_counted_apart(self):
        row = dict(ROWS[0], text='정부는 “가상 사업”을  시작했다.\n대상은 30명이다.', clean_text='')
        self.assertEqual(trial.locate('사업”을 시작했다. 대상은', row)[1], 'exact')
        self.assertEqual(trial.locate("'가상 사업'을 시작했다", row), (None, 'similar'))
        self.assertEqual(trial.locate('대상은 40명이다', row), (None, 'missing'))
        self.assertEqual(trial.locate(' ', row), (None, 'missing'))

    def test_an_answer_without_any_evidence_is_refused(self):
        with self.assertRaises(ValueError):
            trial.parse_quoted(json.dumps(answer()), ROWS)

    def test_measures_use_the_review_rules_and_flag_invented_numbers(self):
        plain = trial.measure(POST['draft_body'], POST['draft_title'], ROWS)
        self.assertEqual((plain['검수할사실문장'], plain['앱이근거까지고른문장'], plain['인용자료에없는숫자가있는문장']), (10, 10, []))
        self.assertNotIn('댄구절', plain)
        draft, sentences = trial.parse_quoted(json.dumps(answer(
            ('S1', quote(ROWS[0])), text=quote(ROWS[0]) + ' 대상은 98,765명입니다.')), ROWS)
        measured = trial.measure(draft, POST['draft_title'], ROWS, sentences)
        self.assertEqual((measured['댄구절'], measured['원문과글자까지같음'], measured['원문에없음']), (1, 1, 0))
        self.assertEqual(len(measured['인용자료에없는숫자가있는문장']), 1)


class ScreenTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.saved_work = saved_work_fixture()  # a real file of the app, made in its plain offline mode

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ledger = self.root / 'AIBlogAutomation' / 'gemini-free-v1' / 'usage.sqlite3'
        usage.initialize(self.ledger)
        self.enterContext(patch.dict(os.environ, dict(
            AIBLOG_AI_MODE='free', GEMINI_FREE_ENABLE='1', GEMINI_API_KEY=KEY,
            GEMINI_FREE_KEY_SHA256=sha256(KEY.encode()).hexdigest(),
            GEMINI_FREE_CONFIRMED_AT=(datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(),
            GEMINI_FREE_LIMITS=json.dumps(usage.APP_LIMITS))))
        self.enterContext(patch('gemini_operating.ledger_path', return_value=self.ledger))
        self.enterContext(patch('quoted_draft_trial.ledger_path', return_value=self.ledger))
        self.enterContext(patch('gemini_operating.check_web_provenance', return_value={'status': 'unchanged'}))
        self.enterContext(patch('quoted_draft_trial.ROOT', self.root))
        name, raw = self.saved_work
        data = json.loads(raw)
        data['블로그 주제'] = '가상 비교 주제'
        data['v0.2'].update(manual_sources=ROWS, manual_sources_revision=revision(ROWS), evidence_candidates=None)
        (self.root / 'data').mkdir()
        self.work = self.root / 'data' / name
        self.work.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
        self.before = self.work.read_bytes()

    def attempts(self):
        with closing(sqlite3.connect(self.ledger)) as db:
            return db.execute('SELECT purpose, status, input, output FROM attempts ORDER BY rowid').fetchall()

    def open(self):
        return AppTest.from_string('import quoted_draft_trial; quoted_draft_trial.main()', default_timeout=30).run()

    def click(self, app, method):
        next(b for b in app.button if b.label == f'{method}으로 1건 만들기').click().run()
        self.assertFalse(app.exception)

    def saved(self, number):
        path = self.root / 'trial_results' / f'{self.work.stem}-{number}.json'
        return json.loads(path.read_text(encoding='utf-8'))

    def test_each_button_is_one_request_and_results_stay_after_a_restart(self):
        ids = [row['source_id'] for row in ROWS]
        current = dict(draft=f'가상 원고 문장입니다 [자료 ID: {ids[0]}].', source_ids=ids[:1])
        with patch('gemini_operating.post_gemini', side_effect=[response(current),
                                                                response(answer(('S1', quote(ROWS[0]))))]) as post:
            app = self.open()
            self.assertFalse(app.exception)
            self.assertEqual(post.call_count, 0)  # opening the page sends nothing
            self.click(app, trial.CURRENT)
            self.assertEqual(post.call_count, 1)
            self.click(app, trial.QUOTED)
            self.assertEqual(post.call_count, 2)
            sent = [json.loads(call.args[0])['contents'][0]['parts'][0]['text'] for call in post.call_args_list]
            self.assertIn(ids[0], sent[0])
            self.assertNotIn(ids[0], sent[1])  # the new way names sources S1, S2
            again = self.open()
            self.assertFalse([b.label for b in again.button])
            self.assertEqual(post.call_count, 2)
        self.assertEqual(self.attempts(), [('generation', 'completed', 80, 100)] * 2)
        first, second = self.saved(1), self.saved(2)
        self.assertEqual(first['draft'], current['draft'])
        self.assertEqual(second['measures']['원문과글자까지같음'], 1)
        self.assertEqual(second['usage'], dict(status='completed', input=80, output=100, thoughts=7))
        self.assertNotIn(KEY, json.dumps([first, second]))
        self.assertEqual(self.work.read_bytes(), self.before)

    def test_a_failed_or_unusable_answer_is_kept_and_never_sent_again(self):
        with patch('gemini_operating.post_gemini', side_effect=[URLError('가상 연결 실패'), response(answer())]) as post:
            app = self.open()
            self.click(app, trial.CURRENT)
            self.click(app, trial.QUOTED)
            self.open()
            self.assertEqual(post.call_count, 2)
        first, second = self.saved(1), self.saved(2)
        self.assertTrue(first['error'] and second['error'])
        self.assertEqual((first['raw'], first['usage']['status']), ('', 'uncertain'))
        self.assertIn('가상 정리 문장', second['raw'])  # kept for reading even though it was refused
        self.assertEqual(second['usage']['status'], 'invalid_result')


if __name__ == '__main__':
    unittest.main()
