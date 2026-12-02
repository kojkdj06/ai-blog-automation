"""Generate blank human-review worksheets from the pinned synthetic dataset."""
import argparse
import csv
from html import escape
from pathlib import Path

from evaluation.fact_review import read_json, validate_cases


DATA = Path(__file__).resolve().parent
PRIORITY = {
    'synthetic-15': '복합 주장',
    'synthetic-20': '인과 과장과 근거 부족의 경계',
    'synthetic-23': '범위 확대',
    'synthetic-37': '범위 확대',
}
POLICY = {'synthetic-06', 'synthetic-07', 'synthetic-08'}
COLUMNS = (
    '사례 ID', '원문 그룹 ID', '검토 우선순위', '가상 원문 전체', '검토 대상 주장',
    '현재 정답 유형', '현재 정답 판단 근거', '주된 오류', '보조 오류', '원문 근거 구절',
    '근거 시작', '근거 끝(미포함)', '검토 상태', '사람의 최종 판정', '사람의 수정 의견',
    '최종 검토 일자',
)
ANNOTATION_FIELDS = {'source_group_id', 'primary_error', 'secondary_errors', 'review_status'}


def worksheet_rows(cases, annotations):
    validate_cases(cases)
    if len(cases) != 40:
        raise ValueError('검토표 입력은 40건이어야 합니다.')
    if (type(annotations) is not dict or set(annotations) != {'dataset_version', 'cases'}
            or type(annotations['dataset_version']) is not int or annotations['dataset_version'] != 1
            or type(annotations['cases']) is not dict):
        raise ValueError('검토 메타데이터 형식 또는 버전이 올바르지 않습니다.')
    metadata = annotations['cases']
    if metadata.keys() != {case['id'] for case in cases}:
        raise ValueError('데이터와 검토 메타데이터의 사례 ID가 일치하지 않습니다.')

    by_source = {}
    by_group = {}
    rows = []
    for case in cases:
        case_id = case['id']
        info = metadata[case_id]
        if type(info) is not dict or set(info) != ANNOTATION_FIELDS:
            raise ValueError(f'{case_id}: 검토 메타데이터 필드가 올바르지 않습니다.')
        group = info['source_group_id']
        primary, secondary, status = info['primary_error'], info['secondary_errors'], info['review_status']
        if (not isinstance(group, str) or not group.strip()
                or (primary is not None and (not isinstance(primary, str) or not primary.strip()))
                or not isinstance(secondary, list)
                or any(not isinstance(tag, str) or not tag.strip() for tag in secondary)
                or status not in ('confirmed', 'pending_human_review')):
            raise ValueError(f'{case_id}: 검토 메타데이터 값이 올바르지 않습니다.')
        source = case['source']
        if by_source.setdefault(source, group) != group or by_group.setdefault(group, source) != source:
            raise ValueError(f'{case_id}: 원문과 그룹 ID의 연결이 일치하지 않습니다.')
        if case_id in PRIORITY:
            priority = '1. 우선 검토 — ' + PRIORITY[case_id]
        elif case_id in POLICY:
            priority = '3. 확정 정책 대조'
        else:
            priority = '2. 일반 검토 대기' if status == 'pending_human_review' else ''
        evidence = case['evidence']
        rows.append(dict(zip(COLUMNS, (
            case_id, group, priority, source, case['claim'], case['gold'], case['rationale'],
            primary if primary is not None else '', ', '.join(secondary),
            evidence['text'], str(evidence['start']), str(evidence['end']), status, '', '', '',
        ), strict=True)))
    return sorted(rows, key=lambda row: (row['검토 우선순위'][:1], row['사례 ID']))


def markdown(rows):
    lines = [
        '# 사실 검토 평가 정답 검토표', '',
        '40건 모두 가상 자료입니다. 우선 검토 4건부터 원문 전체와 주장을 대조하세요.',
        '06~08번의 `confirmed`는 기존 정책이 확정됐다는 원본 표시입니다.',
        '이 검토표 생성은 독립적인 사람 검토를 대신하지 않습니다.',
        '최종 판정·수정 의견·검토 일자는 사람이 작성합니다.',
        '근거 위치는 Python 문자 인덱스이며 끝 위치는 포함하지 않습니다.', '',
    ]
    for row in rows:
        lines.extend((f"## {row['사례 ID']}", '', '| 검토 항목 | 내용 |', '|---|---|'))
        for column in COLUMNS:
            value = escape(row[column]).replace('|', '&#124;').replace('\n', '<br>')
            lines.append(f'| {column} | {value} |')
        lines.append('')
    return '\n'.join(lines)


def export_worksheets(output_dir):
    rows = worksheet_rows(read_json(DATA / 'fact_review_40.json'),
                          read_json(DATA / 'fact_review_40_annotations.json'))
    csv_path = output_dir / 'fact_review_40_worksheet.csv'
    md_path = output_dir / 'fact_review_40_worksheet.md'
    if csv_path.exists() or md_path.exists():
        raise FileExistsError('검토표가 이미 있습니다. 새 출력 폴더를 사용하세요.')
    with csv_path.open('x', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=COLUMNS, lineterminator='\n', quoting=csv.QUOTE_ALL)
        writer.writeheader()
        writer.writerows(rows)
    with md_path.open('x', encoding='utf-8', newline='\n') as stream:
        stream.write(markdown(rows))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output_dir', type=Path, help='Existing output directory')
    args = parser.parse_args()
    try:
        export_worksheets(args.output_dir)
    except (OSError, ValueError) as error:
        parser.exit(2, f'{error}\n')


if __name__ == '__main__':
    main()
