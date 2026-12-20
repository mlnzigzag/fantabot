"""Fonte dati LiveScore (API JSON pubblica dell'app), usata come riserva di SofaScore.

Endpoint usati (base https://prod-public-api.livescore.com/v1/api/app):
  /stage/soccer/{paese}/{torneo}/0?MD=1    -> tutte le partite della stagione (380), con la giornata
  /incidents/soccer/{id}?locale=en         -> gol, assist, rigori, cartellini
  /lineups/soccer/{id}?locale=en           -> cambi (negli incidenti non ci sono), formazioni, indisponibili

L'ultimo numero di /stage/... è lo scarto dall'UTC in ore: con 0 il campo Esd
(AAAAMMGGhhmmss) è in UTC.

Mappatura verificata il 19/12/2026 su Frosinone–Lazio e Inter–Torino (Serie A 26/27),
confrontando con SofaScore. Vedi docs/fonte-dati.md.
"""
from __future__ import annotations

import logging
import re
import time
import unicodedata
from datetime import datetime, timezone
from statistics import median
from typing import Any, Callable

from ..models import FINISHED, NOT_STARTED, Absent, Fixture, Incident, LineupPlayer, Lineups, TeamLineup
from .base import ProviderBlocked, ProviderError

log = logging.getLogger(__name__)

BASE_URL = "https://prod-public-api.livescore.com/v1/api/app"
STAGE_CACHE_SECONDS = 60

# Codici IT degli incidenti.
IT_GOAL = 36
IT_PENALTY_GOAL = 37
IT_MISSED_PENALTY = 38  # senza esito (parato/fuori): IR vale al più "VAR"
IT_OWN_GOAL = 39        # Nm = squadra che beneficia del gol
IT_YELLOW = 43
IT_YELLOW_RED = 44
IT_RED = 45
IT_VAR = 62
IT_ASSIST = 63
IT_SUB_OUT = 4
IT_SUB_IN = 5
POS_COACH = 10  # PosA dell'allenatore (Gasperini, Abate)
# Formazioni (Lu[].Ps): Pos 1-4 = portiere, difensore, centrocampista, attaccante; Fp "linea:posto"
# solo per i titolari. Prima dell'ufficialità Ps contiene solo l'allenatore.
_POSITIONS = {1: "G", 2: "D", 3: "M", 4: "F"}
# Indisponibili (Lu[].IS): Rt 4 = infortunio o malattia (Rs: "Thigh injury", "Illness", "Unknown"),
# Rt 2 = squalifica (Rs: "Yellow card accumulation suspension", Pobega in Fiorentina–Bologna, 16ª).
IS_INJURY = 4
IS_SUSPENSION = 2
_GOALS = {IT_GOAL: "regular", IT_PENALTY_GOAL: "penalty", IT_OWN_GOAL: "own"}
_CARDS = {IT_YELLOW: "yellow", IT_YELLOW_RED: "yellowRed", IT_RED: "red"}
_IGNORED = {IT_VAR, IT_ASSIST, 1038}

# Stato (campo Eps, minuscolo e senza punto finale) -> stato del bot. Durante la partita
# Eps contiene il minuto ("45'") o "HT": tutto ciò che non è qui sotto vale "inprogress".
_STATUS = {
    "ns": NOT_STARTED,
    "ft": FINISHED, "aet": FINISHED, "ap": FINISHED, "pen": FINISHED, "aw": FINISHED, "awarded": FINISHED,
    "postp": "postponed", "postponed": "postponed",
    "canc": "canceled", "cancelled": "canceled", "canceled": "canceled",
    "aband": "abandoned", "abd": "abandoned", "abandoned": "abandoned",
    "susp": "interrupted", "int": "interrupted", "interrupted": "interrupted",
}

# Nomi LiveScore -> nomi SofaScore (shortName), così i messaggi non cambiano con la fonte.
TEAM_DISPLAY = {
    "AS Roma": "Roma",
    "AC Milan": "Milan",
    "Como 1907": "Como",
    "Hellas Verona": "Verona",
    "AC Pisa": "Pisa",
    "Pisa SC": "Pisa",
}

_TEAM_NOISE = {"ac", "as", "ssc", "ss", "us", "fc", "cfc", "afc", "calcio", "1907", "1913", "1919", "hellas", "sc"}


# --------------------------------------------------------------------------- parsing

def team_key(name: str) -> str:
    """Chiave per confrontare i nomi delle squadre tra fonti diverse ("AS Roma" == "Roma")."""
    text = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    words = [w for w in re.split(r"[^a-z0-9]+", text) if w and w not in _TEAM_NOISE]
    return " ".join(words) or text


def _team_name(team: list[dict] | None) -> str:
    name = ((team or [{}])[0].get("Nm") or "?").strip()
    return TEAM_DISPLAY.get(name, name)


def parse_esd(value: Any) -> int:
    """Esd (AAAAMMGGhhmmss, in UTC con lo scarto 0 nell'URL) -> epoch."""
    dt = datetime.strptime(str(value), "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
    return int(dt.timestamp())


def parse_status(eps: Any, esid: Any = None) -> str:
    key = str(eps or "").strip().lower().rstrip(".")
    if key in _STATUS:
        return _STATUS[key]
    if esid == 1:
        return NOT_STARTED
    if esid == 6:
        return FINISHED
    return "inprogress"


def _score(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def event_round(e: dict) -> int | None:
    """Giornata dell'evento. None se ErnInf non è un numero (es. "Regular Season")."""
    value = str(e.get("ErnInf") or "")
    return int(value) if value.isdigit() else None


def parse_event(e: dict[str, Any], rnd: int | None = None) -> Fixture:
    """Converte un evento LiveScore in Fixture (id LiveScore, da abbinare a quello SofaScore)."""
    return Fixture(
        id=int(e["Eid"]),
        round=rnd if rnd is not None else (event_round(e) or 0),
        start_ts=parse_esd(e["Esd"]),
        status=parse_status(e.get("Eps"), e.get("Esid")),
        home=_team_name(e.get("T1")),
        away=_team_name(e.get("T2")),
        home_score=_score(e.get("Tr1")),
        away_score=_score(e.get("Tr2")),
    )


def assign_rounds(events: list[dict]) -> dict[str, int]:
    """Giornata di ogni evento (per Eid), deducendo quelle con ErnInf non numerico.

    Ogni squadra gioca una volta per giornata: un evento senza numero va nella giornata in cui
    mancano entrambe le sue squadre, scegliendo, se più d'una, quella con la data mediana più vicina.
    """
    rounds: dict[str, int] = {}
    teams: dict[int, set[str]] = {}
    starts: dict[int, list[int]] = {}
    unlabeled = []
    for e in events:
        rnd = event_round(e)
        if rnd is None:
            unlabeled.append(e)
            continue
        rounds[str(e["Eid"])] = rnd
        teams.setdefault(rnd, set()).update({_team_name(e.get("T1")), _team_name(e.get("T2"))})
        starts.setdefault(rnd, []).append(parse_esd(e["Esd"]))
    for e in unlabeled:
        home, away = _team_name(e.get("T1")), _team_name(e.get("T2"))
        start = parse_esd(e["Esd"])
        candidates = [r for r, t in teams.items() if home not in t and away not in t]
        if not candidates:
            log.warning("LiveScore: giornata non deducibile per %s – %s (Eid %s)", home, away, e.get("Eid"))
            continue
        best = min(candidates, key=lambda r: abs(median(starts[r]) - start))
        rounds[str(e["Eid"])] = best
        teams[best].update({home, away})
    return rounds


def _person(i: dict, names: str) -> str | None:
    short = i.get("Pn")
    if names == "full":
        full = f"{i.get('Fn') or ''} {i.get('Ln') or ''}".strip()
        return full or short
    return short


def _added(i: dict) -> int | None:
    added = i.get("MinEx")
    return added if added else None


def _flatten(incs: dict) -> list[dict]:
    """Incidenti in ordine cronologico; i gruppi (gol + assist) restano liste."""
    out = []
    for period in sorted(incs or {}, key=lambda p: int(p) if str(p).isdigit() else 99):
        out.extend(incs[period] or [])
    return out


def parse_incidents(raw: dict[str, Any], lineups: dict[str, Any] | None = None,
                    names: str = "short") -> list[Incident]:
    """Converte incidenti (e cambi dalle formazioni) LiveScore in Incident.

    Codici IT: 36 gol, 37 rigore, 39 autogol, 63 assist (nel gruppo del gol), 38 rigore sbagliato
    (senza esito), 43 giallo, 44 doppio giallo, 45 rosso, 62 VAR (ignorato).
    Nm: 1 casa, 2 trasferta. Minuto: Min + MinEx.
    Cartellini: NoP=true = dato a chi non era in campo; PosA=10 = allenatore (staff), altrimenti
    è un giocatore in panchina o già sostituito.
    """
    out: list[Incident] = []
    score = [0, 0]
    for item in _flatten((raw or {}).get("Incs") or {}):
        group = item.get("Incs") or [item]
        main = next((g for g in group if g.get("IT") in _GOALS), None)
        if main is not None:
            assist = next((g for g in group if g.get("IT") == IT_ASSIST), None)
            is_home = main.get("Nm") == 1
            sc = main.get("Sc") or item.get("Sc")
            if isinstance(sc, list) and len(sc) == 2:
                # La squadra che beneficia del gol è quella il cui punteggio sale: vale anche per gli autogol.
                if sc[0] > score[0]:
                    is_home = True
                elif sc[1] > score[1]:
                    is_home = False
                score = list(sc)
            out.append(Incident(
                kind="goal", minute=int(main.get("Min") or 0), added=_added(main), is_home=is_home,
                player=_person(main, names), detail=_GOALS[main["IT"]],
                assist=_person(assist, names) if assist else None,
            ))
            continue
        for i in group:
            it = i.get("IT")
            if it in _CARDS:
                off_pitch = bool(i.get("NoP"))
                staff = i.get("PosA") == POS_COACH or (off_pitch and not i.get("Pnum"))
                out.append(Incident(
                    kind="card", minute=int(i.get("Min") or 0), added=_added(i), is_home=i.get("Nm") == 1,
                    player=_person(i, names), detail=_CARDS[it], staff=staff, bench=off_pitch and not staff,
                ))
            elif it == IT_MISSED_PENALTY:
                out.append(Incident(
                    kind="missed_penalty", minute=int(i.get("Min") or 0), added=_added(i),
                    is_home=i.get("Nm") == 1, player=_person(i, names), detail="",
                ))
            elif it not in _IGNORED:
                log.info("LiveScore: incidente con codice IT %s ignorato (%s %s')", it, i.get("Pn"), i.get("Min"))
    out.extend(parse_subs(lineups, names))
    out.sort(key=lambda x: x.sort_key)
    return out


def parse_subs(lineups: dict[str, Any] | None, names: str = "short") -> list[Incident]:
    """Cambi dalla sezione Subs delle formazioni: IT 5 entra, IT 4 esce, collegati da IDo.

    Un'uscita senza ingresso collegato (es. infortunio a cambi esauriti) diventa un cambio senza
    giocatore entrato, come in SofaScore.
    """
    out = []
    items = _flatten((lineups or {}).get("Subs") or {})
    outs = {(i.get("Nm"), str(i.get("ID"))): i for i in items if i.get("IT") == IT_SUB_OUT}
    paired = {(i.get("Nm"), str(i.get("IDo"))) for i in items if i.get("IT") == IT_SUB_IN}
    for key, i in outs.items():
        if key not in paired:
            out.append(Incident(
                kind="sub", minute=int(i.get("Min") or 0), added=_added(i), is_home=i.get("Nm") == 1,
                player=None, player_out=_person(i, names), detail="regular",
            ))
    for i in items:
        if i.get("IT") != IT_SUB_IN:
            continue
        gone = outs.get((i.get("Nm"), str(i.get("IDo"))))
        out.append(Incident(
            kind="sub", minute=int(i.get("Min") or 0), added=_added(i), is_home=i.get("Nm") == 1,
            player=_person(i, names), player_out=_person(gone, names) if gone else None, detail="regular",
        ))
    return out


def _lineup_name(p: dict, names: str) -> str:
    first, last = (p.get("Fn") or "").strip(), (p.get("Ln") or "").strip()
    if names == "full":
        return p.get("Snm") or f"{first} {last}".strip() or "?"
    if first and last:
        return f"{first[0]}. {last}"
    return p.get("Snm") or last or first or "?"


def _fp_key(p: dict) -> tuple[int, int]:
    try:
        line, place = str(p.get("Fp")).split(":")
        return int(line), int(place)
    except ValueError:
        return 99, 99


def parse_team_lineup(team: dict[str, Any], names: str = "short") -> TeamLineup:
    people = [p for p in team.get("Ps") or [] if _num(p.get("PosA") or p.get("Pos")) != POS_COACH]
    starters = sorted((p for p in people if p.get("Fp")), key=_fp_key)
    bench = [p for p in people if not p.get("Fp")]
    players = [LineupPlayer(_lineup_name(p, names), _POSITIONS.get(_num(p.get("Pos")), ""), False) for p in starters]
    players += [LineupPlayer(_lineup_name(p, names), _POSITIONS.get(_num(p.get("Pos")), ""), True) for p in bench]
    missing = []
    for p in team.get("IS") or []:
        reason = str(p.get("Rs") or "")
        rt = _num(p.get("Rt"))
        if rt == IS_SUSPENSION or "suspen" in reason.lower() or "card" in reason.lower():
            kind = "suspension"
        elif rt == IS_INJURY or "injur" in reason.lower():
            kind = "injury"
        else:
            kind = "other"
        missing.append(Absent(_lineup_name(p, names), kind, reason))
    fo = team.get("Fo") or []
    formation = "-".join(str(x) for x in fo) if fo and starters else None
    return TeamLineup(formation=formation, players=players, missing=missing)


def parse_lineups(raw: dict[str, Any] | None, names: str = "short") -> Lineups | None:
    """Formazioni LiveScore. Ufficiali quando compaiono i titolari; niente voti né statistiche."""
    if not raw:
        return None
    teams = {_num(t.get("Tnb")): t for t in raw.get("Lu") or []}
    home = parse_team_lineup(teams.get(1) or {}, names)
    away = parse_team_lineup(teams.get(2) or {}, names)
    return Lineups(confirmed=bool(home.starters and away.starters), home=home, away=away)


def _num(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def current_round_from(events: list[dict], rounds: dict[str, int], now: int) -> int:
    """Giornata corrente: la prima, in ordine di data, la cui data mediana non è passata da più di 36 ore.

    Usa la mediana e non la prima partita non finita, così un recupero fissato più avanti
    non fa tornare indietro la giornata corrente.
    """
    starts: dict[int, list[int]] = {}
    for e in events:
        rnd = rounds.get(str(e["Eid"]))
        if rnd is not None:
            starts.setdefault(rnd, []).append(parse_esd(e["Esd"]))
    if not starts:
        raise ProviderError("LiveScore: nessuna partita nel torneo")
    medians = sorted((median(s), r) for r, s in starts.items())
    for med, rnd in medians:
        if med >= now - 36 * 3600:
            return rnd
    return medians[-1][1]


# --------------------------------------------------------------------------- client

class LiveScoreProvider:
    name = "LiveScore"

    def __init__(
        self,
        competition: str = "italy/serie-a",
        impersonate: str = "chrome",
        timeout: int = 20,
        player_names: str = "short",
        now: Callable[[], float] = time.time,
    ) -> None:
        from curl_cffi import requests as cffi_requests  # import ritardato: i test non lo richiedono

        self._session = cffi_requests.Session(impersonate=impersonate)
        self._timeout = timeout
        self.competition = competition.strip("/")
        self._names = player_names
        self._now = now
        self._stage: tuple[float, list[dict], dict[str, int]] | None = None

    # ------------------------------------------------------------------ HTTP
    def _get(self, path: str) -> Any:
        url = BASE_URL + path
        try:
            resp = self._session.get(url, timeout=self._timeout)
        except Exception as exc:
            raise ProviderError(f"LiveScore {path}: {exc}") from exc
        if resp.status_code in (403, 429):
            raise ProviderBlocked(f"LiveScore HTTP {resp.status_code} su {path}")
        if resp.status_code == 404:
            return None
        if resp.status_code >= 400:
            raise ProviderError(f"LiveScore HTTP {resp.status_code} su {path}")
        try:
            return resp.json()
        except ValueError as exc:
            raise ProviderError(f"LiveScore {path}: risposta non JSON") from exc

    def _events(self) -> tuple[list[dict], dict[str, int]]:
        """Partite della stagione e loro giornata, con una cache breve: un aggiornamento = una richiesta."""
        now = self._now()
        if self._stage and now - self._stage[0] < STAGE_CACHE_SECONDS:
            return self._stage[1], self._stage[2]
        data = self._get(f"/stage/soccer/{self.competition}/0?MD=1") or {}
        try:
            events = data["Stages"][0]["Events"]
            rounds = assign_rounds(events)
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise ProviderError(f"LiveScore: formato torneo inatteso: {exc!r}") from exc
        self._stage = (now, events, rounds)
        return events, rounds

    # ------------------------------------------------------------------ Provider
    def current_round(self) -> int:
        events, rounds = self._events()
        return current_round_from(events, rounds, int(self._now()))

    def round_fixtures(self, rnd: int) -> list[Fixture]:
        events, rounds = self._events()
        try:
            return [parse_event(e, rnd) for e in events if rounds.get(str(e["Eid"])) == rnd]
        except (KeyError, TypeError, ValueError) as exc:
            raise ProviderError(f"LiveScore: formato partite inatteso (giornata {rnd}): {exc!r}") from exc

    def find_event_id(self, home: str, away: str) -> int | None:
        """Id LiveScore della partita casa–trasferta (in un campionato è unica nella stagione)."""
        events, _ = self._events()
        key = (team_key(home), team_key(away))
        for e in events:
            if (team_key(_team_name(e.get("T1"))), team_key(_team_name(e.get("T2")))) == key:
                return int(e["Eid"])
        return None

    def lineups(self, event_id: int) -> Lineups | None:
        raw = self._get(f"/lineups/soccer/{event_id}?locale=en")
        try:
            return parse_lineups(raw, self._names)
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise ProviderError(f"LiveScore: formato formazioni inatteso (evento {event_id}): {exc!r}") from exc

    def incidents(self, event_id: int) -> list[Incident]:
        raw = self._get(f"/incidents/soccer/{event_id}?locale=en") or {}
        try:
            lineups = self._get(f"/lineups/soccer/{event_id}?locale=en")
        except ProviderError as exc:
            # Meglio un resoconto senza cambi che nessun resoconto.
            log.warning("LiveScore: cambi non disponibili per l'evento %s: %s", event_id, exc)
            lineups = None
        try:
            return parse_incidents(raw, lineups, self._names)
        except (KeyError, TypeError, ValueError) as exc:
            raise ProviderError(f"LiveScore: formato incidenti inatteso (evento {event_id}): {exc!r}") from exc
