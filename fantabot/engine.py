"""Logica del bot: un ciclo (tick) ogni TICK_SECONDS.

Ogni tick:
  1. aggiorna il calendario (ogni REFRESH_INTERVAL minuti)
  2. controlla lo stato delle partite in corso (ogni POLL_INTERVAL minuti, solo se serve)
  3. invia i messaggi dovuti, una sola volta per chat (tabella notifications)

Oltre ai messaggi del calendario: indisponibili nel messaggio del mattino, formazioni ufficiali
pubblicate prima del termine (LINEUPS_DEADLINE minuti prima della prima partita), top e flop
nel messaggio di fine giornata e, all'admin, un riepilogo di servizio a fine giornata.
Con YOUTUBE_API_KEY cerca gli highlights delle partite finite e li aggiunge ai messaggi già inviati.

Tutto è idempotente: dopo un riavvio il bot riprende senza doppioni, e i messaggi
"a orario" (mattino, countdown, inizio) scaduti da più di NOTIFY_GRACE_MIN minuti
vengono saltati invece che inviati in ritardo. Dettagli in docs/architettura.md.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable

from . import formatter as fmt
from .fantavoto import match_scores, top_flop
from .clock import Clock
from .config import Config
from .db import DB
from .highlights import HighlightsError, find, matches
from .models import FINISHED, UNPLAYED, Fixture, season_of
from .notifier import NotifyEditRejected, NotifyError, NotifyPermanentError
from .providers.base import Provider, ProviderError

log = logging.getLogger(__name__)

DAY = 86400
LIVE_HORIZON = DAY          # oltre 24h dal calcio d'inizio una partita non si controlla più
FT_LATE_LIMIT = 6 * 3600    # resoconto di fine partita: inviato anche in ritardo, fino a 6 ore
OPEN_ROUNDS_LOOKBACK = 60 * DAY
LINEUPS_WINDOW = 90 * 60    # formazioni: si controllano da 90' prima del calcio d'inizio (escono ~60' prima)
LINEUPS_RECHECK = 180       # ... ogni 3 minuti per partita, fino al termine di invio
TOP_FLOP_WAIT = 30 * 60     # fine giornata: se i voti non arrivano, dopo 30' si manda senza top e flop
TOP_FLOP_RETRY = 300
SUMMARY_DEFAULT_SPAN = 7 * DAY
SUMMARY_LATE_LIMIT = 6 * 3600  # riepilogo admin solo per una fine giornata recente (non per quelle già passate)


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
        request_pause: float = 0.0,
        youtube=None,
    ) -> None:
        self.cfg = cfg
        self.db = db
        self.provider = provider
        self.notifier = notifier
        self.admin_notifier = admin_notifier
        self.clock = clock
        self.heartbeat_path = heartbeat_path
        self.request_pause = request_pause  # secondi tra richieste in serie (indisponibili, top e flop)
        self.youtube = youtube  # YouTubeClient, None = highlights spenti
        if youtube is not None:  # video di canali tolti da YOUTUBE_CHANNELS: si cercano di nuovo
            db.drop_highlights_except(youtube.channels)
        self._last_highlights = 0  # ultimo controllo
        self._highlights_since: int | None = None  # ultimo controllo riuscito
        self._last_poll = 0
        self._blocked_until = 0
        self._failures = 0
        self._alerted = False
        self._dead_chats: set[int] = set()  # chat che Telegram rifiuta in modo permanente
        self._lineups_checked: dict[int, int] = {}
        self._absentees_cache: dict[int | None, tuple[int, str | None]] = {}
        self._top_flop: dict[str, tuple[int, tuple | None]] = {}  # chiave -> (ultimo tentativo, risultato)

    # ================================================================== tick
    def tick(self) -> None:
        now = self.clock.now()
        self._maybe_refresh(now)
        self._maybe_poll(now)
        self._process(now)
        self._maybe_highlights(now)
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

    def _fetch(self, now: int, fn: Callable, *args):
        """Come _call, ma distingue "nessun dato" (("ok", None)) da "fonte non disponibile" (None)."""
        return self._call(now, lambda: ("ok", fn(*args)))

    def _pause(self, n: int) -> None:
        if n and self.request_pause:
            time.sleep(self.request_pause)

    def _source(self) -> str | None:
        """Fonte dell'ultima risposta ricevuta (SofaScore o LiveScore)."""
        return getattr(self.provider, "last_source", None) or getattr(self.provider, "name", None)

    def _finish(self, text: str) -> str:
        return fmt.with_source(text, self._source()) if self.cfg.show_source else text

    def _on_failure(self, now: int, exc: Exception) -> None:
        self.db.log_event(now, "source_error", str(exc))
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
                           lambda: fmt.morning(rnd, plan.first_matches, tz, self._absentees(plan, now)))
        for minutes in self.cfg.pre_kickoff_offsets:
            due = first - minutes * 60
            if due < morning:
                continue  # cadrebbe prima del messaggio del mattino: non ha senso
            self._dispatch(chats, f"{prefix}:pre{minutes}", due, now, grace,
                           lambda m=minutes: fmt.pre_kickoff(rnd, m, plan.first_matches, tz))
        self._dispatch(chats, f"{prefix}:kickoff", first, now, grace,
                       lambda: fmt.kickoff(rnd, plan.first_matches))
        if self.cfg.show_lineups and hasattr(self.provider, "lineups"):
            self._lineups(prefix, plan, chats, now)

    def _absentees(self, plan: RoundPlan, now: int) -> str | None:
        """Riquadro degli indisponibili. Se la fonte non risponde il mattino parte senza (o con una parte)."""
        if not self.cfg.show_absentees or not hasattr(self.provider, "lineups"):
            return None
        cached = self._absentees_cache.get(plan.first_kickoff)
        if cached and now - cached[0] < 600:  # es. invio fallito: non si rifanno 10 richieste a ogni ciclo
            return cached[1]
        matches = []
        for n, fx in enumerate(sorted(plan.regular, key=lambda f: f.start_ts)):
            self._pause(n)
            res = self._fetch(now, self.provider.lineups, fx.id)
            if res is None:
                log.warning("Indisponibili incompleti: fonte dati non disponibile")
                break
            if res[1] is not None:
                matches.append((fx, res[1]))
        text = fmt.absentees(matches)
        self._absentees_cache[plan.first_kickoff] = (now, text)
        return text

    def _lineups(self, prefix: str, plan: RoundPlan, chats: list[int], now: int) -> None:
        """Formazioni ufficiali, una per partita, solo se pubblicate prima del termine di invio."""
        deadline = plan.first_kickoff - self.cfg.lineups_deadline * 60
        if now >= deadline:
            return
        for fx in sorted(plan.regular, key=lambda f: f.start_ts):
            if now < fx.start_ts - LINEUPS_WINDOW:
                continue
            key = f"{prefix}:lu{fx.id}"
            targets = [c for c in chats if self.db.notif_status(c, key) is None]
            if not targets or now - self._lineups_checked.get(fx.id, 0) < LINEUPS_RECHECK:
                continue
            self._lineups_checked[fx.id] = now
            res = self._fetch(now, self.provider.lineups, fx.id)
            if res is None:
                return
            lu = res[1]
            if lu is None or not lu.confirmed or not lu.home.starters or not lu.away.starters:
                continue
            text = self._finish(fmt.lineups(fx, lu, self.cfg.tz))
            for chat in targets:
                self._send(chat, key, text, now)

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
        text = fmt.match_report(fx, incidents, self.cfg.show_substitutions, self.cfg.show_staff_cards)
        video = self.db.highlight(fx.id)
        return fmt.with_highlight(text, video) if video else text

    def _round_end(self, rnd: int, prefix: str, plan: RoundPlan, chats: list[int], now: int) -> None:
        if not plan.complete:
            return
        key = f"{prefix}:end"
        pending = []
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
            pending.append(chat)
        if pending:
            ranking = self._ranking(key, plan, now)
            if ranking == "wait":
                return
            top, flop = ranking or (None, None)
            for chat in pending:
                self._send(chat, key, self.round_end_text(rnd, plan, chat, top, flop), now)
        self._admin_summary(rnd, prefix, chats, now)

    def round_end_text(self, rnd: int, plan: RoundPlan, chat: int, top=None, flop=None) -> str:
        """Fine giornata con i link ai resoconti di quella chat e agli highlights già trovati."""
        links, videos = {}, {}
        for f in plan.regular:
            link = fmt.message_link(chat, self.db.notif_msg_id(chat, f"fx{f.id}:ft"))
            if link:
                links[f.id] = link
            video = self.db.highlight(f.id)
            if video:
                videos[f.id] = video
        return self._finish(fmt.round_end(rnd, plan.regular, plan.deferred, self.cfg.tz, top, flop, links, videos))

    def _ranking(self, key: str, plan: RoundPlan, now: int):
        """Top e flop della giornata: (top, flop), None se non disponibili, "wait" per riprovare più tardi."""
        if not self.cfg.top_flop_count or not hasattr(self.provider, "lineups"):
            return None
        tried, result = self._top_flop.get(key, (0, None))
        if result is None and now - tried >= TOP_FLOP_RETRY:
            result = self.compute_ranking(plan, now)
            self._top_flop[key] = (now, result)
        if result is not None:
            return result
        last_ft = max((f.finished_seen_at or 0) for f in plan.regular) + self.cfg.ft_publish_delay * 60
        if now < last_ft + TOP_FLOP_WAIT:
            return "wait"
        log.warning("Top e flop non disponibili (voti mancanti): fine giornata inviata senza")
        return None

    def compute_ranking(self, plan: RoundPlan, now: int):
        scores = []
        for n, fx in enumerate(f for f in plan.regular if f.status == FINISHED):
            self._pause(n)
            lu = self._fetch(now, self.provider.lineups, fx.id)
            source = self._source()
            if lu is None or lu[1] is None or not any(p.rating is not None for p in lu[1].home.players):
                return None  # fonte giù, oppure senza voti (LiveScore): niente classifica parziale
            self._pause(1)
            incidents = self._call(now, self.provider.incidents, fx.id)
            if incidents is None or self._source() != source:
                return None  # voti e incidenti devono venire dalla stessa fonte (nomi uguali)
            scores.extend(match_scores(fx, lu[1], incidents, self.cfg.bonus))
        if not scores:
            return None
        top, flop = top_flop(scores, self.cfg.top_flop_count)
        return top, flop

    # ================================================================== highlights
    def _maybe_highlights(self, now: int) -> None:
        if self.youtube is None or now - self._last_highlights < self.cfg.highlights_interval * 60:
            return
        self._last_highlights = now
        finished = self.db.finished_since(now - self.cfg.highlights_hours * 3600)
        self.find_highlights(finished, now)
        self._apply_highlights(finished)

    def find_highlights(self, fixtures: list[Fixture], now: int) -> int:
        """Cerca gli highlights mancanti delle partite indicate. Restituisce quanti ne ha trovati."""
        missing = [f for f in fixtures if f.status == FINISHED and not self.db.highlight(f.id)]
        if not missing:
            return 0
        # Di solito basta la prima pagina; dopo una pausa si risale fino all'ultimo controllo riuscito.
        since = min(f.start_ts for f in missing)
        if self._highlights_since is not None:
            since = max(since, self._highlights_since - 3600)
        try:
            videos = [v for v in self.youtube.recent_videos(since) if any(matches(f, v) for f in missing)]
            videos = self.youtube.viewable(videos)
        except HighlightsError as exc:
            self.db.log_event(now, "highlight_error", str(exc))
            log.warning("Highlights: %s", exc)
            return 0
        self._highlights_since = now
        found = 0
        for fx in missing:
            video = find(fx, videos, self.youtube.channels)
            if video:
                self.db.save_highlight(fx.id, video.url, video.title, video.channel, now)
                self.db.log_event(now, "highlight", f"{fx.home}-{fx.away}: {video.url}")
                log.info("Highlights %s-%s: %s (%s)", fx.home, fx.away, video.url, video.channel)
                found += 1
        return found

    def _apply_highlights(self, fixtures: list[Fixture]) -> None:
        """Aggiunge i video ai messaggi già inviati. Una modifica fallita si ritenta al controllo successivo."""
        for fx in fixtures:
            url = self.db.highlight(fx.id)
            if not url:
                continue
            for chat in self.db.enabled_chats():
                self._edit(chat, f"fx{fx.id}:ft", url, lambda t: fmt.with_highlight(t, url))
                self._edit(chat, f"{season_of(fx.start_ts)}/r{fx.round}:end", url,
                           lambda t: fmt.with_round_highlight(t, fx, url))

    def _edit(self, chat: int, key: str, url: str, change: Callable[[str], str]) -> None:
        current = self.db.editable(chat, key)
        if chat in self._dead_chats or current is None or url in current[1]:
            return
        msg_id, old = current
        text = change(old)
        if text == old:
            return
        try:
            self.notifier.edit(chat, msg_id, text)
        except NotifyEditRejected as exc:
            self.db.set_text(chat, key, None)  # messaggio cancellato: non si riprova
            log.warning("Highlights non aggiunti a %s nella chat %s: %s", key, chat, exc)
            return
        except NotifyError as exc:
            log.warning("Modifica di %s nella chat %s fallita: %s (riprovo)", key, chat, exc)
            return
        self.db.set_text(chat, key, text)
        log.info("Highlights aggiunti a %s nella chat %s", key, chat)

    # ================================================================== riepilogo admin
    def _admin_summary(self, rnd: int, prefix: str, chats: list[int], now: int) -> None:
        admin = self.cfg.admin_chat_id
        if not self.cfg.admin_summary or admin is None or not self.admin_notifier:
            return
        key = f"{prefix}:admin"
        statuses = [self.db.notif_status(c, f"{prefix}:end") for c in chats]
        if self.db.notif_status(admin, key) or None in statuses or "sent" not in statuses:
            return
        sent_at = max(self.db.notif_at(c, f"{prefix}:end") or 0 for c in chats)
        if now - sent_at > SUMMARY_LATE_LIMIT:
            self.db.mark(admin, key, "skipped", now)
            return
        since = int(self.db.meta_get("admin_summary_at") or now - SUMMARY_DEFAULT_SPAN)
        text = self._finish(fmt.admin_summary(rnd, since, now, self.cfg.tz, self._summary_lines(since, now)))
        try:
            self.admin_notifier.send(admin, text)
        except NotifyError as exc:
            log.warning("Riepilogo admin non inviato: %s (riprovo)", exc)
            return
        self.db.mark(admin, key, "sent", now)
        self.db.meta_set("admin_summary_at", now)
        log.info("Inviato %s all'admin", key)

    def _summary_lines(self, since: int, now: int) -> list[str]:
        primary = getattr(self.provider, "primary_name", None) or self._source() or "fonte dati"
        secondary = getattr(self.provider, "secondary_name", None)
        counts = self.db.sent_between(since, now, exclude_chat=self.cfg.admin_chat_id)
        events = self.db.events_between(since, now)
        by_kind: dict[str, list] = {}
        for e in events:
            by_kind.setdefault(e["kind"], []).append(e)

        sent, skipped = counts.get("sent", 0), counts.get("skipped", 0)
        lines = [f"✉️ Messaggi inviati: {sent}" + (f" (saltati perché scaduti: {skipped})" if skipped else "")]

        if secondary:
            # Intervalli sulla riserva: da fallback_start a fallback_end (o a ora se ancora in corso).
            start = self.db.last_event("fallback_start", since)
            end = self.db.last_event("fallback_end", since)
            open_at = since if start and (not end or end["at"] < start["at"]) else None
            used, seconds = 0, 0
            for e in events:
                if e["kind"] == "fallback_start" and open_at is None:
                    open_at, used = e["at"], used + 1
                elif e["kind"] == "fallback_end" and open_at is not None:
                    seconds += e["at"] - open_at
                    open_at = None
            if open_at is not None:
                seconds += now - open_at
                used = max(used, 1)
            if used:
                minutes = max(1, round(seconds / 60))
                lines.append(f"🔁 {secondary} usato {used} {'volta' if used == 1 else 'volte'}, "
                             f"per {fmt.duration_it(minutes)} in tutto" + (" (in uso ora)" if open_at else ""))
            else:
                lines.append(f"🔁 {secondary} mai usato")
            errors = len(by_kind.get("primary_error", []))
            if errors:
                lines.append(f"⚠️ Errori di {primary}: {errors}")
        if self.youtube is not None:
            errors = len(by_kind.get("highlight_error", []))
            lines.append(f"🎬 Highlights trovati: {len(by_kind.get('highlight', []))}"
                         + (f" (errori di YouTube: {errors})" if errors else ""))
        down = len(by_kind.get("source_error", []))
        if down:
            lines.append(f"⚠️ Fonte dati non disponibile: {down} {'volta' if down == 1 else 'volte'}")
        send_errors = len(by_kind.get("send_error", []))
        if send_errors:
            lines.append(f"⚠️ Invii falliti e ritentati: {send_errors}")
        for e in by_kind.get("dead_chat", []):
            lines.append(f"⛔ Chat non raggiungibile: {fmt._e(e['detail'])}")
        crashes = len(by_kind.get("crash", []))
        if crashes:
            lines.append(f"💥 Errori imprevisti nel ciclo: {crashes} (dettagli nel log)")
        for e in by_kind.get("update", []):
            lines.append(f"⬆️ Aggiornato {fmt._e(e['detail'])} ({fmt.when_it(e['at'], self.cfg.tz)})")
        starts = len(by_kind.get("start", []))
        if starts:
            lines.append(f"🔄 Avvii del servizio: {starts}")
        return lines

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
            text = self._finish(render())
        except _RenderLater:
            return
        for chat in targets:
            self._send(chat, key, text, now)

    def _send(self, chat: int, key: str, text: str, now: int) -> None:
        if chat in self._dead_chats:
            return
        try:
            msg_id = self.notifier.send(chat, text)
        except NotifyPermanentError as exc:
            # Riprovare non serve: si smette di scrivere a questa chat fino al prossimo riavvio.
            self._dead_chats.add(chat)
            self.db.log_event(now, "dead_chat", f"{chat}: {exc}")
            log.error("Chat %s non raggiungibile: %s. Nessun altro invio fino al riavvio", chat, exc)
            self.notify_admin(f"Non riesco a scrivere nella chat {chat}: {exc}. "
                              "Correggi TELEGRAM_CHAT_IDS nel .env e riavvia il servizio.")
            return
        except NotifyError as exc:
            self.db.log_event(now, "send_error", f"{key} -> {chat}: {exc}")
            log.error("Invio %s alla chat %s fallito: %s (riprovo al prossimo ciclo)", key, chat, exc)
            return
        self.db.mark(chat, key, "sent", now, msg_id if isinstance(msg_id, int) else None, text)
        log.info("Inviato %s alla chat %s", key, chat)

    # ================================================================== varie
    def _heartbeat(self, now: int) -> None:
        if self.heartbeat_path is None:
            return
        try:
            self.heartbeat_path.write_text(str(now))
        except OSError as exc:
            log.warning("Heartbeat non scritto: %s", exc)
