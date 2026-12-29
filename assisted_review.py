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
    read = _read_by_ai(row, option, source)
    for finding in claim_points.compare(claim, excerpt, sources).findings:
        kind, text = finding.point.kind, finding.point.text
        if kind == 'number' and finding.state != 'here' and not _nearby(finding.point, read):
            return f'AI가 근거로 든 구절에 없는 숫자·날짜: {text}'
        if kind == 'target' and finding.state != 'here' and not _whole_source_about(finding.point, excerpt, source):
            return f'AI가 근거로 든 구절에 없는 대상: {text}'
        if kind == 'name' and finding.state in ('missing', 'outside'):
            return f'원문 본문에서 찾지 못한 말: {text}'
    # '오늘'의 '늘'은 늘었다는 말이 아니다. case_evidence의 규칙을 고치면 저장된 근거 묶음과 달라져 작업 파일이 열리지 않는다.
    if not any(direction_agrees(*(re.sub('오늘|하늘', '', text) for text in (claim_core(claim), part))) for part in _parts(claim, excerpt)):
        return '늘었는지 줄었는지, 또는 "않다·제외" 같은 말이 원문 구절과 다름'
    # 앱이 이 문장의 근거로 고르지 않고 보류한 구절. 문장이 구절과 거의 같은 글이면 같은 이야기로 본다.
    if option[3] != 'candidate' and coverage(claim_core(claim), excerpt) < NEAR_COPY:
        return 'AI가 근거로 든 구절이 같은 사업·제도 이야기인지 앱이 확정하지 못함'
    return difference(claim_core(claim), excerpt, source)


def _read_by_ai(row, option, source):
    """AI가 이 구절과 함께 읽은 앞뒤 글까지."""
    sentence = row['sentence']
    candidate = next((c for c in (*sentence.get('candidates', ()), *sentence.get('review_candidates', ())) if c['candidate_id'] == option[0]), None)
    if candidate is None or source is None:
        return option[2]
    radius = subscription_review.RADIUS
    return source['text'][max(0, candidate['start'] - radius):candidate['end'] + radius]


def _nearby(point, read):
    """'제14차'·'40시간' 같은 숫자는 AI가 함께 읽은 바로 앞뒤 글에 있어도 된다. 금액·날짜·비율은 구절 안에 있어야 한다."""
    return (not {q.unit for q in point.value} & {'money', 'date', 'year', '%', '%p'}
            and claim_points.locate(point, read) is not None)


def _parts(claim, excerpt):
    """구절 전체와, 구절이 여러 말을 이어 적었으면 문장과 거의 같은 토막. '…까지 적용되며, 업종별 차등은 없습니다'의 '없'은 앞 토막의 말이 아니다."""
    core = claim_core(claim)
    pieces = re.split(r'(?<=[며고]),\s*|(?<=다)\.\s*|\n+', excerpt)
    return [excerpt, *(piece for piece in pieces if piece and len(pieces) > 1 and coverage(core, piece) >= NEAR_COPY)]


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
