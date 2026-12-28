"""Shared, durable quota for the free Gemini operating path."""

from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import hmac
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
from uuid import UUID
from zoneinfo import ZoneInfo

from ai_mode import gemini_free_enabled
from gemini_wire import MODEL

PACIFIC = ZoneInfo('America/Los_Angeles')
# Token limits count a request by its UTF-8 bytes, several times more than its real tokens in Korean.
# input_tpm: two full requests in a minute (rpm). input_tpd: the four drafts a day that output_tpd allows.
APP_LIMITS = dict(rpm=2, input_tpm=128000, rpd=10, requests_month=100,
                  input_tpd=256000, output_tpd=20000)
SCHEMA = """CREATE TABLE attempts(
    id TEXT PRIMARY KEY, model TEXT NOT NULL, purpose TEXT NOT NULL,
    hash TEXT NOT NULL UNIQUE, started INTEGER NOT NULL, day TEXT NOT NULL,
    status TEXT NOT NULL, reserved_input INTEGER NOT NULL, reserved_output INTEGER NOT NULL,
    input INTEGER, output INTEGER, thoughts INTEGER)"""
APP_ID = 0x47454D31
# The only outcomes after which a person may send the same request again: Google answered with an error and its
# API error page says to wait and retry. Every other outcome keeps the request blocked for good. 504 and a client
# timeout may have been processed, 502 is not documented, and an old plain 'http_error' row does not say which it was.
RESENDABLE = {'http_error_500': 500, 'http_error_503': 503}


class GeminiError(ValueError):
    """Fixed, safe messages suitable for user-facing errors."""


@dataclass(frozen=True)
class Confirmation:
    key: str = field(repr=False)
    stamp: datetime
    limits: dict

    def valid_at(self, now):
        return (self.stamp <= now < self.stamp + timedelta(hours=8)
                and self.stamp.astimezone(PACIFIC).date() == now.astimezone(PACIFIC).date())


@dataclass(frozen=True)
class Resend:
    """The failed attempt a person may follow with one more send of the same request."""
    attempt_id: str
    http_status: int
    started: int  # Unix time of that attempt
    sends: int  # how many times this request was sent so far


def configuration(now=None):
    if not gemini_free_enabled():
        raise GeminiError('Gemini 무료 외부 전송이 비활성 상태입니다.')
    now = now or datetime.now(timezone.utc)
    try:
        key = os.environ['GEMINI_API_KEY']
        key_hash = os.environ['GEMINI_FREE_KEY_SHA256']
        stamp = datetime.fromisoformat(os.environ['GEMINI_FREE_CONFIRMED_AT'])
        values = json.loads(os.environ['GEMINI_FREE_LIMITS'])
        if (not re.fullmatch(r'[A-Za-z0-9_-]{20,200}', key) or not re.fullmatch('[0-9a-f]{64}', key_hash)
                or not hmac.compare_digest(sha256(key.encode('ascii')).hexdigest(), key_hash)
                or stamp.utcoffset() is None or type(values) is not dict or values.keys() != APP_LIMITS.keys()
                or any(type(value) is not int or value < 1 for value in values.values())):
            raise ValueError
        limits = {name: min(values[name], ceiling) for name, ceiling in APP_LIMITS.items()}
        confirmation = Confirmation(key, stamp, limits)
        if not confirmation.valid_at(now):
            raise ValueError
        return confirmation
    except (KeyError, ValueError, TypeError, OverflowError):
        raise GeminiError('이 키의 결제 미연결·무료 자격·오늘의 한도 확인이 없거나 만료됐습니다.') from None


def ledger_path():
    if os.name == 'nt':
        import ctypes
        make_path = ctypes.windll.shell32.SHGetKnownFolderPath
        make_path.argtypes = (ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p,
                              ctypes.POINTER(ctypes.c_void_p))
        make_path.restype = ctypes.c_long
        release = ctypes.windll.ole32.CoTaskMemFree
        release.argtypes = (ctypes.c_void_p,)
        release.restype = None
        folder = ctypes.create_string_buffer(UUID('f1b32785-6fba-4fcf-9d55-7b8e7f157091').bytes_le)
        result = ctypes.c_void_p()
        try:
            if make_path(folder, 0, None, ctypes.byref(result)) != 0 or not result:
                raise GeminiError('Windows LocalAppData 경로를 확인할 수 없습니다.')
            base = Path(ctypes.wstring_at(result))
        finally:
            if result:
                release(result)
    else:
        base = Path.home() / '.local/state'
    if not base.is_absolute() or '..' in base.parts or base.drive.startswith('\\\\'):
        raise GeminiError('Gemini 무료 사용량 원장의 사용자 경로를 확인할 수 없습니다.')
    return base / 'AIBlogAutomation' / 'gemini-free-v1' / 'usage.sqlite3'


def _safe(path, *, create=False):
    for node in (path, *path.parents):
        if not node.exists() and node != path:
            if create and node in (path.parent, path.parent.parent):
                continue
        if node == path and create and not node.exists() and not node.is_symlink():
            continue
        info = node.lstat()
        if (stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or (node == path and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1))
                or (node != path and not stat.S_ISDIR(info.st_mode))):
            raise PermissionError
        if node in (path, path.parent, path.parent.parent) and os.name == 'nt':
            from recovery_acl import require_private
            require_private(path=node)
        if node in (path, path.parent) and os.name != 'nt' and (info.st_uid != os.getuid() or info.st_mode & 0o077):
            raise PermissionError


@contextmanager
def _transaction(path, *, initialize=False):
    try:
        _safe(path)
        with closing(sqlite3.connect(path.as_uri() + '?mode=rw', uri=True,
                                     isolation_level=None, timeout=5)) as db:
            db.execute('PRAGMA synchronous=EXTRA')
            db.execute('BEGIN IMMEDIATE')
            if db.execute('PRAGMA journal_mode').fetchone() != ('delete',):
                raise GeminiError('Gemini 원장 저널 설정을 확인하세요.')
            if not initialize and (
                db.execute('PRAGMA application_id').fetchone() != (APP_ID,)
                or db.execute('SELECT sql FROM sqlite_schema WHERE sql IS NOT NULL').fetchall() != [(SCHEMA,)]
            ):
                raise GeminiError('Gemini 무료 사용량 원장의 형식을 확인하세요.')
            yield db
            db.commit()
    except (OSError, sqlite3.Error, OverflowError):
        raise GeminiError('Gemini 무료 사용량 원장을 안전하게 열거나 갱신할 수 없습니다.') from None


def initialize(path):
    try:
        _safe(path, create=True)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
    except OSError:
        raise GeminiError('Gemini 원장 파일이 이미 있거나 만들 수 없습니다.') from None
    with _transaction(path, initialize=True) as db:
        db.execute(SCHEMA)
        db.execute(f'PRAGMA application_id={APP_ID}')


def _totals(db, day, since, month):
    def tokens(column, reserved):
        return f'coalesce(sum(max(coalesce({column},0),{reserved})),0)'
    daily = db.execute(f'''SELECT count(*), {tokens("input","reserved_input")},
        coalesce(sum(max(coalesce(output,0)+coalesce(thoughts,0),reserved_output)),0)
        FROM attempts WHERE day=?''', (day,)).fetchone()
    minute = db.execute(f'''SELECT count(*), {tokens("input","reserved_input")} FROM attempts
        WHERE started>?''', (since,)).fetchone()
    monthly, = db.execute('SELECT count(*) FROM attempts WHERE substr(day,1,7)=?', (month,)).fetchone()
    return daily, minute, monthly


def snapshot(path, now=None):
    now = now or datetime.now(timezone.utc)
    day = now.astimezone(PACIFIC).date().isoformat()
    with _transaction(path) as db:
        daily, _, monthly = _totals(db, day, int(now.timestamp()) - 60, day[:7])
        pending, = db.execute("SELECT count(*) FROM attempts WHERE status IN ('reserved','uncertain')").fetchone()
    return daily[0], monthly, pending


def sends_left(path, confirmation, *, input_reserve, output_reserve, now=None):
    """How many more requests of this size reserve() would accept today, ignoring its per-minute limits. Read-only."""
    now = now or datetime.now(timezone.utc)
    day, limits = now.astimezone(PACIFIC).date().isoformat(), confirmation.limits
    with _transaction(path) as db:
        if db.execute("SELECT 1 FROM attempts WHERE day=? AND status IN ('rate_limited','over_limit')", (day,)).fetchone():
            return 0
        daily, _, monthly = _totals(db, day, int(now.timestamp()) - 60, day[:7])
    return max(0, min(limits['rpd'] - daily[0], limits['requests_month'] - monthly,
                      (limits['input_tpd'] - daily[1]) // input_reserve,
                      (limits['output_tpd'] - daily[2]) // output_reserve))


def next_reset(now=None):
    """When the app's daily count starts over: the next midnight in US Pacific time (read-only, no I/O)."""
    now = now or datetime.now(timezone.utc)
    local = now.astimezone(PACIFIC)
    tomorrow = datetime.combine(local.date() + timedelta(days=1), datetime.min.time(), PACIFIC)
    return tomorrow.astimezone(timezone.utc)


def _sends(db, digest):
    """Every attempt of this request, oldest first. The first is stored under its digest and later ones under
    'digest:2', 'digest:3', …, so the table format is unchanged and an older app still finds, and refuses, the request."""
    prefix = digest + ':'
    return db.execute('SELECT id, status, started FROM attempts WHERE hash=? OR substr(hash,1,?)=? ORDER BY rowid',
                      (digest, len(prefix), prefix)).fetchall()


def _resend(sends):
    if not sends or any(status not in RESENDABLE for _, status, _ in sends):
        return None
    attempt_id, status, started = sends[-1]
    return Resend(attempt_id, RESENDABLE[status], started, len(sends))


def recorded(path, digest):
    """(already sent?, the failure a person may follow with another send or None). Read-only."""
    with _transaction(path) as db:
        sends = _sends(db, digest)
        return bool(sends), _resend(sends)


def reserve(path, confirmation, *, purpose, request_id, digest, input_reserve, output_reserve, resend_of=None):
    """Record the attempt before it is sent. The same request is refused unless resend_of names its latest attempt
    and all of its attempts ended in a server error (RESENDABLE). A resend is a new row and counts in full."""
    with _transaction(path) as db:
        now = datetime.now(timezone.utc)
        if not confirmation.valid_at(now):
            raise GeminiError('Gemini 무료 프로젝트 확인이 만료됐습니다.')
        day = now.astimezone(PACIFIC).date().isoformat()
        sends = _sends(db, digest)
        resend = _resend(sends)
        allowed = resend is not None and resend.attempt_id == resend_of if sends else resend_of is None
        if not allowed or db.execute('SELECT 1 FROM attempts WHERE id=?', (request_id,)).fetchone():
            raise GeminiError('같은 Gemini 요청의 기록이 있습니다. 자동 재전송하지 않습니다.')
        if db.execute("SELECT 1 FROM attempts WHERE day=? AND status IN ('rate_limited','over_limit')", (day,)).fetchone():
            raise GeminiError('오늘 Gemini 사용량 제한이 기록되어 전송을 중단했습니다.')
        last, = db.execute('SELECT max(started) FROM attempts').fetchone()
        if last is not None and last > int(now.timestamp()):
            raise GeminiError('시스템 시간이 이전 전송보다 이릅니다. 사용량 한도를 확인하세요.')
        daily, minute, monthly = _totals(db, day, int(now.timestamp()) - 60, day[:7])
        limits = confirmation.limits
        if (minute[0] >= limits['rpm'] or minute[1] + input_reserve > limits['input_tpm']
                or daily[0] >= limits['rpd'] or monthly >= limits['requests_month']
                or daily[1] + input_reserve > limits['input_tpd']
                or daily[2] + output_reserve > limits['output_tpd']):
            raise GeminiError('Gemini 무료 요청 또는 토큰의 앱 사용 상한에 도달했습니다.')
        db.execute('INSERT INTO attempts VALUES(?,?,?,?,?,?,?,?,?,NULL,NULL,NULL)',
                   (request_id, MODEL, purpose, f'{digest}:{len(sends) + 1}' if sends else digest,
                    int(now.timestamp()), day, 'reserved',
                    input_reserve, output_reserve))


def settle(path, request_id, status, usage=(None, None, None)):
    with _transaction(path) as db:
        changed = db.execute('''UPDATE attempts SET status=?, input=?, output=?, thoughts=?
            WHERE id=? AND status='reserved' ''', (status, *usage, request_id)).rowcount
        if changed != 1:
            raise GeminiError('Gemini 시도 정산 상태를 확인할 수 없습니다.')


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description='Create a separate empty Gemini usage ledger.')
    parser.add_argument('--initialize-new', action='store_true', required=True)
    parser.parse_args()
    try:
        initialize(ledger_path())
    except GeminiError as error:
        parser.exit(1, str(error) + '\n')
