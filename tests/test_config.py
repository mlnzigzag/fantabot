from datetime import time

import pytest

from fantabot.config import ConfigError, load_config


def test_defaults(cfg):
    assert cfg.morning_time == time(7, 30)
    assert cfg.pre_kickoff_offsets == (120, 60, 35)
    assert cfg.tournament_id == 23
    assert cfg.season_id is None
    assert cfg.show_substitutions and not cfg.show_staff_cards


def test_offsets_sorted_and_deduplicated(cfg, monkeypatch):
    monkeypatch.setenv("PRE_KICKOFF_OFFSETS", "35, 120,60,60,0")
    assert load_config(None, require_telegram=False).pre_kickoff_offsets == (120, 60, 35)


def test_offsets_empty_disables(cfg, monkeypatch):
    monkeypatch.setenv("PRE_KICKOFF_OFFSETS", "")
    assert load_config(None, require_telegram=False).pre_kickoff_offsets == ()


def test_multiple_chats(cfg, monkeypatch):
    monkeypatch.setenv("TELEGRAM_TOKEN", "x")
    monkeypatch.setenv("TELEGRAM_CHAT_IDS", "-1001, -1002")
    assert load_config(None).chat_ids == (-1001, -1002)


def test_missing_token(cfg):
    with pytest.raises(ConfigError):
        load_config(None, require_telegram=True)


@pytest.mark.parametrize("var,value", [("MORNING_TIME", "7.30"), ("POLL_INTERVAL", "due"), ("PLAYER_NAMES", "x")])
def test_invalid_values(cfg, monkeypatch, var, value):
    monkeypatch.setenv(var, value)
    with pytest.raises(ConfigError):
        load_config(None, require_telegram=False)


def test_version_from_file():
    from pathlib import Path

    from fantabot import __version__

    assert __version__ == (Path(__file__).resolve().parent.parent / "VERSION").read_text().strip()
