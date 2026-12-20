"""Modelli di dominio, indipendenti dalla fonte dati."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone

FINISHED = "finished"
NOT_STARTED = "notstarted"
IN_PROGRESS = "inprogress"
# Stati di una partita che non verrà giocata nella data prevista.
UNPLAYED = frozenset({"postponed", "canceled", "cancelled", "abandoned", "removed"})


SEASON_START_MONTH = 7  # la stagione di Serie A va da agosto a maggio: luglio separa le stagioni


def season_of(ts: int) -> int:
    """Anno d'inizio della stagione di una partita: 2026 per tutta la 26/27 (luglio 2026 - giugno 2027)."""
    dt = datetime.fromtimestamp(ts, timezone.utc)
    return dt.year if dt.month >= SEASON_START_MONTH else dt.year - 1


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
    bench: bool = False  # cartellino a un giocatore che non era in campo (panchina, già sostituito)

    @property
    def minute_known(self) -> bool:
        # SofaScore dà time=-5 ai cartellini a chi è fuori dal campo: il minuto non è noto.
        return self.minute >= 0

    @property
    def sort_key(self) -> tuple[int, int]:
        # Minuto ignoto: in fondo alla lista
        return (self.minute if self.minute_known else 999, self.added or 0)


@dataclass
class LineupPlayer:
    """Giocatore in distinta. Le statistiche ci sono solo a partita iniziata, e solo su SofaScore."""

    name: str
    position: str = ""  # G | D | M | F, "" se ignota
    substitute: bool = False
    rating: float | None = None  # voto SofaScore; None se non ha giocato abbastanza o fonte senza voti
    minutes: int | None = None
    goals_conceded: int = 0
    penalty_saves: int = 0


@dataclass
class Absent:
    """Giocatore indisponibile. kind: "injury" | "suspension" | "other" (es. scelta del club)."""

    name: str
    kind: str
    detail: str = ""


@dataclass
class TeamLineup:
    formation: str | None = None  # es. "3-5-2"
    players: list[LineupPlayer] = field(default_factory=list)
    missing: list[Absent] = field(default_factory=list)

    @property
    def starters(self) -> list[LineupPlayer]:
        return [p for p in self.players if not p.substitute]


@dataclass
class Lineups:
    """Distinte di una partita. confirmed: formazioni ufficiali (prima sono quelle probabili, o nessuna)."""

    confirmed: bool
    home: TeamLineup
    away: TeamLineup

    def side(self, is_home: bool) -> TeamLineup:
        return self.home if is_home else self.away
