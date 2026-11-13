"""Pure session-to-work adapter. No Streamlit or storage I/O.

No work identity or timestamp is generated: both are caller-owned. Existing
history validation does not generate temporary revision identities or timestamps.

Approval/verification fields are historical snapshot data, never an authorization
to restore approval or publish. A later restore UI must invalidate them explicitly.
The caller supplies a recovery UUID even for legacy manual work. Document state
must already refer to that UUID (e.g. app.metadata(work_id=...)); mismatches are
rejected, not silently relinked. No manual file identity/binding is accepted.
"""
from datetime import datetime
import uuid

from recovery import (DEFAULT_MAX_BYTES, META_FIELDS, RecoveryError,
                      RecoveryLimitError, prepare_recovery_work)


class RecoveryAdapterError(ValueError):
    """Invalid adapter input; messages contain no input text or secret values."""


def _ordered(value):
    if type(value) is dict:
        return {key: _ordered(value[key]) for key in sorted(value)}
    if type(value) is list:
        return [_ordered(item) for item in value]
    return value


def build_recovery_work(*, topic, references, draft_title, draft,
                        recovery_work_id, created_at, metadata,
                        max_bytes=DEFAULT_MAX_BYTES):
    """Build a detached, deterministic work dict, without saving a snapshot.

    created_at is a caller-owned, fixed timezone-aware ISO string; it is copied
    unchanged into the existing manual JSON timestamp field. metadata uses the
    app.metadata() field names, not arbitrary session_state. Existing title/body
    fields, if supplied, must agree with the explicit inputs.

    Only pre-existing matching approval versions may be copied; no version,
    verification result or approval is invented or recomputed here.
    """
    if any(type(value) is not str for value in
           (topic, references, draft_title, draft, recovery_work_id, created_at)):
        raise RecoveryAdapterError('Text, work ID and timestamp inputs must be strings.')
    try:
        if str(uuid.UUID(recovery_work_id)) != recovery_work_id:
            raise ValueError()
    except ValueError:
        raise RecoveryAdapterError('Supply a canonical recovery UUID; legacy IDs are not converted.') from None
    try:
        if datetime.fromisoformat(created_at).utcoffset() is None:
            raise ValueError()
    except ValueError:
        raise RecoveryAdapterError('created_at must be a fixed ISO timestamp with timezone.') from None
    if type(metadata) is not dict or not set(metadata) <= META_FIELDS:
        raise RecoveryAdapterError('Unexpected metadata fields; pass work metadata only.')
    for key, expected in (('draft_title', draft_title), ('draft_body', draft)):
        if key in metadata and metadata[key] != expected:
            raise RecoveryAdapterError('Explicit draft inputs and metadata disagree.')
    if metadata.get('approval') is True:
        version = metadata.get('draft_version')
        if type(version) is not str or not version or metadata.get('approved_version') != version:
            raise RecoveryAdapterError('Stored approval versions disagree or are missing.')
    meta = dict(metadata, draft_title=draft_title, draft_body=draft)
    work = {'블로그 주제': topic, '참고자료': references,
            '저장한 날짜와 시간': created_at, 'work_id': recovery_work_id,
            '원고': draft, 'v0.2': meta}
    try:
        validated = prepare_recovery_work(work, max_bytes=max_bytes)
    except RecoveryLimitError:
        raise
    except RecoveryError:
        raise RecoveryAdapterError('Work metadata or document references are invalid for recovery.') from None
    return _ordered(validated)
