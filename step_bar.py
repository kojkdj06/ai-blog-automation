"""Progress bar of the everyday steps. Display only: it reads session values and never decides
whether an action is allowed (approval, limits and send guards stay in their own modules)."""

STEPS = (
    ('home', '1. 주제'),
    ('sources', '2. 자료'),
    ('draft', '3. 원고'),
    ('final_simple', '4. 검수'),
)


def step_states(state, final_status):
    """Return {page: done} from values already on screen. final_status is final[4] or None."""
    return {
        'home': bool(str(state.get('topic', '')).strip()),
        'sources': bool(state.get('manual_sources')),
        'draft': bool(str(state.get('draft', '')).strip()),
        'final_simple': final_status == 'approved',
    }


def badges(state, current, final_status):
    done = step_states(state, final_status)
    parts = []
    for page, label in STEPS:
        if page == current:
            parts.append(':blue-badge[' + ('✓ ' if done[page] else '▶ ') + label + ' · 지금 화면]')
        elif done[page]:
            parts.append(':green-badge[✓ ' + label + ']')
        else:
            parts.append(':gray-badge[' + label + ']')
    return ' → '.join(parts)


def render(st, state, current, final_status):
    st.markdown(badges(state, current, final_status))
    st.caption('✓ 표시는 진행 상황 안내일 뿐이며, 승인·전송 조건은 각 화면의 기존 확인을 그대로 따릅니다.')
