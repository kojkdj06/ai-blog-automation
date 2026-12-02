"""Default-free policy shared by API and UI entry points."""
import os


def legacy_openai_enabled():
    return os.environ.get('AIBLOG_AI_MODE') == 'legacy-openai'
