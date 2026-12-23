"""Deterministic lexical evidence suggestions, never factual verification."""
from copy import deepcopy
from functools import lru_cache
import json
import re

from manual_sources import revision, text_hash, validate_sources
from candidate_analysis import relevance, assess_numbers, assess_numbers_legacy
from case_evidence import CASE_REASON, IDENTITY_REASON, case_related
from policy_identity import (candidate_gate, classify_candidate, classify_contextual_candidate,
                             programme_context)

CURRENT_METHOD = 'lexical_v8'  # v7 plus relevance for case/statistics articles (case_evidence)
CONTEXTUAL_METHODS = ('lexical_v6', 'lexical_v7', CURRENT_METHOD)
CLASSIFIED_METHODS = ('lexical_v4', 'lexical_v5', *CONTEXTUAL_METHODS)
NUMERIC_METHODS = ('lexical_v5', *CONTEXTUAL_METHODS)

STOPWORDS = {'그리고', '그러나', '하지만', '있습니다', '합니다', '입니다', 'the', 'and', 'with', 'this'}


def spans(text):
    """Split at newlines or whitespace after punctuation; keep original character offsets."""
    start = 0
    for match in re.finditer(r'(?<=[.!?。！？])\s+|\n+', text):
        yield from trimmed_span(text, start, match.start())
        start = match.end()
    yield from trimmed_span(text, start, len(text))


def trimmed_span(text, start, end):
    while start < end and text[start].isspace():
        start += 1
    while end > start and text[end - 1].isspace():
        end -= 1
    if start < end:
        yield start, end, text[start:end]


def terms(text):
    return {t for t in re.findall(r'[가-힣a-z0-9]+', text.casefold())
            if len(t) >= 2 and t not in STOPWORDS}


def context_revision(draft, sources, title=''):
    return text_hash(json.dumps([draft, title, revision(sources)], ensure_ascii=False))


def build_candidates(draft, sources, title='', *, method='lexical_v3'):
    if method not in ('lexical_v1', 'lexical_v2', 'lexical_v3', *CLASSIFIED_METHODS):
        raise ValueError('지원하지 않는 근거 탐색 방식입니다.')
    context = context_revision(draft, sources, title)
    allow_exclusion_variants = method in ('lexical_v7', CURRENT_METHOD)
    draft_profile = (programme_context(title, draft, allow_exclusion_variants=allow_exclusion_variants)
                     if method in CONTEXTUAL_METHODS else None)
    passages = []
    for source in sources:
        profile = (programme_context(source['title'], source['text'], allow_exclusion_variants=allow_exclusion_variants)
                   if draft_profile is not None else None)
        for begin, end, _ in spans(source['text']):
            # Bound excerpts without rewriting any of the original text.
            for start in range(begin, end, 400):
                stop = min(start + 400, end)
                excerpt = source['text'][start:stop]
                passages.append((source, start, stop, excerpt, terms(excerpt), profile))
    sentences = []
    for start, end, text in spans(draft):
        sentence_id = text_hash(json.dumps([start, end, text], ensure_ascii=False))
        keywords = terms(text)
        candidates = []
        review_candidates, excluded_candidates = [], []
        for source, begin, stop, excerpt, tokens, profile in passages:
            matched = sorted(keywords & tokens)
            exact = text.casefold() in excerpt.casefold()
            gate = candidate_gate(text, excerpt, title, source['title']) if method == 'lexical_v3' else None
            if gate and not gate['allowed']:
                continue
            ranking = relevance(text, excerpt) if method != 'lexical_v1' else None
            if not exact and not matched and not (ranking and (ranking['item_match'] > 0 or ranking['keyword_overlap'])):
                continue
            candidate = dict(source_id=source['source_id'], source_sha256=source['sha256'],
                             title=source['title'], publisher=source['publisher'],
                             excerpt=excerpt, start=begin, end=stop, matched_terms=matched,
                             match_kind='substring' if exact else 'keywords')
            candidate['candidate_id'] = text_hash(json.dumps(candidate, ensure_ascii=False, sort_keys=True))
            # Identity uses the original v1 payload; ranking and warnings never rebind a choice.
            if method != 'lexical_v1':
                candidate['relevance'] = ranking
                candidate['numeric_review'] = (assess_numbers if method in NUMERIC_METHODS else assess_numbers_legacy)(text, excerpt)
            if gate:
                candidate['policy_identity'] = gate
            if method in CLASSIFIED_METHODS:
                candidate['classification'] = (classify_contextual_candidate(
                    text, excerpt, title, source['title'], draft_profile, profile,
                    allow_exclusion_variants=allow_exclusion_variants) if draft_profile is not None
                    else classify_candidate(text, excerpt, title, source['title']))
                classification = candidate['classification']
                if (method == CURRENT_METHOD and classification['status'] == 'review_only'
                        and classification['reason'] == IDENTITY_REASON
                        and classification['identity']['status'] in ('unnamed', 'uncertain')
                        and case_related(text, excerpt)):
                    candidate['classification'] = dict(classification, status='related', reason=CASE_REASON,
                                                       basis='case_overlap')
                bucket = candidate['classification']['status']
                if bucket != 'related':
                    (review_candidates if bucket == 'review_only' else excluded_candidates).append(candidate)
                    continue
            candidates.append(candidate)
        if method != 'lexical_v1':
            candidates.sort(key=lambda c: (-c['relevance']['item_match'], c['match_kind'] != 'substring',
                                          -c['relevance']['keyword_overlap'], -len(c['matched_terms']),
                                          c['source_id'], c['start']))
        else:
            candidates.sort(key=lambda c: (c['match_kind'] != 'substring', -len(c['matched_terms']),
                                           c['source_id'], c['start']))
        sentence = dict(sentence_id=sentence_id, start=start, end=end, text=text, candidates=candidates[:5])
        if method in CLASSIFIED_METHODS:
            review_candidates.sort(key=lambda c: (-c['relevance']['item_match'], -c['relevance']['keyword_overlap'], c['source_id'], c['start']))
            sentence.update(review_candidates=review_candidates[:5], excluded_candidates=excluded_candidates)
        sentences.append(sentence)
    return dict(version=1, method=method, context_revision=context,
                sentences=sentences, selections={})


def _part_text(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False)


@lru_cache(maxsize=4)
def _expected_book(draft, sources_text, title, method):
    """(text of each rebuilt part, allowed choices per sentence). The search is pure but takes about half a second
    on a full post, and one screen rerun validates the same book several times (each recovery autosave does it
    three times): rebuild once per exact input. The given book is never cached or trusted."""
    expected = build_candidates(draft, json.loads(sources_text), title, method=method)
    return ({key: _part_text(value) for key, value in expected.items() if key != 'selections'},
            {s['sentence_id']: frozenset(c['candidate_id'] for c in s['candidates']) for s in expected['sentences']})


def validate_book(book, draft, sources, title=''):
    if type(book) is not dict or set(book) - {'auto_links'} != {'version', 'method', 'context_revision', 'sentences', 'selections'}:
        raise ValueError('근거 후보 구조가 올바르지 않습니다.')
    if type(book['version']) is not int or type(book['selections']) is not dict:
        raise ValueError('근거 후보 버전 또는 선택 구조가 올바르지 않습니다.')
    if any(type(value) is not str for value in (book['method'], draft, title)):
        raise ValueError('근거 후보의 방식·원고·제목 형식이 올바르지 않습니다.')
    validate_sources(sources)
    parts, choices = _expected_book(draft, json.dumps(sources, ensure_ascii=False), title, book['method'])
    if any(_part_text(book[key]) != text for key, text in parts.items()):
        raise ValueError('근거 후보가 현재 원고·자료와 일치하지 않습니다. 후보를 다시 탐색하세요.')
    for sentence_id, candidate_id in book['selections'].items():
        if type(candidate_id) is not str or candidate_id not in choices.get(sentence_id, ()):
            raise ValueError('선택한 근거 후보가 현재 문장에 없습니다.')
    links = book.get('auto_links', {})
    if type(links) is not dict or any(book['selections'].get(key) != value for key, value in links.items()):
        raise ValueError('자동 연결 기록이 현재 근거 선택과 일치하지 않습니다.')
    return book


def select_candidate(book, sentence_id, candidate_id):
    allowed = next((s['candidates'] for s in book['sentences'] if s['sentence_id'] == sentence_id), None)
    if allowed is None or (candidate_id and candidate_id not in {c['candidate_id'] for c in allowed}):
        raise ValueError('현재 문장의 근거 후보만 선택할 수 있습니다.')
    result = deepcopy(book)
    if candidate_id:
        result['selections'][sentence_id] = candidate_id
    else:
        result['selections'].pop(sentence_id, None)
    result.get('auto_links', {}).pop(sentence_id, None)  # a person's choice replaces the automatic link
    if not result.get('auto_links', True):
        result.pop('auto_links')
    return result
