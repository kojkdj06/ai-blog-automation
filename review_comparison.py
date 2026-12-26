"""Read-only projections for comparing current draft sentences with registered evidence."""
import re

from candidate_analysis import categories
from claim_review import check_source_link
from numeric_analysis import numeric_values
from evidence_candidates import context_revision

KINDS = {
    'amount': '금액(원)', 'year': '연도', 'age': '연령(세)', 'date': '기간·날짜',
    'duration': '기간 길이', 'percent': '백분율(%)', 'people': '인원(명)', 'households': '가구 수',
}
HIGHLIGHTS = re.compile(
    r'(?<!\d)\d{4}[-./]\d{1,2}[-./]\d{1,2}(?!\d)|\d[\d,.]*(?:\s*[-./~–]\s*\d+){0,2}\s*(?:만\s*원|천\s*원|원|년|월|일|세|명|가구|개월|%|％)'
    r'|신청\s*(?:대상|자격|기간)|지원\s*(?:대상|기간)|대상|자격|조건|예외|이상|이하|미만|초과|한도'
)


def escape(text):
    """The text as plain characters inside Markdown: source text must not become a link, an image or formatting."""
    return re.sub(r'([\\`*_{}\[\]()#+.!<>|~&$-])', r'\\\1', text)


def highlighted(text):
    parts = []
    cursor = 0
    for match in HIGHLIGHTS.finditer(text):
        # Markdown does not close bold between '%' and a letter ("89%가"), so the sign stays outside.
        value = match[0].rstrip('%％ ')
        parts.extend((escape(text[cursor:match.start()]), '**' + escape(value) + '**'))
        cursor = match.start() + len(value)
    parts.append(escape(text[cursor:]))
    return ''.join(parts)


MARK_COLORS = {'here': 'green', 'listed': 'blue', 'other': 'blue', 'outside': 'orange', 'missing': 'orange'}


def colored(text, state):
    word = escape(text)
    return f':{MARK_COLORS[state]}-background[{"**" + word + "**" if MARK_COLORS[state] == "orange" else word}]'


def marked(text, marks):
    """highlighted()에 확인할 말의 바탕색을 더한다. marks는 (시작, 끝, claim_points 상태). 겹치면 앞의 것만 칠한다."""
    parts, cursor = [], 0
    for start, end, state in sorted(marks):
        if start < cursor or start >= end:
            continue
        parts.append(highlighted(text[cursor:start]))
        parts.append(colored(text[start:end], state))
        cursor = end
    parts.append(highlighted(text[cursor:]))
    return ''.join(parts)


def sentence_priority(sentence, selections):
    if any(row.get('numeric_review', {}).get('status') == 'suspected_mismatch'
           for row in sentence['candidates'] + sentence.get('review_candidates', [])):
        return 0, '불일치 의심'
    if not sentence['candidates']:
        return 1, '선택 가능한 근거 부족'
    if sentence['sentence_id'] not in selections:
        return 2, '근거 미선택'
    return 3, '근거 선택됨 · 사람 확인 필요'


def selected_pairs(state):
    draft = state.get('draft', '')
    sources = state.get('manual_sources', [])
    book = state.get('evidence_candidates')
    if not book or book['context_revision'] != context_revision(draft, sources, state.get('draft_title', '')):
        return [], None
    pairs = []
    for sentence in book['sentences']:
        selected = book['selections'].get(sentence['sentence_id'])
        for candidate in sentence['candidates']:
            if candidate['candidate_id'] == selected:
                if (draft[sentence['start']:sentence['end']] == sentence['text']
                        and candidate.get('classification', {}).get('status', 'related') == 'related'
                        and check_source_link(candidate, sources)['status'] == 'linked'):
                    pairs.append((sentence, candidate))
                break
    return pairs, len(book['sentences'])


def auto_pairs(state):
    """(sentence_id, candidate_id) pairs the app linked automatically and a person has not changed."""
    book = state.get('evidence_candidates') or {}
    return {(sid, cid) for sid, cid in (book.get('auto_links') or {}).items()
            if book.get('selections', {}).get(sid) == cid}


def comparison_topics(text):
    """Classify text for display independently of candidate selection and approval."""
    kinds = numeric_values(text).keys()
    named = categories(text)
    topics = set()
    if kinds & {'amount', 'people', 'households', 'percent'} or 'amount' in named:
        topics.add('numbers')
    if kinds & {'year', 'date', 'duration'} or named & {'application_period', 'support_period'}:
        topics.add('dates')
    if 'age' in kinds or 'target' in named or re.search(
            r'자격|조건|예외|제외|중복\s*(?:수혜|지원)|수혜자|거주|미취업', text):
        topics.add('scope')
    return topics


def card_evidence(pairs, local, opinions, sources):
    grouped = {item: [] for item in ('source', 'numbers', 'dates', 'scope', 'conflicts')}
    grouped['source'] = pairs
    for sentence, candidate in pairs:
        for item in comparison_topics(sentence['text']) & comparison_topics(candidate['excerpt']):
            grouped[item].append((sentence, candidate))

    # Conflict references are scoped to their original sentence and candidate pair.
    # A conflict is shown for review without promoting either source to selected evidence.
    index = {}
    conflicts = []
    for row in local['sentences'] if local else ():
        sid = row['sentence_id']
        for entry in row['candidates']:
            candidate = entry['candidate']
            index[sid, candidate['candidate_id']] = (row, candidate)
        conflicts.extend((sid, *entry['candidate_ids']) for entry in row['source_conflicts'])
    conflicts.extend((sid, *evidence) for (sid, evidence), outcome in (opinions or {}).items()
                     if outcome == 'potential_conflict')
    seen = set()
    for sid, first, second in conflicts:
        key = (sid, *sorted((first, second)))
        if key in seen or (sid, first) not in index or (sid, second) not in index:
            continue
        sentence, left = index[sid, first]
        _, right = index[sid, second]
        if all(check_source_link(candidate, sources)['status'] == 'linked' for candidate in (left, right)):
            grouped['conflicts'].append((sentence, left, right))
            seen.add(key)
    return grouped


def render_pair(claim, excerpt, *, labels=('원고', '등록 원문 발췌'), source_first=False, claim_marks=(), excerpt_marks=()):
    import streamlit as st

    if source_first:
        # 원문(근거) → 원고(확인할 문장) 순서. 사람이 원문을 먼저 읽고 원고와 맞는지 보게 한다.
        left, middle, right = st.columns([10, 1, 10])
        with left:
            st.markdown('**' + labels[1] + '**')
            st.markdown(marked(excerpt, excerpt_marks))
        with middle:
            st.markdown('**→**')
        with right:
            st.markdown('**' + labels[0] + '**')
            st.markdown(marked(claim, claim_marks))
        return
    left, right = st.columns(2)
    with left:
        st.markdown('**' + labels[0] + '**')
        st.markdown(highlighted(claim))
    with right:
        st.markdown('**' + labels[1] + '**')
        st.markdown(highlighted(excerpt))


def render_source(source, number):
    import streamlit as st

    st.text(f'자료 {number} · ' + source['title'])
    st.text('출처: ' + source['publisher'])
    st.caption('발행일: ' + (source['published_at'] or '미입력'))
    if source['url']:
        st.link_button('원문 링크 열기', source['url'], key='compare_link_' + source['source_id'],
                       help='등록한 링크를 브라우저에서 직접 엽니다.')
    else:
        st.caption('등록된 원문 링크 없음')
    with st.expander('등록 원문 전체 보기', expanded=False):
        st.text(source['text'])
