"""구독 AI 근거 대조 사용량 원장(공급자별로 분리). 외부 호출 없음.

- 위치: %LOCALAPPDATA%\\AIBlogAutomation\\<공급자 ledger_name>\\usage.sqlite3 (Gemini 원장과 다른 파일).
- 처음 쓸 때 공급자 폴더가 아예 없으면 폴더와 빈 원장을 만든다. 폴더는 있는데 원장 파일만 없으면
  (지워졌을 수 있으므로) 새로 만들지 않고 막는다.
- 보낸 내용의 해시·건수·상태만 남기고 본문은 남기지 않는다.
- 앱 상한(하루·한 달 건수)은 구독의 실제 남은 양이 아니다. 구독 사용량은 앱이 알 수 없다.
"""
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import os
import sqlite3
from zoneinfo import ZoneInfo

from gemini_usage import _safe, ledger_path as _gemini_ledger_path

SEOUL = ZoneInfo('Asia/Seoul')
# 기존 Gemini 앱 상한(하루 10·한 달 100)과 같은 숫자로 시작한다. 구독 한도에서 나온 숫자가 아니며 koj가 정해 바꿀 수 있다.
APP_LIMITS = dict(per_day=10, per_month=100)
SCHEMA = """CREATE TABLE attempts(
    id TEXT PRIMARY KEY, provider TEXT NOT NULL, hash TEXT NOT NULL, started INTEGER NOT NULL,
    day TEXT NOT NULL, status TEXT NOT NULL, sentences INTEGER NOT NULL)"""
APP_ID = 0x53554231
OPEN_STATES = ('reserved', 'uncertain')
STALE_SECONDS = 15 * 60  # 실행 제한 시간(180초)보다 충분히 길게


class UsageError(ValueError):
    """고정 문구."""


def ledger_path(provider):
    try:
        base = _gemini_ledger_path().parent.parent  # %LOCALAPPDATA%\AIBlogAutomation
    except ValueError:
        raise UsageError('사용량 원장의 사용자 경로를 확인할 수 없습니다.') from None
    if not provider.ledger_name.replace('-', '').isalnum():
        raise UsageError('사용량 원장 이름이 올바르지 않습니다.')
    return base / provider.ledger_name / 'usage.sqlite3'


@contextmanager
def _transaction(path, *, initialize=False):
    try:
        _safe(path)
        with closing(sqlite3.connect(path.as_uri() + '?mode=rw', uri=True, isolation_level=None, timeout=5)) as db:
            db.execute('PRAGMA synchronous=EXTRA')
            db.execute('BEGIN IMMEDIATE')
            if not initialize and (
                db.execute('PRAGMA application_id').fetchone() != (APP_ID,)
                or db.execute('SELECT sql FROM sqlite_schema WHERE sql IS NOT NULL').fetchall() != [(SCHEMA,)]
            ):
                raise UsageError('구독 AI 사용량 원장의 형식을 확인하세요.')
            yield db
            db.commit()
    except (OSError, sqlite3.Error, OverflowError, PermissionError):
        raise UsageError('구독 AI 사용량 원장을 안전하게 열거나 갱신할 수 없습니다.') from None


def ensure(path):
    """원장이 있으면 그대로, 공급자 폴더가 아예 없을 때만 새로 만든다."""
    if path.exists():
        return path
    if path.parent.exists():
        raise UsageError('사용량 원장 파일이 없어졌습니다. 기록을 잃지 않도록 새로 만들지 않습니다. 원장 위치를 확인하세요.')
    try:
        path.parent.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        path.parent.mkdir(mode=0o700)
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
    except OSError:
        raise UsageError('사용량 원장을 만들 수 없습니다.') from None
    with _transaction(path, initialize=True) as db:
        db.execute(SCHEMA)
        db.execute(f'PRAGMA application_id={APP_ID}')
    return path


def _period(now):
    day = now.astimezone(SEOUL).date().isoformat()
    return day, day[:7]


def snapshot(path, now=None):
    """(오늘 건수, 이번 달 건수, 미확정 건수). 읽기만."""
    day, month = _period(now or datetime.now(timezone.utc))
    with _transaction(path) as db:
        daily, = db.execute('SELECT count(*) FROM attempts WHERE day=?', (day,)).fetchone()
        monthly, = db.execute('SELECT count(*) FROM attempts WHERE substr(day,1,7)=?', (month,)).fetchone()
        pending, = db.execute(f"SELECT count(*) FROM attempts WHERE status IN {OPEN_STATES}").fetchone()
    return daily, monthly, pending


def reserve(path, provider, *, request_id, digest, sentences, limits=APP_LIMITS, now=None):
    """실행 전 1건 예약. 상한 도달·미확정 기록·시계 역행이면 막는다. 실패한 시도도 1건으로 센다."""
    now = now or datetime.now(timezone.utc)
    day, month = _period(now)
    with _transaction(path) as db:
        if db.execute('SELECT 1 FROM attempts WHERE id=?', (request_id,)).fetchone():
            raise UsageError('같은 동의로 이미 한 번 실행했습니다. 다시 보내려면 새로 동의하세요.')
        # 앱이 실행 중 꺼져 정산되지 못한 오래된 예약은 '처리 여부 불명'으로 바꾼다(건수에는 그대로 포함).
        db.execute("UPDATE attempts SET status='uncertain' WHERE status='reserved' AND started<?",
                   (int(now.timestamp()) - STALE_SECONDS,))
        if db.execute("SELECT 1 FROM attempts WHERE status='reserved'").fetchone():
            raise UsageError('끝나지 않은 AI 대조 기록이 있어 새로 보내지 않습니다. 다른 창에서 대조 중이면 끝난 뒤에, '
                             '아니면 15분 뒤에 다시 누르세요.')
        last, = db.execute('SELECT max(started) FROM attempts').fetchone()
        if last is not None and last > int(now.timestamp()):
            raise UsageError('시스템 시간이 이전 실행보다 이릅니다. 사용량 한도를 확인할 수 없어 막았습니다.')
        daily, = db.execute('SELECT count(*) FROM attempts WHERE day=?', (day,)).fetchone()
        monthly, = db.execute('SELECT count(*) FROM attempts WHERE substr(day,1,7)=?', (month,)).fetchone()
        if daily >= limits['per_day'] or monthly >= limits['per_month']:
            raise UsageError(f'앱 상한(하루 {limits["per_day"]}회·한 달 {limits["per_month"]}회)에 도달했습니다. '
                             '사람이 줄별로 직접 판정하세요.')
        db.execute('INSERT INTO attempts VALUES(?,?,?,?,?,?,?)',
                   (request_id, provider.key, digest, int(now.timestamp()), day, 'reserved', sentences))


def settle(path, request_id, status):
    with _transaction(path) as db:
        changed = db.execute("UPDATE attempts SET status=? WHERE id=? AND status='reserved'",
                             (status, request_id)).rowcount
        if changed != 1:
            raise UsageError('AI 대조 기록 정산 상태를 확인할 수 없습니다.')
