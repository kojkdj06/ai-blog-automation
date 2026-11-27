import copy
import json
from pathlib import Path
import tempfile
import unittest

from dataset_test_support import SYNTHETIC_POLICY_LF_SHA256, normalized_dataset_sha256
from unittest.mock import patch

from evaluate_offline import (DATASET, DEFINITIONS, evaluate_dataset, main, markdown,
                              metrics, offline, ratio, validate_dataset)


def row(gold, returned, pairs=()):
    return dict(gold_candidate_ids=gold, retrieved=[{'annotation_id': r} for r in returned],
                numeric_pairs=[dict(expected=a, predicted=b) for a, b in pairs])


class MetricTests(unittest.TestCase):
    def test_hand_calculated_multi_gold_missing_prediction_and_negative_queries(self):
        positive, negative = 'suspected_mismatch', 'needs_review'
        rows = [row(['a', 'b'], ['a'], [(positive, positive), (negative, positive)]),
                row(['c'], [], [(positive, negative), (negative, negative)]),
                row([], ['wrong']), row([], [])]
        result = metrics(rows)
        self.assertEqual(result['precision_at_1'], ratio(1, 2))
        self.assertEqual(result['recall_at_5'], ratio(.5, 2))
        self.assertEqual(result['no_evidence_false_positive_rate'], ratio(1, 2))
        self.assertEqual(result['numeric_precision'], ratio(1, 2))
        self.assertEqual(result['numeric_recall'], ratio(1, 2))
        self.assertEqual(result['numeric_confusion'], dict(tp=1, fp=1, fn=1, tn=1))

    def test_top1_wrong_but_recall_complete_and_duplicate_not_double_counted(self):
        result = metrics([row(['a', 'b'], ['wrong', 'a', 'b', 'a'])])
        self.assertEqual(result['precision_at_1']['value'], 0)
        self.assertEqual(result['recall_at_5']['value'], 1)

    def test_rank_six_does_not_count(self):
        result = metrics([row(['gold'], ['a', 'b', 'c', 'd', 'e', 'gold'])])
        self.assertEqual(result['recall_at_5']['value'], 0)

    def test_zero_denominators_are_none_not_perfect(self):
        result = metrics([])
        for key in ('precision_at_1', 'recall_at_5', 'no_evidence_false_positive_rate',
                    'numeric_precision', 'numeric_recall'):
            self.assertIsNone(result[key]['value'])
            self.assertEqual(result[key]['denominator'], 0)

    def test_no_numeric_predictions_with_gold_positive_has_undefined_precision_zero_recall(self):
        result = metrics([row(['a'], [], [('suspected_mismatch', 'needs_review')])])
        self.assertIsNone(result['numeric_precision']['value'])
        self.assertEqual(result['numeric_recall']['value'], 0)

    def test_no_gold_numeric_positives_with_predictions_has_zero_precision_undefined_recall(self):
        result = metrics([row([], ['a'], [('needs_review', 'suspected_mismatch')])])
        self.assertEqual(result['numeric_precision']['value'], 0)
        self.assertIsNone(result['numeric_recall']['value'])


class EvaluationTests(unittest.TestCase):
    def setUp(self):
        self.raw = DATASET.read_bytes()
        self.dataset = json.loads(self.raw)

    def test_frozen_dataset_count_distribution_and_checksum(self):
        from collections import Counter
        validate_dataset(self.dataset, min_cases=50)
        counts = Counter(c['type'] for c in self.dataset['cases'])
        self.assertEqual(len(counts), 10)
        self.assertTrue(all(v == 6 for v in counts.values()))
        self.assertEqual(normalized_dataset_sha256(self.raw),
                         SYNTHETIC_POLICY_LF_SHA256)

    def test_bad_gold_and_incomplete_numeric_annotation_fail(self):
        for key, value in [('gold_candidate_ids', ['unknown']), ('numeric_expectations', []), ('claim', '')]:
            bad = copy.deepcopy(self.dataset)
            bad['cases'][0][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                validate_dataset(bad)
        bad = copy.deepcopy(self.dataset)
        bad['cases'].append(bad['cases'][0])
        with self.assertRaises(ValueError):
            validate_dataset(bad)

    def test_real_algorithms_called_and_annotations_not_mutated(self):
        import evaluate_offline as evaluator
        small = copy.deepcopy(self.dataset)
        small['cases'] = [small['cases'][0]]
        before = copy.deepcopy(small)
        with patch.object(evaluator, 'build_candidates', wraps=evaluator.build_candidates) as search, \
                patch.object(evaluator, 'assess_numbers', wraps=evaluator.assess_numbers) as compare, offline():
            result = evaluate_dataset(small)
        self.assertEqual(search.call_count, 1)
        self.assertEqual(compare.call_count, len(small['cases'][0]['sources']))
        self.assertEqual(small, before)
        self.assertEqual(result['by_type'][small['cases'][0]['type']], result['overall'])

    def test_repeated_evaluation_is_deterministic(self):
        small = copy.deepcopy(self.dataset)
        small['cases'] = small['cases'][:2]
        with offline():
            self.assertEqual(evaluate_dataset(small), evaluate_dataset(small))

    def test_network_fence(self):
        import socket
        with offline():
            with self.assertRaises(RuntimeError):
                socket.getaddrinfo('example.org', 443)
            with socket.socket() as sock, self.assertRaises(RuntimeError):
                sock.connect(('8.8.8.8', 443))

    def test_cli_outputs_json_markdown_provenance_and_keeps_dataset(self):
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(main(['--output-dir', folder]), 0)
            report = json.loads((Path(folder) / 'report.json').read_text(encoding='utf-8'))
            text = (Path(folder) / 'report.md').read_text(encoding='utf-8')
        self.assertEqual(report['overall']['case_count'], 60)
        self.assertEqual(len(report['cases']), 60)
        self.assertEqual(report['dataset_version'], 'synthetic-policy-v1.0.0')
        self.assertEqual(report['definitions'], DEFINITIONS)
        self.assertIn('evidence_candidates.py', report['provenance']['code_sha256'])
        self.assertIn('candidate_analysis.py', report['provenance']['code_sha256'])
        self.assertTrue(report['executed_at'].endswith('+09:00'))
        self.assertIn('N/A', text)
        self.assertIn('테스트 통과율이 아닙니다', text)
        self.assertIn('## 실패 사례', text)
        self.assertEqual(DATASET.read_bytes(), self.raw)

    def test_unknown_excerpt_does_not_get_credit_by_matching_source_only(self):
        small = copy.deepcopy(self.dataset)
        small['cases'] = [small['cases'][0]]
        source = small['cases'][0]['sources'][1]
        fake = dict(sentences=[dict(candidates=[dict(source_id=source['source_id'],
                                                   candidate_id='fake', excerpt='가짜 발췌')])])
        with patch('evaluate_offline.build_candidates', return_value=fake):
            result = evaluate_dataset(small)
        self.assertEqual(result['overall']['precision_at_1']['value'], 0)
        self.assertEqual(result['overall']['recall_at_5']['value'], 0)

    def test_output_cannot_write_user_data(self):
        with self.assertRaises(SystemExit):
            main(['--output-dir', str(Path('data').resolve())])


if __name__ == '__main__':
    unittest.main()
