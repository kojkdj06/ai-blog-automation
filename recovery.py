"""Independent recovery snapshots; no Streamlit, network, ledger or restore actions.

save(work, expected_sha256=None) creates a snapshot only if none exists. Updates
must supply the sha256 returned by load/save. Unknown top-level/session fields
are omitted; unknown fields inside structured records are rejected. Free text is
preserved, so callers must not pass credentials as draft/reference text.

The project must be on a trusted LOCAL filesystem. Directory identities and
opened files are checked, but this is not a sandbox against a process that can
arbitrarily rename/delete the storage tree. Windows checks the ACLs for the
project/recovery directories and opened files. Network filesystem locking
guarantees are outside this contract. Lock files must never be removed while
the store is in use.
"""
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass, replace
from datetime import datetime, timezone
import errno
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import stat
import threading
import uuid
from weakref import WeakValueDictionary

from review_scope_records import HISTORY as SCOPE_HISTORY
from work_topic import REVIEW
from storage import (AI_REVIEW_RECORDS, MAX_WORK_BYTES, atomic_write, reject_json_constant,
                     unique_json_object, validate_work)

if os.name == 'nt':
    import recovery_acl


WORK_FIELDS = frozenset({'블로그 주제', '참고자료', '저장한 날짜와 시간', '원고', 'work_id', 'v0.2'})
META_FIELDS = frozenset({
    'schema_version', 'mock', 'manual_sources', 'manual_sources_revision',
    'manual_checked_revision', 'evidence_candidates', 'draft_revision_history',
    'document_states', 'evidence_revision', 'evidence_review_required',
    'evidence_verification_status', 'publication_ready', 'common_search_results',
    'sources', 'source_evaluations', 'verification', 'checked', 'revalidation_needed',
    'approval', 'draft_version', 'approved_version', 'draft_title', 'draft_body', 'improvements',
    AI_REVIEW_RECORDS, SCOPE_HISTORY, REVIEW,
})
LEGACY_FIELDS = frozenset({
    'id', 'title', 'source', 'source_type', 'published_at', 'identifier', 'claims',
    'applicable_year', 'policy', 'conditions', 'original', 'searched_at', 'mock', 'topic', 'search_result',
})
RECOVERY_FIELDS = frozenset({'format_version', 'saved_at', 'sha256'})
DEFAULT_MAX_BYTES = MAX_WORK_BYTES
MAX_JSON_DEPTH = 64
MAX_JSON_NODES = 200_000
_WINDOWS = os.name == 'nt'
_THREAD_LOCKS = WeakValueDictionary()
_THREAD_LOCKS_GUARD = threading.Lock()


class RecoveryError(ValueError):
    """Invalid or unavailable recovery data; messages never include work content."""


class RecoveryConflict(RecoveryError):
    """Snapshot changed or is busy; caller must reload and resolve explicitly."""


class RecoveryLimitError(RecoveryError):
    """Snapshot exceeds the configured byte or JSON complexity budget."""


class RecoveryDiscoveryLimit(RecoveryLimitError):
    """Safe reason code, never candidate names/content."""
    def __init__(self, reason):
        self.reason = reason
        super().__init__('Recovery discovery resource limit exceeded.')


class _PathChangedError(OSError):
    """A checked directory/lock identity changed during an operation."""


class RecoverySaveUncertain(RecoveryError):
    """A write was attempted but its outcome cannot be confirmed. Never retry blind."""

    def __init__(self, attempted_sha256):
        self.attempted_sha256 = attempted_sha256
        super().__init__('Save outcome is uncertain; reload and resolve before retrying. '
                         'Do not reuse the previous checksum without reloading.')


class _LockReleaseError(OSError):
    """The operation body completed, but explicit OS unlocking failed."""


@dataclass(frozen=True)
class Snapshot:
    work: dict
    sha256: str
    saved_at: str
    changed: bool = False
    cleanup_warning: bool = False


@dataclass(frozen=True)
class RecoveryCandidate:
    work_id: str
    title: str
    saved_at: str
    sha256: str


@dataclass(frozen=True)
class RecoveryDiscovery:
    candidates: tuple[RecoveryCandidate, ...] = ()
    rejected: int = 0


def _uuid(value):
    try:
        if type(value) is str and str(uuid.UUID(value)) == value:
            return value
    except ValueError:
        pass
    raise RecoveryError('A canonical UUID work_id is required.')


def _preflight(value, limit):
    """Bound work BEFORE deepcopy/JSONEncoder, including its giant-string chunks.

    Walk iterators rather than materializing a list of child nodes. String JSON
    escaping is measured in small pieces so a huge scalar cannot allocate a huge
    escaped string before the byte limit is checked. Cycles/depth/node budgets
    also bound JSON parsing/validation amplification, not just file bytes.
    """
    remaining = limit
    nodes = 0
    active = set()

    def visit(item, depth):
        nonlocal remaining, nodes
        nodes += 1
        if depth > MAX_JSON_DEPTH or nodes > MAX_JSON_NODES:
            raise RecoveryLimitError('Snapshot JSON complexity limit exceeded.')
        if type(item) is str:
            remaining -= 2
            if len(item) > remaining:
                raise RecoveryLimitError('Snapshot byte limit exceeded.')
            for start in range(0, len(item), 8192):
                part = json.encoder.encode_basestring(item[start:start + 8192])
                remaining -= len(part.encode('utf-8')) - 2
                if remaining < 0:
                    raise RecoveryLimitError('Snapshot byte limit exceeded.')
        elif type(item) in (dict, list):
            identity = id(item)
            if identity in active:
                raise RecoveryError('Cyclic snapshot data is not supported.')
            active.add(identity)
            remaining -= 2 + max(0, len(item) - 1)
            if remaining < 0:
                raise RecoveryLimitError('Snapshot byte limit exceeded.')
            try:
                if type(item) is dict:
                    for key, child in item.items():
                        if type(key) is not str:
                            raise RecoveryError('JSON keys must be strings.')
                        visit(key, depth + 1)
                        remaining -= 1
                        visit(child, depth + 1)
                else:
                    for child in item:
                        visit(child, depth + 1)
            finally:
                active.remove(identity)
        else:
            if type(item) not in (int, float, bool, type(None)):
                raise RecoveryError('Only JSON values are supported.')
            if type(item) is int and item.bit_length() > limit * 4:
                raise RecoveryLimitError('Snapshot integer limit exceeded.')
            remaining -= len(json.dumps(item, allow_nan=False))
        if remaining < 0:
            raise RecoveryLimitError('Snapshot byte limit exceeded.')

    visit(value, 0)


def _encoded_chunks(value, limit, *, pretty=False):
    _preflight(value, limit)
    encoder = (json.JSONEncoder(ensure_ascii=False, indent=2, allow_nan=False) if pretty else
               json.JSONEncoder(ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False))
    total = 0
    for chunk in encoder.iterencode(value):
        for start in range(0, len(chunk), 8192):
            text = chunk[start:start + 8192]
            data = text.encode('utf-8')
            # storage.atomic_write uses a text file: Windows expands formatting LF.
            total += len(data) + (text.count('\n') if pretty and _WINDOWS else 0)
            if total > limit:
                raise RecoveryLimitError('Snapshot serialized byte limit exceeded.')
            yield data


def _sha(value, limit=DEFAULT_MAX_BYTES):
    digest = hashlib.sha256()
    for chunk in _encoded_chunks(value, limit):
        digest.update(chunk)
    return digest.hexdigest()


def _legacy_records(rows):
    for row in rows:
        if type(row) is not dict or not set(row) <= LEGACY_FIELDS:
            raise RecoveryError('Unexpected search record fields.')
        if 'search_result' in row:
            # The adapter embeds the RAW record, then adds search_result to the
            # outer record only. A second embedded search_result is never valid.
            legacy = row['search_result']['metadata']['legacy_record']
            if type(legacy) is not dict or set(legacy) != LEGACY_FIELDS - {'search_result'}:
                raise RecoveryError('Unexpected embedded legacy record fields.')


def _work_copy(work, limit=DEFAULT_MAX_BYTES):
    try:
        if type(work) is not dict or not WORK_FIELDS <= work.keys() or type(work['v0.2']) is not dict:
            raise RecoveryError('A complete work document is required.')
        selected = {key: work[key] for key in WORK_FIELDS}
        selected['v0.2'] = {key: value for key, value in work['v0.2'].items() if key in META_FIELDS}
        _preflight(selected, limit)
        result = deepcopy(selected)
        _uuid(result['work_id'])
        validate_work(result)
        meta = result['v0.2']
        if 'mock' in meta and type(meta['mock']) is not bool:
            raise RecoveryError('Mock flag must be boolean.')
        if 'draft_body' in meta and meta['draft_body'] != result['원고']:
            raise RecoveryError('Draft fields disagree.')
        _legacy_records(meta.get('sources', []))
        _legacy_records(meta.get(REVIEW, {}).get('sources', []))
        if meta.get('checked') is not None:
            _legacy_records(meta['checked'][4])
        for key in ('verification', 'improvements', 'source_evaluations'):
            allowed = ({'source_id', 'priority', 'reason'} if key == 'source_evaluations' else
                       {'claim', 'error_type', 'status', 'reason', 'source_ids'})
            if any(set(row) != allowed for row in meta.get(key, [])):
                raise RecoveryError('Unexpected review record fields.')
        for row in (*meta.get('common_search_results', []),
                    *meta.get(REVIEW, {}).get('common_search_results', [])):
            metadata = row.get('metadata', {})
            types = {'mock': bool, 'summary': str, 'summary_kind': str, 'verification_status': str}
            if any(key not in types or type(value) is not types[key] for key, value in metadata.items()):
                raise RecoveryError('Unexpected search metadata fields.')
        return result
    except RecoveryLimitError:
        raise
    except (TypeError, ValueError, KeyError, OverflowError, RecursionError):
        raise RecoveryError('Invalid recovery work document.') from None


def _validate_max_bytes(max_bytes):
    if type(max_bytes) is not int or max_bytes < 1:
        raise RecoveryLimitError('max_bytes must be a positive integer.')


def prepare_recovery_work(work, *, max_bytes=DEFAULT_MAX_BYTES):
    """Return a detached work using the store's bounded allowlist policy.

    Pure validation: no files, locks, clock or identity generation. The budget
    bounds work content; save additionally budgets its timestamp/hash envelope
    and pretty serialization (including Windows newline expansion).
    Unknown root/metadata fields follow the existing store projection policy.
    Existing RecoveryError subclasses propagate unchanged.
    """
    _validate_max_bytes(max_bytes)
    return _work_copy(work, max_bytes)


def _lock_fd(fd):
    os.lseek(fd, 0, os.SEEK_SET)
    if _WINDOWS:
        import msvcrt
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock_fd(fd):
    if _WINDOWS:
        import msvcrt
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_UN)


def _safe_path(path):
    for part in (path, *path.parents):
        if _is_link(part):
            raise RecoveryError('Linked recovery paths are not supported.')
    if path.exists() and not stat.S_ISREG(path.stat().st_mode):
        raise RecoveryError('Recovery target must be a regular file.')
    if path.exists() and path.stat().st_nlink != 1:
        raise RecoveryError('Hard-linked recovery targets are not supported.')


def _is_link(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return (stat.S_ISLNK(info.st_mode) or
            bool(getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT))


def _identity(info):
    if not info.st_ino:
        raise RecoveryError('Filesystem does not provide stable file identities.')
    return info.st_dev, info.st_ino


def _opened_identity(fd, path):
    info = os.fstat(fd)
    named = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or
            _is_link(path) or _identity(info) != _identity(named)):
        raise RecoveryError('Opened recovery file identity or links are unsafe.')
    if _WINDOWS:
        _require_private_acl(fd=fd)
    elif info.st_uid != os.geteuid() or info.st_mode & 0o022:
        raise RecoveryError('Recovery files must be owned by this user and not writable by others.')
    return _identity(info)


def _require_private_acl(**target):
    try:
        recovery_acl.require_private(**target)
    except OSError:
        raise RecoveryError('Windows ACL must verify a trusted owner and restricted recovery writes.') from None


def _read_up_to(file, limit):
    return file.read(limit + 1)


def _json_complexity(raw):
    """Reject excessive token/container counts before allocating parsed objects.

    This is a conservative resource scan, not a JSON validator; json.loads still
    validates syntax, duplicate keys and constants afterwards.
    """
    quoted = escaped = atom = False
    depth = nodes = 0
    for byte in raw:
        if quoted:
            if escaped:
                escaped = False
            elif byte == 92:
                escaped = True
            elif byte == 34:
                quoted = False
            continue
        if byte in b' \r\n\t,:]}':
            atom = False
            if byte in b']}':
                depth -= 1
            continue
        if byte in b'{[':
            atom = False
            depth += 1
            nodes += 1
        elif byte == 34:
            quoted = True
            atom = False
            nodes += 1
        elif not atom:
            atom = True
            nodes += 1
        if depth > MAX_JSON_DEPTH or nodes > MAX_JSON_NODES:
            raise RecoveryLimitError('Recovery JSON complexity limit exceeded before parsing.')


class RecoveryStore:
    def __init__(self, project_root=None, *, max_bytes=DEFAULT_MAX_BYTES):
        """max_bytes bounds actual JSON file bytes, including indentation/header.

        Default 16 MiB leaves room for about fifty before/after snapshots of a
        100 KiB draft plus metadata. It is configurable; history is never pruned.
        """
        _validate_max_bytes(max_bytes)
        self.max_bytes = max_bytes
        project = Path(project_root) if project_root is not None else Path(__file__).parent
        self.root = project.absolute() / 'data' / 'private' / 'recovery'

    def _directories(self):
        signature = []
        for part in (self.root, *self.root.parents):
            info = part.lstat()
            if _is_link(part) or not stat.S_ISDIR(info.st_mode):
                raise RecoveryError('Recovery ancestors must be real directories.')
            if part in (self.root, *self.root.parents[:3]):
                if _WINDOWS:
                    _require_private_acl(path=part)
                elif info.st_uid != os.geteuid() or info.st_mode & 0o022:
                    raise RecoveryError('Project/recovery directories must be owned by this user and not writable by others.')
            signature.append((str(part), _identity(info)))
        return tuple(signature)

    def path_for(self, work_id):
        return self.root / (_uuid(work_id) + '.json')

    @contextmanager
    def _locked(self, work_id):
        path = self.path_for(work_id)
        _safe_path(path)
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        _safe_path(path)
        directories = self._directories()
        lock_path = path.with_suffix('.lock')
        _safe_path(lock_path)
        key = os.path.normcase(str(lock_path))
        with _THREAD_LOCKS_GUARD:
            guard = _THREAD_LOCKS.get(key)
            if guard is None:
                guard = threading.Lock()
                _THREAD_LOCKS[key] = guard
        if not guard.acquire(blocking=False):
            raise RecoveryConflict('Snapshot is busy.')
        try:
            flags = os.O_RDWR | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0)
            with os.fdopen(os.open(lock_path, flags, 0o600), 'r+b', buffering=0) as lock:
                identity = _opened_identity(lock.fileno(), lock_path)
                def verify():
                    try:
                        if (self._directories() != directories or
                                _opened_identity(lock.fileno(), lock_path) != identity):
                            raise _PathChangedError('Recovery directory or lock was replaced.')
                    except (RecoveryError, OSError):
                        raise _PathChangedError('Recovery directory or lock was replaced.') from None
                if os.fstat(lock.fileno()).st_size == 0:
                    lock.write(b'\0')
                try:
                    _lock_fd(lock.fileno())
                except OSError as error:
                    if error.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                        raise RecoveryConflict('Snapshot is busy.') from None
                    raise
                body_failed = False
                try:
                    verify()
                    yield path, verify
                    verify()
                except BaseException:
                    body_failed = True
                    raise
                finally:
                    try:
                        _unlock_fd(lock.fileno())
                    except OSError:
                        # Closing the descriptor below still releases its lock.
                        # Never mask an operation error with a cleanup error.
                        if not body_failed:
                            raise _LockReleaseError('Explicit snapshot unlock failed.') from None
                # Keep the lock file: unlinking it can split competing locks across inodes.
        finally:
            guard.release()

    def _read(self, path, work_id, *, budget=None):
        _safe_path(path)
        try:
            flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
            with os.fdopen(os.open(path, flags), 'rb') as file:
                _opened_identity(file.fileno(), path)
                before = os.fstat(file.fileno())
                if before.st_size > self.max_bytes:
                    raise RecoveryLimitError('Recovery file exceeds max_bytes; nothing was read.')
                if budget is not None and before.st_size > budget['remaining']:
                    raise RecoveryDiscoveryLimit('bytes')
                read_limit = min(self.max_bytes, budget['remaining']) if budget is not None else self.max_bytes
                raw = _read_up_to(file, read_limit)
                if budget is not None:
                    budget['remaining'] -= len(raw)
                    if budget['remaining'] < 0:
                        raise RecoveryDiscoveryLimit('bytes')
                if len(raw) > self.max_bytes:
                    raise RecoveryLimitError('Recovery file grew beyond max_bytes.')
                after = os.fstat(file.fileno())
                _opened_identity(file.fileno(), path)
                if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                    raise RecoveryError('Recovery file changed while reading.')
        except FileNotFoundError:
            return None
        try:
            _json_complexity(raw)
            payload = json.loads(raw, object_pairs_hook=unique_json_object, parse_constant=reject_json_constant)
            _preflight(payload, self.max_bytes)
            if type(payload) is not dict:
                raise RecoveryError('Invalid snapshot object.')
            info = payload.pop('_recovery')
            if (type(info) is not dict or set(info) != RECOVERY_FIELDS or
                    type(info['format_version']) is not int or info['format_version'] != 1):
                raise RecoveryError('Unsupported recovery format.')
            if type(info['sha256']) is not str or re.fullmatch('[0-9a-f]{64}', info['sha256']) is None:
                raise RecoveryError('Invalid snapshot checksum.')
            if datetime.fromisoformat(info['saved_at']).utcoffset() is None:
                raise RecoveryError('Snapshot time must include a timezone.')
            work = _work_copy(payload, self.max_bytes)
            if work['work_id'] != work_id or _sha(payload, self.max_bytes) != _sha(work, self.max_bytes):
                raise RecoveryError('Snapshot identity or field mismatch.')
            header = {k: info[k] for k in ('format_version', 'saved_at')}
            expected = _sha(dict(work, _recovery=header), self.max_bytes)
            if not hmac.compare_digest(expected, info['sha256']):
                raise RecoveryError('Snapshot checksum mismatch.')
            return Snapshot(work, expected, info['saved_at'])
        except RecoveryLimitError:
            raise
        except (TypeError, ValueError, KeyError, OverflowError, RecursionError):
            raise RecoveryError('Invalid or unsupported recovery snapshot.') from None

    def discover(self, *, max_entries=20000, max_candidates=2000, max_total_bytes=256 * 1024 * 1024):
        """Inspect bounded directory entries; return validated summaries only.

        Trusted local directory premise matches load/save. No JSON replacement
        or deletion; load may create persistent lock files. No raw names/errors
        are returned for rejected entries. Titles are clipped to 200 characters
        for the listing; body/session/private metadata never enter the result.
        This is an observation, not a reservation against future filesystem edits.
        """
        for limit in (max_entries, max_candidates, max_total_bytes):
            if type(limit) is not int or limit < 1:
                raise RecoveryLimitError('Discovery limits must be positive integers.')
        budget = {'remaining': max_total_bytes}
        try:
            _safe_path(self.root / '00000000-0000-4000-8000-000000000000.json')
            if not self.root.exists():
                return RecoveryDiscovery()
            signature = self._directories()
            names = []
            rejected = 0
            with os.scandir(self.root) as entries:
                for count, entry in enumerate(entries, 1):
                    if count > max_entries:
                        raise RecoveryDiscoveryLimit('entries')
                    if not entry.name.endswith('.json'):
                        continue
                    try:
                        work_id = _uuid(entry.name[:-5])
                    except RecoveryError:
                        continue
                    if len(names) >= max_candidates:
                        raise RecoveryDiscoveryLimit('candidates')
                    names.append(work_id)
            candidates = []
            for work_id in sorted(names):
                try:
                    result = self.load(work_id, _budget=budget)
                    if result is None:
                        rejected += 1  # Removed during scan: not confirmed absent at startup.
                        continue
                    if len(result.saved_at) > 128:
                        raise RecoveryError('Invalid listing timestamp.')
                    candidates.append(RecoveryCandidate(work_id,
                        result.work['v0.2'].get('draft_title', '')[:200],
                        result.saved_at, result.sha256))
                except RecoveryDiscoveryLimit:
                    raise
                except (RecoveryError, OSError):
                    rejected += 1
            if self._directories() != signature:
                raise RecoveryError('Recovery directory changed during discovery.')
            return RecoveryDiscovery(tuple(candidates), rejected)
        except OSError:
            raise RecoveryError('Recovery candidates could not be inspected.') from None

    def load(self, work_id, *, _budget=None):
        """Read and validate only; never apply state or change approval/identities."""
        path = self.path_for(work_id)
        try:
            _safe_path(path)
            if not self.root.exists():
                return None
            with self._locked(work_id) as (path, verify):
                result = self._read(path, work_id, budget=_budget)
                verify()
                return result
        except OSError:
            raise RecoveryError('Snapshot could not be read.') from None

    def save(self, work, *, expected_sha256):
        """Compare-and-swap under an OS lock; None explicitly means first creation.

        Returns Snapshot(changed=False) without writing if allowed content is
        unchanged. Even an identical stale writer must first reload its token.
        cleanup_warning=True means the result was verified after a cleanup/write
        error. RecoverySaveUncertain means the caller MUST reload and resolve;
        it must not automatically retry using its previous token.
        """
        data = prepare_recovery_work(work, max_bytes=self.max_bytes)
        if expected_sha256 is not None and (type(expected_sha256) is not str or
                re.fullmatch('[0-9a-f]{64}', expected_sha256) is None):
            raise RecoveryError('Invalid expected snapshot checksum.')
        proposed = None
        try:
            with self._locked(data['work_id']) as (path, verify):
                current = self._read(path, data['work_id'])
                if (current.sha256 if current else None) != expected_sha256:
                    raise RecoveryConflict('Snapshot changed; reload before saving.')
                if current and _sha(current.work, self.max_bytes) == _sha(data, self.max_bytes):
                    proposed = current
                    return current
                info = dict(format_version=1, saved_at=datetime.now(timezone.utc).isoformat())
                token = _sha(dict(data, _recovery=info), self.max_bytes)
                payload = dict(data, _recovery=dict(info, sha256=token))
                for _ in _encoded_chunks(payload, self.max_bytes, pretty=True):
                    pass
                verify()
                proposed = Snapshot(deepcopy(data), token, info['saved_at'], changed=True)
                atomic_write(path, payload, max_bytes=self.max_bytes)
                return proposed
        except OSError as error:
            if proposed is not None:
                if isinstance(error, _PathChangedError):
                    # Do not verify a commit through a replacement directory.
                    raise RecoverySaveUncertain(proposed.sha256) from None
                return self._confirm_save(data['work_id'], proposed, expected_sha256)
            raise RecoveryError('Snapshot could not be saved; retry after checking storage.') from None

    def _confirm_save(self, work_id, proposed, previous_sha256):
        """Reacquire the lock and inspect the committed file, never write/rollback.

        Failure to unlock the verification handle does not invalidate a read
        completed while locked. The descriptor is closed before returning.
        """
        verified = None
        try:
            with self._locked(work_id) as (path, verify):
                verified = self._read(path, work_id)
                verify()
        except _LockReleaseError:
            pass
        except (OSError, RecoveryError):
            raise RecoverySaveUncertain(proposed.sha256) from None
        if verified is not None and verified.sha256 == proposed.sha256:
            return replace(verified, changed=proposed.changed, cleanup_warning=True)
        if (verified.sha256 if verified else None) == previous_sha256:
            raise RecoveryError('Save was not committed; the previous snapshot is unchanged.') from None
        raise RecoverySaveUncertain(proposed.sha256) from None

    def archive(self, work_id, *, expected_sha256, destination):
        """Move a confirmed snapshot out of discovery into a new folder; never delete.

        The JSON moves under the OS lock only while its checksum still equals
        expected_sha256, so a snapshot changed by anyone else stays in place.
        The lock file follows after the lock is released. Returns False when only
        the lock file could not be moved; a lone lock file is never a candidate.
        """
        if type(expected_sha256) is not str or re.fullmatch('[0-9a-f]{64}', expected_sha256) is None:
            raise RecoveryError('A confirmed snapshot checksum is required.')
        destination = Path(destination).absolute()
        if destination == self.root or self.root in destination.parents:
            raise RecoveryError('Archive must be outside the recovery folder.')
        path = self.path_for(work_id)
        try:
            _safe_path(destination)
            destination.mkdir(parents=True, exist_ok=False, mode=0o700)
            with self._locked(work_id) as (path, verify):
                current = self._read(path, work_id)
                if current is None or current.sha256 != expected_sha256:
                    raise RecoveryConflict('Snapshot changed; it was kept in place.')
                verify()
                os.replace(path, destination / path.name)
        except OSError:
            raise RecoveryError('Snapshot could not be archived.') from None
        try:
            os.replace(path.with_suffix('.lock'), destination / path.with_suffix('.lock').name)
        except OSError:
            return False
        return True
