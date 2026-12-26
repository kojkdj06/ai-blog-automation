"""Conservative surface matching for case/statistics articles, and automatic evidence links.

Not fact verification. A draft sentence is linked to a registered passage only when the sentence cites
that source, the wording overlaps strongly, every number and date of the sentence appears in the passage
and no negation or direction word flips. Anything unclear stays unlinked for a person to decide.
"""
from copy import deepcopy
import re

from candidate_analysis import categories, keywords

COVERAGE = 0.45       # share of the sentence's character pairs found in the passage
SHARED_WORDS = 3      # content words in common
MARGIN = 0.1          # two sources this close in score make a link ambiguous
CASE_REASON = '사례·통계 글: 문장과 원문 구절의 표현이 크게 겹치고 수치가 원문에 그대로 있습니다. 사실 검증은 아닙니다.'
IDENTITY_REASON = '명칭 생략·약칭·표기 차이로 동일성을 확정할 수 없습니다.'

MARKER = re.compile(r'\[자료 ID:\s*([^\]\r\n]*)\]')


def cited_sources(text):
    """문장이 [자료 ID: …]로 인용한 자료 ID들(소문자)."""
    return {part.strip().casefold() for ids in MARKER.findall(text) for part in re.split(r'[,;]', ids) if part.strip()}


_NUMBER = re.compile(r'(\d[\d,]*(?:\.\d+)?)\s*(%|％|[가-힣])?')
_NEGATION = re.compile(r'않|없|아니|아닙|못\s*[하했]|불가|제외|금지|반대')
_UP = re.compile(r'증가|(?<![오하])늘|확대|상승|높아|높은|올라|커졌|급증')
_DOWN = re.compile(r'감소|줄|축소|하락|낮아|낮은|내려|작아|단축|급감')
_PARTICLE = re.compile(r'(?:은|는|에서는|에서|에는|이|가)$')


def split_inline_heading(text):
    """('heading', 'rest') for text that starts with "## " and has no line break after the heading.

    The heading ends before the first word (third word or later) that carries a subject/topic particle,
    e.g. "## 서울시의 AI 활용 사례 서울시에서는 ..." -> ("서울시의 AI 활용 사례", "서울시에서는 ...").
    Returns ('', text) when no split point is found.
    """
    if not text.startswith('## '):
        return '', text
    words = text[3:].split(' ')
    for index in range(2, min(len(words), 14)):
        word = words[index]
        if len(word) >= 3 and _PARTICLE.search(word):
            return ' '.join(words[:index]), ' '.join(words[index:])
    return '', text


def is_heading_line(text):
    """A "## " line that is only a subheading (no digits, no citation, no sentence after it)."""
    text = ' '.join(text.split())
    return (text.startswith('## ') and len(text) > 3 and not re.search(r'\d|\[자료 ID', text)
            and not split_inline_heading(text)[0])


def claim_core(text):
    """The factual part of a draft sentence: no citation marker, no inline heading."""
    heading, rest = split_inline_heading(' '.join(MARKER.sub(' ', text).split()))
    return rest if heading else ' '.join(MARKER.sub(' ', text).split()).removeprefix('## ')


def _pairs(text):
    text = re.sub(r'[^가-힣A-Za-z0-9%]', '', text.casefold())
    return {text[i:i + 2] for i in range(len(text) - 1)}


def coverage(claim, excerpt):
    claim_pairs = _pairs(claim)
    return len(claim_pairs & _pairs(excerpt)) / len(claim_pairs) if claim_pairs else 0.0


def number_tokens(text):
    return {(number.replace(',', ''), (unit or '').replace('％', '%')) for number, unit in _NUMBER.findall(text)}


def numbers_present(claim, excerpt):
    """Every number (with its unit) of the claim occurs in the excerpt."""
    available = number_tokens(excerpt)
    for number, unit in number_tokens(claim):
        if not any(number == other and (not unit or not other_unit or unit == other_unit)
                   for other, other_unit in available):
            return False
    return True


def direction_agrees(claim, excerpt):
    if bool(_NEGATION.search(claim)) != bool(_NEGATION.search(excerpt)):
        return False
    for flag_claim, flag_excerpt in ((_UP, _DOWN), (_DOWN, _UP)):
        if flag_claim.search(claim) and not flag_excerpt.search(claim) and (
                flag_excerpt.search(excerpt) and not flag_claim.search(excerpt)):
            return False
    return True


def falls(text):
    """줄었다고 말하는 글인지."""
    return bool(_DOWN.search(text))


def assess(claim_text, excerpt):
    claim = claim_core(claim_text)
    score = coverage(claim, excerpt)
    shared = len(keywords(claim) & keywords(excerpt))
    return dict(coverage=round(score, 3), shared=shared, numbers=numbers_present(claim, excerpt),
                direction=direction_agrees(claim, excerpt),
                ok=bool(claim) and score >= COVERAGE and shared >= SHARED_WORDS
                and numbers_present(claim, excerpt) and direction_agrees(claim, excerpt))


def case_related(claim_text, excerpt):
    """Relevance for case/statistics text: only when neither side is about eligibility, periods or amounts."""
    claim = claim_core(claim_text)
    if categories(claim) or categories(excerpt):
        return False
    return assess(claim_text, excerpt)['ok']


def auto_link(book):
    """Copy of `book` with strongly matching, cited sentences selected and recorded in `auto_links`.

    A sentence that already has a selection (a person's or an earlier one) is never touched. Only candidates
    of a source the sentence cites are considered; two sources with close scores leave the sentence unlinked.
    """
    result = deepcopy(book)
    links = dict(result.get('auto_links', {}))
    for sentence in result['sentences']:
        sid = sentence['sentence_id']
        cited = {part.strip() for ids in MARKER.findall(sentence['text']) for part in re.split(r'[,;]', ids)}
        if sid in result['selections'] or not cited:
            continue
        scored = []
        for candidate in sentence['candidates']:
            if (candidate['source_id'] not in cited
                    or candidate.get('classification', {}).get('status', 'related') != 'related'
                    or candidate.get('numeric_review', {}).get('status') == 'suspected_mismatch'):
                continue
            verdict = assess(sentence['text'], candidate['excerpt'])
            if verdict['ok']:
                scored.append((verdict['coverage'], candidate))
        if not scored:
            continue
        scored.sort(key=lambda row: (-row[0], row[1]['start']))
        best_score, best = scored[0]
        if any(other['source_id'] != best['source_id'] and best_score - score < MARGIN
               for score, other in scored[1:]):
            continue
        result['selections'][sid] = best['candidate_id']
        links[sid] = best['candidate_id']
    if links:
        result['auto_links'] = links
    return result
