"""Fonte dati SofaScore (API JSON non ufficiale del sito).

Le richieste passano da curl_cffi con impersonate="chrome": SofaScore sta dietro
Cloudflare, che rifiuta (403) i client riconoscibili dall'impronta TLS, come curl
o httpx, anche con uno user agent da browser.

Endpoint usati (base https://www.sofascore.com/api/v1):
  /unique-tournament/{t}/seasons                       -> stagioni (la prima è la corrente)
  /unique-tournament/{t}/season/{s}/rounds             -> giornata corrente
  /unique-tournament/{t}/season/{s}/events/round/{n}   -> partite di una giornata
  /event/{id}/incidents                                -> gol, cartellini, cambi, ...
  /event/{id}/lineups                                  -> formazioni, voti, indisponibili
"""
from __future__ import annotations

import logging
from typing import Any

from ..models import Absent, Fixture, Incident, LineupPlayer, Lineups, TeamLineup
from .base import ProviderBlocked, ProviderError

log = logging.getLogger(__name__)

BASE_URL = "https://www.sofascore.com/api/v1"


# --------------------------------------------------------------------------- parsing

def _person_name(obj: dict | None, style: str) -> str | None:
    if not obj:
        return None
    if style == "short":
        return obj.get("shortName") or obj.get("name")
    return obj.get("name") or obj.get("shortName")


def _team_name(team: dict) -> str:
    return team.get("shortName") or team.get("name") or "?"


def parse_event(e: dict[str, Any]) -> Fixture:
    """Converte un evento SofaScore in Fixture."""
    return Fixture(
        id=int(e["id"]),
        round=int((e.get("roundInfo") or {}).get("round") or 0),
        start_ts=int(e["startTimestamp"]),
        status=str((e.get("status") or {}).get("type") or "unknown"),
        home=_team_name(e.get("homeTeam") or {}),
        away=_team_name(e.get("awayTeam") or {}),
        home_score=(e.get("homeScore") or {}).get("current"),
        away_score=(e.get("awayScore") or {}).get("current"),
    )


def parse_incidents(raw: list[dict[str, Any]], names: str = "short") -> list[Incident]:
    """Converte gli incidenti SofaScore in Incident, scartando quelli non rilevanti.

    Mappatura verificata su dati reali della Serie A 26/27:
      goal / regular | penalty | ownGoal          (assist in assist1)
      card / yellow | red | yellowRed             (rescinded=true -> annullato; staff: manager senza player;
                                                   time=-5: dato a chi è fuori dal campo, minuto ignoto)
      inGamePenalty / missed                      (description: "Off target", "Saved", ...)
      substitution / regular | injury             (playerIn entra, playerOut esce)
    Ignorati: period, injuryTime, varDecision.
    """
    out: list[Incident] = []
    for i in raw:
        itype = i.get("incidentType")
        iclass = i.get("incidentClass")
        minute = int(i.get("time") or 0)
        added = i.get("addedTime")
        if added in (None, 0, 999):
            added = None
        is_home = bool(i.get("isHome"))

        if itype == "goal":
            detail = {"penalty": "penalty", "ownGoal": "own"}.get(iclass, "regular")
            out.append(
                Incident(
                    kind="goal",
                    minute=minute,
                    added=added,
                    is_home=is_home,
                    player=_person_name(i.get("player"), names) or i.get("playerName"),
                    detail=detail,
                    assist=_person_name(i.get("assist1"), names),
                )
            )
        elif itype == "card":
            if i.get("rescinded"):
                continue
            player = _person_name(i.get("player"), names)
            staff = player is None and bool(i.get("manager"))
            if staff:
                player = _person_name(i.get("manager"), names)
            out.append(
                Incident(
                    kind="card",
                    minute=minute,
                    added=added,
                    is_home=is_home,
                    player=player or i.get("playerName"),
                    detail=str(iclass or "yellow"),
                    staff=staff,
                    bench=not staff and minute < 0,
                )
            )
        elif itype == "inGamePenalty" and iclass == "missed":
            out.append(
                Incident(
                    kind="missed_penalty",
                    minute=minute,
                    added=added,
                    is_home=is_home,
                    player=_person_name(i.get("player"), names) or i.get("playerName"),
                    detail=str(i.get("description") or ""),
                )
            )
        elif itype == "substitution":
            injury = iclass == "injury" or bool(i.get("injury"))
            out.append(
                Incident(
                    kind="sub",
                    minute=minute,
                    added=added,
                    is_home=is_home,
                    player=_person_name(i.get("playerIn"), names),
                    player_out=_person_name(i.get("playerOut"), names),
                    detail="injury" if injury else "regular",
                )
            )
    out.sort(key=lambda x: x.sort_key)
    return out


# Indisponibili: reason 1 = infortunio, 11 = squalifica per somma di ammonizioni, 4 = scelta del club
# (verificati sulla 15ª-17ª giornata 26/27). Le squalifiche si riconoscono anche dalla descrizione.
MISSING_INJURY = {1}
MISSING_SUSPENSION = {11}


def _absent_kind(reason: Any, description: str) -> str:
    desc = description.lower()
    if reason in MISSING_SUSPENSION or "suspen" in desc or "card" in desc:
        return "suspension"
    if reason in MISSING_INJURY or "injur" in desc:
        return "injury"
    return "other"


def _num(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def parse_team_lineup(side: dict[str, Any] | None, names: str = "short") -> TeamLineup:
    side = side or {}
    players = []
    for p in side.get("players") or []:
        person = p.get("player") or {}
        stats = p.get("statistics") or {}
        rating = stats.get("rating")
        players.append(LineupPlayer(
            name=_person_name(person, names) or "?",
            position=str(p.get("position") or person.get("position") or ""),
            substitute=bool(p.get("substitute")),
            rating=float(rating) if rating is not None else None,
            minutes=_num(stats["minutesPlayed"]) if "minutesPlayed" in stats else None,
            goals_conceded=_num(stats.get("goalsConceded")),
            penalty_saves=_num(stats.get("penaltySave")),
        ))
    missing = []
    for m in side.get("missingPlayers") or []:
        if m.get("type", "missing") != "missing":  # es. "doubtful": in dubbio, non indisponibile
            continue
        description = str(m.get("description") or "")
        missing.append(Absent(_person_name(m.get("player"), names) or "?",
                              _absent_kind(m.get("reason"), description), description))
    return TeamLineup(formation=side.get("formation") or None, players=players, missing=missing)


def parse_lineups(raw: dict[str, Any] | None, names: str = "short") -> Lineups | None:
    """Formazioni SofaScore. Prima dell'ufficialità (confirmed=false) i giocatori sono quelli probabili."""
    if not raw:
        return None
    return Lineups(confirmed=bool(raw.get("confirmed")),
                   home=parse_team_lineup(raw.get("home"), names),
                   away=parse_team_lineup(raw.get("away"), names))


# --------------------------------------------------------------------------- client

class SofaScoreProvider:
    name = "SofaScore"

    def __init__(
        self,
        tournament_id: int = 23,
        season_id: int | None = None,
        impersonate: str = "chrome",
        timeout: int = 20,
        player_names: str = "short",
    ) -> None:
        from curl_cffi import requests as cffi_requests  # import ritardato: i test non lo richiedono

        self._session = cffi_requests.Session(impersonate=impersonate)
        self._timeout = timeout
        self.tournament_id = tournament_id
        self._season_id = season_id
        self._season_fixed = season_id is not None  # SOFASCORE_SEASON_ID impostato: non si cambia
        self._names = player_names

    # ------------------------------------------------------------------ HTTP
    def _get(self, path: str) -> Any:
        url = BASE_URL + path
        try:
            resp = self._session.get(url, timeout=self._timeout)
        except Exception as exc:  # errori di rete, timeout, DNS...
            raise ProviderError(f"{path}: {exc}") from exc
        if resp.status_code in (403, 429):
            raise ProviderBlocked(f"HTTP {resp.status_code} su {path}")
        if resp.status_code == 404:
            return None
        if resp.status_code >= 400:
            raise ProviderError(f"HTTP {resp.status_code} su {path}")
        try:
            return resp.json()
        except ValueError as exc:
            raise ProviderError(f"{path}: risposta non JSON") from exc

    # ------------------------------------------------------------------ dati grezzi
    @property
    def season_id(self) -> int:
        if self._season_id is None:
            data = self._get(f"/unique-tournament/{self.tournament_id}/seasons")
            try:
                self._season_id = int(data["seasons"][0]["id"])
            except (TypeError, KeyError, IndexError, ValueError) as exc:
                raise ProviderError("impossibile determinare la stagione corrente") from exc
            log.info("Stagione rilevata automaticamente: %s", self._season_id)
        return self._season_id

    def seasons(self) -> list[dict]:
        data = self._get(f"/unique-tournament/{self.tournament_id}/seasons") or {}
        return data.get("seasons", [])

    def raw_round_events(self, rnd: int) -> list[dict]:
        data = self._get(f"/unique-tournament/{self.tournament_id}/season/{self.season_id}/events/round/{rnd}")
        return (data or {}).get("events", [])

    def raw_incidents(self, event_id: int) -> list[dict]:
        data = self._get(f"/event/{event_id}/incidents")
        return (data or {}).get("incidents", [])

    # ------------------------------------------------------------------ Provider
    def _refresh_season(self) -> None:
        """Rileva di nuovo la stagione corrente, così il bot passa da solo alla stagione successiva."""
        if self._season_fixed or self._season_id is None:
            return
        try:
            latest = int(self.seasons()[0]["id"])
        except (IndexError, KeyError, TypeError, ValueError):
            return  # risposta inattesa: si tiene la stagione nota
        if latest != self._season_id:
            log.info("Nuova stagione rilevata: %s (prima %s)", latest, self._season_id)
            self._season_id = latest

    def current_round(self) -> int:
        self._refresh_season()
        data = self._get(f"/unique-tournament/{self.tournament_id}/season/{self.season_id}/rounds")
        try:
            return int(data["currentRound"]["round"])
        except (TypeError, KeyError, ValueError) as exc:
            raise ProviderError("risposta /rounds senza currentRound") from exc

    def round_fixtures(self, rnd: int) -> list[Fixture]:
        events = self.raw_round_events(rnd)
        try:
            return [parse_event(e) for e in events]
        except (KeyError, TypeError, ValueError) as exc:
            raise ProviderError(f"formato partite inatteso (giornata {rnd}): {exc!r}") from exc

    def raw_lineups(self, event_id: int) -> dict | None:
        return self._get(f"/event/{event_id}/lineups")

    def lineups(self, event_id: int) -> Lineups | None:
        raw = self.raw_lineups(event_id)
        try:
            return parse_lineups(raw, self._names)
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise ProviderError(f"formato formazioni inatteso (evento {event_id}): {exc!r}") from exc

    def incidents(self, event_id: int) -> list[Incident]:
        raw = self.raw_incidents(event_id)
        try:
            return parse_incidents(raw, self._names)
        except (KeyError, TypeError, ValueError) as exc:
            raise ProviderError(f"formato incidenti inatteso (evento {event_id}): {exc!r}") from exc
