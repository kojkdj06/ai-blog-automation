"""Workspace navigation and adapters for Streamlit's page-local widget state."""
from uuid import uuid4

from recovery_restore import restore_incomplete

PAGES = {
    'home': '1. 주제 정하기',
    'sources': '2. 자료 모으기',
    'draft': '3. 원고 만들기',
    'facts': '사실 검토',
    'final_simple': '4. 검수·게시용 원고',
    'final': '최종 검수(고급)',
    'blogger': 'Blogger 비공개 초안 저장',
    'settings': '환경 설정',
    'guide': '0. 사용설명서',
}
# Everyday steps stay visible; the rest appear only with the advanced switch.
BASIC_PAGES = ('guide', 'home', 'sources', 'draft', 'final_simple')
ADVANCED_PAGES = ('facts', 'final', 'blogger', 'settings')
NEXT_STEP = {'guide': 'home', 'home': 'sources', 'sources': 'draft', 'draft': 'final_simple'}
PAGE = 'workspace_page'
ADVANCED = 'workspace_advanced'
VISIT = 'workspace_visit'
VISIT_PAGE = 'workspace_visit_page'
LEFT = 'workspace_visit_left'


def new_visit(state):
    state[VISIT] = str(uuid4())
    state[VISIT_PAGE] = state.get(PAGE, 'home')
    state.pop(LEFT, None)


def leave_page(state):
    """Same work, other screen. What was typed right before the click may still arrive with it (see bind)."""
    left = state.get(LEFT) or state.get(VISIT)
    new_visit(state)
    state[LEFT] = left


def _advanced_changed(state):
    # Hiding the advanced menu while one of its screens is open returns to step 1.
    if not state.get(ADVANCED) and state.get(PAGE) in ADVANCED_PAGES:
        state[PAGE] = 'home'
        leave_page(state)


def navigation():
    import streamlit as st

    state = st.session_state
    state.pop(LEFT, None)  # callbacks of the click that moved here are over
    state.setdefault(PAGE, 'home')
    if state[PAGE] in ADVANCED_PAGES:
        state[ADVANCED] = True
    if VISIT not in state:
        new_visit(state)
    menu = st.sidebar.container()
    advanced = st.sidebar.toggle('고급 메뉴 보기', key=ADVANCED, on_change=_advanced_changed, args=(state,))
    st.sidebar.caption('사실 검토·최종 검수(고급)·Blogger·환경 설정 화면이 추가로 보입니다.')
    pages = BASIC_PAGES + (ADVANCED_PAGES if advanced else ())
    selected = menu.radio('작업 화면', pages, format_func=PAGES.get, key=PAGE,
                          on_change=leave_page, args=(state,))
    return lambda page: selected == page


def go_to(state, page):
    if page in PAGES and not restore_incomplete(state):
        if page in ADVANCED_PAGES:
            state[ADVANCED] = True
        state[PAGE] = page
        leave_page(state)


def next_step_button(state, page):
    """Move to the following everyday step with the same guarded route as the menu."""
    import streamlit as st

    target = NEXT_STEP.get(page)
    if target is None:
        return
    st.divider()
    action_button(st.button, '다음 단계: ' + PAGES[target] + ' →', key='workspace_step_next_' + page,
                  type='primary', on_click=go_to, args=(state, target))


def guarded(state, visit, callback, args=(), kwargs=None):
    def invoke():
        page_matches = visit is None or state.get(PAGE, 'home') == state.get(VISIT_PAGE)
        if page_matches and not restore_incomplete(state) and state.get(VISIT) == visit:
            callback(*args, **(kwargs or {}))
    return invoke


def widget_key(state, name):
    visit = state.get(VISIT)
    return f'_workspace_{visit}_{name}' if visit else name


def bind(widget, label, *options, key, on_change=None, args=(), **kwargs):
    """Copy inputs into durable session keys only on the current widget's event.

    A text box sends its text when it loses focus. When that happens by clicking the menu, both changes arrive
    together and the menu's callback may come first: the text belongs to the screen being left, so it still counts.
    After another work was opened it does not."""
    import streamlit as st

    state = st.session_state
    visit = state.get(VISIT)
    if not visit:
        return widget(label, *options, key=key, on_change=on_change, args=args, **kwargs)
    temporary = widget_key(state, key)
    if key in state:
        if temporary not in state or state[temporary] != state[key]:
            state[temporary] = state[key]
        kwargs.pop('value', None)
    def commit():
        state[key] = state[temporary]
        if on_change is not None:
            on_change(*args)
    current = guarded(state, visit, commit)
    def typed():
        if visit in (state.get(VISIT), state.get(LEFT)) and not restore_incomplete(state):
            commit()
    is_text = widget.__name__ in ('text_input', 'text_area')
    value = widget(label, *options, key=temporary, on_change=typed if is_text else current, **kwargs)
    if key not in state:
        state[key] = value
    return value


def action_button(widget, label, *, key=None, on_click=None, args=(), **kwargs):
    import streamlit as st

    state = st.session_state
    visit = state.get(VISIT)
    if not visit:
        return widget(label, key=key, on_click=on_click, args=args, **kwargs)
    callback = guarded(state, visit, on_click, args) if on_click is not None else None
    # Form IDs already include their own logical identity. A visit also isolates
    # trigger values from a page that was unmounted and then revisited.
    widget_id = (None if key is None and widget.__name__ == 'form_submit_button'
                 else widget_key(state, key or label))
    return widget(label, key=widget_id, on_click=callback, **kwargs)
