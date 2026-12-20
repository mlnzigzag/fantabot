"""Interfaccia comune delle fonti dati.

Per aggiungere una fonte basta una classe con questi metodi (e l'attributo name)
che restituisca i modelli di fantabot.models. Vedi docs/fonte-dati.md.
"""
from __future__ import annotations

from typing import Protocol

from ..models import Fixture, Incident, Lineups


class ProviderError(Exception):
    """Errore generico della fonte dati (rete, risposta inattesa, ecc.)."""


class ProviderBlocked(ProviderError):
    """La fonte ha rifiutato la richiesta (HTTP 403/429): il bot rallenta."""


class Provider(Protocol):
    def current_round(self) -> int:
        """Numero della giornata corrente."""

    def round_fixtures(self, rnd: int) -> list[Fixture]:
        """Partite di una giornata, con stato e risultato aggiornati. Lista vuota se non esiste."""

    def incidents(self, event_id: int) -> list[Incident]:
        """Eventi (gol, cartellini, rigori sbagliati, cambi) di una partita."""

    def lineups(self, event_id: int) -> Lineups | None:
        """Formazioni, voti e indisponibili di una partita. None se la fonte non le ha (ancora)."""
