from copy import deepcopy
import csv
from hashlib import sha256
from io import StringIO
import unittest

from evaluation.approve_fact_review import PRE_REVIEW_COLUMNS, verify_approvals
from evaluation.fact_review import prepare_case, read_json
from evaluation.review_worksheets import COLUMNS, DATA, worksheet_rows
from test_semantic_review import MODEL


class FactReviewApprovalTests(unittest.TestCase):
    def setUp(self):
        self.cases = read_json(DATA / 'fact_review_40.json')
        self.annotations = read_json(DATA / 'fact_review_40_annotations.json')
        self.rows = worksheet_rows(self.cases, self.annotations)
        for row in self.rows:
            row['사람의 수정 의견'] = 'YES'
            row.update(dict.fromkeys(PRE_REVIEW_COLUMNS, '적용하지 않는 예비 검토 의견'))

    def encode(self, rows):
        stream = StringIO(newline='')
        writer = csv.DictWriter(stream, fieldnames=COLUMNS + PRE_REVIEW_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
        return stream.getvalue().encode('utf-8-sig')

    def test_approval_records_preserve_labels_dates_and_scoring_scope(self):
        approvals = verify_approvals(self.encode(self.rows), self.cases, self.annotations)
        committed = read_json(DATA / 'fact_review_40_approvals_v1.json')
        self.assertEqual(approvals, committed['cases'])
        self.assertEqual(sum(row['automatic_scoring'] for row in approvals.values()), 30)
        self.assertTrue(all(row['user_approved'] and row['reviewed_on'] is None
                            and row['revision_comment'] == '' for row in approvals.values()))
        self.rows[0]['최종 검토 일자'] = '2026-11-19'
        dated = verify_approvals(self.encode(self.rows), self.cases, self.annotations)
        self.assertEqual(dated[self.rows[0]['사례 ID']]['reviewed_on'], '2026-11-19')

    def test_rejects_content_changes_missing_approval_and_duplicate_ids(self):
        for column, value in (
            ('현재 정답 유형', 'changed'), ('현재 정답 판단 근거', 'changed'),
            ('가상 원문 전체', 'changed'), ('근거 끝(미포함)', '-1'),
            ('원문 그룹 ID', 'changed'), ('사람의 수정 의견', ''),
            ('사람의 최종 판정', 'changed'), ('최종 검토 일자', '2026-02-30'),
            ('사례 ID', self.rows[1]['사례 ID']),
        ):
            with self.subTest(column=column):
                rows = deepcopy(self.rows)
                rows[0][column] = value
                with self.assertRaises(ValueError):
                    verify_approvals(self.encode(rows), self.cases, self.annotations)
        with self.assertRaises(ValueError):
            verify_approvals(self.encode(self.rows[:-1]), self.cases, self.annotations)

    def test_committed_snapshot_and_request_body_match_baseline(self):
        approved = DATA / 'fact_review_40_approved_v1.json'
        self.assertEqual(approved.read_bytes(), (DATA / 'fact_review_40.json').read_bytes())
        metadata = read_json(DATA / 'fact_review_40_approvals_v1.json')
        self.assertEqual(metadata['dataset_sha256'], sha256(approved.read_bytes()).hexdigest())
        self.assertEqual(metadata['annotations_sha256'],
                         sha256((DATA / 'fact_review_40_annotations.json').read_bytes()).hexdigest())
        for original, snapshot in zip(self.cases, read_json(approved), strict=True):
            prepared = prepare_case(snapshot, MODEL)
            self.assertEqual(prepared, prepare_case(original, MODEL))
            altered = dict(snapshot, gold='changed', rationale='승인 검증 표식', evidence=None,
                           approval=metadata['cases'][snapshot['id']])
            self.assertEqual(prepare_case(altered, MODEL), prepared)
