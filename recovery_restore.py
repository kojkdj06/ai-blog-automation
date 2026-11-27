"""Pure preparation of a detached, unapproved NEW work; no files/clock/UUID creation."""
from dataclasses import dataclass
import uuid

from document_state import new_book, search_results, evidence_status
from manual_sources import revision
from recovery import DEFAULT_MAX_BYTES, RecoveryError, prepare_recovery_work
from recovery_adapter import build_recovery_work
from storage import AI_REVIEW_RECORDS
from review_scope_records import HISTORY as SCOPE_HISTORY
from work_topic import REVIEW


def prepare_restored_state(work, *, new_work_id, created_at, max_bytes=DEFAULT_MAX_BYTES):
    """Preserve draft, sources/history; discard current review/candidate decisions.

    Document collection states are reset rather than trusting old paths/attempts.
    No manual binding, filename, old approval or old save token is returned.
    """
    if type(new_work_id) is not str or str(uuid.UUID(new_work_id)) != new_work_id:
        raise RecoveryError('A canonical new work UUID is required.')
    original = prepare_recovery_work(work, max_bytes=max_bytes)
    if new_work_id == original['work_id']:
        raise RecoveryError('Restore requires a distinct new work UUID.')
    meta = original['v0.2']
    sources = meta.get('sources', [])
    common = meta.get('common_search_results', [])
    manual = meta.get('manual_sources', [])
    book = new_book(search_results(sources, common), new_work_id, search_run_id=new_work_id)
    flags = evidence_status(book)
    reset = dict(schema_version='0.2.2', mock=meta.get('mock', True), sources=sources,
                 common_search_results=common, manual_sources=manual,
                 manual_sources_revision=revision(manual), manual_checked_revision='',
                 draft_revision_history=meta.get('draft_revision_history', []),
                 document_states=book, evidence_candidates=None,
                 **{k: v for k, v in flags.items() if k != 'user_approval_current'},
                 verification=[], improvements=[], source_evaluations=[], checked=None,
                 revalidation_needed=True, approval=False, approved_version='', draft_version='')
    for key in (AI_REVIEW_RECORDS, SCOPE_HISTORY, REVIEW):
        if key in meta:
            reset[key] = meta[key]
    validated = build_recovery_work(topic=original['블로그 주제'], references=original['참고자료'],
        draft_title=meta.get('draft_title', ''), draft=original['원고'],
        recovery_work_id=new_work_id, created_at=created_at, metadata=reset, max_bytes=max_bytes)
    checked = validated['v0.2']
    state = dict(topic=validated['블로그 주제'], references=validated['참고자료'],
                 draft=validated['원고'], draft_title=checked['draft_title'],
                 active_work_id=new_work_id, evaluations=[], observed_version='',
                 recovered_from_work_id=original['work_id'])
    if REVIEW in checked:
        state[REVIEW] = checked[REVIEW]
    state[AI_REVIEW_RECORDS] = checked.get(AI_REVIEW_RECORDS, {'version': 1, 'records': []})
    state[SCOPE_HISTORY] = checked.get(SCOPE_HISTORY, [])
    for key in ('sources', 'common_search_results', 'manual_sources', 'manual_checked_revision',
                'draft_revision_history', 'document_states', 'evidence_candidates',
                'evidence_revision', 'evidence_review_required', 'evidence_verification_status',
                'publication_ready', 'verification', 'checked', 'approval', 'approved_version'):
        state[key] = checked[key]
    return state


RESTORE_TRANSACTION = '_recovery_apply_transaction'
_TERMINAL_PHASES = frozenset({'completed', 'rolled_back'})


@dataclass(frozen=True)
class RestoreTransaction:
    phase: str
    before: tuple = ()


class RestoreRollbackError(RecoveryError):
    """Session stays blocked; rollback could not be completed."""


def restore_incomplete(state):
    transaction = state.get(RESTORE_TRANSACTION)
    return (transaction is not None and
            (not isinstance(transaction, RestoreTransaction) or
             transaction.phase not in _TERMINAL_PHASES))


def _rollback_patch(state, transaction):
    # Immutable journal survives any yield/exception between individual writes.
    state[RESTORE_TRANSACTION] = RestoreTransaction('rolling_back', transaction.before)
    for key, existed, value in transaction.before:
        if existed:
            state[key] = value
        else:
            state.pop(key, None)
    state[RESTORE_TRANSACTION] = RestoreTransaction('rolled_back')


def recover_interrupted_patch(state):
    """Run before widgets/review/save. Roll back interrupted work, never finish it.

    Execution-control BaseExceptions deliberately propagate. Another interruption
    leaves a nonterminal journal for the next run. A failed rollback latches a
    blocked state; no automatic retry of that failed rollback is performed.
    """
    transaction = state.get(RESTORE_TRANSACTION)
    if not restore_incomplete(state):
        return True
    if (not isinstance(transaction, RestoreTransaction) or
            transaction.phase not in ('prepared', 'applying', 'rolling_back')):
        return False
    try:
        _rollback_patch(state, transaction)
    except Exception:
        state[RESTORE_TRANSACTION] = RestoreTransaction('blocked', transaction.before)
        return False
    return True


def apply_session_patch(state, updates, remove):
    """Journal first, publish completed last. No BaseException is swallowed.

    Ordinary errors roll back; rollback failure or execution interruption leaves
    the session gated off until pre-render recovery has completed safely.
    Unrelated button/widget keys are never rewritten during rollback.
    """
    remove = tuple(remove)
    if RESTORE_TRANSACTION in updates or RESTORE_TRANSACTION in remove or restore_incomplete(state):
        raise RestoreRollbackError('An incomplete restore must be resolved first.')
    affected = sorted(set(updates) | set(remove))
    before = tuple((key, key in state, state.get(key)) for key in affected)
    transaction = RestoreTransaction('prepared', before)
    state[RESTORE_TRANSACTION] = transaction
    try:
        state[RESTORE_TRANSACTION] = RestoreTransaction('applying', before)
        for key in remove:
            state.pop(key, None)
        for key, value in updates.items():
            state[key] = value
        state[RESTORE_TRANSACTION] = RestoreTransaction('completed')
    except Exception:
        try:
            _rollback_patch(state, transaction)
        except Exception:
            state[RESTORE_TRANSACTION] = RestoreTransaction('blocked', before)
            raise RestoreRollbackError('Restore rollback failed; session actions are blocked.') from None
        raise
