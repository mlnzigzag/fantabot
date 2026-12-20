"""Fonte dati simulata: riproduce una giornata già giocata, registrata con `record`.

Lo stato di ogni partita dipende dall'orologio simulato:
  prima del calcio d'inizio -> notstarted
  per MATCH_MINUTES minuti   -> inprogress
  dopo                       -> stato registrato (di solito finished)
Le partite registrate come rinviate restano rinviate.
Le formazioni registrate (con voti) sono restituite solo dal calcio d'inizio: prima la
partita ha soltanto gli indisponibili, come le formazioni non ancora ufficiali.
"""
from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

from ..clock import Clock
from ..models import IN_PROGRESS, NOT_STARTED, UNPLAYED, Fixture, Incident, Lineups
from .sofascore import parse_event, parse_incidents, parse_lineups

MATCH_MINUTES = 115


class ReplayProvider:
    name = "SofaScore"  # i file di replay sono registrati da SofaScore

    def __init__(self, path: str | Path, clock: Clock, player_names: str = "short") -> None:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        self.round: int = int(data["round"])
        self._events: list[dict] = data["events"]
        self._incidents: dict[str, list[dict]] = {str(k): v for k, v in data.get("incidents", {}).items()}
        self._lineups: dict[str, dict] = {str(k): v for k, v in data.get("lineups", {}).items()}
        self._clock = clock
        self._names = player_names

    def fixtures_final(self) -> list[Fixture]:
        return [parse_event(e) for e in self._events]

    def current_round(self) -> int:
        return self.round

    def round_fixtures(self, rnd: int) -> list[Fixture]:
        if rnd != self.round:
            return []
        now = self._clock.now()
        out = []
        for fx in self.fixtures_final():
            if fx.status in UNPLAYED:
                out.append(fx)
            elif now < fx.start_ts:
                out.append(replace(fx, status=NOT_STARTED, home_score=None, away_score=None))
            elif now < fx.start_ts + MATCH_MINUTES * 60:
                out.append(replace(fx, status=IN_PROGRESS))
            else:
                out.append(fx)
        return out

    def incidents(self, event_id: int) -> list[Incident]:
        return parse_incidents(self._incidents.get(str(event_id), []), self._names)

    def lineups(self, event_id: int) -> Lineups | None:
        lineups = parse_lineups(self._lineups.get(str(event_id)), self._names)
        fx = next((f for f in self.fixtures_final() if f.id == event_id), None)
        if lineups is None or fx is None or self._clock.now() >= fx.start_ts:
            return lineups
        for side in (lineups.home, lineups.away):
            side.players = []
        lineups.confirmed = False
        return lineups
