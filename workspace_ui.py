"""Workspace navigation and adapters for Streamlit's page-local widget state."""
from uuid import uuid4

from recovery_restore import restore_incomplete

PAGES = {
    'home': '홈 및 작업 관리',
    'sources': '자료 수집',
    'draft': '원고 작성',
    'facts': '사실 검토',
    'quality': '품질 평가',
    'final_simple': '최종 검수(간편)',
    'final': '최종 검수(고급)',
    'blogger': 'Blogger 비공개 초안 저장',
    'settings': '환경 설정',
}
PAGE = 'workspace_page'
VISIT = 'workspace_visit'
VISIT_PAGE = 'workspace_visit_page'


def new_visit(state):
    state[VISIT] = str(uuid4())
    state[VISIT_PAGE] = state.get(PAGE, 'home')


def navigation():
    import streamlit as st

    state = st.session_state
    if VISIT not in state:
        new_visit(state)
    selected = st.sidebar.radio('작업 화면', tuple(PAGES), format_func=PAGES.get, key=PAGE,
                                on_change=new_visit, args=(state,))
    return lambda page: selected == page


def go_to(state, page):
    if page in PAGES and not restore_incomplete(state):
        state[PAGE] = page
        new_visit(state)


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
    """Copy inputs into durable session keys only on the current widget's event."""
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
    value = widget(label, *options, key=temporary, on_change=guarded(state, visit, commit), **kwargs)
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
