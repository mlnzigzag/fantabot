"""Testi dei messaggi Telegram (HTML). Esempi in docs/messaggi.md."""
from __future__ import annotations

import re
from datetime import datetime
from html import escape, unescape
from zoneinfo import ZoneInfo

from .models import FINISHED, UNPLAYED, Fixture, Incident

MISSED_PENALTY_IT = {
    "saved": "parato",
    "off target": "fuori",
    "missed": "fuori",
    "woodwork": "legno",
    "post": "palo",
    "crossbar": "traversa",
}

STATUS_IT = {
    "postponed": "rinviata",
    "canceled": "annullata",
    "cancelled": "annullata",
    "abandoned": "sospesa",
    "removed": "rimossa",
}


def _e(text: str | None) -> str:
    return escape(text or "?")


def hhmm(ts: int, tz: ZoneInfo) -> str:
    return datetime.fromtimestamp(ts, tz).strftime("%H:%M")


_GIORNI = ("lun", "mar", "mer", "gio", "ven", "sab", "dom")


def when_it(ts: int, tz: ZoneInfo) -> str:
    """Es. 'ven 11/12 20:45' (indipendente dal locale di sistema)."""
    dt = datetime.fromtimestamp(ts, tz)
    return f"{_GIORNI[dt.weekday()]} {dt:%d/%m %H:%M}"


def round_label(rnd: int) -> str:
    return f"{rnd}ª giornata"


def duration_it(minutes: int) -> str:
    hours, mins = divmod(minutes, 60)
    parts = []
    if hours:
        parts.append("1 ora" if hours == 1 else f"{hours} ore")
    if mins:
        parts.append("1 minuto" if mins == 1 else f"{mins} minuti")
    return " e ".join(parts) or "0 minuti"


def minute_str(inc: Incident) -> str:
    if not inc.minute_known:
        return ""
    return f"{inc.minute}+{inc.added}'" if inc.added else f"{inc.minute}'"


def _who_when(i: Incident) -> str:
    when = minute_str(i)
    return f"{_e(i.player)} {when}" if when else _e(i.player)


def matchup(fx: Fixture) -> str:
    return f"{_e(fx.home)} – {_e(fx.away)}"


def score_line(fx: Fixture) -> str:
    if fx.home_score is None or fx.away_score is None:
        return matchup(fx)
    return f"{_e(fx.home)} {fx.home_score}–{fx.away_score} {_e(fx.away)}"


def _first_matches_block(first: list[Fixture], tz: ZoneInfo) -> str:
    when = hhmm(first[0].start_ts, tz)
    games = ", ".join(f"<b>{matchup(f)}</b>" for f in first)
    label = "Prima partita" if len(first) == 1 else "Prime partite"
    return f"{label}: {games} alle {when}"


# --------------------------------------------------------------------------- pre-giornata

def morning(rnd: int, first: list[Fixture], tz: ZoneInfo) -> str:
    return f"📅 <b>Oggi inizia la {round_label(rnd)}</b>\n{_first_matches_block(first, tz)}"


def pre_kickoff(rnd: int, minutes: int, first: list[Fixture], tz: ZoneInfo) -> str:
    return f"⏰ <b>Tra {duration_it(minutes)} inizia la {round_label(rnd)}</b>\n{_first_matches_block(first, tz)}"


def kickoff(rnd: int, first: list[Fixture]) -> str:
    games = ", ".join(matchup(f) for f in first)
    return f"🟢 <b>{round_label(rnd).capitalize()} iniziata!</b>\nIn campo: {games}"


# --------------------------------------------------------------------------- fine partita

def _team_lines(fx: Fixture, items: list[Incident], render) -> list[str]:
    lines = []
    for is_home, team in ((True, fx.home), (False, fx.away)):
        parts = [render(i) for i in items if i.is_home == is_home]
        if parts:
            lines.append(f"<i>{_e(team)}</i>: " + ", ".join(parts))
    return lines


def _goal(i: Incident) -> str:
    text = f"{_e(i.player)} {minute_str(i)}"
    if i.detail == "penalty":
        text += " (rig.)"
    elif i.detail == "own":
        text += " (aut.)"
    if i.assist:
        text += f" (ass. {_e(i.assist)})"
    return text


def _card(i: Incident) -> str:
    text = _who_when(i)
    if i.staff:
        text += " (all.)"
    elif i.bench:
        text += " (dalla panchina)"
    if i.detail == "yellowRed":
        text += " (doppio giallo)"
    return text


def _missed(i: Incident) -> str:
    how = MISSED_PENALTY_IT.get(i.detail.lower(), i.detail.lower()) if i.detail else ""
    return f"{_e(i.player)} {minute_str(i)}" + (f" ({_e(how)})" if how else "")


def _sub(i: Incident) -> str:
    if i.player is None and i.player_out:
        # Uscito senza che entrasse nessuno (es. infortunio a cambi esauriti)
        why = "uscito per infortunio" if i.detail == "injury" else "uscito"
        return f"{_e(i.player_out)} {minute_str(i)} ({why}, senza sostituto)"
    text = f"{_e(i.player)} {minute_str(i)} (per {_e(i.player_out)}"
    return text + (", infortunio)" if i.detail == "injury" else ")")


def match_report(
    fx: Fixture,
    incidents: list[Incident],
    show_substitutions: bool = True,
    show_staff_cards: bool = False,
) -> str:
    goals = [i for i in incidents if i.kind == "goal"]
    missed = [i for i in incidents if i.kind == "missed_penalty"]
    cards = [i for i in incidents if i.kind == "card" and (show_staff_cards or not i.staff)]
    yellows = [i for i in cards if i.detail == "yellow"]
    reds = [i for i in cards if i.detail in ("red", "yellowRed")]
    subs = [i for i in incidents if i.kind == "sub"]

    out = [f"🏁 <b>{score_line(fx)}</b>", f"<i>{round_label(fx.round).capitalize()} · finale</i>"]

    def section(title: str, items: list[Incident], render) -> None:
        if items:
            out.append("")
            out.append(title)
            out.extend(_team_lines(fx, items, render))

    if goals:
        section("⚽ <b>Gol</b>", goals, _goal)
    else:
        out.extend(["", "⚽ Nessun gol"])
    section("❌ <b>Rigori sbagliati</b>", missed, _missed)
    section("🟥 <b>Espulsi</b>", reds, _card)
    section("🟨 <b>Ammoniti</b>", yellows, _card)
    if show_substitutions:
        section("🔄 <b>Subentrati</b>", subs, _sub)
    return "\n".join(out)


# --------------------------------------------------------------------------- fine giornata

def round_end(rnd: int, regular: list[Fixture], deferred: list[Fixture], tz: ZoneInfo) -> str:
    out = [f"🏁 <b>{round_label(rnd).capitalize()} terminata</b>", ""]
    out.extend(score_line(f) for f in regular if f.status == FINISHED)
    if deferred:
        out.append("")
        out.append("⏳ <b>Da recuperare</b>")
        for f in deferred:
            if f.status in UNPLAYED:
                note = STATUS_IT.get(f.status, f.status)
            else:
                note = "recupero " + datetime.fromtimestamp(f.start_ts, tz).strftime("%d/%m alle %H:%M")
            out.append(f"{matchup(f)} ({note})")
    return "\n".join(out)


# --------------------------------------------------------------------------- servizio

def admin_alert(text: str) -> str:
    return f"⚠️ <b>FantaBot</b>\n{_e(text)}"


_TAGS = re.compile(r"</?(b|i)>")


def to_plain(text: str) -> str:
    """Toglie i tag HTML usati nei messaggi, per la stampa a terminale."""
    return unescape(_TAGS.sub("", text))
