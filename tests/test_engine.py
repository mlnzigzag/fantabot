from dataclasses import replace
from datetime import datetime

import pytest


from fantabot.__main__ import run_replay
from fantabot.clock import SimClock
from fantabot.db import DB
from fantabot.engine import Engine, RoundPlan
from fantabot.models import Fixture
from fantabot.notifier import NotifyError, NotifyPermanentError
from fantabot.providers.base import ProviderBlocked
from fantabot.providers.replay import ReplayProvider


class Collector:
    def __init__(self, clock):
        self.clock = clock
        self.sent = []

    def send(self, chat_id, text):
        self.sent.append((self.clock.now(), chat_id, text))


def _ts(cfg, s):
    return int(datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=cfg.tz).timestamp())


def _keys(db, chat=0, status="sent"):
    return [r["key"] for r in db.notifications(chat) if r["status"] == status]


# ---------------------------------------------------------------- replay completo
def test_full_round_sequence(cfg, sample_path):
    db, notifier = run_replay(cfg, sample_path, notifier=None)
    keys = _keys(db)
    assert keys == [
        "2026/r15:morning", "2026/r15:pre120", "2026/r15:pre60", "2026/r15:pre35", "2026/r15:kickoff",
        "fx16285124:ft", "fx16285125:ft", "fx16285120:ft", "2026/r15:end",
    ]
    assert not _keys(db, status="skipped")


def test_timings(cfg, sample_path):
    db, notifier = run_replay(cfg, sample_path)
    times = {r["key"]: r["at"] for r in db.notifications(0)}
    assert times["2026/r15:morning"] == _ts(cfg, "2026-12-11 07:30")
    assert times["2026/r15:pre120"] == _ts(cfg, "2026-12-11 18:45")
    assert times["2026/r15:pre35"] == _ts(cfg, "2026-12-11 20:10")
    assert times["2026/r15:kickoff"] == _ts(cfg, "2026-12-11 20:45")
    # fine partita simulata a 20:45 + 115' = 22:40; rilevata entro POLL_INTERVAL, poi FT_PUBLISH_DELAY
    ft = times["fx16285124:ft"]
    assert _ts(cfg, "2026-12-11 22:47") <= ft <= _ts(cfg, "2026-12-11 22:50")
    assert times["2026/r15:end"] >= times["fx16285120:ft"]


def test_multichat_no_duplicates(cfg, sample_path):

    db, _ = run_replay(cfg, sample_path, notifier=Collector(SimClock(0)), chat_ids=[-100, -200])
    assert _keys(db, -100) == _keys(db, -200)
    assert len(_keys(db, -100)) == 9


def test_custom_offsets(cfg, sample_path):
    cfg2 = replace(cfg, pre_kickoff_offsets=(90, 15))
    db, _ = run_replay(cfg2, sample_path)
    keys = _keys(db)
    assert "2026/r15:pre90" in keys and "2026/r15:pre15" in keys and "2026/r15:pre120" not in keys


def test_offset_before_morning_is_dropped(cfg, sample_path):
    # partita alle 20:45: un avviso 14 ore prima cadrebbe alle 06:45, prima delle 07:30
    cfg2 = replace(cfg, pre_kickoff_offsets=(14 * 60, 60))
    db, _ = run_replay(cfg2, sample_path)
    keys = _keys(db)
    assert "2026/r15:pre840" not in keys and "2026/r15:pre60" in keys


# ---------------------------------------------------------------- avvio a metà giornata
def _engine(cfg, sample_path, start):
    clock = SimClock(start)
    provider = ReplayProvider(sample_path, clock)
    notifier = Collector(clock)
    db = DB(":memory:")
    db.sync_chats([0], start)
    return Engine(cfg, db, provider, notifier, clock), clock, db, notifier


def _run_until(engine, clock, end, step=60):
    while clock.now() <= end:
        engine.tick()
        clock.advance(step)


def test_start_late_skips_stale_messages(cfg, sample_path):
    # Bot avviato venerdì alle 19:05: mattino e -2h già passati da oltre 15 minuti
    engine, clock, db, _ = _engine(cfg, sample_path, _ts(cfg, "2026-12-11 19:05"))
    _run_until(engine, clock, _ts(cfg, "2026-12-11 21:00"))
    assert set(_keys(db, status="skipped")) == {"2026/r15:morning", "2026/r15:pre120"}
    assert _keys(db) == ["2026/r15:pre60", "2026/r15:pre35", "2026/r15:kickoff"]


def test_start_after_matches_finished_no_old_reports(cfg, sample_path):
    # Primo avvio domenica sera: tutte le partite giocate risultano già finite
    engine, clock, db, notifier = _engine(cfg, sample_path, _ts(cfg, "2026-12-13 22:00"))
    _run_until(engine, clock, _ts(cfg, "2026-12-14 23:00"))
    assert notifier.sent == []
    assert "2026/r15:end" in _keys(db, status="skipped")


def test_start_during_match_sends_report(cfg, sample_path):
    # Avvio durante Inter–Torino (15:00): il resoconto arriva, la fine giornata pure
    engine, clock, db, notifier = _engine(cfg, sample_path, _ts(cfg, "2026-12-13 16:00"))
    _run_until(engine, clock, _ts(cfg, "2026-12-13 20:00"))
    sent = _keys(db)
    assert "fx16285120:ft" in sent and "fx16285125:ft" not in sent
    assert sent[-1] == "2026/r15:end"


def test_restart_no_duplicates(cfg, sample_path):
    engine, clock, db, notifier = _engine(cfg, sample_path, _ts(cfg, "2026-12-11 00:00"))
    _run_until(engine, clock, _ts(cfg, "2026-12-11 23:00"))
    before = len(notifier.sent)
    # "riavvio": nuovo engine sullo stesso database, stesso istante
    engine2 = Engine(cfg, db, engine.provider, notifier, clock)
    for _ in range(30):
        engine2.tick()
        clock.advance(60)
    assert len(notifier.sent) == before


# ---------------------------------------------------------------- errori
class FlakyProvider:
    def __init__(self, inner, fail_incidents=0):
        self.inner = inner
        self.fail_incidents = fail_incidents

    def current_round(self):
        return self.inner.current_round()

    def round_fixtures(self, rnd):
        return self.inner.round_fixtures(rnd)

    def incidents(self, eid):
        if self.fail_incidents > 0:
            self.fail_incidents -= 1
            raise ProviderBlocked("HTTP 403 su /event/x/incidents")
        return self.inner.incidents(eid)


def test_provider_block_delays_but_delivers(cfg, sample_path):
    engine, clock, db, notifier = _engine(cfg, sample_path, _ts(cfg, "2026-12-11 22:00"))
    engine.provider = FlakyProvider(engine.provider, fail_incidents=3)
    _run_until(engine, clock, _ts(cfg, "2026-12-12 01:00"))
    assert "fx16285124:ft" in _keys(db)


class FailingNotifier:
    def __init__(self, fails):
        self.fails = fails
        self.sent = []

    def send(self, chat, text):
        if self.fails > 0:
            self.fails -= 1
            raise NotifyError("Telegram HTTP 502")
        self.sent.append(text)


def test_telegram_failure_retried(cfg, sample_path):
    engine, clock, db, _ = _engine(cfg, sample_path, _ts(cfg, "2026-12-11 20:40"))
    engine.notifier = FailingNotifier(fails=2)
    _run_until(engine, clock, _ts(cfg, "2026-12-11 20:50"))
    assert "2026/r15:kickoff" in _keys(db)


# ---------------------------------------------------------------- RoundPlan
def test_round_plan_recovery_window():
    base = 1_800_000_000
    fx = [
        Fixture(1, 10, base, "finished", "A", "B", 1, 0),
        Fixture(2, 10, base + 3600, "finished", "C", "D", 0, 0),
        Fixture(3, 10, base + 30 * 86400, "notstarted", "E", "F"),  # recupero tra un mese
        Fixture(4, 10, base + 7200, "postponed", "G", "H"),
    ]
    plan = RoundPlan.build(fx, recovery_days=4)
    assert plan.first_kickoff == base
    assert [f.id for f in plan.regular] == [1, 2]
    assert {f.id for f in plan.deferred} == {3, 4}
    assert plan.complete


def test_round_plan_all_postponed():
    plan = RoundPlan.build([Fixture(1, 1, 0, "postponed", "A", "B")], 4)
    assert plan.first_kickoff is None and not plan.complete


# ---------------------------------------------------------------- stagioni
class OneRound:
    def __init__(self, fixtures):
        self.fixtures = fixtures

    def current_round(self):
        return 1

    def round_fixtures(self, rnd):
        return [f for f in self.fixtures if f.round == rnd]

    def incidents(self, eid):
        return []


def test_new_season_same_round_number(cfg):
    """La 1ª giornata 27/28 riceve i suoi messaggi anche se la 1ª del 26/27 li ha già avuti."""
    db = DB(":memory:")
    db.sync_chats([0], 0)
    old = Fixture(100, 1, _ts(cfg, "2026-08-23 18:30"), "finished", "Lazio", "Roma", 1, 0)
    db.upsert_fixture(old, old.start_ts)
    for k in ("morning", "pre120", "pre60", "pre35", "kickoff", "end"):
        db.mark(0, f"2026/r1:{k}", "sent", old.start_ts)
    new = Fixture(200, 1, _ts(cfg, "2027-08-22 18:30"), "notstarted", "Inter", "Milan")
    clock = SimClock(_ts(cfg, "2027-08-22 07:00"))
    engine = Engine(cfg, db, OneRound([new]), Collector(clock), clock)
    _run_until(engine, clock, _ts(cfg, "2027-08-22 19:00"))
    assert _keys(db)[-5:] == ["2027/r1:morning", "2027/r1:pre120", "2027/r1:pre60", "2027/r1:pre35", "2027/r1:kickoff"]
    assert "Inter – Milan" in engine.notifier.sent[-1][2]


def test_old_keys_migrated(tmp_path):
    """Le chiavi registrate dalla 0.2.1 ("r15:end") prendono la stagione: niente messaggi ripetuti."""
    path = tmp_path / "db.sqlite3"
    db = DB(path)
    db.mark(0, "r15:end", "sent", 1797200000)        # dicembre 2026
    db.mark(0, "fx16285124:ft", "sent", 1797200000)
    db.conn.execute("DELETE FROM meta WHERE k = 'schema'")
    db.conn.commit()
    db.close()
    db = DB(path)
    assert [r["key"] for r in db.notifications(0)] == ["2026/r15:end", "fx16285124:ft"]


# ---------------------------------------------------------------- Telegram: errori permanenti
class DeadChatNotifier:
    def __init__(self):
        self.calls = 0

    def send(self, chat, text):
        self.calls += 1
        raise NotifyPermanentError("il gruppo è diventato un supergruppo, il nuovo id è -100123")


class AdminCollector:
    def __init__(self):
        self.sent = []

    def send(self, chat, text):
        self.sent.append((chat, text))


def test_permanent_telegram_error_alerts_once(cfg, sample_path):
    cfg2 = replace(cfg, admin_chat_id=42)
    engine, clock, db, _ = _engine(cfg2, sample_path, _ts(cfg, "2026-12-11 07:29"))
    engine.notifier = DeadChatNotifier()
    engine.admin_notifier = admin = AdminCollector()
    _run_until(engine, clock, _ts(cfg, "2026-12-11 21:00"))
    assert engine.notifier.calls == 1                 # nessun nuovo tentativo dopo il primo errore
    assert len(admin.sent) == 1 and "-100123" in admin.sent[0][1]
    assert _keys(db) == []


def test_check_response():
    from fantabot.notifier import check_response

    assert check_response(200, {"ok": True}) is None
    assert check_response(429, {"ok": False, "parameters": {"retry_after": 5}}) == 5
    with pytest.raises(NotifyPermanentError, match="-1001234"):
        check_response(400, {"ok": False, "description": "Bad Request: group chat was upgraded to a supergroup chat",
                             "parameters": {"migrate_to_chat_id": -1001234}})
    with pytest.raises(NotifyPermanentError):
        check_response(403, {"ok": False, "description": "Forbidden: bot was kicked from the group chat"})
    with pytest.raises(NotifyPermanentError):
        check_response(400, {"ok": False, "description": "Bad Request: chat not found"})
    with pytest.raises(NotifyError) as exc:
        check_response(502, {"ok": False, "description": "Bad Gateway"})
    assert not isinstance(exc.value, NotifyPermanentError)


def test_telegram_html_rejected_falls_back_to_plain():
    from fantabot.notifier import TelegramNotifier

    class Resp:
        def __init__(self, status, data):
            self.status_code, self._data = status, data

        def json(self):
            return self._data

    class Session:
        def __init__(self):
            self.payloads = []

        def post(self, url, json, timeout):
            self.payloads.append(dict(json))
            if "parse_mode" in json:
                return Resp(400, {"ok": False, "description": "Bad Request: can't parse entities: unsupported tag"})
            return Resp(200, {"ok": True})

    n = TelegramNotifier.__new__(TelegramNotifier)
    n._session, n._url, n._timeout = Session(), "x", 1
    n.send(1, "<b>A &amp; B</b><blockquote expandable>c</blockquote>")
    assert [("parse_mode" in p, p["text"]) for p in n._session.payloads] == [
        (True, "<b>A &amp; B</b><blockquote expandable>c</blockquote>"), (False, "A & Bc")]
