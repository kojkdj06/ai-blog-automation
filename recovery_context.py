"""Pure recovery context transitions; no session, files, clocks or UUID allocation.

Keep Contexts in session_state, separate from manual-save authorization/bindings.
source_key is an opaque UI association only, never a path or permission token.
Candidate inspection must be supplied by the future I/O layer. This layer never
restores work, accepts historic approval, deletes candidates or authorizes posting.
Paused contexts deliberately have no automatic retry/resume transition.
"""
from dataclasses import dataclass, replace
from datetime import datetime
from enum import Enum
import re
import uuid

from recovery import (RecoveryConflict, RecoveryError, RecoveryLimitError,
                      RecoverySaveUncertain, Snapshot)


class UnknownHash(Enum):
    UNKNOWN = 'unknown'


UNKNOWN_HASH = UnknownHash.UNKNOWN


@dataclass(frozen=True)
class RecoveryContext:
    recovery_work_id: str
    created_at: str
    source_key: str
    expected_sha256: str | None | UnknownHash = UNKNOWN_HASH
    phase: str = 'pending'
    last_error: str | None = None
    has_content: bool = False
    cleanup_warning_pending: bool = False


@dataclass(frozen=True)
class Contexts:
    """Immutable per-UUID registry; switching never discards another work."""
    entries: tuple[RecoveryContext, ...] = ()
    active_id: str | None = None

    @property
    def active(self):
        return next((c for c in self.entries if c.recovery_work_id == self.active_id), None)


def _token(value):
    if type(value) is not str or re.fullmatch('[0-9a-f]{64}', value) is None:
        raise ValueError('A confirmed snapshot checksum is required.')
    return value


def _put(state, context):
    return Contexts(tuple(c for c in state.entries
                          if c.recovery_work_id != context.recovery_work_id) + (context,),
                    context.recovery_work_id)


def _active(state):
    if state.active is None:
        raise ValueError('No active recovery context.')
    return state.active


def activate(state, *, recovery_work_id, created_at, source_key, has_content):
    """Activate known UUID, or register pending. Caller supplies stable time/UUID.

    Legacy IDs must have a separately allocated recovery UUID. A collision with
    different creation time/source is rejected, never silently rebound.
    """
    if (type(recovery_work_id) is not str or
            str(uuid.UUID(recovery_work_id)) != recovery_work_id):
        raise ValueError('Supply a canonical recovery UUID, not a legacy ID.')
    if type(created_at) is not str or datetime.fromisoformat(created_at).utcoffset() is None:
        raise ValueError('Supply a fixed timezone-aware creation time.')
    if type(source_key) is not str or not source_key or type(has_content) is not bool:
        raise ValueError('Supply an opaque source key and explicit content flag.')
    existing = next((c for c in state.entries if c.recovery_work_id == recovery_work_id), None)
    if existing:
        if (existing.created_at, existing.source_key) != (created_at, source_key):
            raise ValueError('Recovery identity already belongs to another context.')
        return _put(state, replace(existing, has_content=has_content))
    return _put(state, RecoveryContext(recovery_work_id, created_at, source_key,
                                       has_content=has_content))


def manual_save_result(state, *, success, **new_identity):
    """Called only after manual I/O completes. Failure preserves exact state.

    New manual save uses a new UUID/context; no existing recovery entry is removed.
    The recovery source key grants no manual overwrite permission.
    """
    if type(success) is not bool:
        raise ValueError('Explicit manual save outcome required.')
    return activate(state, **new_identity) if success else state


def manual_load_result(state, *, success, **identity):
    """Successful load rechecks candidates, even if returning to a known work."""
    if type(success) is not bool:
        raise ValueError('Explicit manual load outcome required.')
    if not success:
        return state
    activated = activate(state, **identity)
    return _put(activated, replace(_active(activated), expected_sha256=UNKNOWN_HASH,
                                   phase='pending', last_error=None))


def candidates_checked(state, *, snapshot_sha256):
    """None means confirmed absence, not unknown/not-yet-read.

    A found candidate stays blocked. Choosing/applying recovery is a separate
    future UI transaction, never implicit consent to overwrite.
    """
    context = _active(state)
    if context.phase != 'pending':
        raise ValueError('Candidate check is allowed only for pending context.')
    token = None if snapshot_sha256 is None else _token(snapshot_sha256)
    return _put(state, replace(context, expected_sha256=token,
                               phase='ready' if token is None else 'candidate'))


def decline_recovery(state):
    context = _active(state)
    if context.phase != 'candidate':
        raise ValueError('No pending recovery choice.')
    return _put(state, replace(context, phase='paused', last_error='candidate_preserved'))


def can_save(state):
    context = state.active
    return bool(context and context.phase == 'ready' and context.has_content and
                (context.expected_sha256 is None or type(context.expected_sha256) is str))


def save_succeeded(state, snapshot):
    """Accept only confirmed results for the active work; keep fixed created_at.

    No changed timestamp bookkeeping: identical payloads are no-write operations
    in RecoveryStore.save. expected_sha256 is never a manual JSON checksum.
    """
    context = _active(state)
    if not can_save(state) or not isinstance(snapshot, Snapshot):
        raise ValueError('No authorized recovery save in progress.')
    if (snapshot.work.get('work_id') != context.recovery_work_id or
            snapshot.work.get('저장한 날짜와 시간') != context.created_at):
        raise ValueError('Save result belongs to another recovery context.')
    return _put(state, replace(context, expected_sha256=_token(snapshot.sha256),
                               last_error='cleanup_warning' if (snapshot.cleanup_warning or context.cleanup_warning_pending) else None,
                               cleanup_warning_pending=context.cleanup_warning_pending or snapshot.cleanup_warning))


def save_failed(state, error):
    """Pause without exposing error text/data. Uncertain invalidates old token.

    Resolving requires explicit user review in a later I/O layer, no auto retry.
    The attempted hash on RecoverySaveUncertain is not a confirmed save token.
    """
    context = _active(state)
    if not can_save(state):
        raise ValueError('No authorized recovery save in progress.')
    if isinstance(error, RecoverySaveUncertain):
        code, token = 'save_uncertain', UNKNOWN_HASH
    elif isinstance(error, RecoveryConflict):
        code, token = 'conflict', context.expected_sha256
    elif isinstance(error, RecoveryLimitError):
        code, token = 'limit', context.expected_sha256
    elif isinstance(error, RecoveryError):
        code, token = 'save_error', context.expected_sha256
    else:
        raise TypeError('Expected a recovery save error.')
    return _put(state, replace(context, phase='paused', last_error=code,
                               expected_sha256=token))


def inspection_failed(state, error):
    """Pause failed initial inspection; absence was never established."""
    context = _active(state)
    if context.phase != 'pending':
        raise ValueError('No pending candidate inspection.')
    code = ('limit' if isinstance(error, RecoveryLimitError) else
            'conflict' if isinstance(error, RecoveryConflict) else 'inspection_error')
    return _put(state, replace(context, phase='paused', last_error=code,
                               expected_sha256=UNKNOWN_HASH))


def acknowledge_cleanup_warning(state, work_id):
    """Clear only this work's notification; never unlock saves or alter tokens."""
    if not any(c.recovery_work_id == work_id for c in state.entries):
        raise ValueError('Unknown recovery context.')
    return Contexts(tuple(replace(c, cleanup_warning_pending=False,
                           last_error=None if c.last_error == 'cleanup_warning' else c.last_error)
                          if c.recovery_work_id == work_id else c for c in state.entries),
                    state.active_id)


def owns_only_candidate(state, active_work_id, discovery):
    """Require the current source binding AND a confirmed matching save token."""
    context = state.active
    return bool(context and context.phase == 'ready' and
                context.source_key == 'new:' + active_work_id and
                type(context.expected_sha256) is str and
                discovery is not None and not discovery.rejected and
                len(discovery.candidates) == 1 and
                discovery.candidates[0].work_id == context.recovery_work_id and
                discovery.candidates[0].sha256 == context.expected_sha256)
