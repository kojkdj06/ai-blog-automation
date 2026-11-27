from collections import Counter
from pathlib import Path
import unittest

from evaluation.fact_review import EXPECTED, prepare_case, read_json, score, validate_cases
from semantic_review import parse_response
from test_semantic_review import MODEL, envelope, response_data


DATA = Path(__file__).resolve().parents[1] / 'evaluation'


class FactReviewDatasetTests(unittest.TestCase):
    def setUp(self):
        self.cases = validate_cases(read_json(DATA / 'fact_review_40.json'))
        self.annotations = read_json(DATA / 'fact_review_40_annotations.json')

    def test_balance_sample_compatibility_and_annotation_coverage(self):
        self.assertEqual(Counter(row['gold'] for row in self.cases),
                         dict(supported=10, contradicted=10, insufficient=10, distorted=10))
        self.assertEqual(self.cases[:8], read_json(DATA / 'fact_review_sample.json'))
        self.assertEqual(self.annotations['dataset_version'], 1)
        metadata = self.annotations['cases']
        self.assertEqual(set(metadata), {case['id'] for case in self.cases})
        by_source = {}
        by_group = {}
        for case in self.cases:
            info = metadata[case['id']]
            group = info['source_group_id']
            source = case['source']
            self.assertEqual(by_source.setdefault(source, group), group)
            self.assertEqual(by_group.setdefault(group, source), source)
            self.assertEqual(info['primary_error'] is None, case['gold'] == 'supported')
            self.assertIsInstance(info['secondary_errors'], list)
            expected_status = ('confirmed' if case['id'] in {'synthetic-06', 'synthetic-07', 'synthetic-08'}
                               else 'pending_human_review')
            self.assertEqual(info['review_status'], expected_status)
        self.assertEqual(metadata['synthetic-08']['secondary_errors'], ['explicit_contradiction'])

    def test_review_metadata_never_changes_wire_requests(self):
        for case in self.cases:
            with self.subTest(case=case['id']):
                original = prepare_case(case, MODEL)
                changed = dict(case, gold='different_label', rationale='정답 유출 확인용 표식',
                               evidence=None, **self.annotations['cases'][case['id']])
                self.assertEqual(prepare_case(changed, MODEL), original)
                self.assertEqual(len(original['input']['claims'][0]['candidates']), 1)

    def test_full_fake_run_keeps_distortion_unscored(self):
        results = {}
        for case in self.cases:
            prepared = prepare_case(case, MODEL)
            outcome = EXPECTED.get(case['gold'], 'omits_qualifications')
            results[case['id']] = parse_response(envelope(response_data(prepared, outcome)), prepared)
        report = score(self.cases, results, MODEL)
        self.assertEqual((report['ai_assisted'], report['scorable'], report['correct']), (40, 30, 30))
        self.assertIsNone(report['by_type']['distorted']['accuracy'])
        self.assertTrue(all(row['correct'] is None for row in report['cases'] if row['gold'] == 'distorted'))
