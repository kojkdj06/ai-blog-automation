"""Record the explicit YES approvals for the unchanged synthetic 40-case dataset."""
import argparse
from collections import Counter
import csv
from datetime import date
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path

from evaluation.fact_review import EXPECTED, LABELS, read_json
from evaluation.review_worksheets import COLUMNS, DATA, worksheet_rows


PRE_REVIEW_COLUMNS = ('AI 예비 검토 분류', 'AI 원문 대조 메모', '권장 후속 조치')
HUMAN_COLUMNS = ('사람의 최종 판정', '사람의 수정 의견', '최종 검토 일자')


def verify_approvals(csv_bytes, cases, annotations):
    expected = {row['사례 ID']: row for row in worksheet_rows(cases, annotations)}
    if (Counter(case['gold'] for case in cases) != dict.fromkeys(LABELS, 10)
            or len({row['원문 그룹 ID'] for row in expected.values()}) != 36):
        raise ValueError('Expected 10 cases per type and 36 source groups.')
    reader = csv.DictReader(StringIO(csv_bytes.decode('utf-8-sig'), newline=''), strict=True)
    columns = reader.fieldnames or []
    if len(columns) != len(set(columns)) or set(columns) not in (
            set(COLUMNS), set(COLUMNS + PRE_REVIEW_COLUMNS)):
        raise ValueError('Unexpected review CSV columns.')
    approvals = {}
    for row in reader:
        case_id = row['사례 ID']
        if None in row or any(value is None for value in row.values()):
            raise ValueError('Malformed review CSV row.')
        if case_id not in expected or case_id in approvals:
            raise ValueError('Unknown or duplicate review case ID.')
        baseline = expected[case_id]
        if any(row[column] != baseline[column] for column in COLUMNS if column not in HUMAN_COLUMNS):
            raise ValueError(f'{case_id}: reviewed content differs from the baseline.')
        label = baseline['현재 정답 유형']
        if row['사람의 수정 의견'] != 'YES' or row['사람의 최종 판정'] not in ('', label):
            raise ValueError(f'{case_id}: missing approval or incompatible final label.')
        reviewed_on = row['최종 검토 일자']
        if reviewed_on and date.fromisoformat(reviewed_on).isoformat() != reviewed_on:
            raise ValueError(f'{case_id}: review date must use YYYY-MM-DD.')
        approvals[case_id] = dict(
            source_group_id=baseline['원문 그룹 ID'], user_approved=True,
            final_label=label, revision_comment='', reviewed_on=reviewed_on or None,
            automatic_scoring=label in EXPECTED,
        )
    if approvals.keys() != expected.keys():
        raise ValueError('The review CSV must approve all 40 cases.')
    return dict(sorted(approvals.items()))


def export(csv_path, output_dir):
    dataset = DATA / 'fact_review_40.json'
    annotations = DATA / 'fact_review_40_annotations.json'
    source_bytes = csv_path.read_bytes()
    dataset_bytes = dataset.read_bytes()
    approvals = verify_approvals(source_bytes, read_json(dataset), read_json(annotations))
    approved_path = output_dir / 'fact_review_40_approved_v1.json'
    record_path = output_dir / 'fact_review_40_approvals_v1.json'
    if approved_path.exists() or record_path.exists():
        raise FileExistsError('Approval output already exists.')
    record = dict(
        approval_version=1, dataset_version=1,
        reviewed_csv_sha256=sha256(source_bytes).hexdigest(),
        dataset_sha256=sha256(dataset_bytes).hexdigest(),
        annotations_sha256=sha256(annotations.read_bytes()).hexdigest(),
        cases=approvals,
    )
    with approved_path.open('xb') as stream:
        stream.write(dataset_bytes)
    with record_path.open('x', encoding='utf-8', newline='\n') as stream:
        stream.write(json.dumps(record, ensure_ascii=False, indent=2) + '\n')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('review_csv', type=Path)
    parser.add_argument('output_dir', type=Path)
    args = parser.parse_args()
    try:
        export(args.review_csv, args.output_dir)
    except (OSError, ValueError, csv.Error) as error:
        parser.exit(2, f'{error}\n')


if __name__ == '__main__':
    main()
