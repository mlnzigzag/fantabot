"""Testi dei messaggi Telegram (HTML). Esempi in docs/messaggi.md."""
from __future__ import annotations

import re
from datetime import datetime
from html import escape, unescape
from zoneinfo import ZoneInfo

from .models import FINISHED, UNPLAYED, Fixture, Incident, Lineups, TeamLineup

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

def _absent_line(team: str, lineup: TeamLineup) -> str | None:
    """ "<i>Torino</i>: ⛔ R. Rodríguez · 🚑 A. Cacciamani, R. Belghali" """
    parts = []
    for kind, icon in (("suspension", "⛔"), ("injury", "🚑")):
        names = [_e(a.name) for a in lineup.missing if a.kind == kind]
        if names:
            parts.append(f"{icon} " + ", ".join(names))
    return f"<i>{_e(team)}</i>: " + " · ".join(parts) if parts else None


def absentees(matches: list[tuple[Fixture, Lineups]]) -> str | None:
    """Squalificati e infortunati per squadra, in un riquadro richiudibile. None se non c'è nessuno."""
    lines = []
    for fx, lu in matches:
        for team, side in ((fx.home, lu.home), (fx.away, lu.away)):
            line = _absent_line(team, side)
            if line:
                lines.append(line)
    if not lines:
        return None
    return "<blockquote expandable>🩹 <b>Indisponibili</b> (⛔ squalificati, 🚑 infortunati)\n" + "\n".join(lines) + "</blockquote>"


def morning(rnd: int, first: list[Fixture], tz: ZoneInfo, missing: str | None = None) -> str:
    text = f"📅 <b>Oggi inizia la {round_label(rnd)}</b>\n{_first_matches_block(first, tz)}"
    return f"{text}\n\n{missing}" if missing else text


def pre_kickoff(rnd: int, minutes: int, first: list[Fixture], tz: ZoneInfo) -> str:
    return f"⏰ <b>Tra {duration_it(minutes)} inizia la {round_label(rnd)}</b>\n{_first_matches_block(first, tz)}"


def kickoff(rnd: int, first: list[Fixture]) -> str:
    games = ", ".join(matchup(f) for f in first)
    return f"🟢 <b>{round_label(rnd).capitalize()} iniziata!</b>\nIn campo: {games}"


def _lineup_groups(lineup: TeamLineup) -> list[list[str]]:
    """Titolari divisi per reparto secondo il modulo (portiere; difesa; ...), nell'ordine della fonte."""
    starters = lineup.starters
    names = [_e(p.name) for p in starters]
    try:
        sizes = [1] + [int(x) for x in (lineup.formation or "").split("-")]
    except ValueError:
        sizes = []
    if sum(sizes) == len(names) == 11:
        groups, i = [], 0
        for n in sizes:
            groups.append(names[i:i + n])
            i += n
        return groups
    by_role = [[_e(p.name) for p in starters if p.position == r] for r in ("G", "D", "M", "F")]
    other = [_e(p.name) for p in starters if p.position not in ("G", "D", "M", "F")]
    return [g for g in by_role + [other] if g]


def lineups(fx: Fixture, lu: Lineups, tz: ZoneInfo) -> str:
    out = [f"📋 <b>Formazioni ufficiali</b>", f"<b>{matchup(fx)}</b> · ore {hhmm(fx.start_ts, tz)}"]
    for team, side in ((fx.home, lu.home), (fx.away, lu.away)):
        module = f" ({_e(side.formation)})" if side.formation else ""
        out.extend(["", f"<i>{_e(team)}</i>{module}", "; ".join(", ".join(g) for g in _lineup_groups(side))])
    return "\n".join(out)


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

def num_it(x: float, decimals: int = 2) -> str:
    """7.25 -> "7,25", 13.0 -> "13", 6.5 -> "6,5"."""
    text = f"{x:.{decimals}f}".rstrip("0").rstrip(".")
    return text.replace(".", ",").replace("-", "−")


def _score_row(n: int, s) -> str:
    """ "1. N. Rovella (Lazio) <b>15</b> (9 + ⚽ ⚽)", "… <b>−1,5</b> (4,5 − 6 gol subiti)" """
    detail = num_it(s.vote)
    bonus = [_e(t) for t, v in s.events if v >= 0]
    malus = [_e(t) for t, v in s.events if v < 0]
    if bonus:
        detail += " + " + " ".join(bonus)
    if malus:
        detail += " − " + " ".join(malus)
    return f"{n}. {_e(s.name)} ({_e(s.team)}) <b>{num_it(s.total)}</b> ({detail})"


def top_flop_block(top: list, flop: list) -> list[str]:
    out = ["", "🔝 <b>Top</b> (voto + bonus/malus)"]
    out.extend(_score_row(n, s) for n, s in enumerate(top, 1))
    out.extend(["", "🔻 <b>Flop</b>"])
    out.extend(_score_row(n, s) for n, s in enumerate(flop, 1))
    return out


def message_link(chat_id: int, msg_id: int | None) -> str | None:
    """Link a un messaggio: Telegram li dà solo per supergruppi e canali (id -100...), non per i gruppi base."""
    chat = str(chat_id)
    if msg_id is None or not chat.startswith("-100"):
        return None
    return f"https://t.me/c/{chat[4:]}/{msg_id}"


def round_end(rnd: int, regular: list[Fixture], deferred: list[Fixture], tz: ZoneInfo,
              top: list | None = None, flop: list | None = None, links: dict[int, str] | None = None,
              videos: dict[int, str] | None = None) -> str:
    """links: id partita -> link al suo resoconto; il risultato diventa un link (un tocco e si torna su).
    videos: id partita -> highlights su YouTube; icona a fine riga."""
    out = [f"🏁 <b>{round_label(rnd).capitalize()} terminata</b>", ""]
    for f in regular:
        if f.status != FINISHED:
            continue
        link = (links or {}).get(f.id)
        line = f'<a href="{escape(link)}">{score_line(f)}</a>' if link else score_line(f)
        video = (videos or {}).get(f.id)
        out.append(line + _video_icon(video) if video else line)
    if top and flop:
        out.extend(top_flop_block(top, flop))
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


def admin_summary(rnd: int, since: int, until: int, tz: ZoneInfo, lines: list[str]) -> str:
    head = [f"📊 <b>FantaBot · riepilogo {round_label(rnd)}</b>", f"<i>dal {when_it(since, tz)} al {when_it(until, tz)}</i>", ""]
    return "\n".join(head + lines)


# --------------------------------------------------------------------------- highlights

_FOOTER = "\n\n<code>Fonte: "
_HIGHLIGHT = re.compile(r'\n\n🎬 <a href="[^"]*">Highlights</a>')


def _video_icon(url: str) -> str:
    return f' <a href="{escape(url)}">🎬</a>'


def with_highlight(text: str, url: str) -> str:
    """Aggiunge il link agli highlights in fondo al resoconto, prima della riga della fonte.
    Se c'è già un altro video, lo sostituisce."""
    text = _HIGHLIGHT.sub("", text)
    body, sep, source = text.rpartition(_FOOTER)
    if not sep:
        body, source = text, ""
    return f'{body}\n\n🎬 <a href="{escape(url)}">Highlights</a>{sep}{source}'


def with_round_highlight(text: str, fx: Fixture, url: str) -> str:
    """Aggiunge l'icona del video alla riga della partita nel messaggio di fine giornata già inviato."""
    row = re.compile(rf"^(?:<a [^>]*>)?{re.escape(score_line(fx))}(?:</a>)?(?P<old> <a [^>]*>🎬</a>)?$", re.M)
    return row.sub(lambda m: m.group(0).removesuffix(m.group("old") or "") + _video_icon(url), text, count=1)


def with_source(text: str, source: str | None) -> str:
    """Riga in monospace in fondo al messaggio con la fonte dei dati."""
    return f"{text}{_FOOTER}{_e(source)}</code>" if source else text


_TAGS = re.compile(r"</?(b|i|code)>|<blockquote[^>]*>|</blockquote>|<a [^>]*>|</a>")


def to_plain(text: str) -> str:
    """Toglie i tag HTML usati nei messaggi, per la stampa a terminale."""
    return unescape(_TAGS.sub("", text))
