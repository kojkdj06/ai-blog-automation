"""Prepare synthetic evaluation requests and score saved semantic review results offline."""
import argparse
import json
from pathlib import Path

from claim_review import review_claims
from manual_sources import text_hash
from semantic_review import SUPPORTED_MODELS, build_request, validate_result


EXPECTED = {
    'supported': 'supports_in_context',
    'contradicted': 'contradicts_in_context',
    'insufficient': 'insufficient_evidence',
}
LABELS = (*EXPECTED, 'distorted')
CASE_FIELDS = {
    'id', 'source', 'claim', 'gold', 'rationale', 'evidence', 'source_type', 'dataset_version',
}


def validate_cases(cases):
    if type(cases) is not list:
        raise ValueError('Dataset must be a JSON array.')
    ids = set()
    for case in cases:
        if type(case) is not dict or set(case) != CASE_FIELDS:
            raise ValueError('Invalid case fields or missing gold label.')
        if any(type(case[key]) is not str or not case[key].strip()
               for key in CASE_FIELDS - {'evidence', 'dataset_version'}):
            raise ValueError('Case text and gold label must be nonempty strings.')
        if (type(case['dataset_version']) is not int or case['dataset_version'] != 1
                or case['gold'] not in LABELS or case['source_type'] != 'synthetic'):
            raise ValueError('Unsupported dataset version, gold label or source type.')
        if case['id'] in ids:
            raise ValueError('Duplicate case ID.')
        ids.add(case['id'])
        evidence = case['evidence']
        if type(evidence) is not dict or set(evidence) != {'start', 'end', 'text'}:
            raise ValueError('Invalid evidence fields.')
        start, end, quote = evidence['start'], evidence['end'], evidence['text']
        if (type(start) is not int or type(end) is not int or type(quote) is not str
                or not 0 <= start < end <= len(case['source'])
                or case['source'][start:end] != quote or not quote.strip()):
            raise ValueError('Evidence must match its source character offsets.')
    return cases


def _prepare_case(case, model):
    """Use one synthetic source and the first ranked 4A candidate, independently of gold."""
    source = dict(version=1, source_id='evaluation:' + case['id'], provider='user_manual',
                  title='가상 평가 자료', publisher='가상 평가용', url='', published_at='',
                  text=case['source'], sha256=text_hash(case['source']),
                  registered_at='2000-01-01T00:00:00+00:00', updated_at='2000-01-01T00:00:00+00:00',
                  url_status='not_provided', verification_status='unverified')
    review = review_claims(case['claim'], [source])
    if len(review['sentences']) != 1 or review['sentences'][0]['text'] != case['claim']:
        raise ValueError('Each evaluation claim must be exactly one complete 4A sentence.')
    sentence = review['sentences'][0]
    candidates = [entry['candidate']['candidate_id'] for entry in sentence['candidates'][:1]]
    prepared = build_request(review, case['claim'], [source],
                             selections={sentence['sentence_id']: candidates}, model=model)
    return prepared, sentence['candidates']


def prepare_case(case, model):
    prepared, _ = _prepare_case(case, model)
    return prepared


def _retrieval_report(candidates, prepared, evidence):
    def covers(span):
        return span['start'] <= evidence['start'] and evidence['end'] <= span['end']

    selected = prepared['input']['claims'][0]['candidates'][0] if candidates else None
    return dict(
        candidates=[
            dict(candidate_id=entry['candidate']['candidate_id'],
                 start=entry['candidate']['start'], end=entry['candidate']['end'],
                 covers_annotated_span=covers(entry['candidate']))
            for entry in candidates
        ],
        selected_candidate_id=selected['candidate_id'] if selected else None,
        selected_context_covers_annotated_span=covers(selected['context']) if selected else None,
    )


def score(cases, results, model):
    validate_cases(cases)
    if type(model) is not str or model not in SUPPORTED_MODELS:
        raise ValueError('Unsupported review model.')
    if type(results) is not dict or results.keys() - {case['id'] for case in cases}:
        raise ValueError('Results must map known case IDs to native semantic results.')
    rows = []
    for case in cases:
        case_id, gold = case['id'], case['gold']
        prepared, candidates = _prepare_case(case, model)
        outcome = None
        execution = 'missing' if candidates else 'local_only'
        if case_id in results:
            checked = validate_result(results[case_id], prepared)
            execution = checked['execution']
            if execution == 'ai_assisted':
                outcome = checked['ai_result']['assessments'][0]['outcome']
        expected = EXPECTED.get(gold)
        pipeline_outcome = prepared['local_results'][0]['outcome'] if not candidates else outcome
        rows.append(dict(
            id=case_id, gold=gold, execution=execution, outcome=outcome,
            retrieval=_retrieval_report(candidates, prepared, case['evidence']),
            ai_judgment=dict(
                status={'ai_assisted': 'returned', 'local_only': 'not_applicable',
                        'missing': 'missing'}[execution],
                outcome=outcome,
                correct=(expected == outcome) if expected is not None and outcome is not None else None,
            ),
            pipeline_outcome=pipeline_outcome,
            correct=(expected == pipeline_outcome) if expected is not None else None,
        ))
    by_type = {}
    for label in LABELS:
        group = [row for row in rows if row['gold'] == label]
        correct = None if label not in EXPECTED else sum(row['correct'] is True for row in group)
        by_type[label] = dict(total=len(group), correct=correct,
                              accuracy=correct / len(group) if group and correct is not None else None)
    scorable = sum(row['correct'] is not None for row in rows)
    correct = sum(row['correct'] is True for row in rows)
    false_support = [row['id'] for row in rows if row['gold'] in ('contradicted', 'distorted')
                     and row['outcome'] == 'supports_in_context']
    ai_scorable = [row['ai_judgment']['correct'] for row in rows
                   if row['ai_judgment']['correct'] is not None]
    return dict(dataset_version=1, model=model, total=len(rows), scorable=scorable,
                correct=correct, accuracy=correct / scorable if scorable else None, by_type=by_type,
                ai_assisted=sum(row['execution'] == 'ai_assisted' for row in rows),
                ai_returned_scorable=len(ai_scorable),
                ai_returned_accuracy=sum(ai_scorable) / len(ai_scorable) if ai_scorable else None,
                false_support_count=len(false_support), false_support_ids=false_support, cases=rows)


def read_json(path):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError('Duplicate JSON key.')
            result[key] = value
        return result

    return json.loads(path.read_text(encoding='utf-8'), object_pairs_hook=unique)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dataset', type=Path)
    parser.add_argument('--model', required=True, choices=sorted(SUPPORTED_MODELS))
    parser.add_argument('--results', type=Path, help='Native results JSON. Omit to prepare requests only.')
    parser.add_argument('--output', type=Path, help='New JSON file. Defaults to stdout.')
    args = parser.parse_args(argv)
    try:
        cases = validate_cases(read_json(args.dataset))
        if args.results is None:
            output = {}
            for case in cases:
                prepared = prepare_case(case, args.model)
                output[case['id']] = dict(
                    request_revision=prepared['request_revision'],
                    body=json.loads(prepared['body']) if prepared['input']['claims'] else None,
                    local_results=prepared['local_results'],
                )
        else:
            output = score(cases, read_json(args.results), args.model)
        rendered = json.dumps(output, indent=2, ensure_ascii=False) + '\n'
        if args.output is None:
            print(rendered, end='')
        else:
            with args.output.open('x', encoding='utf-8') as stream:
                stream.write(rendered)
    except (OSError, ValueError) as error:
        parser.exit(2, f'Evaluation failed: {error}\n')


if __name__ == '__main__':
    main()
