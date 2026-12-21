"""Riga di comando: python -m fantabot <comando>. Vedi README.md."""
from __future__ import annotations

import argparse
import json
import logging
import signal
import sys
import time
from datetime import datetime
from pathlib import Path

from . import __version__
from . import formatter as fmt
from .clock import RealClock, SimClock
from .config import Config, ConfigError, load_config
from .db import DB
from .engine import Engine, RoundPlan
from .fantavoto import match_scores, top_flop
from .models import FINISHED, UNPLAYED
from .notifier import ConsoleNotifier, NotifyError, TelegramNotifier

log = logging.getLogger("fantabot")


def _setup_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level, logging.INFO),
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def _sofascore(cfg: Config):
    from .providers.sofascore import SofaScoreProvider

    return SofaScoreProvider(cfg.tournament_id, cfg.season_id, cfg.impersonate, cfg.http_timeout, cfg.player_names)


def _provider(cfg: Config, db: DB, source: str = "auto"):
    """Fonte dati: SofaScore con riserva LiveScore (auto), oppure una sola delle due."""
    if source == "sofascore" or (source == "auto" and cfg.fallback_source == "none"):
        return _sofascore(cfg)
    from .providers.fallback import FallbackProvider
    from .providers.livescore import LiveScoreProvider

    livescore = LiveScoreProvider(cfg.livescore_competition, cfg.impersonate, cfg.http_timeout, cfg.player_names)
    if source == "livescore":
        return FallbackProvider(None, livescore, db, now=time.time, force_secondary=True)
    return FallbackProvider(_sofascore(cfg), livescore, db, now=time.time)


def _youtube(cfg: Config, db: DB):
    if not cfg.youtube_api_key:
        return None
    from .highlights import YouTubeClient

    return YouTubeClient(cfg.youtube_api_key, cfg.youtube_channels, cfg.http_timeout, cache=db)


# --------------------------------------------------------------------------- run
def cmd_run(cfg: Config, args) -> int:
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    clock = RealClock()
    db = DB(cfg.db_path)
    db.sync_chats(cfg.chat_ids, clock.now())
    notifier = TelegramNotifier(cfg.telegram_token, cfg.http_timeout)
    provider = _provider(cfg, db)
    engine = Engine(cfg, db, provider, notifier, clock, admin_notifier=notifier,
                    heartbeat_path=cfg.data_dir / "heartbeat", request_pause=1.0,
                    youtube=_youtube(cfg, db))
    if hasattr(provider, "on_switch"):
        provider.on_switch = engine.notify_admin
    previous = db.meta_get("version")
    db.log_event(clock.now(), "start", __version__)
    if previous != __version__:
        db.meta_set("version", __version__)
        if previous:
            db.log_event(clock.now(), "update", f"da {previous} a {__version__}")
        engine.notify_admin(f"Aggiornato da {previous} a {__version__}." if previous else f"Avviata la versione {__version__}.")

    stop = {"flag": False}

    def _stop(signum, _frame):
        log.info("Segnale %s ricevuto, chiusura in corso", signum)
        stop["flag"] = True

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    log.info("FantaBot %s avviato: chat %s, ciclo ogni %ss", __version__, list(cfg.chat_ids), cfg.tick_seconds)
    while not stop["flag"]:
        try:
            engine.tick()
        except Exception as exc:  # un errore imprevisto non deve fermare il bot
            log.exception("Errore imprevisto nel ciclo")
            try:
                db.log_event(clock.now(), "crash", repr(exc))
            except Exception:
                pass
        for _ in range(cfg.tick_seconds):
            if stop["flag"]:
                break
            time.sleep(1)
    db.close()
    log.info("FantaBot fermato")
    return 0


# --------------------------------------------------------------------------- check
def cmd_check(cfg: Config, args) -> int:
    if args.source == "livescore":
        provider = _provider(cfg, DB(cfg.db_path), "livescore")
        print(f"LiveScore {cfg.livescore_competition} (id abbinati a SofaScore tramite il database {cfg.db_path};"
              " negativi = non abbinati)")
    else:
        provider = _sofascore(cfg)
        print(f"Torneo {cfg.tournament_id}, stagione {provider.season_id}")
    current = provider.current_round()
    print(f"Giornata corrente: {current}\n")
    for rnd in (current, current + 1):
        print(f"── {fmt.round_label(rnd)}")
        for f in provider.round_fixtures(rnd):
            when = fmt.when_it(f.start_ts, cfg.tz)
            score = f" {f.home_score}-{f.away_score}" if f.home_score is not None else ""
            print(f"  {f.id:>9}  {when}  {f.status:<11} {f.home} – {f.away}{score}")
        print()
    return 0


# --------------------------------------------------------------------------- test-telegram
def cmd_test_telegram(cfg: Config, args) -> int:
    notifier = TelegramNotifier(cfg.telegram_token, cfg.http_timeout)
    ok = True
    targets = list(cfg.chat_ids) + ([cfg.admin_chat_id] if cfg.admin_chat_id else [])
    for chat in targets:
        try:
            notifier.send(chat, "✅ <b>FantaBot</b> collegato correttamente a questa chat.")
            print(f"chat {chat}: OK")
        except NotifyError as exc:
            ok = False
            print(f"chat {chat}: ERRORE {exc}")
    return 0 if ok else 1


# --------------------------------------------------------------------------- notify-admin
def cmd_notify_admin(cfg: Config, args) -> int:
    """Invia un avviso a ADMIN_CHAT_ID (usato da deploy/update.sh)."""
    if cfg.admin_chat_id is None:
        print("ADMIN_CHAT_ID non impostato: avviso non inviato", file=sys.stderr)
        return 0
    try:
        TelegramNotifier(cfg.telegram_token, cfg.http_timeout).send(cfg.admin_chat_id, fmt.admin_alert(args.text))
    except NotifyError as exc:
        print(f"Avviso non inviato: {exc}", file=sys.stderr)
        return 1
    return 0


# --------------------------------------------------------------------------- preview
def cmd_preview(cfg: Config, args) -> int:
    """Stampa il resoconto di fine partita di un evento reale, senza inviarlo."""
    provider = _provider(cfg, DB(cfg.db_path), "livescore") if args.source == "livescore" else _sofascore(cfg)
    rnd = args.round or provider.current_round()
    fixtures = {f.id: f for f in provider.round_fixtures(rnd)}
    fx = fixtures.get(args.event_id)
    if fx is None:
        print(f"Evento {args.event_id} non trovato nella {fmt.round_label(rnd)} (usa --round)")
        return 1
    text = fmt.match_report(fx, provider.incidents(fx.id), cfg.show_substitutions, cfg.show_staff_cards)
    print(text if args.html else fmt.to_plain(text))
    return 0


# --------------------------------------------------------------------------- preview-round
def cmd_preview_round(cfg: Config, args) -> int:
    """Stampa indisponibili, formazioni ufficiali già uscite e fine giornata con top e flop, senza inviarli."""
    provider = _provider(cfg, DB(cfg.db_path), "livescore") if args.source == "livescore" else _sofascore(cfg)
    rnd = args.round or provider.current_round()
    plan = RoundPlan.build(provider.round_fixtures(rnd), cfg.recovery_days)
    show = (lambda t: t) if args.html else fmt.to_plain
    matches, scores = [], []
    for fx in sorted(plan.regular, key=lambda f: f.start_ts):
        lu = provider.lineups(fx.id)
        time.sleep(args.pause)
        if lu is None:
            continue
        matches.append((fx, lu))
        if lu.confirmed and fx.status != FINISHED:
            print(show(fmt.lineups(fx, lu, cfg.tz)) + "\n")
        if fx.status == FINISHED and any(p.rating is not None for p in lu.home.players):
            scores.extend(match_scores(fx, lu, provider.incidents(fx.id), cfg.bonus))
            time.sleep(args.pause)
    print(show(fmt.absentees(matches) or "Nessun indisponibile") + "\n")
    top, flop = top_flop(scores, cfg.top_flop_count) if scores and cfg.top_flop_count else (None, None)
    print(show(fmt.round_end(rnd, plan.regular, plan.deferred, cfg.tz, top, flop)))
    return 0


# --------------------------------------------------------------------------- highlights
def _latest_round(cfg: Config, db: DB, now: int, rnd: int | None = None) -> tuple[int, RoundPlan] | None:
    """Ultima giornata terminata presente nel database (oppure la giornata rnd, se è lì)."""
    best = None
    for season, r in db.rounds_between(now - 60 * 86400, now):
        if rnd is not None and r != rnd:
            continue
        plan = RoundPlan.build(db.season_round(season, r), cfg.recovery_days)
        if (plan.complete or (rnd is not None and plan.regular)) and (
                best is None or plan.first_kickoff > best[1].first_kickoff):
            best = (r, plan)
    return best


def cmd_repost_round(cfg: Config, args) -> int:
    """Rimanda ad ADMIN_CHAT_ID la fine giornata, con top e flop, link ai resoconti e highlights."""
    if cfg.admin_chat_id is None and not args.dry_run:
        print("ADMIN_CHAT_ID non impostato nel .env", file=sys.stderr)
        return 1
    db, clock = DB(cfg.db_path), RealClock()
    now = clock.now()
    latest = _latest_round(cfg, db, now, args.round)
    if latest is None:
        print("Giornata non trovata nel database: nessuna giornata terminata negli ultimi 60 giorni"
              if args.round is None else f"{fmt.round_label(args.round)} non trovata nel database", file=sys.stderr)
        return 1
    rnd, plan = latest
    engine = Engine(cfg, db, _sofascore(cfg), None, clock, request_pause=1.0, youtube=_youtube(cfg, db))
    if engine.youtube is None:
        print("YOUTUBE_API_KEY non impostata: solo gli highlights già salvati")
    else:
        engine.find_highlights(plan.regular, now)
    top = flop = None
    if cfg.top_flop_count:
        print(f"Calcolo top e flop della {fmt.round_label(rnd)} (circa mezzo minuto)...")
        top, flop = engine.compute_ranking(plan, now) or (None, None)
        if top is None:
            print("Top e flop non disponibili (SofaScore non risponde o voti mancanti)")
    # I link portano ai resoconti del gruppo: si usa la prima chat che li ha ricevuti.
    chats = [c for c in cfg.chat_ids if any(db.notif_msg_id(c, f"fx{f.id}:ft") for f in plan.regular)]
    text = engine.round_end_text(rnd, plan, chats[0] if chats else 0, top, flop)
    finished = [f for f in plan.regular if f.status == FINISHED]
    print(f"Highlights: {sum(1 for f in finished if db.highlight(f.id))} su {len(finished)} partite")
    for f in finished:
        if not db.highlight(f.id):
            print(f"  manca {f.home} – {f.away}")
    if args.dry_run:
        print("\n" + text)
        return 0
    try:
        TelegramNotifier(cfg.telegram_token, cfg.http_timeout).send(cfg.admin_chat_id, text)
    except NotifyError as exc:
        print(f"Invio non riuscito: {exc}", file=sys.stderr)
        return 1
    print(f"Fine {fmt.round_label(rnd)} inviata all'admin")
    return 0


def cmd_highlights_check(cfg: Config, args) -> int:
    """Verifica chiave e canali YouTube, senza inviare né salvare video."""
    from .highlights import HighlightsError, find, matches

    db = DB(cfg.db_path)
    youtube = _youtube(cfg, db)
    if youtube is None:
        print("YOUTUBE_API_KEY non impostata nel .env", file=sys.stderr)
        return 1
    latest = _latest_round(cfg, db, RealClock().now())
    since = latest[1].first_kickoff if latest else None
    videos, ok = [], True
    for handle in youtube.channels:
        try:
            got = youtube.channel_videos(handle, since)
        except HighlightsError as exc:
            print(f"{handle}: ERRORE {exc}")
            ok = False
            continue
        if not got:
            print(f"{handle}: canale non trovato o senza video")
            ok = False
            continue
        videos.extend(got)
        print(f"{handle}: OK, {len(got)} video letti. Ultimi:")
        for v in got[:3]:
            print(f"    {fmt.when_it(v.published, cfg.tz)}  {v.title}")
    if latest:
        candidates = [v for v in videos if any(matches(f, v) for f in latest[1].regular)]
        try:
            videos = youtube.viewable(candidates)
        except HighlightsError as exc:
            print(f"Verifica della visibilità in Italia: ERRORE {exc}")
            return 1
        if len(videos) < len(candidates):
            print(f"\nScartati perché non visibili in Italia: {len(candidates) - len(videos)}")
        print(f"\n{fmt.round_label(latest[0]).capitalize()}:")
        for f in latest[1].regular:
            v = find(f, videos, youtube.channels)
            print(f"  {f.home} – {f.away}: " + (f"{v.url}  {v.channel}  {v.title}" if v else "nessun video"))
    return 0 if ok else 1


# --------------------------------------------------------------------------- record
def cmd_record(cfg: Config, args) -> int:
    """Salva una giornata (partite + incidenti) in un file JSON per la modalità replay."""
    provider = _sofascore(cfg)
    events = provider.raw_round_events(args.round)
    if not events:
        print(f"Nessuna partita per la {fmt.round_label(args.round)}")
        return 1
    incidents, lineups = {}, {}
    for e in events:
        if (e.get("status") or {}).get("type") == FINISHED:
            incidents[str(e["id"])] = provider.raw_incidents(e["id"])
            time.sleep(args.pause)
        raw = provider.raw_lineups(e["id"])
        if raw:
            lineups[str(e["id"])] = raw
        time.sleep(args.pause)
    out = Path(args.out or cfg.data_dir / "replay" / f"serie_a_{provider.season_id}_g{args.round}.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"round": args.round, "season": provider.season_id,
                               "events": events, "incidents": incidents, "lineups": lineups},
                              ensure_ascii=False), encoding="utf-8")
    print(f"Salvato {out} ({len(events)} partite, {len(incidents)} con incidenti)")
    return 0


# --------------------------------------------------------------------------- replay
def run_replay(cfg: Config, path: str | Path, notifier=None, step: int = 60, speed: float = 0.0,
               chat_ids: list[int] | None = None):
    """Riproduce una giornata registrata con orologio simulato. Restituisce (db, notifier)."""
    from .providers.replay import MATCH_MINUTES, ReplayProvider

    probe = ReplayProvider(path, SimClock(0), cfg.player_names)
    starts = [f.start_ts for f in probe.fixtures_final() if f.status not in UNPLAYED]
    if not starts:
        raise SystemExit("Il file non contiene partite giocabili")
    first_day = datetime.fromtimestamp(min(starts), cfg.tz).date()
    start = int(datetime.combine(first_day, datetime.min.time(), tzinfo=cfg.tz).timestamp())
    end = max(starts) + (MATCH_MINUTES + cfg.ft_publish_delay + cfg.poll_interval + 30) * 60

    clock = SimClock(start)
    provider = ReplayProvider(path, clock, cfg.player_names)
    notifier = notifier or ConsoleNotifier(clock, cfg.tz)
    db = DB(":memory:")
    db.sync_chats(chat_ids or list(cfg.chat_ids) or [0], clock.now())
    engine = Engine(cfg, db, provider, notifier, clock)

    while clock.now() <= end:
        engine.tick()
        clock.advance(step)
        if speed > 0:
            time.sleep(step / speed)
    return db, notifier


def cmd_replay(cfg: Config, args) -> int:
    notifier = None
    if args.telegram:
        if not cfg.telegram_token or not cfg.chat_ids:
            print("Per --telegram servono TELEGRAM_TOKEN e TELEGRAM_CHAT_IDS")
            return 1
        notifier = TelegramNotifier(cfg.telegram_token, cfg.http_timeout)
    db, _ = run_replay(cfg, args.file, notifier, step=args.step, speed=args.speed)
    sent = [r for r in db.notifications() if r["status"] == "sent"]
    skipped = [r for r in db.notifications() if r["status"] == "skipped"]
    print(f"Replay terminato: {len(sent)} messaggi inviati, {len(skipped)} saltati")
    return 0


# --------------------------------------------------------------------------- main
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="fantabot", description="Bot Telegram per la giornata di Serie A")
    parser.add_argument("--env", default=".env", help="file di configurazione (default: .env)")
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("run", help="avvia il bot (servizio)")
    p = sub.add_parser("check", help="verifica la fonte dati e mostra la giornata corrente e la successiva")
    p.add_argument("--source", choices=["sofascore", "livescore"], default="sofascore",
                   help="fonte da interrogare (default sofascore)")
    sub.add_parser("test-telegram", help="invia un messaggio di prova alle chat configurate")
    p = sub.add_parser("notify-admin", help="invia un avviso a ADMIN_CHAT_ID")
    p.add_argument("text")

    p = sub.add_parser("preview", help="mostra il resoconto di una partita reale senza inviarlo")
    p.add_argument("event_id", type=int)
    p.add_argument("--round", type=int, help="giornata (default: corrente)")
    p.add_argument("--html", action="store_true", help="mostra i tag HTML")
    p.add_argument("--source", choices=["sofascore", "livescore"], default="sofascore",
                   help="fonte da interrogare (default sofascore; l'id resta quello SofaScore)")

    p = sub.add_parser("preview-round", help="mostra indisponibili, formazioni e top/flop di una giornata")
    p.add_argument("--round", type=int, help="giornata (default: corrente)")
    p.add_argument("--html", action="store_true", help="mostra i tag HTML")
    p.add_argument("--pause", type=float, default=1.0, help="secondi tra le richieste (default 1)")
    p.add_argument("--source", choices=["sofascore", "livescore"], default="sofascore",
                   help="fonte da interrogare (default sofascore)")

    p = sub.add_parser("repost-round", help="rimanda all'admin la fine dell'ultima giornata, con gli highlights")
    p.add_argument("--round", type=int, help="giornata (default: l'ultima terminata)")
    p.add_argument("--dry-run", action="store_true", help="stampa il messaggio senza inviarlo")
    sub.add_parser("highlights-check", help="verifica chiave e canali YouTube")

    p = sub.add_parser("record", help="salva una giornata giocata per il replay")
    p.add_argument("round", type=int)
    p.add_argument("--out", help="file di destinazione")
    p.add_argument("--pause", type=float, default=1.0, help="secondi tra le richieste (default 1)")

    p = sub.add_parser("replay", help="riproduce una giornata registrata con orologio simulato")
    p.add_argument("file")
    p.add_argument("--step", type=int, default=60, help="secondi simulati per ciclo (default 60)")
    p.add_argument("--speed", type=float, default=0.0, help="fattore di velocità; 0 = il più veloce possibile")
    p.add_argument("--telegram", action="store_true", help="invia davvero i messaggi su Telegram")

    args = parser.parse_args(argv)
    needs_telegram = args.command in {"run", "test-telegram", "notify-admin", "repost-round"}
    try:
        cfg = load_config(args.env, require_telegram=needs_telegram)
    except ConfigError as exc:
        print(f"Errore di configurazione: {exc}", file=sys.stderr)
        return 2
    _setup_logging(cfg.log_level if args.command == "run" else "WARNING")

    handlers = {
        "run": cmd_run,
        "check": cmd_check,
        "test-telegram": cmd_test_telegram,
        "notify-admin": cmd_notify_admin,
        "preview": cmd_preview,
        "preview-round": cmd_preview_round,
        "repost-round": cmd_repost_round,
        "highlights-check": cmd_highlights_check,
        "record": cmd_record,
        "replay": cmd_replay,
    }
    return handlers[args.command](cfg, args)


if __name__ == "__main__":
    sys.exit(main())
