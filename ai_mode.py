"""Default-free policy shared by API and UI entry points."""
import os


def legacy_openai_enabled():
    return os.environ.get('AIBLOG_AI_MODE') == 'legacy-openai'


def gemini_free_enabled():
    """True only for a launcher-confirmed Gemini free-tier run (never with the legacy OpenAI mode)."""
    return not legacy_openai_enabled() and os.environ.get('GEMINI_FREE_ENABLE') == '1'
