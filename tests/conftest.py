import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

SAMPLE = ROOT / "tests" / "data" / "round_sample.json"

# Il campione è generato (tests/data è escluso da git): lo rigenera a ogni avvio dei test, così
# segue sempre make_sample.py (anche dopo un aggiornamento automatico sul server).
import runpy  # noqa: E402

runpy.run_path(str(ROOT / "tests" / "make_sample.py"))

_ENV_KEYS = [
    "TELEGRAM_TOKEN", "TELEGRAM_CHAT_IDS", "ADMIN_CHAT_ID", "MORNING_TIME", "PRE_KICKOFF_OFFSETS",
    "NOTIFY_GRACE_MIN", "FT_PUBLISH_DELAY", "POLL_INTERVAL", "POLL_START_AFTER", "REFRESH_INTERVAL",
    "RECOVERY_DAYS", "SHOW_SUBSTITUTIONS", "SHOW_STAFF_CARDS", "PLAYER_NAMES", "SOFASCORE_SEASON_ID",
    "FALLBACK_SOURCE", "LIVESCORE_COMPETITION", "SHOW_SOURCE", "SHOW_ABSENTEES", "SHOW_LINEUPS",
    "LINEUPS_DEADLINE", "TOP_FLOP_COUNT", "BONUS_MALUS", "ADMIN_SUMMARY",
    "YOUTUBE_API_KEY", "YOUTUBE_CHANNELS", "HIGHLIGHTS_INTERVAL", "HIGHLIGHTS_HOURS",
]


@pytest.fixture
def cfg(monkeypatch):
    for k in _ENV_KEYS:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("TZ", "Europe/Rome")
    from fantabot.config import load_config

    return load_config(env_file=None, require_telegram=False)


@pytest.fixture
def sample_path():
    return SAMPLE
