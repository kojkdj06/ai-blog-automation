"""AI 대조를 통과한 문장을 사람이 버튼 한 번으로 '일치' 처리하는 규칙과 화면 (12/26 koj 선택 "AI 통과분은 한 번에").

- 통과 = 구독 AI(subscription_review)가 문제를 찾지 못했고, 앱의 규칙 점검(app_reason)도 모두 지난 문장.
  AI 의견이 없거나(실패·형식 오류·보낼 수 없음) 하나라도 걸리면 묶음에 넣지 않고 사람이 문장마다 본다.
- 사람이 한 번이라도 '수정 필요'로 판정한 문장은 글이 바뀌거나 사람이 '일치'로 고칠 때까지 묶음에 넣지 않는다.
- 사람이 버튼을 눌러야 판정이 된다. 자동으로 통과시키지 않고, 이미 사람이 판정한 문장은 건드리지 않는다.
- 판정·기록은 simple_review가 하고, 직접 대조한 문장과 구분해 남긴다. 외부 호출 없음.
"""
from collections import namedtuple
import re

import claim_points
from case_evidence import cited_sources, claim_core, coverage, direction_agrees
from final_review import FIXED
from final_review_display import compare_claim
from review_comparison import escape
from review_scope import doubted_texts
import subscription_review
from subscription_review import Note
from wording_check import difference

# ready: {sentence_id: option_id} 한 번에 처리할 문장과 근거 구절 / notes: {sentence_id: 직접 봐야 하는 이유(Note)}
Checked = namedtuple('Checked', 'ready notes')
SHOW = 'simple_show_assisted'
PLACE = 14  # 값의 자리를 견줄 때 보는 앞뒤 글자 수
TOO_CLOSE = 0.05  # 비슷한 정도의 차이가 이보다 작으면 어느 토막 이야기인지 가리지 못한 것으로 보고 모두 맞아야 한다
LINKING = frozenset('또한 그리고 하지만 특히 한편 아울러 이처럼 따라서 통해 위해 대해 대한 위한 따라 따른 관한 의한'.split())  # 뜻을 바꾸지 않는 이음말
NEAR_COPY = 0.7  # 원고 문장의 글자쌍이 이만큼 구절에 있으면 거의 같은 글로 본다


def app_reason(row, option, sources):
    """AI가 뒷받침한다고 본 구절을 앱 규칙으로 다시 본다. 걸리면 이유, 문제없으면 ''."""
    claim, excerpt = row['sentence']['text'], option[2]
    if compare_claim(claim, excerpt)[0] == 'different_values':
        return '앱이 원고와 원문의 값 차이를 감지함'
    source = next((s for s in sources if s['source_id'] == option[4]), None)
    cited = cited_sources(claim)
    if cited and option[4].casefold() not in cited:
        return '문장이 인용한 자료가 아닌 다른 자료에서 근거를 찾음'
    for finding in claim_points.compare(claim, excerpt, sources).findings:
        kind, text = finding.point.kind, finding.point.text
        if kind == 'number' and finding.state != 'here':
            return f'AI가 근거로 든 구절에 없는 숫자·날짜: {text}'
        if kind == 'target' and finding.state != 'here' and not _whole_source_about(finding.point, excerpt, source):
            return f'AI가 근거로 든 구절에 없는 대상: {text}'
        if kind == 'name' and finding.state in ('missing', 'outside'):
            return f'원문 본문에서 찾지 못한 말: {text}'
    moved = _in_another_place(claim_core(claim), excerpt)
    if moved:
        return f'구절에 비슷한 값이 여럿이라 이 값의 자리가 맞는지 앱이 확인하지 못함: {moved}'
    # '오늘'의 '늘'은 늘었다는 말이 아니다. case_evidence의 규칙을 고치면 저장된 근거 묶음과 달라져 작업 파일이 열리지 않는다.
    if not all(direction_agrees(*(re.sub('오늘|하늘', '', text) for text in (claim_core(claim), part))) for part in closest_parts(claim, excerpt)):
        return '늘었는지 줄었는지, 또는 "않다·제외" 같은 말이 원문 구절과 다름'
    # 앱이 이 문장의 근거로 고르지 않고 보류한 구절. 문장이 구절과 거의 같은 글이면 같은 이야기로 본다.
    if option[3] != 'candidate':
        if coverage(claim_core(claim), excerpt) < NEAR_COPY:
            return 'AI가 근거로 든 구절이 같은 사업·제도 이야기인지 앱이 확정하지 못함'
        # 한 낱말만 달라도('과태료'와 '벌금') 다른 말이 될 수 있다.
        absent = [point.text for point in claim_points.points(claim_core(claim)) if point.kind == 'word' and not claim_points.locate(point, excerpt)]
        absent = absent or _absent_words(claim_core(claim), excerpt)
        if absent:
            return f'AI가 근거로 든 구절에 없는 말: {absent[0]}'
    return difference(claim_core(claim), excerpt, source)


def _absent_words(claim, excerpt):
    """마지막 풀이말을 뺀 문장의 낱말 중 구절에 없는 것. claim_points는 '고등학생'을 '학생'으로만 보고 '기존·우선' 같은 흔한 말은 건너뛰므로 따로 본다.

    구절의 낱말이 그 말로 시작해야 있는 것으로 본다('초등학생'에 '학생'이 들어 있어도 같은 대상이 아니다). 띄어쓰기는 무시한다."""
    values = [(q.start, q.end) for q in claim_points.quantities(claim) if q.unit]  # 단위가 있는 값은 위에서 값으로 견주었다
    words = [m for m in re.finditer('[가-힣A-Za-z0-9]{2,}', claim)][:-1]
    starts = [claim_points._squash(excerpt[m.start():]) for m in re.finditer('[가-힣A-Za-z0-9]+', excerpt)]
    absent = []
    for match in words:
        word = match[0]
        if word in LINKING or any(start < match.end() and match.start() < end for start, end in values):
            continue
        noun = claim_points._VERB_NOUN.match(word)
        # '높은'과 '높아'처럼 꼴이 바뀌는 풀이말은 첫 글자만 견준다.
        stem = noun[1] if noun else word[0] if claim_points._PREDICATE.search(word) else claim_points._strip_josa(word)
        if not any(rest.startswith(stem.casefold()) for rest in starts):
            absent.append(word)
    return absent


def _in_another_place(claim, excerpt):
    """구절에 같은 종류의 다른 값이 있을 때, 문장의 값이 구절에서도 같은 자리(앞뒤 말)에 있는지 본다. 아니거나 가릴 수 없으면 그 값.

    '최저시급은 10,700원, 환산 시급은 12,840원'에서 '환산 시급은 10,700원'이라고 쓰면 값은 구절에 있어도 자리가 다르다."""
    def spans(text):
        found = {}
        for quantity in claim_points.quantities(text):
            found.setdefault((quantity.start, quantity.end), []).append(quantity)
        return found

    there = spans(excerpt)
    for (start, end), values in spans(claim).items():
        same, other = [], []
        for (left, right), group in there.items():
            if values[0].unit in {q.unit for q in group}:
                agrees = all(any(claim_points._same_quantity(v, q) for q in group) for v in values)
                (same if agrees else other).append(_place_likeness((claim[:start], claim[end:]), (excerpt[:left], excerpt[right:])))
        if same and other and (max(same)[0] <= max(other)[0]
                               or max(n for _, n in other) >= max(n for _, n in same) + 2):  # 바로 앞의 이름('최저시급은')이 다른 값의 것이다
            return claim[start:end]
    return ''


def _place_likeness(first, second):
    """(값의 앞뒤 글이 얼마나 같은지, 값 바로 앞에서 이어서 같은 글자 수). 값에 바로 붙은 말이 이어서 같을수록 크다."""
    squash = lambda text: re.sub(r'[^가-힣A-Za-z0-9%]', '', text)
    ends = [_range_end(*sides) for sides in (first, second)]
    total, runs = PLACE if ends[0] and ends[0] == ends[1] else 0, []
    for a, b in ((squash(first[0])[::-1], squash(second[0])[::-1]), (squash(first[1]), squash(second[1]))):
        a, b = a[:PLACE], b[:PLACE]
        joined = next((n for n, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
        runs.append(joined)
        total += joined + len({a[i:i + 2] for i in range(len(a) - 1)} & {b[i:i + 2] for i in range(len(b) - 1)})
    return total, runs[0]


def _range_end(before, after):
    """값이 기간의 시작('부터', '~' 앞)인지 끝('까지', '~' 뒤)인지. 모르면 ''."""
    if re.match(r'\.?\s*(?:\([월화수목금토일]\))?\s*(?:까지|이내)', after) or re.search(r'(?:부터|[~∼〜])\s*$', before):
        return 'end'
    return 'start' if re.match(r'\.?\s*(?:\([월화수목금토일]\))?\s*(?:부터|[~∼〜])', after) else ''


def closest_parts(claim, excerpt):
    """방향을 견줄 글: 구절에서 문장과 가장 비슷한 토막(비슷한 정도를 가리기 어려우면 여럿), 거의 같은 토막이 없으면 구절 전체. '…까지 적용되며, 업종별 차등은 없습니다'의 '없'은 앞 토막의 말이 아니다."""
    core = claim_core(claim)
    pieces = re.split(r'(?<=[며고]),\s*|(?<=다)\.\s*|\n+', excerpt)
    likeness = [(coverage(core, piece), piece) for piece in pieces if piece]
    best = max((score for score, _ in likeness), default=0)
    # '서울 청년은 신청할 수 있으며, 부산 청년은 신청할 수 없습니다'에서 부산 이야기를 서울 토막과 견주면 뒤집힌 문장이 통과한다.
    return [piece for score, piece in likeness if score >= best - TOO_CLOSE] if best >= NEAR_COPY else [excerpt]


def _whole_source_about(target, excerpt, source):
    """자료 전체가 그 대상 이야기인지('청년 월세 지원사업 공고'). 구절에 다른 대상이 나오면 그 구절은 믿지 않는다."""
    return bool(source and re.search(target.value, source['title'])
                and not any(point.kind == 'target' for point in claim_points.points(excerpt)))


def fixed_ids(state, rows):
    """사람이 전에 '수정 필요'로 판정했고 글이 그대로인 문장. AI에도 다시 보내지 않는다."""
    return {row['sentence']['sentence_id'] for row in rows if row['sentence']['text'] in state.get(FIXED, ())}


def check(state, rows, judged):
    """지금 원고·자료·의견으로 다시 계산한 통과 문장과, AI 답이 있는데 통과하지 못한 문장의 이유."""
    ready, notes = {}, {}
    provider = subscription_review.active_provider()
    if provider is None:
        return Checked(ready, notes)
    items = subscription_review.opinions(state, provider)['items']
    sources, doubted, fixed = state.get('manual_sources', []), doubted_texts(state), fixed_ids(state, rows)
    for row in rows:
        sid = row['sentence']['sentence_id']
        item = items.get(sid)
        if sid in fixed and sid not in judged:
            notes[sid] = Note('전에 "수정 필요"로 판정한 문장이라 묶음에 넣지 않았습니다. 직접 봐야 합니다.', '')
            continue
        if item is None:
            continue
        note = subscription_review.attention_note(item)
        if not note and (row['findings'] or row['sentence']['text'] in doubted):
            note = _app_note('앱이나 다른 AI 검토가 감지한 의심 사항이 있음')
        if not note:
            supported = [e['candidate_id'] for e in subscription_review.verdict(item)['shown']]
            supported.sort(key=lambda cid: cid != row['selected'])  # 앱이 고른 근거를 먼저 쓴다
            options = {o[0]: o for o in row['options']}
            reasons = {cid: app_reason(row, options[cid], sources) for cid in supported if cid in options}
            passed = next((cid for cid, why in reasons.items() if not why), None)
            if passed is None:
                note = _app_note(next(iter(reasons.values()), 'AI가 근거로 든 구절이 지금 화면의 원문 구절에 없음'))
            elif sid not in judged and sid not in fixed:
                ready[sid] = passed
        if note:
            notes[sid] = note
    return Checked(ready, notes)


def _app_note(reason):
    return Note('AI는 문제를 찾지 못했지만 앱 점검에 걸려 직접 봐야 합니다.', reason)


def _pairs(state, rows, options):
    """훑어보기용 짧은 목록: 문장마다 원고와 근거 구절."""
    from simple_review import short_citations
    lines = []
    for row in rows:
        chosen = next(o for o in row['options'] if o[0] == options[row['sentence']['sentence_id']])
        claim = short_citations(row['sentence']['text'], (), state.get('manual_sources', []))[0]
        lines.append(f'**문장 {row["number"]}**  \n원고 · {escape(" ".join(claim.split()))}  \n'
                     f'원문 · {escape(" ".join(chosen[2].split())) or "원문 전체"}')
    return '\n\n'.join(lines)


def render_passed(state, rows, judged, assisted, checked, *, guard, accept, undo, blocked, conflicts=False, conflicts_done=False):
    """통과 문장 묶음 버튼과 훑어보기. 아래 목록에서 숨길 문장 ID를 돌려준다.

    assisted는 이미 한 번에 처리한 문장 ID, accept(ready)·undo()는 simple_review의 기록 함수, blocked는 아직 누르면 안 되는 이유(없으면 ''),
    conflicts는 '상충 없음'도 함께 처리할지, conflicts_done은 이미 그렇게 처리했는지."""
    import streamlit as st
    from workspace_ui import widget_key

    accepted = {sid: judged[sid][0] for sid in assisted if sid in judged}
    options = {**accepted, **checked.ready}
    shown = [row for row in rows if row['sentence']['sentence_id'] in options]
    if not shown:
        return set()
    with st.container(border=True):
        if checked.ready:
            st.markdown(f'**AI 통과 문장 {len(checked.ready)}개** · Claude와 앱 점검이 모두 문제를 찾지 못했습니다.')
            if blocked:
                st.warning(blocked)
            else:
                st.caption('문장을 고치면 AI 의견이 지워지니 이 버튼을 먼저 누르세요. AI도 틀릴 수 있으니 게시 전에 원고 전체를 한 번 읽어 주세요.')
                st.button(f'AI 통과 문장 {len(checked.ready)}개 ' + ('모두 일치 · 상충 없음으로 처리' if conflicts else '모두 일치로 처리'), key=widget_key(state, 'simple_accept_assisted'),
                          type='primary', on_click=guard(accept, dict(checked.ready)))
        if accepted:
            line = st.container(horizontal=True, vertical_alignment='center')
            line.markdown(f'AI 통과 문장 {len(accepted)}개를 "일치"로'
                          + (', 자료 간 상충은 "상충 없음"으로' if conflicts_done else '') + ' 처리했습니다.')
            line.button('되돌리기', key=widget_key(state, 'simple_undo_assisted'), on_click=guard(undo))
        with st.expander(f'AI 통과 문장 {len(shown)}개 훑어보기'):
            st.markdown(_pairs(state, shown, options))
        everything = st.toggle('이 문장들도 아래 목록에 펼치기', key=widget_key(state, SHOW),
                               help='한 문장만 "수정 필요"로 바꾸거나 고치고 싶을 때 켭니다.')
    return set() if everything else set(options)
