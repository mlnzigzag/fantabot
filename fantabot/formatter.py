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

def _teams(fx: Fixture):
    return ((True, fx.home), (False, fx.away))


def _team_lines(fx: Fixture, items: list[Incident], render, prefix: str = "") -> list[str]:
    """Una riga per squadra: "🟨 <i>Roma</i>: M. Soulé 39', E. Ndicka 63'"."""
    lines = []
    for is_home, team in _teams(fx):
        parts = [render(i) for i in items if i.is_home == is_home]
        if parts:
            lines.append(f"{prefix}<i>{_e(team)}</i>: " + ", ".join(parts))
    return lines


def _goal_minute(i: Incident) -> str:
    text = minute_str(i)
    if i.detail == "penalty":
        text += " (rig.)"
    elif i.detail == "own":
        text += " (aut.)"
    if i.assist:
        text += f" (ass. {_e(i.assist)})"
    return text


def _goal_lines(goals: list[Incident]) -> list[str]:
    """Un marcatore per riga; più gol dello stesso giocatore sulla stessa riga, ognuno con le sue note:
    "• L. Martínez 50', 89' (ass. N. Barella)"."""
    by_player: dict[str | None, list[Incident]] = {}
    for g in goals:  # già in ordine cronologico: l'ordine delle righe è quello del primo gol
        by_player.setdefault(g.player, []).append(g)
    return [f"• {_e(player)} " + ", ".join(_goal_minute(g) for g in gs) for player, gs in by_player.items()]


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
    """ "46' M. Koné ⇄ M. de Roon": prima chi entra, poi chi esce."""
    when = minute_str(i)
    if i.player is None and i.player_out:
        # Uscito senza che entrasse nessuno (es. infortunio a cambi esauriti)
        why = "uscito per infortunio" if i.detail == "injury" else "uscito"
        return f"{when} {_e(i.player_out)} ({why}, senza sostituto)"
    text = f"{when} {_e(i.player)} ⇄ {_e(i.player_out)}"
    return text + (" (infortunio)" if i.detail == "injury" else "")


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

    # Gol: un blocco per squadra, un marcatore per riga
    if goals:
        for is_home, team in _teams(fx):
            team_goals = [g for g in goals if g.is_home == is_home]
            if team_goals:
                out.extend(["", f"⚽ <b>{_e(team)}</b>"])
                out.extend(_goal_lines(team_goals))
    else:
        out.extend(["", "⚽ Nessun gol"])

    if missed:
        out.extend(["", "❌ <b>Rigori sbagliati</b>"])
        out.extend(_team_lines(fx, missed, _missed))

    # Cartellini: una riga per squadra, il simbolo basta come titolo
    card_lines = _team_lines(fx, reds, _card, "🟥 ") + _team_lines(fx, yellows, _card, "🟨 ")
    if card_lines:
        out.append("")
        out.extend(card_lines)

    # Cambi: in un blocco richiudibile, un cambio per riga
    if show_substitutions and subs:
        body = ["🔄 <b>Cambi</b>"]
        for is_home, team in _teams(fx):
            team_subs = [i for i in subs if i.is_home == is_home]
            if team_subs:
                body.append(f"<i>{_e(team)}</i>")
                body.extend(_sub(i) for i in team_subs)
        out.extend(["", "<blockquote expandable>" + "\n".join(body) + "</blockquote>"])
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


_TAGS = re.compile(r"</?(b|i)>|<blockquote[^>]*>|</blockquote>")


def to_plain(text: str) -> str:
    """Toglie i tag HTML usati nei messaggi, per la stampa a terminale."""
    return unescape(_TAGS.sub("", text))
