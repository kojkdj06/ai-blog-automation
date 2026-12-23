"""Bounded local review hints, never fact verification or publication permission.

review_claims/validate_review are pure. check_web_provenance is a separate,
explicit READ-ONLY disk check; it never fetches URLs or returns local paths.
"""
from copy import deepcopy
from functools import lru_cache
from itertools import combinations
import json
import re

from evidence_candidates import build_candidates, context_revision, spans
from manual_sources import FIELDS, has_valid_fields, revision, text_hash, validate_sources
from numeric_analysis import assess_numbers
from candidate_analysis import dated_spans
from policy_identity import classify_candidate

ALGORITHM = 'claim_review_v1'
MAX_DRAFT_CHARS = 20_000
MAX_CLAIM_CHARS = 2_000
MAX_SOURCES = 16
MAX_SOURCE_CHARS = 200_000
MAX_METADATA_CHARS = 16_000
MAX_SENTENCES = 200
MAX_PASSAGES = 1_000
MAX_SEARCH_PAIRS = 20_000
MAX_CANDIDATES = 200
MAX_CONTEXT_CHARS = 200_000
MAX_CONFLICT_PAIRS = 1_000
CONTEXT_RADII = (0, 120, 400)  # seed, narrow context, wider context (characters per side)
MAX_WINDOW_CHARS = 1_200  # v5 seed <= 400 + 2 * 400


class ClaimReviewError(ValueError):
    """Invalid input/result; messages never include user text."""


class ClaimReviewLimitError(ClaimReviewError):
    """A fixed resource budget was exceeded; no partial report is returned."""


def _inputs(draft, sources, title):
    if type(draft) is not str or type(title) is not str or type(sources) is not list:
        raise ClaimReviewError('원고·제목·자료 형식이 올바르지 않습니다.')
    if len(draft) > MAX_DRAFT_CHARS or len(title) > 500 or len(sources) > MAX_SOURCES:
        raise ClaimReviewLimitError('원고·제목·자료 수 제한을 초과했습니다.')
    text_chars = metadata_chars = 0
    for row in sources:
        if not has_valid_fields(row):
            raise ClaimReviewError('등록 자료 구조가 올바르지 않습니다.')
        if any(type(row[k]) is not str for k in FIELDS - {'version'}):
            raise ClaimReviewError('등록 자료 값이 올바르지 않습니다.')
        text_chars += len(row['text'])
        metadata_chars += sum(len(row[k]) for k in FIELDS - {'version', 'text'})
    if text_chars > MAX_SOURCE_CHARS or metadata_chars > MAX_METADATA_CHARS:
        raise ClaimReviewLimitError('자료 문자 수 제한을 초과했습니다.')
    try:
        validate_sources(sources)
    except (ValueError, TypeError, OverflowError):
        raise ClaimReviewError('등록 자료 검증에 실패했습니다.') from None
    sentences = list(spans(draft))
    passages = sum((end-start+399)//400 for row in sources for start, end, _ in spans(row['text']))
    if (len(sentences) > MAX_SENTENCES or any(end-start > MAX_CLAIM_CHARS for start, end, _ in sentences)
            or passages > MAX_PASSAGES or len(sentences)*passages > MAX_SEARCH_PAIRS):
        raise ClaimReviewLimitError('문장·구절·검색 처리량 제한을 초과했습니다.')


def check_source_link(candidate, sources):
    """Check an existing reference against CURRENT sources, without modifying either.

    A changed source is distinguished from a missing ID or tampered excerpt.
    This check alone neither ranks a candidate nor establishes its factuality.
    """
    if type(candidate) is not dict or type(sources) is not list:
        return {'status': 'invalid_reference'}
    rows = [s for s in sources if type(s) is dict and s.get('source_id') == candidate.get('source_id')]
    if not rows:
        return {'status': 'missing_source'}
    if len(rows) != 1:
        return {'status': 'invalid_source'}
    row = rows[0]
    if type(row.get('text')) is not str or row.get('sha256') != text_hash(row['text']):
        return {'status': 'invalid_source_hash'}
    if candidate.get('source_sha256') != row['sha256']:
        return {'status': 'source_changed'}
    start, end = candidate.get('start'), candidate.get('end')
    if (type(start) is not int or type(end) is not int or not 0 <= start < end <= len(row['text'])
            or candidate.get('excerpt') != row['text'][start:end]):
        return {'status': 'excerpt_mismatch'}
    return {'status': 'linked'}


def _contexts(candidate, source):
    result = []
    for stage, radius in enumerate(CONTEXT_RADII):
        start = max(0, candidate['start']-radius)
        end = min(len(source['text']), candidate['end']+radius)
        if result and (start, end) == (result[-1]['start'], result[-1]['end']):
            continue
        if end-start > MAX_WINDOW_CHARS:
            raise ClaimReviewLimitError('문맥 구간 제한을 초과했습니다.')
        result.append(dict(stage=stage, radius=radius, start=start, end=end,
                           text=source['text'][start:end]))
    return result


_SOURCE_ID = re.compile(r'\[자료 ID: ([^\]\r\n]+)\]')


def _calendar_seed(text, source, dates, occurrences, title):
    matches = [(value, start, end) for value, start, end in occurrences if value in dates]
    if {value for value, _, _ in matches} != dates:
        return None
    start, end = matches[0][1], matches[-1][2]
    if end - start > 400:
        return None
    # Include nearby labels while keeping exact source offsets and the existing excerpt bound.
    start = max(0, start - min(40, (400 - (end - start)) // 2))
    end = min(len(source['text']), end + 40, start + 400)
    excerpt = source['text'][start:end]
    classification = classify_candidate(text, excerpt, title, source['title'])
    if classification['status'] == 'excluded':
        return None
    classification.update(status='review_only', reason='인용한 원문에서 날짜 표기가 일치합니다. 일정의 대상과 의미는 확인이 필요합니다.')
    seed = dict(source_id=source['source_id'], source_sha256=source['sha256'], title=source['title'],
                publisher=source['publisher'], excerpt=excerpt, start=start, end=end, matched_terms=[],
                match_kind='calendar_dates')
    seed['candidate_id'] = text_hash(json.dumps(seed, ensure_ascii=False, sort_keys=True))
    return dict(seed, classification=classification)



def review_claims(draft, sources, title=''):
    """Review every sentence (not automatic claim detection/decomposition).

    All bounded expansion stages are returned for audit, not used to promote a
    decision. Related and review-only seeds retain their original v5 classification;
    excluded candidates are never promoted. No seed means NO invented context.
    """
    _inputs(draft, sources, title)
    book = build_candidates(draft, sources, title, method='lexical_v5')
    rows = {s['source_id']: s for s in sources}
    calendar = {}
    groups = []
    for sentence in book['sentences']:
        text = sentence['text']
        seeds = sentence['candidates'] + sentence['review_candidates']
        cited = set(_SOURCE_ID.findall(text)) & rows.keys()
        dates = {value for value, _, _ in dated_spans(_SOURCE_ID.sub('', text))} if cited else set()
        if dates:
            dated = []
            for source_id in sorted(cited):
                if source_id not in calendar:
                    calendar[source_id] = dated_spans(rows[source_id]['text'])
                seed = _calendar_seed(text, rows[source_id], dates, calendar[source_id], title)
                if seed:
                    dated.append(seed)
            if dated or any(calendar[source_id] for source_id in cited):
                # A weak match on an isolated number is not cited date-list evidence.
                seeds = dated
        groups.append(seeds)
    if (sum(map(len, groups)) > MAX_CANDIDATES
            or sum(len(g)*(len(g)-1)//2 for g in groups) > MAX_CONFLICT_PAIRS):
        raise ClaimReviewLimitError('후보·자료 비교 처리량 제한을 초과했습니다.')
    total_chars = 0
    sentences = []
    for sentence, seeds in zip(book['sentences'], groups):
        candidates = []
        reasons = ['사실 검증 완료가 아니며 추가 확인이 필요합니다.']
        for seed in seeds:
            link = check_source_link(seed, sources)
            if link['status'] != 'linked':
                raise ClaimReviewError('현재 자료와 후보 참조가 일치하지 않습니다.')
            contexts = _contexts(seed, rows[seed['source_id']])
            total_chars += sum(len(c['text']) for c in contexts)
            if total_chars > MAX_CONTEXT_CHARS:
                raise ClaimReviewLimitError('전체 문맥 처리량 제한을 초과했습니다.')
            for context in contexts:
                context['numeric_review'] = assess_numbers(sentence['text'], context['text'])
            candidates.append(dict(candidate=deepcopy(seed), source_link=link,
                                   numeric_review=assess_numbers(sentence['text'], seed['excerpt']),
                                   contexts=contexts))
        conflicts = []
        for left, right in combinations(seeds, 2):
            if left['source_id'] == right['source_id']:
                continue
            comparison = assess_numbers(left['excerpt'], right['excerpt'])
            if comparison['status'] == 'suspected_mismatch':
                conflicts.append(dict(candidate_ids=[left['candidate_id'], right['candidate_id']],
                                      numeric_review=comparison))
        if not seeds:
            reasons.append('후보 없음: 임의 위치의 문맥을 사용하지 않습니다.')
        if any(c['numeric_review']['status'] == 'suspected_mismatch' or
               any(x['numeric_review']['status'] == 'suspected_mismatch' for x in c['contexts'])
               for c in candidates):
            reasons.append('원고와 근거의 수치 불일치가 의심됩니다.')
        if any(c['classification']['status'] == 'review_only' for c in seeds):
            reasons.append('관련성이 불명확한 보류 후보가 포함되어 있습니다.')
        if conflicts:
            reasons.append('자료 간 수치 충돌이 의심되며 정답 자료를 자동 선택하지 않습니다.')
        sentences.append(dict(sentence_id=sentence['sentence_id'], start=sentence['start'], end=sentence['end'],
                              text=sentence['text'], status='needs_review', label='추가 확인 필요',
                              candidates=candidates, source_conflicts=conflicts, reasons=reasons))
    return dict(version=1, algorithm=ALGORITHM, candidate_method='lexical_v5',
                context_revision=context_revision(draft, sources, title),
                draft_sha256=text_hash(draft), title_sha256=text_hash(title),
                sources_revision=revision(sources), status='needs_review', publication_ready=False,
                sentences=sentences)


def _report_text(report):
    return json.dumps(report, ensure_ascii=False, sort_keys=True, allow_nan=False)


@lru_cache(maxsize=4)
def _expected_text(draft, sources_text, title):
    """review_claims is pure and takes about half a second on a full post, and every screen rerun validates
    the same report again: compute the expected text once per exact input."""
    return _report_text(review_claims(draft, json.loads(sources_text), title))


def validate_review(result, draft, sources, title=''):
    """Compare with the recomputed versioned pure result; reject stale AND tampered reports.

    These reports are intentionally not added to manual JSON or recovery schemas.
    """
    _inputs(draft, sources, title)
    expected = _expected_text(draft, json.dumps(sources, ensure_ascii=False), title)
    # bool/int equality must not permit a modified contract to pass.
    try:
        equal = type(result) is dict and _report_text(result) == expected
    except (ValueError, TypeError, RecursionError):
        equal = False
    if not equal:
        raise ClaimReviewError('검토 결과가 현재 입력·알고리즘과 일치하지 않습니다.')
    return json.loads(expected)


def check_web_provenance(source, *, project_root):
    """Optional live, read-only disk check, separate from the deterministic report.

    not_available is normal for manual sources, NOT a broken reference. Omit all
    paths/metadata/error details from the returned status. Recheck when needed;
    this observation is not proof of source authenticity or a lasting save token.
    """
    from source_provenance import lookup_provenance
    try:
        validate_sources([source])
    except (ValueError, TypeError, KeyError):
        return {'status': 'invalid_source'}
    result = lookup_provenance(project_root, source)
    status = result.get('status')
    if status not in ('unchanged', 'modified_since_registration', 'not_available', 'error'):
        status = 'error'
    if status in ('unchanged', 'modified_since_registration'):
        if source['url'] != result['metadata']['final_url']:
            return {'status': 'reference_mismatch'}
    if status == 'error':
        safe_codes = {'missing_file', 'raw_hash_mismatch', 'extracted_hash_mismatch',
                      'unsafe_path', 'file_changed', 'invalid_metadata', 'file_unavailable',
                      'invalid_file_or_size', 'invalid_metadata_or_sensitive_url'}
        code = result.get('code')
        return {'status': 'error', 'code': code if code in safe_codes else 'invalid_or_unavailable'}
    return {'status': status}
