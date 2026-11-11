"""Evaluate frozen synthetic annotations; never modify the application algorithm."""
import argparse
from collections import Counter
from contextlib import ExitStack, contextmanager
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import platform
import socket
from unittest.mock import patch
from zoneinfo import ZoneInfo

from evidence_candidates import build_candidates
from candidate_analysis import assess_numbers, assess_numbers_legacy
from manual_sources import make_source
from policy_identity import candidate_gate

ROOT = Path(__file__).resolve().parent
DATASET = ROOT / 'evaluation/datasets/synthetic_policy_v1.json'
DEFINITIONS = {
    'pool_separation': 'overall/by_type은 일반 후보만 계산합니다. review_only_metrics/review_by_type은 보류 목록만 같은 분모로 계산하며 둘을 합산하지 않습니다.',
    'precision_at_1': '정답이 있는 사례 중 최상위 후보가 정답인 사례 비율. 후보 미반환도 0점.',
    'recall_at_5': '정답이 있는 사례별 |상위5개 정답 교집합|/|전체 정답|의 매크로 평균. 복수 정답 중 하나만 찾으면 부분 점수.',
    'no_evidence_false_positive_rate': '정답이 없는 사례 중 후보를 하나 이상 반환한 사례 비율.',
    'numeric_precision': '전체 주석 원고-원문 쌍의 TP/(TP+FP). 양성은 suspected_mismatch. 검색 순위와 독립적으로 비교.',
    'numeric_recall': '전체 주석 원고-원문 쌍의 TP/(TP+FN). needs_review는 음성. 정답 없는 무관 자료 쌍도 포함.',
    'zero_denominator': '분모 0은 JSON null, Markdown N/A. 빈 근거 사례는 검색 P@1/Recall@5 분모에서 제외.',
}


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


@contextmanager
def offline():
    with ExitStack() as stack:
        for target in ('socket.getaddrinfo', 'socket.create_connection', 'socket.socket.connect',
                       'socket.socket.connect_ex', 'socket.socket.sendto'):
            stack.enter_context(patch(target, side_effect=RuntimeError('Offline evaluation: network forbidden')))
        stack.enter_context(patch.dict(os.environ, {'TAVILY_ENABLE_NETWORK': '0'}))
        yield


def validate_dataset(data, min_cases=1):
    if not isinstance(data, dict) or not data.get('version') or not data.get('disclaimer'):
        raise ValueError('평가셋 버전과 가상 자료 고지가 필요합니다.')
    cases = data.get('cases')
    if not isinstance(cases, list) or len(cases) < min_cases:
        raise ValueError('평가 사례 수가 부족합니다.')
    ids = set()
    for case in cases:
        for key in ('case_id', 'type', 'claim', 'explanation'):
            if type(case.get(key)) is not str or not case[key].strip():
                raise ValueError('평가 사례 필수 문자열 누락')
        if case['case_id'] in ids:
            raise ValueError('평가 사례 ID 중복')
        ids.add(case['case_id'])
        if type(case.get('sources')) is not list or type(case.get('gold_candidate_ids')) is not list or type(case.get('numeric_expectations')) is not list:
            raise ValueError('평가 사례 목록 형식 오류')
        passages, sources = set(), set()
        for row in case['sources']:
            for key in ('source_id', 'passage_id', 'title', 'publisher', 'text'):
                if type(row.get(key)) is not str or not row[key].strip():
                    raise ValueError('자료 필수 문자열 누락')
            if row['passage_id'] in passages or row['source_id'] in sources:
                raise ValueError('자료 또는 발췌 ID 중복')
            if len(row['text']) > 400:
                raise ValueError('v1 평가셋은 한 자료당 400자 이하 발췌를 사용합니다.')
            passages.add(row['passage_id']); sources.add(row['source_id'])
        gold = case['gold_candidate_ids']
        if any(type(g) is not str for g in gold) or len(set(gold)) != len(gold) or not set(gold) <= passages:
            raise ValueError('정답 후보 식별자 오류')
        checks = case['numeric_expectations']
        if len(checks) != len(passages) or {c.get('candidate_id') for c in checks} != passages:
            raise ValueError('모든 자료 쌍에 수치 정답이 필요합니다.')
        for check in checks:
            if check.get('expected') not in ('suspected_mismatch', 'needs_review') or not check.get('explanation'):
                raise ValueError('수치 정답 형식 오류')
    return data


def ratio(numerator, denominator):
    return dict(value=numerator / denominator if denominator else None,
                numerator=numerator, denominator=denominator)


def metrics(rows):
    positives = [r for r in rows if r['gold_candidate_ids']]
    negatives = [r for r in rows if not r['gold_candidate_ids']]
    top_hits = sum(bool(r['retrieved']) and r['retrieved'][0]['annotation_id'] in r['gold_candidate_ids'] for r in positives)
    recalls = [len({c['annotation_id'] for c in r['retrieved'][:5]} & set(r['gold_candidate_ids'])) /
               len(r['gold_candidate_ids']) for r in positives]
    counts = Counter()
    for row in rows:
        for pair in row['numeric_pairs']:
            predicted = pair['predicted'] == 'suspected_mismatch'
            expected = pair['expected'] == 'suspected_mismatch'
            counts['tp' if predicted and expected else 'fp' if predicted else 'fn' if expected else 'tn'] += 1
    return dict(case_count=len(rows), positive_cases=len(positives), no_evidence_cases=len(negatives),
                precision_at_1=ratio(top_hits, len(positives)),
                recall_at_5=ratio(sum(recalls), len(positives)),
                no_evidence_false_positive_rate=ratio(sum(bool(r['retrieved']) for r in negatives), len(negatives)),
                numeric_precision=ratio(counts['tp'], counts['tp'] + counts['fp']),
                numeric_recall=ratio(counts['tp'], counts['tp'] + counts['fn']),
                numeric_confusion={k: counts[k] for k in ('tp', 'fp', 'fn', 'tn')})


def evaluate_dataset(dataset, method='lexical_v5'):
    validate_dataset(dataset)
    results = []
    for case in dataset['cases']:
        sources = []
        for raw in case['sources']:
            source = make_source(raw['title'], raw['publisher'], text=raw['text'])
            source.update(source_id=raw['source_id'], registered_at='2026-01-01T00:00:00+09:00',
                          updated_at='2026-01-01T00:00:00+09:00')
            sources.append(source)
        book = build_candidates(case['claim'], sources, method=method)
        if len(book['sentences']) != 1:
            raise ValueError(case['case_id'] + ': 평가 v1은 원고 한 문장만 허용합니다.')
        retrieved = []
        review_retrieved = []
        sentence = book['sentences'][0]
        for candidate in sentence['candidates'] + sentence.get('review_candidates', []):
            # Map to human annotation only by exact source and excerpt, never by rank/gold label.
            matched = next((r['passage_id'] for r in case['sources']
                            if r['source_id'] == candidate['source_id'] and r['text'] == candidate['excerpt']), None)
            destination = review_retrieved if candidate.get('classification', {}).get('status') == 'review_only' else retrieved
            entry = dict(annotation_id=matched, algorithm_candidate_id=candidate['candidate_id'],
                         source_id=candidate['source_id'], excerpt=candidate['excerpt'])
            if candidate.get('classification'):
                entry['classification'] = candidate['classification']
            destination.append(entry)
        excluded_annotations = [dict(candidate_id=next((r['passage_id'] for r in case['sources']
                                  if r['source_id'] == c['source_id'] and r['text'] == c['excerpt']), None),
                                  **c['classification']) for c in sentence.get('excluded_candidates', [])]
        numeric_pairs = []
        for check in case['numeric_expectations']:
            raw = next(r for r in case['sources'] if r['passage_id'] == check['candidate_id'])
            review = (assess_numbers if method == 'lexical_v5' else assess_numbers_legacy)(case['claim'], raw['text'])
            numeric_pairs.append(dict(candidate_id=check['candidate_id'], expected=check['expected'],
                                      source_id=raw['source_id'], source_text=raw['text'],
                                      predicted=review['status'], analysis=review, explanation=check['explanation']))
        gold = case['gold_candidate_ids']
        issues = []
        if gold:
            if not retrieved or retrieved[0]['annotation_id'] not in gold:
                issues.append('top1_incorrect')
            if not set(gold) <= {r['annotation_id'] for r in retrieved}:
                issues.append('gold_missing_top5')
        elif retrieved:
            issues.append('no_evidence_false_positive')
        if any(p['expected'] != p['predicted'] for p in numeric_pairs):
            issues.append('numeric_error')
        results.append(dict(case_id=case['case_id'], type=case['type'], claim=case['claim'],
                            excluded_annotations=excluded_annotations if method in ('lexical_v4', 'lexical_v5') else [dict(candidate_id=r['passage_id'],
                                **candidate_gate(case['claim'], r['text'], '', r['title']))
                                for r in case['sources'] if method == 'lexical_v3' and
                                not candidate_gate(case['claim'], r['text'], '', r['title'])['allowed']],
                            annotated_sources=case['sources'],
                            review_retrieved=review_retrieved,
                            gold_candidate_ids=gold, retrieved=retrieved, numeric_pairs=numeric_pairs,
                            failures=issues, explanation=case['explanation']))
    types = sorted({r['type'] for r in results})
    review_rows = [dict(r, retrieved=r['review_retrieved']) for r in results]
    return dict(overall=metrics(results), review_only_metrics=metrics(review_rows),
                review_by_type={t: metrics([r for r in review_rows if r['type'] == t]) for t in types},
                by_type={t: metrics([r for r in results if r['type'] == t]) for t in types},
                cases=results, failures=[r for r in results if r['failures']])


def percent(metric):
    return 'N/A' if metric['value'] is None else f"{metric['value'] * 100:.2f}%"


def compare_results(before, after):
    if [r['case_id'] for r in before['cases']] != [r['case_id'] for r in after['cases']]:
        raise ValueError('같은 사례와 순서로 비교해야 합니다.')
    improvements, regressions, lost_gold, excluded_gold = [], [], [], []
    for old, new in zip(before['cases'], after['cases']):
        if old['gold_candidate_ids'] != new['gold_candidate_ids'] or old['claim'] != new['claim']:
            raise ValueError('정답과 원고가 다른 결과는 비교할 수 없습니다.')
        removed = sorted(set(old['failures']) - set(new['failures']))
        added = sorted(set(new['failures']) - set(old['failures']))
        if removed:
            improvements.append(dict(case_id=new['case_id'], resolved=removed))
        if added:
            regressions.append(dict(case_id=new['case_id'], added=added))
        lost = ({c['annotation_id'] for c in old['retrieved']} & set(old['gold_candidate_ids'])) - {c['annotation_id'] for c in new['retrieved']}
        if lost:
            lost_gold.append(dict(case_id=new['case_id'], lost_candidate_ids=sorted(lost)))
        for exclusion in new.get('excluded_annotations', []):
            if exclusion['candidate_id'] in new['gold_candidate_ids']:
                excluded_gold.append(dict(case_id=new['case_id'], **exclusion))
    return dict(before=before['overall'], after=after['overall'], improved_cases=improvements,
                regressed_cases=regressions, lost_previously_retrieved_gold=lost_gold,
                gold_rejected_by_gate=excluded_gold)


def markdown(report):
    lines = ['# 가상 정책 오프라인 평가', '', report['disclaimer'], '',
             f"실행: {report['executed_at']} / 데이터셋: {report['dataset_version']} / 방법: {report['provenance']['algorithm_method']}", '',
             '평가 점수는 테스트 통과율이 아닙니다. 실제 정책 문서 전체로 일반화할 수 없습니다.', '',
             '## 계산 기준', '']
    lines += [f'- **{k}**: {v}' for k, v in DEFINITIONS.items()]
    lines += ['', '## 전체 및 유형별 지표', '',
              '|유형|사례|P@1|Recall@5|근거 없음 오탐|수치 Precision|수치 Recall|',
              '|---|---:|---:|---:|---:|---:|---:|']
    for name, values in [('일반 후보 전체', report['overall'])] + list(report['by_type'].items()):
        columns = [percent(values[k]) for k in ('precision_at_1', 'recall_at_5', 'no_evidence_false_positive_rate', 'numeric_precision', 'numeric_recall')]
        lines.append(f"|{name}|{values['case_count']}|" + '|'.join(columns) + '|')
    lines += ['', '## 검토용 보류 후보 검색 (일반 후보와 합산하지 않음)', '',
              '동일한 정답 있음 49사례/정답 없음 11사례 분모를 사용합니다. 보류는 선택·승인 근거가 아닙니다. 수치 지표는 검색과 독립적인 전체 쌍 평가로 위와 동일합니다.', '',
              '|유형|보류 P@1|보류 Recall@5|정답 없음에 보류 제시율|', '|---|---:|---:|---:|']
    for name, values in [('전체', report['review_only_metrics'])] + list(report['review_by_type'].items()):
        lines.append('|' + name + '|' + '|'.join(percent(values[k]) for k in ('precision_at_1', 'recall_at_5', 'no_evidence_false_positive_rate')) + '|')
    lines += ['', '수치 혼동행렬: `' + json.dumps(report['overall']['numeric_confusion']) + '`', '',
              '지표의 분자·분모, 모든 사례의 예측과 발췌는 JSON에 포함합니다.', '', '## 실패 사례', '']
    if 'comparison' in report:
        comparison = report['comparison']
        lines += ['### 동일 평가셋 변경 전후 비교', '',
                  f"|지표|{comparison['before_method']}|{comparison['after_method']}|", '|---|---:|---:|']
        for key in ('precision_at_1', 'recall_at_5', 'no_evidence_false_positive_rate', 'numeric_precision', 'numeric_recall'):
            lines.append(f"|{key}|{percent(comparison['before'][key])}|{percent(comparison['after'][key])}|")
        lines += ['', '개선 사례: ' + ', '.join(r['case_id'] for r in comparison['improved_cases']),
                  '', '새 실패 사례: ' + ', '.join(r['case_id'] for r in comparison['regressed_cases']),
                  '', '새로 제외된 기존 정답: ' + json.dumps(comparison['lost_previously_retrieved_gold'], ensure_ascii=False), '']
        for rejected in comparison['gold_rejected_by_gate']:
            lines.append(f"- 정답 제외 {rejected['case_id']} / {rejected['candidate_id']}: {rejected['reason']}")
        lines.append('')
    if not report['failures']:
        lines += ['실패 사례 없음.']
    for row in report['failures']:
        lines += [f"### {row['case_id']} · {row['type']}", '', row['claim'], '',
                  '- 실패: ' + ', '.join(row['failures']), '- 정답: ' + (', '.join(row['gold_candidate_ids']) or '없음'),
                  '- 예측: ' + (', '.join(str(r['annotation_id']) for r in row['retrieved']) or '없음'),
                  '- 정답 설명: ' + row['explanation']]
        for source in row['annotated_sources']:
            lines.append('- 자료 ' + source['passage_id'] + ': ' + source['text'])
        lines.append('- 검토용 보류: ' + (', '.join(str(r['annotation_id']) for r in row.get('review_retrieved', [])) or '없음'))
        for pair in row['numeric_pairs']:
            if pair['expected'] != pair['predicted']:
                lines.append(f"- 수치 {pair['candidate_id']}: 정답 {pair['expected']}, 예측 {pair['predicted']}")
        lines.append('')
    lines += ['## 재현 정보', '', '```json', json.dumps(report['provenance'], ensure_ascii=False, indent=2), '```', '',
              '## 제한', '', '수작업 가상 사례의 소규모 고정 평가입니다. 별도 독립 검수자·실제 문서·통계적 신뢰구간은 없습니다. 수치 평가는 검색 성공 여부와 독립적인 원고-자료 쌍 평가이며, 배포 성능이나 사실 검증 정확도가 아닙니다.', '']
    return '\n'.join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dataset', type=Path, default=DATASET)
    parser.add_argument('--method', choices=['lexical_v1', 'lexical_v2', 'lexical_v3', 'lexical_v4', 'lexical_v5'], default='lexical_v5')
    parser.add_argument('--baseline-method', choices=['lexical_v1', 'lexical_v2', 'lexical_v3', 'lexical_v4'])
    parser.add_argument('--output-dir', type=Path, default=ROOT / 'evaluation/results/v3d8')
    args = parser.parse_args(argv)
    output = args.output_dir.resolve()
    if output == ROOT / 'data' or (ROOT / 'data') in output.parents:
        parser.error('사용자 data 폴더에는 평가 결과를 기록할 수 없습니다.')
    with offline():
        raw = args.dataset.read_bytes()
        dataset = validate_dataset(json.loads(raw), min_cases=50)
        report = evaluate_dataset(dataset, method=args.method)
        if args.baseline_method:
            report['comparison'] = compare_results(evaluate_dataset(dataset, method=args.baseline_method), report)
            report['comparison'].update(before_method=args.baseline_method, after_method=args.method)
        report.update(executed_at=datetime.now(ZoneInfo('Asia/Seoul')).isoformat(),
                      dataset_version=dataset['version'], disclaimer=dataset['disclaimer'], definitions=DEFINITIONS,
                      provenance=dict(dataset_sha256=hashlib.sha256(raw).hexdigest(), python=platform.python_version(),
                                      algorithm_method=args.method, code_sha256={name: sha(ROOT / name) for name in
                                      ('evidence_candidates.py', 'candidate_analysis.py', 'numeric_analysis.py', 'policy_identity.py', 'manual_sources.py', 'evaluate_offline.py')}))
        output.mkdir(parents=True, exist_ok=True)
        for name, body in [('report.json', json.dumps(report, ensure_ascii=False, indent=2)), ('report.md', markdown(report))]:
            target = output / name
            if target.resolve() == args.dataset.resolve():
                raise ValueError('평가셋을 결과로 덮어쓸 수 없습니다.')
            target.write_text(body, encoding='utf-8')
        print(json.dumps(report['overall'], ensure_ascii=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
