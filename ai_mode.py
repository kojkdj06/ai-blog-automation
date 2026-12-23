"""Whether this run may use the only AI connection the app has, the free Gemini one."""
import os


def gemini_free_enabled():
    """True only for a launcher-confirmed Gemini free-tier run."""
    return os.environ.get('GEMINI_FREE_ENABLE') == '1'
