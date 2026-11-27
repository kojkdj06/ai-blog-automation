from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from evaluation.fact_review import main, prepare_case, read_json, score, validate_cases
from semantic_review import SemanticReviewError, parse_response
from test_semantic_review import MODEL, envelope, response_data


SAMPLE = Path(__file__).resolve().parents[1] / 'evaluation/fact_review_sample.json'


class FactReviewEvaluationTests(unittest.TestCase):
    def setUp(self):
        self.cases = read_json(SAMPLE)

    def result(self, case, outcome):
        prepared = prepare_case(case, MODEL)
        return parse_response(envelope(response_data(prepared, outcome)), prepared)

    def test_sample_loads_and_prepares_without_gold(self):
        self.assertEqual(len(validate_cases(self.cases)), 8)
        for case in self.cases:
            prepared = prepare_case(case, MODEL)
            self.assertEqual(len(prepared['input']['claims'][0]['candidates']), 1)
            self.assertNotIn(case['rationale'].encode(), prepared['body'])
            changed = dict(case, gold='distorted', rationale='다른 정답 근거', evidence=None)
            self.assertEqual(prepared, prepare_case(changed, MODEL))

    def test_invalid_shapes_offsets_and_missing_gold(self):
        case = self.cases[0]
        invalid = [{}, [None], [dict(case, gold='')], [dict(case, dataset_version=True)],
                   [dict(case, evidence=dict(case['evidence'], start=True))],
                   [dict(case, evidence=dict(case['evidence'], text='변조'))],
                   [{k: v for k, v in case.items() if k != 'gold'}]]
        for data in invalid:
            with self.subTest(data=data), self.assertRaises(ValueError):
                validate_cases(data)

    def test_duplicate_case_id_and_json_key(self):
        with self.assertRaisesRegex(ValueError, 'Duplicate case ID'):
            validate_cases([self.cases[0], self.cases[0]])
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / 'duplicate.json'
            path.write_text('{"case": {}, "case": {}}', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'Duplicate JSON key'):
                read_json(path)

    def test_per_type_accuracy_and_false_support(self):
        outcomes = ['supports_in_context', 'undetermined', 'contradicts_in_context',
                    'supports_in_context', 'insufficient_evidence', 'insufficient_evidence',
                    'omits_qualifications', 'supports_in_context']
        results = {case['id']: self.result(case, outcome)
                   for case, outcome in zip(self.cases, outcomes, strict=True)}
        before = deepcopy(results)
        report = score(self.cases, results, MODEL)
        self.assertEqual(report['scorable'], 6)
        self.assertEqual(report['accuracy'], 4 / 6)
        self.assertEqual([row['accuracy'] for row in report['by_type'].values()], [.5, .5, 1, None])
        self.assertEqual(report['false_support_ids'], ['synthetic-04', 'synthetic-08'])
        self.assertEqual(report['false_support_count'], 2)
        self.assertIsNone(report['cases'][6]['correct'])
        self.assertEqual(before, results)

    def test_zero_and_all_wrong(self):
        self.assertIsNone(score([], {}, MODEL)['accuracy'])
        results = {case['id']: self.result(case, 'undetermined') for case in self.cases}
        report = score(self.cases, results, MODEL)
        self.assertEqual(report['accuracy'], 0)
        self.assertEqual(report['ai_assisted'], 8)
        self.assertEqual(report['ai_returned_scorable'], 6)
        self.assertEqual(report['ai_returned_accuracy'], 0)
        self.assertEqual(score(self.cases, {}, MODEL)['cases'][0]['execution'], 'missing')

    def test_unrelated_claim_uses_only_local_result(self):
        case = dict(self.cases[0], claim='토성의 고리는 얼음 입자로 이루어져 있습니다.',
                    gold='insufficient')
        prepared = prepare_case(case, MODEL)
        self.assertEqual(prepared['input']['claims'], [])
        report = score([case], {case['id']: self.result(case, 'insufficient_evidence')}, MODEL)
        self.assertEqual(report['cases'][0]['execution'], 'local_only')
        self.assertIsNone(report['cases'][0]['outcome'])
        self.assertEqual(report['ai_assisted'], 0)
        self.assertEqual(report['cases'][0]['retrieval']['candidates'], [])
        self.assertIsNone(report['cases'][0]['retrieval']['selected_context_covers_annotated_span'])
        self.assertEqual(report['cases'][0]['ai_judgment']['status'], 'not_applicable')
        self.assertIsNone(report['ai_returned_accuracy'])
        self.assertEqual(report['cases'][0]['pipeline_outcome'], 'insufficient_evidence')
        self.assertEqual(report['accuracy'], 1)
        self.assertEqual(score([case], {}, MODEL), report)

    def test_span_diagnostics_do_not_change_request_or_attribute_errors(self):
        case = self.cases[0]
        before = prepare_case(case, MODEL)
        result = self.result(case, 'contradicts_in_context')
        row = score([case], {case['id']: result}, MODEL)['cases'][0]
        self.assertTrue(row['retrieval']['selected_context_covers_annotated_span'])
        self.assertFalse(row['ai_judgment']['correct'])
        self.assertFalse(row['correct'])
        prefix = '가나다라마바사아자차카타파하. ' * 30
        long_case = dict(case, source=prefix + case['source'],
                         evidence=dict(start=0, end=5, text=prefix[:5]))
        long_prepared = prepare_case(long_case, MODEL)
        self.assertNotEqual(before['request_revision'], long_prepared['request_revision'])
        self.assertTrue(long_prepared['input']['claims'])
        row = score([long_case], {}, MODEL)['cases'][0]
        self.assertFalse(row['retrieval']['selected_context_covers_annotated_span'])
        self.assertEqual(row['ai_judgment']['status'], 'missing')
        self.assertIsNone(row['pipeline_outcome'])

    def test_stale_or_misbound_native_result_rejected(self):
        result = self.result(self.cases[0], 'supports_in_context')
        with self.assertRaises(SemanticReviewError):
            score(self.cases, {self.cases[1]['id']: result}, MODEL)
        with self.assertRaises(ValueError):
            score(self.cases, {'unknown': result}, MODEL)

    def test_json_report_uses_utf8_and_does_not_overwrite(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            results = root / 'results.json'
            output = root / 'report.json'
            case = self.cases[0]
            results.write_text(json.dumps({case['id']: self.result(case, 'supports_in_context')}),
                               encoding='utf-8')
            args = [str(SAMPLE), '--model', MODEL, '--results', str(results), '--output', str(output)]
            main(args)
            self.assertEqual(read_json(output)['accuracy'], 1 / 6)
            original = output.read_bytes()
            with self.assertRaises(SystemExit):
                main(args)
            self.assertEqual(output.read_bytes(), original)
