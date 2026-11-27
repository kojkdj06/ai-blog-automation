"""Local Blogger attempt ledger. A committed claim is required before POST."""
from contextlib import contextmanager, closing
import ctypes
from datetime import datetime, timezone
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys
from uuid import uuid4


SCHEMA = """CREATE TABLE attempts (
    request_sha256 TEXT NOT NULL PRIMARY KEY CHECK(length(request_sha256) = 64),
    blog_id TEXT NOT NULL CHECK(length(blog_id) BETWEEN 1 AND 32),
    attempt_id TEXT NOT NULL UNIQUE CHECK(length(attempt_id) = 36),
    state TEXT NOT NULL CHECK(state IN ('in_flight', 'succeeded', 'rejected', 'uncertain')),
    started_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
) WITHOUT ROWID"""
APP_ID = 0x4149424C
TERMINAL = ('succeeded', 'rejected', 'uncertain')


class AttemptStoreError(ValueError):
    def __init__(self):
        super().__init__('Blogger 전송 원장을 안전하게 확인하거나 기록할 수 없습니다.')


class AttemptExists(AttemptStoreError):
    pass


def _default_path():
    if os.name != 'nt' or not os.environ.get('LOCALAPPDATA'):
        raise AttemptStoreError()
    try:
        local = Path(os.environ['LOCALAPPDATA'])
        private_profile = local.is_relative_to(Path.home())
        fixed_drive = ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p(local.anchor)) == 3
    except (OSError, RuntimeError, ValueError, AttributeError):
        raise AttemptStoreError() from None
    if (not local.is_absolute() or '..' in local.parts or not private_profile
            or local.drive.startswith('\\\\') or not fixed_drive):
        raise AttemptStoreError()
    return local / 'AIBlogAutomation' / 'blogger-attempts-v1' / 'attempts.sqlite3'


def _inspect(path, expected):
    info = path.lstat()
    if (not expected(info.st_mode) or getattr(info, 'st_file_attributes', 0)
            & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise AttemptStoreError()
    return info


def _directories_signature(directory):
    return tuple((info.st_dev, info.st_ino)
                 for path in (directory, *directory.parents)
                 for info in (_inspect(path, stat.S_ISDIR),))


def _private(path, info):
    # Windows uses inherited user-profile ACLs. Never auto-modify permissions.
    if os.name != 'nt' and (info.st_uid != os.geteuid() or info.st_mode & 0o077):
        raise AttemptStoreError()
    if not os.access(path, os.W_OK) or not info.st_mode & stat.S_IWUSR:
        raise AttemptStoreError()


def _signature(path):
    directories = _directories_signature(path.parent)
    _private(path.parent, path.parent.lstat())
    info = _inspect(path, stat.S_ISREG)
    _private(path, info)
    if info.st_nlink != 1:
        raise AttemptStoreError()
    for suffix in ('-journal', '-wal', '-shm'):
        sidecar = path.with_name(path.name + suffix)
        try:
            extra = _inspect(sidecar, stat.S_ISREG)
        except FileNotFoundError:
            continue
        if suffix != '-journal' or extra.st_nlink != 1:
            raise AttemptStoreError()
    return directories, info.st_dev, info.st_ino


def _utc_now():
    return datetime.now(timezone.utc).isoformat()


def _validate_key(request_sha256, blog_id):
    if (not isinstance(request_sha256, str) or re.fullmatch(r'[0-9a-f]{64}', request_sha256) is None
            or not isinstance(blog_id, str) or re.fullmatch(r'[0-9]{1,32}', blog_id) is None):
        raise AttemptStoreError()


class BloggerAttemptStore:
    def __init__(self, path=None, *, timeout=0.5):
        self._path = None if path is None else Path(path).absolute()
        self._timeout = timeout

    def _location(self):
        return _default_path() if self._path is None else self._path

    def initialize(self):
        """First installation only. A leftover directory also blocks reinitialization."""
        try:
            path = self._location()
            parent = path.parent.parent
            # The default can create the application directory under LocalAppData.
            if self._path is None:
                _directories_signature(parent.parent)
                parent.mkdir(mode=0o700, exist_ok=True)
            _directories_signature(parent)
            path.parent.mkdir(mode=0o700)
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(fd)
            with self._connect(check_schema=False) as db:
                db.execute('BEGIN IMMEDIATE')
                db.execute(SCHEMA)
                db.execute(f'PRAGMA application_id={APP_ID}')
                db.execute('PRAGMA user_version=1')
        except (OSError, sqlite3.Error):
            raise AttemptStoreError() from None

    @contextmanager
    def _connect(self, *, check_schema=True):
        try:
            path = self._location()
            signature = _signature(path)
            # mode=rw is required: SQLite must never create a blank production ledger.
            uri = path.as_uri() + '?mode=rw'
            with closing(sqlite3.connect(uri, uri=True, timeout=self._timeout)) as db:
                db.execute('PRAGMA trusted_schema=OFF')
                if db.execute('PRAGMA journal_mode').fetchone() != ('delete',):
                    raise AttemptStoreError()
                db.execute('PRAGMA synchronous=EXTRA')
                if db.execute('PRAGMA synchronous').fetchone() != (3,):
                    raise AttemptStoreError()
                if check_schema:
                    if (db.execute('PRAGMA application_id').fetchone() != (APP_ID,)
                            or db.execute('PRAGMA user_version').fetchone() != (1,)
                            or db.execute("SELECT sql FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%'")
                            .fetchall() != [(SCHEMA,)]
                            or db.execute('PRAGMA quick_check(1)').fetchall() != [('ok',)]):
                        raise AttemptStoreError()
                with db:
                    yield db
                    if _signature(path) != signature:
                        raise AttemptStoreError()
                if _signature(path) != signature:
                    raise AttemptStoreError()
        except (OSError, sqlite3.Error):
            raise AttemptStoreError() from None

    def status(self, request_sha256, blog_id):
        _validate_key(request_sha256, blog_id)
        with self._connect() as db:
            row = db.execute('SELECT blog_id, state FROM attempts WHERE request_sha256=?',
                             (request_sha256,)).fetchone()
        if row is None:
            return 'not_attempted'
        if row[0] != blog_id or row[1] not in ('in_flight', *TERMINAL):
            raise AttemptStoreError()
        return row[1]

    def claim(self, request_sha256, blog_id):
        _validate_key(request_sha256, blog_id)
        attempt_id = str(uuid4())
        now = _utc_now()
        with self._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            inserted = db.execute(
                """INSERT INTO attempts VALUES (?, ?, ?, 'in_flight', ?, ?)
                   ON CONFLICT(request_sha256) DO NOTHING""",
                (request_sha256, blog_id, attempt_id, now, now),
            )
            if inserted.rowcount != 1:
                raise AttemptExists()
        return attempt_id

    def finish(self, request_sha256, blog_id, attempt_id, state):
        _validate_key(request_sha256, blog_id)
        if state not in TERMINAL:
            raise AttemptStoreError()
        with self._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            updated = db.execute(
                """UPDATE attempts SET state=?, updated_at=?
                   WHERE request_sha256=? AND blog_id=? AND attempt_id=? AND state='in_flight'""",
                (state, _utc_now(), request_sha256, blog_id, attempt_id),
            )
            if updated.rowcount != 1:
                raise AttemptStoreError()


if __name__ == '__main__':
    if sys.argv[1:] != ['--initialize']:
        sys.exit('첫 설치만: python -m blogger_attempt_store --initialize')
    try:
        BloggerAttemptStore().initialize()
    except AttemptStoreError as exc:
        sys.exit(str(exc))
    print('Blogger 전송 원장을 초기화했습니다.')
