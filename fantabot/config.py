"""Caricamento della configurazione da variabili d'ambiente e file .env.

Tutti i parametri sono documentati in docs/configurazione.md e in .env.example.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import time
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


class ConfigError(Exception):
    """Configurazione mancante o non valida."""


def _get(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(name)
    if value is None or value.strip() == "":
        return default
    return value.strip()


def _int(name: str, default: int) -> int:
    value = _get(name)
    if value is None:
        return default
    try:
        return int(value)
    except ValueError:
        raise ConfigError(f"{name} deve essere un numero intero, trovato {value!r}") from None


def _optional_int(name: str) -> int | None:
    value = _get(name)
    if value is None:
        return None
    try:
        return int(value)
    except ValueError:
        raise ConfigError(f"{name} deve essere un numero intero, trovato {value!r}") from None


def _bool(name: str, default: bool) -> bool:
    value = _get(name)
    if value is None:
        return default
    return value.lower() in {"1", "true", "yes", "on", "si", "sì"}


def _int_list(name: str, default: tuple[int, ...]) -> tuple[int, ...]:
    value = _get(name)
    if value is None:
        return default
    try:
        return tuple(int(x) for x in value.split(",") if x.strip())
    except ValueError:
        raise ConfigError(f"{name} deve essere una lista di interi separati da virgola, trovato {value!r}") from None


def _time(name: str, default: str) -> time:
    value = _get(name, default)
    try:
        hours, minutes = value.split(":")
        return time(int(hours), int(minutes))
    except Exception:
        raise ConfigError(f"{name} deve essere nel formato HH:MM, trovato {value!r}") from None


@dataclass(frozen=True)
class Config:
    # Telegram
    telegram_token: str | None
    chat_ids: tuple[int, ...]
    admin_chat_id: int | None
    # Generale
    tz: ZoneInfo
    db_path: Path
    data_dir: Path
    log_level: str
    tick_seconds: int
    # Fonte dati (SofaScore)
    tournament_id: int
    season_id: int | None
    impersonate: str
    http_timeout: int
    # Fonte di riserva
    fallback_source: str  # "livescore" oppure "none"
    livescore_competition: str
    # Notifiche pre-giornata
    morning_time: time
    pre_kickoff_offsets: tuple[int, ...]
    notify_grace_min: int
    # Fine partita / polling
    ft_publish_delay: int
    poll_interval: int
    poll_start_after: int
    refresh_interval: int
    recovery_days: int
    # Contenuto dei messaggi
    show_substitutions: bool
    show_staff_cards: bool
    player_names: str  # "short" (N. Zaniolo) oppure "full" (Nicolò Zaniolo)
    show_source: bool  # riga "Fonte: ..." in fondo ai messaggi
    show_absentees: bool  # infortunati e squalificati nel messaggio del mattino
    # Formazioni ufficiali: inviate solo se pubblicate prima del termine (minuti prima della prima partita)
    show_lineups: bool
    lineups_deadline: int
    # Top e flop a fine giornata
    top_flop_count: int  # 0 = disattivato
    bonus: dict
    # Highlights su YouTube (spenti senza chiave)
    youtube_api_key: str | None
    youtube_channels: tuple[str, ...]
    highlights_interval: int
    highlights_hours: int
    # Riepilogo per l'admin a fine giornata
    admin_summary: bool


def load_config(env_file: str | None = ".env", require_telegram: bool = True) -> Config:
    """Legge .env (se esiste) e le variabili d'ambiente.

    Le variabili già presenti nell'ambiente hanno la precedenza sul file .env.
    """
    if env_file and Path(env_file).exists():
        from dotenv import load_dotenv

        load_dotenv(env_file, override=False)

    token = _get("TELEGRAM_TOKEN")
    chat_ids = _int_list("TELEGRAM_CHAT_IDS", ())
    if require_telegram:
        if not token:
            raise ConfigError("TELEGRAM_TOKEN non impostato")
        if not chat_ids:
            raise ConfigError("TELEGRAM_CHAT_IDS non impostato (almeno un chat id)")

    tz_name = _get("TZ", "Europe/Rome")
    try:
        tz = ZoneInfo(tz_name)
    except ZoneInfoNotFoundError:
        raise ConfigError(
            f"Fuso orario {tz_name!r} non trovato: installa tzdata (apk add tzdata o pip install tzdata)"
        ) from None

    # Variabile presente ma vuota (o "none") = nessun countdown; assente = default.
    raw_offsets = os.environ.get("PRE_KICKOFF_OFFSETS")
    if raw_offsets is not None and raw_offsets.strip().lower() in {"", "none", "no"}:
        offsets: tuple[int, ...] = ()
    else:
        offsets = tuple(sorted({o for o in _int_list("PRE_KICKOFF_OFFSETS", (120, 60, 35)) if o > 0}, reverse=True))

    player_names = (_get("PLAYER_NAMES", "short") or "short").lower()
    if player_names not in {"short", "full"}:
        raise ConfigError(f"PLAYER_NAMES deve essere 'short' o 'full', trovato {player_names!r}")

    data_dir = Path(_get("DATA_DIR", "data"))

    fallback = (_get("FALLBACK_SOURCE", "livescore") or "livescore").lower()
    if fallback not in {"livescore", "none"}:
        raise ConfigError(f"FALLBACK_SOURCE deve essere 'livescore' o 'none', trovato {fallback!r}")

    from .fantavoto import parse_bonus

    try:
        bonus = parse_bonus(_get("BONUS_MALUS"))
    except ValueError as exc:
        raise ConfigError(f"BONUS_MALUS: {exc}") from None

    from .highlights import DEFAULT_CHANNELS

    raw_channels = [c.strip() for c in (_get("YOUTUBE_CHANNELS") or "").split(",") if c.strip()]
    channels = tuple(c if c.startswith(("@", "UC")) else f"@{c}" for c in raw_channels) or DEFAULT_CHANNELS

    return Config(
        telegram_token=token,
        chat_ids=chat_ids,
        admin_chat_id=_optional_int("ADMIN_CHAT_ID"),
        tz=tz,
        db_path=Path(_get("DB_PATH", str(data_dir / "fantabot.sqlite3"))),
        data_dir=data_dir,
        log_level=(_get("LOG_LEVEL", "INFO") or "INFO").upper(),
        tick_seconds=max(5, _int("TICK_SECONDS", 30)),
        tournament_id=_int("SOFASCORE_TOURNAMENT_ID", 23),
        season_id=_optional_int("SOFASCORE_SEASON_ID"),
        impersonate=_get("SOFASCORE_IMPERSONATE", "chrome") or "chrome",
        http_timeout=_int("HTTP_TIMEOUT", 20),
        fallback_source=fallback,
        livescore_competition=_get("LIVESCORE_COMPETITION", "italy/serie-a") or "italy/serie-a",
        morning_time=_time("MORNING_TIME", "07:30"),
        pre_kickoff_offsets=offsets,
        notify_grace_min=_int("NOTIFY_GRACE_MIN", 15),
        ft_publish_delay=_int("FT_PUBLISH_DELAY", 7),
        poll_interval=max(1, _int("POLL_INTERVAL", 2)),
        poll_start_after=_int("POLL_START_AFTER", 100),
        refresh_interval=max(5, _int("REFRESH_INTERVAL", 180)),
        recovery_days=_int("RECOVERY_DAYS", 4),
        show_substitutions=_bool("SHOW_SUBSTITUTIONS", True),
        show_staff_cards=_bool("SHOW_STAFF_CARDS", False),
        player_names=player_names,
        show_source=_bool("SHOW_SOURCE", True),
        show_absentees=_bool("SHOW_ABSENTEES", True),
        show_lineups=_bool("SHOW_LINEUPS", True),
        lineups_deadline=max(0, _int("LINEUPS_DEADLINE", 30)),
        top_flop_count=max(0, _int("TOP_FLOP_COUNT", 3)),
        bonus=bonus,
        youtube_api_key=_get("YOUTUBE_API_KEY"),
        youtube_channels=channels,
        highlights_interval=max(5, _int("HIGHLIGHTS_INTERVAL", 10)),
        highlights_hours=max(1, _int("HIGHLIGHTS_HOURS", 48)),
        admin_summary=_bool("ADMIN_SUMMARY", True),
    )
