"""Fantavoto per top e flop della giornata: voto SofaScore + bonus/malus (valori in BONUS_MALUS).

Gol, assist, cartellini, autogol e rigori sbagliati vengono dagli incidenti (gli stessi del
resoconto); gol subiti, rigori parati e minuti del portiere dalle statistiche delle formazioni.
I giocatori si abbinano per nome: incidenti e formazioni arrivano dalla stessa fonte.
Il voto SofaScore (un decimale) viene arrotondato al mezzo punto, come una pagella: 8,8 → 9,
8,2 → 8, 9,3 → 9,5.
"""
from __future__ import annotations

import math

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


def half_point(rating: float) -> float:
    """Arrotonda al mezzo punto più vicino (a metà strada si arrotonda in su): 8,75 → 9, 8,7 → 8,5."""
    return math.floor(rating * 2 + 0.5 + 1e-9) / 2


@dataclass
class Score:
    name: str
    team: str
    rating: float  # voto SofaScore originale
    vote: float  # voto arrotondato al mezzo punto
    total: float  # fantavoto = vote + bonus/malus
    events: list[tuple[str, float]] = field(default_factory=list)  # es. [("⚽", 3), ("🟨", -0.5)]

    @property
    def tokens(self) -> list[str]:
        return [t for t, _ in self.events]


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

            events: list[tuple[str, float]] = []
            events += [("⚽", bonus["gol"])] * goals
            events += [("🅰️", bonus["assist"])] * assists
            if cards & {"red", "yellowRed"}:  # l'espulsione assorbe l'eventuale ammonizione
                events.append(("🟥", bonus["espulsione"]))
            elif "yellow" in cards:
                events.append(("🟨", bonus["ammonizione"]))
            events += [("autogol", bonus["autogol"])] * own
            events += [("❌ rig. sbagliato", bonus["rigore_sbagliato"])] * missed
            if p.position == "G":
                events += [("🧤 rig. parato", bonus["rigore_parato"])] * p.penalty_saves
                if p.goals_conceded:
                    label = f"{p.goals_conceded} gol subit{'o' if p.goals_conceded == 1 else 'i'}"
                    events.append((label, p.goals_conceded * bonus["gol_subito"]))
                elif not p.substitute and (p.minutes or 0) >= FULL_MATCH:
                    events.append(("porta inviolata", bonus["porta_inviolata"]))
            vote = half_point(p.rating)
            total = round(vote + sum(v for _, v in events), 2)
            out.append(Score(p.name, team, p.rating, vote, total, events))
    return out


def top_flop(scores: list[Score], count: int) -> tuple[list[Score], list[Score]]:
    top = sorted(scores, key=lambda s: (-s.total, -s.rating, s.name))[:count]
    flop = sorted(scores, key=lambda s: (s.total, s.rating, s.name))[:count]
    return top, flop
