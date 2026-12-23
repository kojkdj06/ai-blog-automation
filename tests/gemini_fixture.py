"""A launcher-confirmed Gemini free run with a temporary ledger and invented answers. No real key, no network."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import gemini_usage as usage
from test_gemini_operating import KEY, response
from test_semantic_review import response_data

SEND = 'gemini_operating.post_gemini'  # the one place that reaches the network


def use_gemini(test, *, verified_sources=True):
    """Switch the free mode on for one test. The app's own limits have their own tests, so they are lifted here.

    verified_sources: treat every registered source as an unchanged public original."""
    path = Path(test.enterContext(TemporaryDirectory())) / 'AIBlogAutomation' / 'gemini-free-v1' / 'usage.sqlite3'
    usage.initialize(path)
    test.enterContext(patch.dict(usage.APP_LIMITS, {name: value * 100 for name, value in usage.APP_LIMITS.items()}))
    test.enterContext(patch.dict(os.environ, dict(
        GEMINI_FREE_ENABLE='1', GEMINI_API_KEY=KEY, GEMINI_FREE_KEY_SHA256=sha256(KEY.encode()).hexdigest(),
        GEMINI_FREE_CONFIRMED_AT=(datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(),
        GEMINI_FREE_LIMITS=json.dumps(usage.APP_LIMITS))))
    test.enterContext(patch('gemini_operating.ledger_path', return_value=path))
    if verified_sources:
        test.enterContext(patch('gemini_operating.check_web_provenance', return_value={'status': 'unchanged'}))
    return path


def draft_answer(draft, *source_ids):
    return response(dict(draft=draft, source_ids=list(source_ids)))


def review_answer(preview, outcome='supports_in_context'):
    return response(response_data(preview, outcome))
