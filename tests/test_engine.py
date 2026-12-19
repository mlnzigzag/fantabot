from dataclasses import replace
from datetime import datetime


from fantabot.__main__ import run_replay
from fantabot.clock import SimClock
from fantabot.db import DB
from fantabot.engine import Engine, RoundPlan
from fantabot.models import Fixture
from fantabot.notifier import NotifyError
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
        "r15:morning", "r15:pre120", "r15:pre60", "r15:pre35", "r15:kickoff",
        "fx16285124:ft", "fx16285125:ft", "fx16285120:ft", "r15:end",
    ]
    assert not _keys(db, status="skipped")


def test_timings(cfg, sample_path):
    db, notifier = run_replay(cfg, sample_path)
    times = {r["key"]: r["at"] for r in db.notifications(0)}
    assert times["r15:morning"] == _ts(cfg, "2026-12-11 07:30")
    assert times["r15:pre120"] == _ts(cfg, "2026-12-11 18:45")
    assert times["r15:pre35"] == _ts(cfg, "2026-12-11 20:10")
    assert times["r15:kickoff"] == _ts(cfg, "2026-12-11 20:45")
    # fine partita simulata a 20:45 + 115' = 22:40; rilevata entro POLL_INTERVAL, poi FT_PUBLISH_DELAY
    ft = times["fx16285124:ft"]
    assert _ts(cfg, "2026-12-11 22:47") <= ft <= _ts(cfg, "2026-12-11 22:50")
    assert times["r15:end"] >= times["fx16285120:ft"]


def test_multichat_no_duplicates(cfg, sample_path):

    db, _ = run_replay(cfg, sample_path, notifier=Collector(SimClock(0)), chat_ids=[-100, -200])
    assert _keys(db, -100) == _keys(db, -200)
    assert len(_keys(db, -100)) == 9


def test_custom_offsets(cfg, sample_path):
    cfg2 = replace(cfg, pre_kickoff_offsets=(90, 15))
    db, _ = run_replay(cfg2, sample_path)
    keys = _keys(db)
    assert "r15:pre90" in keys and "r15:pre15" in keys and "r15:pre120" not in keys


def test_offset_before_morning_is_dropped(cfg, sample_path):
    # partita alle 20:45: un avviso 14 ore prima cadrebbe alle 06:45, prima delle 07:30
    cfg2 = replace(cfg, pre_kickoff_offsets=(14 * 60, 60))
    db, _ = run_replay(cfg2, sample_path)
    keys = _keys(db)
    assert "r15:pre840" not in keys and "r15:pre60" in keys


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
    assert set(_keys(db, status="skipped")) == {"r15:morning", "r15:pre120"}
    assert _keys(db) == ["r15:pre60", "r15:pre35", "r15:kickoff"]


def test_start_after_matches_finished_no_old_reports(cfg, sample_path):
    # Primo avvio domenica sera: tutte le partite giocate risultano già finite
    engine, clock, db, notifier = _engine(cfg, sample_path, _ts(cfg, "2026-12-13 22:00"))
    _run_until(engine, clock, _ts(cfg, "2026-12-14 23:00"))
    assert notifier.sent == []
    assert "r15:end" in _keys(db, status="skipped")


def test_start_during_match_sends_report(cfg, sample_path):
    # Avvio durante Inter–Torino (15:00): il resoconto arriva, la fine giornata pure
    engine, clock, db, notifier = _engine(cfg, sample_path, _ts(cfg, "2026-12-13 16:00"))
    _run_until(engine, clock, _ts(cfg, "2026-12-13 20:00"))
    sent = _keys(db)
    assert "fx16285120:ft" in sent and "fx16285125:ft" not in sent
    assert sent[-1] == "r15:end"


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
    assert "r15:kickoff" in _keys(db)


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
