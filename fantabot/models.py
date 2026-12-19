"""Modelli di dominio, indipendenti dalla fonte dati."""
from __future__ import annotations

from dataclasses import dataclass

FINISHED = "finished"
NOT_STARTED = "notstarted"
IN_PROGRESS = "inprogress"
# Stati di una partita che non verrà giocata nella data prevista.
UNPLAYED = frozenset({"postponed", "canceled", "cancelled", "abandoned", "removed"})


@dataclass
class Fixture:
    id: int
    round: int
    start_ts: int  # epoch UTC, secondi
    status: str  # notstarted | inprogress | finished | postponed | canceled | ...
    home: str
    away: str
    home_score: int | None = None
    away_score: int | None = None
    # Valorizzato dal database: istante in cui il bot ha visto la partita passare a "finished".
    # None se la partita era già finita alla prima lettura (avvio del bot) -> nessun messaggio.
    finished_seen_at: int | None = None


@dataclass
class Incident:
    """Evento di una partita già normalizzato.

    kind:
      - "goal"            detail: "regular" | "penalty" | "own"
      - "card"            detail: "yellow" | "red" | "yellowRed"
      - "missed_penalty"  detail: descrizione della fonte (es. "Saved", "Off target")
      - "sub"             detail: "regular" | "injury"  (player = entra, player_out = esce)
    """

    kind: str
    minute: int
    added: int | None
    is_home: bool
    player: str | None
    detail: str
    assist: str | None = None
    player_out: str | None = None
    staff: bool = False  # cartellino a un membro dello staff (allenatore, ecc.)

    @property
    def sort_key(self) -> tuple[int, int]:
        return (self.minute, self.added or 0)
