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
            GEMINI_FREE_ENABLE='1', GEMINI_API_KEY=KEY,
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
        self.first_round(1, trial.CURRENT)

    def first_round(self, number, method, name=None):
        path = self.root / 'trial_results' / f'{name or self.work.stem}-{number}.json'
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(dict(method=method, draft=f'가상 1차 원고 {number}', measures={}, usage={}),
                                   ensure_ascii=False), encoding='utf-8')
        return path

    def attempts(self):
        with closing(sqlite3.connect(self.ledger)) as db:
            return db.execute('SELECT purpose, status, input, output FROM attempts ORDER BY rowid').fetchall()

    def open(self):
        return AppTest.from_string('import quoted_draft_trial; quoted_draft_trial.main()', default_timeout=30).run()

    def labels(self, app):
        self.assertFalse(app.exception)
        return [button.label for button in app.button]

    def click(self, app):
        app.button[0].click().run()
        self.assertFalse(app.exception)

    def saved(self):
        path = self.root / 'trial_results' / f'{self.work.stem}-3.json'
        return json.loads(path.read_text(encoding='utf-8'))

    def test_the_only_button_sends_one_request_and_the_first_round_stays_beside_it(self):
        ids = [row['source_id'] for row in ROWS]
        value = dict(draft=f'가상 원고 문장입니다 [자료 ID: {ids[0]}].', source_ids=ids[:1])
        first = [self.first_round(1, trial.CURRENT), self.first_round(2, trial.QUOTED)]
        before = [path.read_bytes() for path in first]
        with patch('gemini_operating.post_gemini', return_value=response(value)) as post:
            app = self.open()
            self.assertEqual(self.labels(app), [f'{trial.REVISED}으로 1건 만들기'])
            self.assertIn('가상 1차 원고 2', [text.value for text in app.text])
            self.assertEqual(post.call_count, 0)  # opening the page sends nothing
            self.click(app)
            self.assertEqual(self.labels(self.open()), [])
            self.assertEqual(post.call_count, 1)
        self.assertEqual(json.loads(post.call_args.args[0])['systemInstruction']['parts'][0]['text'].count(
            trial.gemini.GENERATION_GUIDE), 1)  # the app's own request, not a copy of it
        self.assertEqual(self.attempts(), [('generation', 'completed', 80, 100)])
        result = self.saved()
        self.assertEqual((result['method'], result['draft']), (trial.REVISED, value['draft']))
        self.assertEqual(result['usage'], dict(status='completed', input=80, output=100, thoughts=7))
        self.assertNotIn(KEY, json.dumps(result))
        self.assertEqual([path.read_bytes() for path in first], before)
        self.assertEqual(self.work.read_bytes(), self.before)

    def test_a_topic_outside_the_first_round_has_no_button(self):
        (self.root / 'trial_results' / f'{self.work.stem}-1.json').unlink()
        app = self.open()
        self.assertEqual(self.labels(app), [])
        self.assertEqual([row.value for row in app.warning], ['1차 결과가 있는 저장 작업이 없습니다.'])

    def test_a_failed_or_unusable_answer_is_kept_and_never_sent_again(self):
        for reply, raw, status in ((URLError('가상 연결 실패'), '', 'uncertain'),
                                   (response(dict(draft='가상 정리 문장', source_ids=[])), '가상 정리 문장', 'invalid_result')):
            with self.subTest(status), patch('gemini_operating.post_gemini', side_effect=[reply]) as post:
                self.click(self.open())
                self.assertEqual(self.labels(self.open()), [])
                self.assertEqual(post.call_count, 1)
                result = self.saved()
                self.assertTrue(result['error'])
                self.assertIn(raw, result['raw'])  # kept for reading even though it was refused
                self.assertEqual(result['usage']['status'], status)
            (self.root / 'trial_results' / f'{self.work.stem}-3.json').unlink()  # start over for the next case
            self.ledger.unlink()
            usage.initialize(self.ledger)

    def test_a_refusal_before_sending_leaves_the_button(self):
        ids = [row['source_id'] for row in ROWS]
        value = dict(draft=f'가상 원고 문장입니다 [자료 ID: {ids[0]}].', source_ids=ids[:1])
        with patch('gemini_operating.post_gemini', return_value=response(value)) as post:
            with patch.dict(usage.APP_LIMITS, output_tpd=4000), patch.dict(
                    os.environ, GEMINI_FREE_LIMITS=json.dumps(dict(usage.APP_LIMITS, output_tpd=4000))):
                app = self.open()
                self.click(app)
                self.assertEqual((post.call_count, self.attempts(), len(app.error)), (0, [], 1))
                self.assertIn('호출 0건', app.error[0].value)
            self.assertFalse(list((self.root / 'trial_results').glob('*-3.json')))
            self.click(self.open())
            self.assertEqual(post.call_count, 1)
        self.assertEqual(self.saved()['draft'], value['draft'])

    def test_the_quoted_request_names_sources_without_their_ids(self):
        body = json.loads(trial.prepare_quoted('가상 비교 주제', ROWS, root=self.root))
        sent = body['contents'][0]['parts'][0]['text']
        self.assertIn('"S1"', sent)
        self.assertFalse([row['source_id'] for row in ROWS if row['source_id'] in sent])


if __name__ == '__main__':
    unittest.main()
