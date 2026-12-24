"""One-screen summary of the automatic local checks (evidence search, 4A local review, repeated or differing text).

Reads results the app already computed locally. It decides nothing and verifies no facts: it only
points at the sentences a person should look at during the final review.
"""
from collections import Counter
import re

from candidate_analysis import missing_schedule_dates, numeric_values
from case_evidence import is_heading_line
from evidence_candidates import spans
from review_comparison import KINDS

MISMATCH = '수치·날짜 불일치 의심'
NO_EVIDENCE = '근거 후보 없음'
UNLINKED = '근거 연결 안 됨'
CONFLICT = '자료 간 수치 충돌 의심'
UNCLEAR = '관련성 불명확한 보류 후보'
SNIPPET = 90


def _values(text):
    values = {key: set(items) for key, items in numeric_values(text).items()}
    for year, month, day in re.findall(r'(?<!\d)(\d{4})[-./](\d{1,2})[-./](\d{1,2})(?!\d)', text):
        values.setdefault('year', set()).add(year)
        values.setdefault('date', set()).add(f'{int(month)}월{int(day)}일')
    for percent in re.findall(r'(?<![\d.])\d+(?:\.\d+)?(?=\s*[%％])', text):
        values.setdefault('percent', set()).add(percent.rstrip('0').rstrip('.') if '.' in percent else percent)
    return values


def diagnose(title, draft):
    """Sentences repeated word for word, and numbers or dates where the title disagrees with the body."""
    counts = Counter(' '.join(text.split()) for _, _, text in spans(draft))
    body = _values(draft)
    return dict(duplicates=[text for text, count in counts.items() if count > 1],
                differences={key: (sorted(values - body[key]), sorted(body[key]))
                             for key, values in _values(title).items() if body.get(key) and values - body[key]})


def _mismatch(sentence):
    return any(candidate['numeric_review']['status'] == 'suspected_mismatch'
               or any(context['numeric_review']['status'] == 'suspected_mismatch' for context in candidate['contexts'])
               for candidate in sentence['candidates'])


def build(review, *, title='', draft='', topic='', sources=(), book=None, commentary=frozenset()):
    """Summary dict for a 4A local review result, or None when there is no current review.

    With `book` (the current evidence candidates) "linked" means a selected evidence candidate, automatic or
    not; `commentary` holds the start offsets of sentences a person confirmed as commentary.
    """
    if not review:
        return None
    sentences = review['sentences']
    attention = []
    with_evidence = mismatches = headings = confirmed = 0
    selected = set(book['selections']) if book else None
    automatic = set(book.get('auto_links', {})) if book else set()
    auto_count = 0
    for number, sentence in enumerate(sentences, 1):
        if is_heading_line(sentence['text']):
            headings += 1  # a subheading line is structure, not a claim
            continue
        if sentence['start'] in commentary:
            confirmed += 1
            continue
        reasons = []
        linked = sentence['sentence_id'] in selected if selected is not None else bool(sentence['candidates'])
        if linked:
            with_evidence += 1
            auto_count += sentence['sentence_id'] in automatic
        else:
            reasons.append(UNLINKED if selected is not None else NO_EVIDENCE)
        if _mismatch(sentence):
            mismatches += 1
            reasons.append(MISMATCH)
        if sentence['source_conflicts']:
            reasons.append(CONFLICT)
        if not linked and any(candidate['candidate'].get('classification', {}).get('status') == 'review_only'
                              for candidate in sentence['candidates']):
            reasons.append(UNCLEAR)
        if reasons:
            text = ' '.join(sentence['text'].split())
            attention.append(dict(number=number, text=text if len(text) <= SNIPPET else text[:SNIPPET] + '…',
                                  reasons=reasons))
    diagnostics = diagnose(title, draft)
    warnings = []
    if diagnostics['duplicates']:
        warnings.append(f"같은 문장이 반복됩니다 ({len(diagnostics['duplicates'])}종)")
    for key in diagnostics['differences']:
        warnings.append('제목과 본문의 수치·날짜가 다릅니다: ' + KINDS[key])
    missing = missing_schedule_dates(topic, draft, list(sources))
    if missing:
        warnings.append(f'일정 관련 원문의 날짜 {len(missing)}개가 원고에 없습니다')
    count = len(sentences) - headings - confirmed
    return dict(sentences=count, with_evidence=with_evidence, auto_linked=auto_count, commentary=confirmed,
                without_evidence=count - with_evidence, mismatches=mismatches,
                quality_warnings=warnings, attention=attention)
