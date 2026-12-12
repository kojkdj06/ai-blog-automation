"""Progress bar of the everyday steps. Display only: it reads session values and never decides
whether an action is allowed (approval, limits and send guards stay in their own modules)."""
from html import escape

STEPS = (
    ('home', '주제'),
    ('sources', '자료'),
    ('draft', '원고'),
    ('final_simple', '검수'),
)


def step_states(state, final_status):
    """Return {page: done} from values already on screen. final_status is final[4] or None."""
    return {
        'home': bool(str(state.get('topic', '')).strip()),
        'sources': bool(state.get('manual_sources')),
        'draft': bool(str(state.get('draft', '')).strip()),
        'final_simple': final_status == 'approved',
    }


def markup(state, current, final_status):
    done = step_states(state, final_status)
    parts = []
    for number, (page, label) in enumerate(STEPS, 1):
        if number > 1:
            parts.append('<div class="aib-line' + (' done' if done[STEPS[number - 2][0]] else '') + '"></div>')
        kind = 'current' if page == current else 'done' if done[page] else 'todo'
        mark = '✓' if done[page] else str(number)
        now = '<span class="aib-now">지금 화면</span>' if page == current else ''
        parts.append(f'<div class="aib-step {kind}" data-step="{page}"><div class="aib-dot">{mark}</div>'
                     f'<div class="aib-name">{number}. {escape(label)}</div>{now}</div>')
    return '<div class="aib-steps">' + ''.join(parts) + '</div>'


def render(st, state, current, final_status):
    st.html(markup(state, current, final_status))
    st.caption('✓ 표시는 진행 상황 안내일 뿐이며, 승인·전송 조건은 각 화면의 기존 확인을 그대로 따릅니다.')
