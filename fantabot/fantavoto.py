"""Fantavoto per top e flop della giornata: voto SofaScore + bonus/malus (valori in BONUS_MALUS).

Gol, assist, cartellini, autogol e rigori sbagliati vengono dagli incidenti (gli stessi del
resoconto); gol subiti, rigori parati e minuti del portiere dalle statistiche delle formazioni.
I giocatori si abbinano per nome: incidenti e formazioni arrivano dalla stessa fonte.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .models import Fixture, Incident, Lineups

DEFAULT_BONUS = {
    "gol": 3.0,
    "assist": 1.0,
    "ammonizione": -0.5,
    "espulsione": -1.0,
    "autogol": -2.0,
    "rigore_sbagliato": -3.0,
    "rigore_parato": 3.0,
    "gol_subito": -1.0,
    "porta_inviolata": 1.0,
}

FULL_MATCH = 90  # minuti: la porta inviolata vale solo per il portiere in campo per tutta la partita


def parse_bonus(text: str | None) -> dict[str, float]:
    """"gol=3,assist=1,ammonizione=-0.5" -> valori; le voci non indicate restano quelle di default."""
    values = dict(DEFAULT_BONUS)
    for part in (text or "").split(","):
        if not part.strip():
            continue
        key, sep, value = part.partition("=")
        key = key.strip().lower()
        if not sep or key not in values:
            raise ValueError(f"voce sconosciuta {part.strip()!r} (valide: {', '.join(DEFAULT_BONUS)})")
        values[key] = float(value.strip())
    return values


@dataclass
class Score:
    name: str
    team: str
    rating: float
    total: float
    events: list[str] = field(default_factory=list)  # es. ["⚽", "⚽", "🅰️", "🟨"]


def match_scores(fx: Fixture, lineups: Lineups, incidents: list[Incident], bonus: dict[str, float]) -> list[Score]:
    """Fantavoto dei giocatori con voto SofaScore di una partita."""
    out = []
    for is_home, team in ((True, fx.home), (False, fx.away)):
        for p in lineups.side(is_home).players:
            if p.rating is None:
                continue
            mine = [i for i in incidents if i.player == p.name and not i.staff]
            goals = sum(1 for i in mine if i.kind == "goal" and i.detail != "own" and i.is_home == is_home)
            own = sum(1 for i in mine if i.kind == "goal" and i.detail == "own" and i.is_home != is_home)
            assists = sum(1 for i in incidents if i.kind == "goal" and i.detail != "own"
                          and i.assist == p.name and i.is_home == is_home)
            cards = {i.detail for i in mine if i.kind == "card" and i.is_home == is_home}
            missed = sum(1 for i in mine if i.kind == "missed_penalty" and i.is_home == is_home)

            total = p.rating
            events: list[str] = []
            total += goals * bonus["gol"]
            events += ["⚽"] * goals
            total += assists * bonus["assist"]
            events += ["🅰️"] * assists
            if cards & {"red", "yellowRed"}:  # l'espulsione assorbe l'eventuale ammonizione
                total += bonus["espulsione"]
                events.append("🟥")
            elif "yellow" in cards:
                total += bonus["ammonizione"]
                events.append("🟨")
            total += own * bonus["autogol"]
            events += ["autogol"] * own
            total += missed * bonus["rigore_sbagliato"]
            events += ["❌ rig. sbagliato"] * missed
            if p.position == "G":
                total += p.penalty_saves * bonus["rigore_parato"]
                events += ["🧤 rig. parato"] * p.penalty_saves
                if p.goals_conceded:
                    total += p.goals_conceded * bonus["gol_subito"]
                    events.append(f"{p.goals_conceded} gol subit{'o' if p.goals_conceded == 1 else 'i'}")
                elif not p.substitute and (p.minutes or 0) >= FULL_MATCH:
                    total += bonus["porta_inviolata"]
                    events.append("porta inviolata")
            out.append(Score(p.name, team, p.rating, round(total, 2), events))
    return out


def top_flop(scores: list[Score], count: int) -> tuple[list[Score], list[Score]]:
    top = sorted(scores, key=lambda s: (-s.total, -s.rating, s.name))[:count]
    flop = sorted(scores, key=lambda s: (s.total, s.rating, s.name))[:count]
    return top, flop
