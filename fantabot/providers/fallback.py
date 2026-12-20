"""Fonte principale con riserva: SofaScore, e LiveScore quando SofaScore non risponde.

Gli id delle partite cambiano da una fonte all'altra, ma le chiavi dei messaggi (fx{id}:ft)
dipendono da loro. Per questo le partite lette dalla riserva vengono abbinate a quelle già nel
database (lette dalla principale) tramite la coppia casa–trasferta, unica in una stagione di
campionato, e ne prendono id, giornata e nomi delle squadre. Una partita mai vista dalla
principale riceve l'id della riserva cambiato di segno (negativo): non può coincidere con un
id SofaScore. Quando la principale torna e la restituisce, la partita provvisoria prende il suo id,
con lo stato e i messaggi già registrati: un resoconto in attesa parte comunque, una volta sola.

Dopo un errore della principale la riserva viene usata direttamente per 1, 2, 4… minuti
(massimo 30); scaduta la pausa si riprova la principale.
"""
from __future__ import annotations

import logging
from dataclasses import replace
from typing import Callable

from ..models import Fixture, Incident, Lineups
from .base import Provider, ProviderError
from .livescore import team_key

log = logging.getLogger(__name__)

MAX_PAUSE = 1800


class FallbackProvider:
    def __init__(
        self,
        primary: Provider,
        secondary,
        db,
        now: Callable[[], int],
        on_switch: Callable[[str], None] | None = None,
        primary_name: str = "SofaScore",
        secondary_name: str = "LiveScore",
        force_secondary: bool = False,
    ) -> None:
        self.primary = primary
        self.secondary = secondary
        self.db = db
        self._now = now
        self.on_switch = on_switch
        self.primary_name = primary_name
        self.secondary_name = secondary_name
        self.force_secondary = force_secondary  # solo per check/preview --source livescore
        self._failures = 0
        self._primary_paused_until = 0
        self._alerted = False
        self.last_source = secondary_name if force_secondary else primary_name

    @property
    def using_secondary(self) -> bool:
        return self._failures > 0

    # ------------------------------------------------------------------ scelta della fonte
    def _run(self, primary_call: Callable, secondary_call: Callable):
        now = int(self._now())
        if not self.force_secondary and now >= self._primary_paused_until:
            try:
                result = primary_call()
            except ProviderError as exc:
                self._primary_failed(now, exc)
            else:
                self._primary_ok(now)
                self.last_source = self.primary_name
                return result
        try:
            result = secondary_call()
            self.last_source = self.secondary_name
            return result
        except ProviderError as exc:
            raise ProviderError(f"{self.primary_name} e {self.secondary_name} non disponibili: {exc}") from exc

    def _event(self, now: int, kind: str, detail: str = "") -> None:
        log_event = getattr(self.db, "log_event", None)
        if log_event:
            log_event(now, kind, detail)

    def _primary_failed(self, now: int, exc: Exception) -> None:
        if not self._failures:
            self._event(now, "fallback_start", str(exc))
        self._event(now, "primary_error", str(exc))
        self._failures += 1
        pause = min(60 * 2 ** (self._failures - 1), MAX_PAUSE)
        self._primary_paused_until = now + pause
        log.warning("%s: %s. Uso %s, riprovo %s tra %ds",
                    self.primary_name, exc, self.secondary_name, self.primary_name, pause)
        if self._failures >= 2 and not self._alerted:  # un errore isolato non merita un avviso
            self._alerted = True
            self._notify(f"{self.primary_name} non risponde ({exc}). Uso {self.secondary_name}.")

    def _primary_ok(self, now: int) -> None:
        if self._failures:
            log.info("%s di nuovo raggiungibile", self.primary_name)
            self._event(now, "fallback_end")
        if self._alerted:
            self._notify(f"{self.primary_name} di nuovo raggiungibile, torno a usarlo.")
        self._failures = 0
        self._primary_paused_until = 0
        self._alerted = False

    def _notify(self, text: str) -> None:
        if self.on_switch:
            self.on_switch(text)

    # ------------------------------------------------------------------ abbinamento id
    def _known(self) -> dict[tuple[str, str], list[Fixture]]:
        known: dict[tuple[str, str], list[Fixture]] = {}
        for fx in self.db.all_fixtures():
            known.setdefault((team_key(fx.home), team_key(fx.away)), []).append(fx)
        return known

    def _map_secondary(self, fixtures: list[Fixture]) -> list[Fixture]:
        known = self._known()
        out = []
        for fx in fixtures:
            candidates = [k for k in known.get((team_key(fx.home), team_key(fx.away)), []) if k.id > 0]
            if candidates:
                # Stessa coppia in stagioni diverse: vale la più vicina nel tempo.
                match = min(candidates, key=lambda k: abs(k.start_ts - fx.start_ts))
                out.append(replace(fx, id=match.id, round=match.round, home=match.home, away=match.away))
            else:
                log.info("%s: %s – %s non abbinata a una partita di %s, id provvisorio %d",
                         self.secondary_name, fx.home, fx.away, self.primary_name, -fx.id)
                out.append(replace(fx, id=-fx.id))
        return out

    def _adopt_provisional(self, fixtures: list[Fixture]) -> None:
        """Le partite con id provvisorio che la principale ora restituisce prendono il suo id."""
        by_pair = {(team_key(f.home), team_key(f.away)): f for f in fixtures}
        for fx in self.db.all_fixtures():
            primary = by_pair.get((team_key(fx.home), team_key(fx.away))) if fx.id < 0 else None
            if primary is not None:
                log.info("Partita %s – %s: id provvisorio %d sostituito da %d di %s",
                         fx.home, fx.away, fx.id, primary.id, self.primary_name)
                self.db.rename_fixture(fx.id, primary.id)

    def _secondary_event_id(self, fixture_id: int) -> int:
        if fixture_id < 0:
            return -fixture_id
        fx = self.db.get_fixture(fixture_id)
        if fx is None:
            raise ProviderError(f"partita {fixture_id} sconosciuta: impossibile cercarla su {self.secondary_name}")
        eid = self.secondary.find_event_id(fx.home, fx.away)
        if eid is None:
            raise ProviderError(f"{fx.home} – {fx.away} non trovata su {self.secondary_name}")
        return eid

    # ------------------------------------------------------------------ Provider
    def current_round(self) -> int:
        return self._run(lambda: self.primary.current_round(), self.secondary.current_round)

    def round_fixtures(self, rnd: int) -> list[Fixture]:
        def primary() -> list[Fixture]:
            fixtures = self.primary.round_fixtures(rnd)
            self._adopt_provisional(fixtures)
            return fixtures

        return self._run(primary, lambda: self._map_secondary(self.secondary.round_fixtures(rnd)))

    def lineups(self, event_id: int) -> Lineups | None:
        if event_id < 0:
            self.last_source = self.secondary_name
            return self.secondary.lineups(-event_id)
        return self._run(lambda: self.primary.lineups(event_id),
                         lambda: self.secondary.lineups(self._secondary_event_id(event_id)))

    def incidents(self, event_id: int) -> list[Incident]:
        if event_id < 0:  # partita vista solo dalla riserva
            self.last_source = self.secondary_name
            return self.secondary.incidents(-event_id)
        return self._run(lambda: self.primary.incidents(event_id),
                         lambda: self.secondary.incidents(self._secondary_event_id(event_id)))
