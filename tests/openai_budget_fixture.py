"""Isolate the real budget ledger for existing Fake provider and AppTest coverage."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import os
import uuid

from openai_budget import Approval, Permit, authorize, configured_limits, initialize, latest, sha

LIMITS_ENV = {f'OPENAI_BUDGET_{key}_MICROUSD': value for key, value in
              (('CALL', '1000000'), ('WORK', '10000000'), ('MONTH', '20000000'))}
LIMITS_ENV['AIBLOG_AI_MODE'] = 'legacy-openai'


def use_budget(test):
    root = test.enterContext(TemporaryDirectory())
    path = Path(root) / 'openai.sqlite3'
    initialize(path)
    test.enterContext(patch('openai_work.ledger_path', return_value=path))
    test.enterContext(patch('openai_budget.ledger_path', return_value=path))
    test.enterContext(patch.dict(os.environ, LIMITS_ENV))
    return path


def approved(path, kind, body):
    """Record an explicit test approval for a direct provider invocation."""
    grant = Approval(str(uuid.uuid4()), str(uuid.uuid4()), 'fixture-scope', 'fixture-draft', configured_limits())
    request_hash = sha(body)
    authorize(path, grant, latest(path, grant.work), kind, request_hash)
    return Permit(grant, request_hash)
