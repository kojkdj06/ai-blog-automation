"""Local sentence scope for editorial review, bound to the current work session."""
from dataclasses import dataclass, field
import re
from uuid import uuid4

from case_evidence import is_heading_line
from evidence_candidates import context_revision, spans
from recovery_restore import restore_incomplete
from review_comparison import comparison_topics
from review_scope_records import HISTORY, MAX_RECORDS, MAX_SENTENCE, MAX_REASON

STATE = 'review_scope_session'
LABELS = {'claim': '검증할 사실 주장', 'transition': '안내·전환', 'uncertain': '판단 불확실',
          'commentary': '해설·의견(사실 주장 아님)'}
TRANSITION = re.compile(
    r'(?:(?:아래|다음)\s*(?:내용|항목)을\s*(?:차례대로\s*)?살펴봅니다|'
    r'참여를 생각하는 독자를 위한 안내입니다|(?:신청 )?일정을 미리 챙겨 두세요|'
    r'자세한 (?:사항|내용)은 (?:등록 |공식 )?(?:공고를|안내문을) 확인하세요|'
    r'이 글은 (?:신청 전 )?참고용입니다|읽어 주셔서 감사합니다|'
    r'아래에서 주요 내용을 살펴보겠습니다|신청 전 안내\s*사항을 확인해\s*주세요)[.!。！]?'
)

# Whole neutral phrasing only. An unfamiliar sentence remains in scope even if
# the user considers it editorial; arbitrary prose cannot be proven non-factual.
USER_TRANSITION = re.compile(
    r'(?:(?:함께|차근차근)\s*(?:내용을\s*)?살펴볼까요|'
    r'정리한 (?:내용|사항)을 참고하시기 바랍니다|'
    r'(?:이어서|마지막으로)\s*(?:다음 )?(?:내용|항목)을 살펴보겠습니다|'
    r'필요한 안내를 천천히 읽어 보세요)[.!?。！？]?'
)


@dataclass(frozen=True)
class Scope:
    revision: tuple
    epoch: str
    overrides: dict = field(default_factory=dict)
    modified: bool = False


def scope_revision(state):
    """The work and content (draft, title, registered sources) that sentence scope decisions belong to."""
    return (state.get('active_work_id'), context_revision(
        state.get('draft', ''), state.get('manual_sources', []), state.get('draft_title', '')))


def synchronize_scope(state):
    revision = scope_revision(state)
    current = state.get(STATE)
    if current is None or current.revision != revision:
        if current and current.modified:
            state.update(approval=False, approved_version='', checked=None, publication_ready=False)
        current = Scope(revision, str(uuid4()))
        state[STATE] = current
    return current


def classify(sentence):
    if is_heading_line(sentence):
        return 'transition', '소제목 줄은 사실 주장이 아닌 글의 구조입니다.'
    if TRANSITION.fullmatch(sentence.strip()):
        return 'transition', '전체 문장이 안내·전환으로 한정되며 독립적인 사실 주장이 없습니다.'
    if comparison_topics(sentence) or re.search(r'\d|지급|제공|지원받|모집|선정|신청\s*방법', sentence):
        return 'claim', '수치·조건·지급·신청 등 확인이 필요한 표현을 포함합니다.'
    return 'uncertain', '단순 안내로 확정할 수 없어 검증 범위에 포함합니다.'


def scope_binding(state):
    current = state.get(STATE)
    return current.epoch if current and current.modified else None


COMMENTARY_REASON = '사람이 인용·수치·고유명 없는 해설·의견 문장으로 확인했습니다.'


def can_confirm_commentary(text):
    """Only a sentence without any citation marker, digit, quoted name or detectable fact topic."""
    text = text.strip()
    return bool(text) and not re.search(r'\d|\[자료 ID|[「『“"\'#]', text) and not comparison_topics(text)


def doubted_texts(state):
    """Sentences the AI comparison found to contradict a source or drop a condition: a person judges them with the
    doubt in view, never as commentary only. Too little evidence is what one expects of real commentary."""
    # final_review.DOUBTS; that module imports this one.
    return {text for (text, _), outcome in (state.get('final_review_ai_doubts') or {}).items()
            if outcome in ('contradicts_in_context', 'omits_qualifications')}


def commentary_candidates(state, sentences):
    """(start, text) of sentences that are in scope, unlinked and eligible for a one-click commentary check."""
    selected = set((state.get('evidence_candidates') or {}).get('selections', {}))
    book = {row['start']: row for row in (state.get('evidence_candidates') or {}).get('sentences', ())}
    doubted = doubted_texts(state)
    return [(start, text) for start, _, text in sentences
            if text not in doubted and can_confirm_commentary(text)
            and sentence_scope(state, start, text)[0] in ('claim', 'uncertain')
            and not (book.get(start) and book[start]['sentence_id'] in selected)]


def confirm_commentary(state, starts):
    """Record the person's explicit decision for the listed sentences. Returns how many were recorded."""
    done = 0
    for start in starts:
        current = synchronize_scope(state)
        if set_scope(state, current.epoch, start, 'commentary', COMMENTARY_REASON):
            done += 1
    return done


def can_confirm_transition(text):
    return bool(TRANSITION.fullmatch(text.strip()) or USER_TRANSITION.fullmatch(text.strip()))


def allowed_scope(outcome, text):
    """Whether a person may give this sentence that scope (leaving the fact check has its own strict rules)."""
    if outcome == 'commentary':
        return can_confirm_commentary(text)
    if outcome == 'transition':
        return can_confirm_transition(text)
    return outcome in ('claim', 'uncertain')


def sentence_scope(state, start, text):
    automatic, reason = classify(text)
    current = state.get(STATE)
    override = current.overrides.get(start) if current else None
    if override and allowed_scope(override[0], text):
        return override
    return automatic, reason


def set_scope(state, epoch, start, outcome, reason=''):
    if restore_incomplete(state):
        return False
    current = synchronize_scope(state)
    if (current.epoch != epoch or outcome not in (None, 'claim', 'uncertain', 'transition', 'commentary')
            or type(start) is not int or type(reason) is not str):
        return False
    sentence = next((text for position, _, text in spans(state.get('draft', '')) if position == start), None)
    reason = reason.strip()
    if (sentence is None or len(reason) > MAX_REASON
            or (outcome == 'transition' and (not reason or not can_confirm_transition(sentence)))
            or (outcome == 'commentary' and (not reason or not can_confirm_commentary(sentence)))):
        return False
    overrides = dict(current.overrides)
    if outcome is None:
        overrides.pop(start, None)
    else:
        reason = reason or '사용자가 검증 범위에 명시적으로 포함했습니다.'
        overrides[start] = (outcome, reason)
    if overrides != current.overrides:
        state[STATE] = Scope(current.revision, str(uuid4()), overrides, modified=True)
        record = dict(revision=current.revision[1], start=start, sentence=sentence[:MAX_SENTENCE],
                      outcome=outcome or 'automatic', reason=reason or '사용자가 자동 분류로 되돌렸습니다.')
        state[HISTORY] = [*state.get(HISTORY, []), record][-MAX_RECORDS:]
        state.update(approval=False, approved_version='', checked=None, publication_ready=False)
    return True


def render_scope_panel(state, sentences):
    import streamlit as st

    pending = [(start, text) for start, _, text in sentences
               if sentence_scope(state, start, text)[0] == 'uncertain']
    if pending:
        with st.expander(f'판단 불확실 문장 · {len(pending)}개', expanded=True):
            st.caption('확인 전에는 이 문장들이 검증 범위에 포함됩니다.')
            for start, text in pending:
                st.text(text)
                render_scope_choice(state, start, text)
    records = state.get(HISTORY, ())
    if records:
        with st.expander('과거 문장 분류 기록'):
            st.caption('저장된 사용자 판단의 이력입니다. 지금 적용 중인 분류는 각 문장에 표시됩니다. '
                       '저장한 내용 그대로 불러오면 분류가 유지되고, 원고·자료가 바뀌었거나 복구한 작업은 다시 확인하세요.')
            for record in reversed(records):
                label = LABELS.get(record['outcome'], '자동 분류 복원')
                st.text(f'{label} · {record["reason"]}\n{record["sentence"]}')


def render_scope_choice(state, start, text):
    import streamlit as st
    from workspace_ui import action_button, guarded, VISIT, widget_key

    current = synchronize_scope(state)
    kind, reason = sentence_scope(state, start, text)
    st.caption(f'{LABELS[kind]} · {reason}')
    with st.expander(f'문장 분류 확인 · {LABELS[kind]}'):
        # Exclusion requires its own explicit confirmation and reason.
        options = (None, 'claim', 'uncertain') + (('commentary',) if current.overrides.get(start, ('',))[0] == 'commentary' else ())
        key = widget_key(state, f'scope_{current.epoch}_{start}')
        selected = current.overrides.get(start, (None, ''))[0]
        if selected == 'transition':
            st.caption('사용자가 사실 주장 없는 안내 문장으로 확인했습니다.')
            action_button(st.button, '안내 확인 철회', key=key + '_withdraw',
                          on_click=set_scope, args=(state, current.epoch, start, None))
        else:
            st.selectbox('검증 범위 조정', options, index=options.index(selected), key=key,
                         format_func=lambda value: LABELS[value] if value else '자동 분류 적용',
                         on_change=guarded(state, state.get(VISIT),
                                           lambda: set_scope(state, current.epoch, start, state[key])))
        if can_confirm_transition(text) and selected != 'transition':
            with st.form(key + '_confirm'):
                st.text_input('안내 문장으로 제외하는 사유', max_chars=MAX_REASON, key=key + '_reason')

                def submit():
                    if not set_scope(state, current.epoch, start, 'transition', state.get(key + '_reason', '')):
                        st.warning('사실 주장이 없는 안내 문장인지 확인하고 제외 사유를 입력하세요.')

                action_button(st.form_submit_button, '안내 문장으로 확인', on_click=submit)
        elif selected != 'transition':
            st.caption('사실·수치·날짜·대상·조건 또는 판단하기 어려운 표현은 안내 문장으로 제외할 수 없습니다.')


CARRIED = ' (문장 수정 전 결정 이어받음)'


def carry_scope(state, previous, previous_book, edited_ids):
    """4단계 '이 문장 고치기' 뒤, 고치지 않은 문장의 범위 결정(해설·안내 확인 등)을 새 원고에 다시 기록한다.

    previous는 고치기 전 Scope다. 문장 글자가 같고 원고에 한 번만 나오는 문장만, 기존 set_scope 검사를 그대로
    거쳐 기록한다(이유 끝에 '문장 수정 전 결정 이어받음'). 다시 기록한 수를 돌려준다. 외부 호출 없음."""
    if not isinstance(previous, Scope) or not previous.overrides:
        return 0
    old = {row['start']: row for row in previous_book['sentences']}
    texts = {}
    for row in previous_book['sentences']:
        texts[row['text']] = texts.get(row['text'], 0) + 1
    fresh = {}
    for start, _, text in spans(state.get('draft', '')):
        fresh.setdefault(text, []).append(start)
    done = 0
    for start, (outcome, reason) in previous.overrides.items():
        row = old.get(start)
        if row is None or row['sentence_id'] in edited_ids or texts[row['text']] != 1:
            continue
        targets = fresh.get(row['text'], [])
        if len(targets) != 1:
            continue
        kept = reason if reason.endswith(CARRIED) else (reason + CARRIED)[:MAX_REASON]
        current = synchronize_scope(state)
        done += set_scope(state, current.epoch, targets[0], outcome, kept)
    return done
