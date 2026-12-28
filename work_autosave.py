"""작업 파일 자동 저장의 세션 기록과 파일 쓰기. 화면(Streamlit)·외부 호출 없음.

사람이 저장 버튼을 잊어도 작업이 파일에 남게 한다. 지키는 것:
- 파일이 이 화면이 마지막으로 읽거나 쓴 그대로일 때만 덮어쓴다(storage.replace_work의 해시 확인). 아니면 WorkFileChanged.
- 사람이 저장했거나 불러온 상태, 검수 기록이 있던 상태는 덮어쓰기 전에 사본을 남긴다. 사본을 못 남기면 덮어쓰지 않는다.
- 새 파일은 다시 읽어 저장하려던 내용과 같은 것을 확인한 뒤에만 원래 파일과 바꾼다.

Autosave 한 개를 세션에 넣어 두고 속성을 직접 바꾼다. 화면을 빨리 조작하면 Streamlit은 실행 중인 스크립트를 세션 값을 읽거나
쓰는 순간에 끊고 새 실행을 시작한다. 파일을 바꾼 직후에 끊기면 세션에는 옛 해시만 남아 우리가 쓴 파일을 남의 변경으로 오해하게
된다. 그래서 파일을 바꾸기 직전에 무엇을 쓰는지(written) 여기에 적어 두고, 다음 실행이 파일과 대조해 이어받는다.
"""
from dataclasses import dataclass
from datetime import datetime
import re
from threading import Lock

from storage import atomic_write, digest, replace_work

SLOT = 'work_autosave'
COPIES = ('private', 'autosave-previous')


@dataclass(frozen=True)
class Written:
    name: str
    data: dict
    digest: str
    stamp: str
    owner: str  # the session's work ID when it was written; data['work_id'] differs for a separate copy
    at: datetime


class Autosave:
    """한 작업에 대한 자동 저장 기록. 다른 작업을 열면 새로 만든다."""

    def __init__(self, keep_copy=False):
        self.lock = Lock()
        self.turn = 0  # one more for every write; a run that was cut off must not write after a newer one
        self.written = None
        self.keep_copy = keep_copy  # the file holds a state a person saved or opened
        self.own_file = ''  # created by autosave and not yet confirmed with the save button
        self.select_file = ''
        self.saved_at = None
        self.problem = ''
        self.notice = ''


def store(slot, turn, path, data, stamp, owner, now, *, expected=None, copy_path=None):
    """data를 path에 쓴다. expected(지금 파일의 해시)가 없으면 새 파일. 더 새로운 실행이 이미 썼으면 False."""
    with slot.lock:
        if slot.turn != turn:
            return False

        def about_to_commit(temp):
            slot.turn += 1
            slot.written = Written(path.name, data, digest(temp, expected=data), stamp, owner, now)

        if expected is None:
            path.parent.mkdir(exist_ok=True)
            atomic_write(path, data, new=True, before_commit=about_to_commit)
        else:
            replace_work(path, data, expected, copy_path=copy_path, before_commit=about_to_commit)
    return True


def copy_path(data_dir, name, now):
    return data_dir.joinpath(*COPIES, name.removesuffix('.json'), now.strftime('%Y%m%d_%H%M%S_%f.json'))


def latest_copy(data_dir, name):
    """(사본 경로, 남긴 시각). 없으면 None."""
    folder = data_dir.joinpath(*COPIES, name.removesuffix('.json'))
    try:
        names = sorted(path.name for path in folder.glob('*.json')
                       if re.fullmatch(r'\d{8}_\d{6}_\d{6}\.json', path.name))
    except OSError:
        return None
    return (folder / names[-1], datetime.strptime(names[-1], '%Y%m%d_%H%M%S_%f.json')) if names else None


def latest_work(data_dir, *, skip_suffix=None):
    """마지막으로 바뀐 작업 파일의 (이름, 바뀐 시각 ns). 없으면 None."""
    found = []
    try:
        for path in data_dir.glob('*.json'):
            if path.is_file() and not (skip_suffix and path.name.endswith(skip_suffix)):
                found.append((path.stat().st_mtime_ns, path.name))
    except OSError:
        return None
    return max(found)[::-1] if found else None
