"""Logica del bot: un ciclo (tick) ogni TICK_SECONDS.

Ogni tick:
  1. aggiorna il calendario (ogni REFRESH_INTERVAL minuti)
  2. controlla lo stato delle partite in corso (ogni POLL_INTERVAL minuti, solo se serve)
  3. invia i messaggi dovuti, una sola volta per chat (tabella notifications)

Tutto è idempotente: dopo un riavvio il bot riprende senza doppioni, e i messaggi
"a orario" (mattino, countdown, inizio) scaduti da più di NOTIFY_GRACE_MIN minuti
vengono saltati invece che inviati in ritardo. Dettagli in docs/architettura.md.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable

from . import formatter as fmt
from .clock import Clock
from .config import Config
from .db import DB
from .models import FINISHED, UNPLAYED, Fixture
from .notifier import NotifyError, NotifyPermanentError
from .providers.base import Provider, ProviderError

log = logging.getLogger(__name__)

DAY = 86400
LIVE_HORIZON = DAY          # oltre 24h dal calcio d'inizio una partita non si controlla più
FT_LATE_LIMIT = 6 * 3600    # resoconto di fine partita: inviato anche in ritardo, fino a 6 ore
OPEN_ROUNDS_LOOKBACK = 60 * DAY


@dataclass
class RoundPlan:
    """Come il bot vede una giornata.

    regular   partite giocate nel weekend della giornata
    deferred  rinviate/annullate o recuperi fissati oltre RECOVERY_DAYS dal primo calcio d'inizio
    """

    first_kickoff: int | None
    first_matches: list[Fixture]
    regular: list[Fixture]
    deferred: list[Fixture]

    @classmethod
    def build(cls, fixtures: list[Fixture], recovery_days: int) -> "RoundPlan":
        playable = [f for f in fixtures if f.status not in UNPLAYED]
        if not playable:
            return cls(None, [], [], list(fixtures))
        first = min(f.start_ts for f in playable)
        limit = first + recovery_days * DAY
        regular = [f for f in playable if f.start_ts <= limit]
        regular_ids = {f.id for f in regular}
        deferred = [f for f in fixtures if f.id not in regular_ids]
        first_matches = [f for f in regular if f.start_ts == first]
        return cls(first, first_matches, regular, deferred)

    @property
    def complete(self) -> bool:
        return bool(self.regular) and all(f.status == FINISHED for f in self.regular)


class _RenderLater(Exception):
    """Il testo non si può ancora comporre (fonte dati non raggiungibile): si riprova al prossimo tick."""


class Engine:
    def __init__(
        self,
        cfg: Config,
        db: DB,
        provider: Provider,
        notifier,
        clock: Clock,
        admin_notifier=None,
        heartbeat_path: Path | None = None,
    ) -> None:
        self.cfg = cfg
        self.db = db
        self.provider = provider
        self.notifier = notifier
        self.admin_notifier = admin_notifier
        self.clock = clock
        self.heartbeat_path = heartbeat_path
        self._last_poll = 0
        self._blocked_until = 0
        self._failures = 0
        self._alerted = False
        self._dead_chats: set[int] = set()  # chat che Telegram rifiuta in modo permanente

    # ================================================================== tick
    def tick(self) -> None:
        now = self.clock.now()
        self._maybe_refresh(now)
        self._maybe_poll(now)
        self._process(now)
        self._heartbeat(now)

    # ================================================================== fonte dati
    def _call(self, now: int, fn: Callable, *args):
        """Chiama la fonte dati gestendo errori e backoff. Restituisce None se non disponibile."""
        if now < self._blocked_until:
            return None
        try:
            result = fn(*args)
        except ProviderError as exc:
            self._on_failure(now, exc)
            return None
        self._on_success()
        return result

    def _on_failure(self, now: int, exc: Exception) -> None:
        self._failures += 1
        delay = min(60 * 2 ** (self._failures - 1), 1800)
        self._blocked_until = now + delay
        log.warning("Fonte dati: %s (errore n.%d, riprovo tra %ds)", exc, self._failures, delay)
        if self._failures >= 3 and not self._alerted:
            self._alerted = True
            self.notify_admin(f"Fonte dati non raggiungibile: {exc}. Continuo a riprovare.")

    def _on_success(self) -> None:
        if self._failures:
            log.info("Fonte dati di nuovo raggiungibile")
            if self._alerted:
                self.notify_admin("Fonte dati di nuovo raggiungibile.")
        self._failures = 0
        self._alerted = False

    def notify_admin(self, text: str) -> None:
        """Avviso a ADMIN_CHAT_ID, se impostato."""
        if not self.admin_notifier or self.cfg.admin_chat_id is None:
            return
        try:
            self.admin_notifier.send(self.cfg.admin_chat_id, fmt.admin_alert(text))
        except NotifyError as exc:
            log.warning("Avviso admin non inviato: %s", exc)

    def _upsert(self, fixtures: list[Fixture], now: int) -> None:
        for fx in fixtures:
            if self.db.upsert_fixture(fx, now):
                log.info("Fine partita rilevata: %s %s-%s %s (id %s)",
                         fx.home, fx.home_score, fx.away_score, fx.away, fx.id)

    def _maybe_refresh(self, now: int) -> None:
        last = int(self.db.meta_get("last_refresh") or 0)
        if now - last < self.cfg.refresh_interval * 60:
            return
        current = self._call(now, self.provider.current_round)
        if current is None:
            return
        rounds = {current - 1, current, current + 1} | self.db.open_rounds(now - OPEN_ROUNDS_LOOKBACK)
        for rnd in sorted(r for r in rounds if r >= 1):
            fixtures = self._call(now, self.provider.round_fixtures, rnd)
            if fixtures is None:
                return
            self._upsert(fixtures, now)
        self.db.meta_set("last_refresh", now)
        log.info("Calendario aggiornato (giornata corrente %d, giornate lette %s)", current, sorted(rounds))

    def _maybe_poll(self, now: int) -> None:
        if now - self._last_poll < self.cfg.poll_interval * 60:
            return
        live = self.db.live_candidates(now, self.cfg.poll_start_after * 60, LIVE_HORIZON)
        if not live:
            return
        self._last_poll = now
        for rnd in sorted({f.round for f in live}):
            fixtures = self._call(now, self.provider.round_fixtures, rnd)
            if fixtures is None:
                return
            self._upsert(fixtures, now)

    # ================================================================== messaggi
    def _process(self, now: int) -> None:
        chats = [c for c in self.db.enabled_chats() if c not in self._dead_chats]
        if not chats:
            return
        for season, rnd in self.db.rounds_between(now - 7 * DAY, now + 2 * DAY):
            fixtures = self.db.season_round(season, rnd)
            plan = RoundPlan.build(fixtures, self.cfg.recovery_days)
            # La stagione è nella chiave: la 1ª giornata 27/28 non è la 1ª giornata 26/27.
            prefix = f"{season}/r{rnd}"
            if plan.first_kickoff is not None:
                self._pre_round(rnd, prefix, plan, chats, now)
            self._match_reports(fixtures, chats, now)
            if plan.first_kickoff is not None:
                self._round_end(rnd, prefix, plan, chats, now)

    def _morning_ts(self, first_kickoff: int) -> int:
        day = datetime.fromtimestamp(first_kickoff, self.cfg.tz).date()
        return int(datetime.combine(day, self.cfg.morning_time, tzinfo=self.cfg.tz).timestamp())

    def _pre_round(self, rnd: int, prefix: str, plan: RoundPlan, chats: list[int], now: int) -> None:
        tz = self.cfg.tz
        first = plan.first_kickoff
        grace = self.cfg.notify_grace_min * 60
        morning = self._morning_ts(first)

        if morning <= first:
            self._dispatch(chats, f"{prefix}:morning", morning, now, grace,
                           lambda: fmt.morning(rnd, plan.first_matches, tz))
        for minutes in self.cfg.pre_kickoff_offsets:
            due = first - minutes * 60
            if due < morning:
                continue  # cadrebbe prima del messaggio del mattino: non ha senso
            self._dispatch(chats, f"{prefix}:pre{minutes}", due, now, grace,
                           lambda m=minutes: fmt.pre_kickoff(rnd, m, plan.first_matches, tz))
        self._dispatch(chats, f"{prefix}:kickoff", first, now, grace,
                       lambda: fmt.kickoff(rnd, plan.first_matches))

    def _match_reports(self, fixtures: list[Fixture], chats: list[int], now: int) -> None:
        delay = self.cfg.ft_publish_delay * 60
        for fx in fixtures:
            if fx.finished_seen_at is None:
                continue
            self._dispatch(chats, f"fx{fx.id}:ft", fx.finished_seen_at + delay, now, FT_LATE_LIMIT,
                           lambda fx=fx: self._render_report(fx, now))

    def _render_report(self, fx: Fixture, now: int) -> str:
        incidents = self._call(now, self.provider.incidents, fx.id)
        if incidents is None:
            raise _RenderLater
        return fmt.match_report(fx, incidents, self.cfg.show_substitutions, self.cfg.show_staff_cards)

    def _round_end(self, rnd: int, prefix: str, plan: RoundPlan, chats: list[int], now: int) -> None:
        if not plan.complete:
            return
        key = f"{prefix}:end"
        text: str | None = None
        for chat in chats:
            if self.db.notif_status(chat, key):
                continue
            ft = [(f, self.db.notif_status(chat, f"fx{f.id}:ft")) for f in plan.regular]
            if any(st is None and f.finished_seen_at is not None for f, st in ft):
                continue  # aspetta che tutti i resoconti siano usciti
            if not any(st == "sent" for _, st in ft):
                # Giornata finita senza che il bot abbia seguito nessuna partita (es. primo avvio).
                self.db.mark(chat, key, "skipped", now)
                continue
            if text is None:
                text = fmt.round_end(rnd, plan.regular, plan.deferred, self.cfg.tz)
            self._send(chat, key, text, now)

    def _dispatch(self, chats: list[int], key: str, due: int, now: int, grace: int,
                  render: Callable[[], str]) -> None:
        if now < due:
            return
        targets = [c for c in chats if self.db.notif_status(c, key) is None]
        if not targets:
            return
        if now - due > grace:
            for chat in targets:
                self.db.mark(chat, key, "skipped", now)
            log.info("Messaggio %s saltato: scaduto da %d minuti", key, (now - due) // 60)
            return
        try:
            text = render()
        except _RenderLater:
            return
        for chat in targets:
            self._send(chat, key, text, now)

    def _send(self, chat: int, key: str, text: str, now: int) -> None:
        if chat in self._dead_chats:
            return
        try:
            self.notifier.send(chat, text)
        except NotifyPermanentError as exc:
            # Riprovare non serve: si smette di scrivere a questa chat fino al prossimo riavvio.
            self._dead_chats.add(chat)
            log.error("Chat %s non raggiungibile: %s. Nessun altro invio fino al riavvio", chat, exc)
            self.notify_admin(f"Non riesco a scrivere nella chat {chat}: {exc}. "
                              "Correggi TELEGRAM_CHAT_IDS nel .env e riavvia il servizio.")
            return
        except NotifyError as exc:
            log.error("Invio %s alla chat %s fallito: %s (riprovo al prossimo ciclo)", key, chat, exc)
            return
        self.db.mark(chat, key, "sent", now)
        log.info("Inviato %s alla chat %s", key, chat)

    # ================================================================== varie
    def _heartbeat(self, now: int) -> None:
        if self.heartbeat_path is None:
            return
        try:
            self.heartbeat_path.write_text(str(now))
        except OSError as exc:
            log.warning("Heartbeat non scritto: %s", exc)
