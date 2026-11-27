from copy import deepcopy
import codecs
import csv
from tempfile import TemporaryDirectory
from pathlib import Path
import unittest

from evaluation.fact_review import read_json
from evaluation.review_worksheets import DATA, export_worksheets, markdown, worksheet_rows


class ReviewWorksheetTests(unittest.TestCase):
    def setUp(self):
        self.cases = read_json(DATA / 'fact_review_40.json')
        self.annotations = read_json(DATA / 'fact_review_40_annotations.json')

    def test_exports_round_trip_without_changing_review_content(self):
        before = deepcopy((self.cases, self.annotations))
        expected = worksheet_rows(self.cases, self.annotations)
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            export_worksheets(root)
            csv_file = root / 'fact_review_40_worksheet.csv'
            md_file = root / 'fact_review_40_worksheet.md'
            self.assertTrue(csv_file.read_bytes().startswith(codecs.BOM_UTF8))
            with csv_file.open(encoding='utf-8-sig', newline='') as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual(rows, expected)
            self.assertEqual(len(rows), 40)
            self.assertEqual(md_file.read_text(encoding='utf-8'), markdown(expected))
            self.assertEqual(md_file.read_text(encoding='utf-8').count('\n## synthetic-'), 40)
            for generated in (csv_file, md_file):
                self.assertEqual(generated.read_bytes(), (DATA / generated.name).read_bytes())
            with self.assertRaises(FileExistsError):
                export_worksheets(root)
        self.assertEqual([row['사례 ID'] for row in rows[:4]],
                         ['synthetic-15', 'synthetic-20', 'synthetic-23', 'synthetic-37'])
        self.assertEqual(sum(row['검토 상태'] == 'pending_human_review' for row in rows), 37)
        by_id = {case['id']: case for case in self.cases}
        for row in rows:
            case = by_id[row['사례 ID']]
            info = self.annotations['cases'][case['id']]
            self.assertEqual(
                [row[key] for key in ('가상 원문 전체', '검토 대상 주장', '현재 정답 유형',
                                      '현재 정답 판단 근거', '원문 근거 구절', '검토 상태',
                                      '원문 그룹 ID', '주된 오류', '보조 오류', '근거 시작',
                                      '근거 끝(미포함)')],
                [case['source'], case['claim'], case['gold'], case['rationale'],
                 case['evidence']['text'], info['review_status'], info['source_group_id'],
                 info['primary_error'] or '', ', '.join(info['secondary_errors']),
                 str(case['evidence']['start']), str(case['evidence']['end'])],
            )
            self.assertEqual([row[key] for key in ('사람의 최종 판정', '사람의 수정 의견', '최종 검토 일자')],
                             ['', '', ''])
        self.assertEqual((self.cases, self.annotations), before)

    def test_rejects_duplicate_missing_invalid_evidence_and_grouping(self):
        for problem in ('duplicate', 'missing', 'offset', 'quote', 'count', 'group', 'missing_field'):
            with self.subTest(problem=problem):
                cases, annotations = deepcopy((self.cases, self.annotations))
                if problem == 'duplicate':
                    cases[1]['id'] = cases[0]['id']
                elif problem == 'missing':
                    del cases[0]['rationale']
                elif problem == 'offset':
                    cases[0]['evidence']['end'] -= 1
                elif problem == 'quote':
                    cases[0]['evidence']['text'] = '다른 인용'
                elif problem == 'count':
                    cases.pop()
                elif problem == 'group':
                    annotations['cases']['synthetic-03']['source_group_id'] = 'wrong'
                else:
                    del annotations['cases']['synthetic-01']['review_status']
                with self.assertRaises(ValueError):
                    worksheet_rows(cases, annotations)
