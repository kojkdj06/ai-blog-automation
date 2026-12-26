"""Share immutable source text only; never share AppTest, session, or saved work."""
from functools import lru_cache
from pathlib import Path
import tempfile
from unittest.mock import patch

from streamlit.testing.v1 import AppTest


@lru_cache(maxsize=1)
def _source_text():
    return (Path(__file__).resolve().parents[1] / 'app.py').read_text(encoding='utf-8')


def app_source(root, *, routed=False, advanced=True):
    source = _source_text().replace('Path(__file__).resolve().parent', 'Path(' + repr(str(root)) + ')')
    if routed:
        if not advanced:
            return source
        # Routed regressions open review screens directly, as if the user had
        # switched on "고급 메뉴 보기"; the default (switch off) has its own tests.
        entry = 'visible = navigation()'
        if source.count(entry) != 1:
            raise AssertionError('Cannot enable the advanced menu for routed tests')
        return source.replace(entry, "st.session_state.setdefault('workspace_advanced', True)\n" + entry)
    # Component regressions render the unchanged production panels together.
    # Navigation and widget lifetimes are exercised by routed AppTests.
    entry = 'visible = navigation()'
    if source.count(entry) != 1:
        raise AssertionError('Cannot mount panels for component regression tests')
    return source.replace(entry, "visible = lambda page: page not in ('settings', 'guide')")



def without_file_autosave(test):
    """The work file cannot be written by itself: only the save buttons and the recovery snapshots remain."""
    test.enterContext(patch('work_autosave.store', side_effect=OSError('가상 디스크 오류')))


def button_errors(app):
    """Errors other than the standing notice of without_file_autosave."""
    return [error.value for error in app.error if not error.value.startswith('자동 저장을 못')]


def choose_mock_search(app):
    """Open the test-only provider: the screen default is Tavily (approval-gated)."""
    next(w for w in app.selectbox if w.label == '검색 공급자').select('mock').run()
    return app


def prepared_app(source, **initial_inputs):
    """Render a fresh session with initial inputs, without replaying unasserted typing.

    Only initial string inputs are accepted, not approval, work bindings, documents,
    or candidate snapshots. Real submit/save/load actions remain in each test.
    """
    allowed = {'topic', 'references', 'draft', 'draft_title', 'manual_new_title',
               'manual_new_publisher', 'manual_new_text'}
    if not initial_inputs.keys() <= allowed or any(type(v) is not str for v in initial_inputs.values()):
        raise ValueError('Only initial text inputs may be prepared')
    app = AppTest.from_string(source)
    for key, value in initial_inputs.items():
        app.session_state[key] = value
    return app.run()


def saved_work_fixture():
    """Create immutable bytes through real UI once; discard the generating session."""
    with tempfile.TemporaryDirectory() as folder:
        app = prepared_app(app_source(folder), topic='기존 주제', references='기존 참고자료')
        for label in ('예시 원고 생성', '새 작업 저장'):
            next(b for b in app.button if b.label == label).click().run()
            if app.exception or button_errors(app):
                raise AssertionError('Failed to prepare saved work using the real UI')
        filename = app.selectbox(key='selected_file').value
        return filename, (Path(folder) / 'data' / filename).read_bytes()
