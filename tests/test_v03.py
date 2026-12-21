"""0.3.0: formazioni, indisponibili, top/flop con fantavoto, riga della fonte, riepilogo admin."""
from dataclasses import replace
from datetime import datetime

import pytest

from fantabot import formatter as fmt
from fantabot.clock import SimClock
from fantabot.db import DB
from fantabot.engine import Engine
from fantabot.fantavoto import DEFAULT_BONUS, match_scores, parse_bonus, top_flop
from fantabot.models import Fixture, Incident, LineupPlayer, Lineups, TeamLineup
from fantabot.providers import livescore, sofascore
from fantabot.providers.fallback import FallbackProvider
from fantabot.providers.base import ProviderBlocked
from fantabot.providers.replay import ReplayProvider


def _ts(cfg, s):
    return int(datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=cfg.tz).timestamp())


class Collector:
    def __init__(self, clock):
        self.clock = clock
        self.sent = []

    def send(self, chat_id, text):
        self.sent.append((self.clock.now(), chat_id, text))


def _keys(db, chat=0):
    return [r["key"] for r in db.notifications(chat) if r["status"] == "sent"]


def _run(engine, clock, end, step=60):
    while clock.now() <= end:
        engine.tick()
        clock.advance(step)


# ---------------------------------------------------------------- parsing SofaScore (struttura reale)
def _ss_player(name, short, pos, sub=False, **stats):
    return {"player": {"name": name, "shortName": short, "position": pos}, "position": pos,
            "substitute": sub, "statistics": stats}


SS_LINEUPS = {
    "confirmed": True,
    "home": {
        "formation": "3-5-2",
        "players": [
            _ss_player("Josep Martínez", "J. Martínez", "G", rating=6.1, minutesPlayed=90, goalsConceded=3,
                       penaltySave=0),
            _ss_player("Benjamin Pavard", "B. Pavard", "D", rating=6.4, minutesPlayed=78),
            _ss_player("Yann Bisseck", "Y. Bisseck", "D", sub=True),
        ],
        "missingPlayers": [
            {"player": {"name": "Yann B", "shortName": "Y. B"}, "type": "missing", "reason": 4,
             "description": "club_decision"},
            {"player": {"name": "Carlos Augusto", "shortName": "C. Augusto"}, "type": "missing", "reason": 1,
             "description": "Muscle Injury"},
            {"player": {"name": "Tommaso Pobega", "shortName": "T. Pobega"}, "type": "missing", "reason": 11,
             "description": "yellow_card_accumulation_suspension"},
            {"player": {"name": "X Y", "shortName": "X. Y"}, "type": "doubtful", "reason": 1},
        ],
    },
    "away": {"formation": "4-3-3", "players": [], "missingPlayers": []},
}


def test_sofascore_lineups():
    lu = sofascore.parse_lineups(SS_LINEUPS)
    assert lu.confirmed and lu.home.formation == "3-5-2"
    gk = lu.home.players[0]
    assert (gk.name, gk.position, gk.rating, gk.minutes, gk.goals_conceded) == ("J. Martínez", "G", 6.1, 90, 3)
    assert lu.home.players[2].substitute and lu.home.players[2].rating is None
    assert [(a.name, a.kind) for a in lu.home.missing] == [
        ("Y. B", "other"), ("C. Augusto", "injury"), ("T. Pobega", "suspension")]  # "doubtful" escluso
    assert sofascore.parse_lineups(None) is None
    assert sofascore.parse_lineups(SS_LINEUPS, "full").home.players[0].name == "Josep Martínez"


# ---------------------------------------------------------------- parsing LiveScore (struttura reale)
def _ls(fn, ln, pos, fp=None, **extra):
    d = {"Fn": fn, "Ln": ln, "Pos": pos, "PosA": pos}
    if fp:
        d["Fp"] = fp
    d.update(extra)
    return d


def test_livescore_lineups_confirmed():
    raw = {"Eid": "1785447", "Lu": [
        {"Tnb": 1, "Fo": [3, 5, 2], "Ps": [
            _ls("Manuel", "Akanji", 2, "2:3"), _ls("Josep", "Martínez", 1, "1:1"), _ls("Benjamin", "Pavard", 2, "2:1"),
            _ls("Cristian", "Chivu", 10, PosA=10), _ls("Kian", "Fitz Jim", 3, Snm="Kian Fitz Jim"),
        ], "IS": [{"Fn": "Hakan", "Ln": "Çalhanoğlu", "Rs": "Calf injury", "Rt": 4},
                  {"Fn": "Tommaso", "Ln": "Pobega", "Rs": "Suspended", "Rt": 2},
                  {"Fn": "Mario", "Ln": "Rossi", "Rs": "Unknown", "Rt": 7}]},
        {"Tnb": 2, "Fo": [4, 3, 3], "Ps": [_ls("Lucas", "Perri", 1, "1:1")]},
    ]}
    lu = livescore.parse_lineups(raw)
    assert lu.confirmed and lu.home.formation == "3-5-2"
    assert [p.name for p in lu.home.starters] == ["J. Martínez", "B. Pavard", "M. Akanji"]  # ordine per Fp
    assert [p.name for p in lu.home.players if p.substitute] == ["K. Fitz Jim"]  # allenatore escluso
    assert [(a.name, a.kind) for a in lu.home.missing] == [
        ("H. Çalhanoğlu", "injury"), ("T. Pobega", "suspension"), ("M. Rossi", "other")]
    assert all(p.rating is None for p in lu.home.players)


def test_livescore_lineups_not_yet_published():
    # Prima dell'ufficialità Ps contiene solo l'allenatore (Fiorentina–Bologna, 17ª, ore 11)
    raw = {"Eid": "1785466", "Lu": [
        {"Tnb": 1, "Ps": [_ls("Paolo", "Vanoli", 10)], "IS": [{"Fn": "Fabiano", "Ln": "Parisi", "Rs": "Knee injury", "Rt": 4}]},
        {"Tnb": 2, "Ps": [_ls("Raffaele", "Palladino", 10)]},
    ]}
    lu = livescore.parse_lineups(raw)
    assert not lu.confirmed and lu.home.formation is None and lu.home.players == []
    assert lu.home.missing[0].name == "F. Parisi"


# ---------------------------------------------------------------- fantavoto
def _p(name, pos="M", rating=6.0, **kw):
    return LineupPlayer(name, pos, rating=rating, **kw)


def test_fantavoto():
    fx = Fixture(1, 15, 0, "finished", "Inter", "Torino", 3, 2)
    home = TeamLineup("3-5-2", [
        _p("GK", "G", 6.5, minutes=90, goals_conceded=0, penalty_saves=1),
        _p("LM", "F", 7.5), _p("NB", "M", 6.8), _p("KB", "D", 5.5), _p("SV", "M", 6.0, substitute=True),
        _p("NR", "D", None),
    ])
    away = TeamLineup("4-3-3", [_p("PER", "G", 5.8, minutes=90, goals_conceded=3), _p("CA", "F", 5.5),
                                _p("PC", "D", 5.0)])
    inc = [
        Incident("goal", 10, None, True, "LM", "regular", assist="NB"),
        Incident("goal", 50, None, True, "LM", "penalty"),
        Incident("goal", 60, None, False, "KB", "own"),          # autogol di KB (Inter) a favore del Torino
        Incident("goal", 70, None, True, "NB", "regular"),
        Incident("card", 20, None, True, "NB", "yellow"),
        Incident("card", 30, None, False, "PC", "yellow"),
        Incident("card", 80, None, False, "PC", "yellowRed"),    # doppio giallo: −1, non −1,5
        Incident("missed_penalty", 75, None, False, "CA", "Saved"),
        Incident("card", -5, None, True, "Mister", "red", staff=True),
    ]
    scores = {s.name: s for s in match_scores(fx, Lineups(True, home, away), inc, DEFAULT_BONUS)}
    assert "NR" not in scores  # senza voto
    # voto arrotondato al mezzo punto (6,8 → 7; 5,8 → 6), poi bonus/malus
    assert (scores["LM"].total, scores["LM"].tokens) == (13.5, ["⚽", "⚽"])
    assert (scores["NB"].vote, scores["NB"].total, scores["NB"].tokens) == (7.0, 10.5, ["⚽", "🅰️", "🟨"])
    assert (scores["KB"].total, scores["KB"].tokens) == (3.5, ["autogol"])
    assert (scores["GK"].total, scores["GK"].tokens) == (10.5, ["🧤 rig. parato", "porta inviolata"])
    assert (scores["PER"].total, scores["PER"].tokens) == (3.0, ["3 gol subiti"])
    assert (scores["PC"].total, scores["PC"].tokens) == (4.0, ["🟥"])
    assert (scores["CA"].total, scores["CA"].tokens) == (2.5, ["❌ rig. sbagliato"])
    top, flop = top_flop(list(scores.values()), 2)
    # NB e GK a 10,5: passa avanti il voto SofaScore originale più alto (6,8 contro 6,5)
    assert [s.name for s in top] == ["LM", "NB"] and [s.name for s in flop] == ["CA", "PER"]


def test_half_point():
    from fantabot.fantavoto import half_point

    assert [half_point(x) for x in (8.8, 8.2, 9.3, 8.7, 8.75, 6.0, 4.5, 6.25)] == [9, 8, 9.5, 8.5, 9, 6, 4.5, 6.5]


def test_score_row():
    from fantabot.fantavoto import Score

    rows = fmt.top_flop_block(
        [Score("N. Rovella", "Lazio", 8.8, 9.0, 15.0, [("⚽", 3), ("⚽", 3)]),
         Score("X", "Y", 7.2, 7.0, 7.5, [("🟨", -0.5), ("🅰️", 1)])],
        [Score("L. Palmisani", "Frosinone", 4.5, 4.5, -1.5, [("6 gol subiti", -6)])])
    assert rows[1] == "🔝 <b>Top</b> (voto + bonus/malus)"
    assert rows[2] == "1. N. Rovella (Lazio) <b>15</b> (9 + ⚽ ⚽)"
    assert rows[3] == "2. X (Y) <b>7,5</b> (7 + 🅰️ − 🟨)"
    assert rows[-1] == "1. L. Palmisani (Frosinone) <b>−1,5</b> (4,5 − 6 gol subiti)"


def test_clean_sheet_needs_full_match():
    fx = Fixture(1, 15, 0, "finished", "A", "B", 0, 0)
    lu = Lineups(True, TeamLineup(None, [_p("G1", "G", 6.0, minutes=60, goals_conceded=0)]),
                 TeamLineup(None, [_p("G2", "G", 6.0, minutes=30, goals_conceded=0, substitute=True)]))
    assert all(s.total == 6.0 for s in match_scores(fx, lu, [], DEFAULT_BONUS))


def test_parse_bonus():
    b = parse_bonus("gol=4, porta_inviolata=0.5")
    assert b["gol"] == 4 and b["porta_inviolata"] == 0.5 and b["assist"] == 1
    with pytest.raises(ValueError):
        parse_bonus("golasso=3")


def test_bonus_config(cfg, monkeypatch):
    from fantabot.config import ConfigError, load_config

    monkeypatch.setenv("BONUS_MALUS", "assist=0.5")
    assert load_config(env_file=None, require_telegram=False).bonus["assist"] == 0.5
    monkeypatch.setenv("BONUS_MALUS", "assist")
    with pytest.raises(ConfigError):
        load_config(env_file=None, require_telegram=False)
    assert cfg.lineups_deadline == 30 and cfg.top_flop_count == 3 and cfg.show_source


# ---------------------------------------------------------------- testi
def _full_side(prefix, formation):
    return TeamLineup(formation, [LineupPlayer(f"{prefix}{i}", "") for i in range(1, 12)]
                      + [LineupPlayer(f"{prefix}S", "", substitute=True)])


def test_lineups_text(cfg):
    fx = Fixture(1, 16, _ts(cfg, "2026-12-20 12:30"), "notstarted", "Fiorentina", "Bologna")
    text = fmt.lineups(fx, Lineups(True, _full_side("F", "4-3-2-1"), _full_side("B", "3-4-3")), cfg.tz)
    assert text.startswith("📋 <b>Formazioni ufficiali</b>\n<b>Fiorentina – Bologna</b> · ore 12:30")
    assert "<i>Fiorentina</i> (4-3-2-1)\nF1; F2, F3, F4, F5; F6, F7, F8; F9, F10; F11" in text
    assert "<i>Bologna</i> (3-4-3)\nB1; B2, B3, B4; B5, B6, B7, B8; B9, B10, B11" in text
    assert "FS" not in text  # panchina esclusa
    # modulo che non torna: per ruolo
    side = TeamLineup(None, [LineupPlayer("A", "F"), LineupPlayer("P", "G"), LineupPlayer("D", "D")])
    assert "P; D; A" in fmt.lineups(fx, Lineups(True, side, side), cfg.tz)


def test_source_line_and_plain():
    text = fmt.with_source("<b>x</b>", "LiveScore")
    assert text == "<b>x</b>\n\n<code>Fonte: LiveScore</code>"
    assert fmt.to_plain(text) == "x\n\nFonte: LiveScore"
    assert fmt.with_source("x", None) == "x"
    assert fmt.num_it(12.25) == "12,25" and fmt.num_it(13.0) == "13" and fmt.num_it(-0.5) == "−0,5"


# ---------------------------------------------------------------- replay completo
def test_replay_morning_absentees_and_top_flop(cfg, sample_path):
    from fantabot.__main__ import run_replay

    db, notifier = run_replay(cfg, sample_path)
    texts = {}
    for at, chat, text in notifier.sent:
        texts.setdefault(text.splitlines()[0], text)
    morning = next(t for k, t in texts.items() if "Oggi inizia" in k)
    assert "<i>Torino</i>: ⛔ R. Rodríguez · 🚑 A. Cacciamani, R. Belghali" in morning
    assert "Bisseck" not in morning  # scelta del club: non è infortunio né squalifica
    end = next(t for k, t in texts.items() if "terminata" in k)
    assert "1. F. Ghedjemis (Frosinone) <b>12</b> (8 + ⚽ 🅰️)" in end
    assert "L. Perri (Torino)" not in end.split("🔻")[1]  # rigore parato: 6,6 − 3 + 3
    assert end.index("🔻 <b>Flop</b>") < end.index("Da recuperare")
    assert all(t.endswith("<code>Fonte: SofaScore</code>") for _, _, t in notifier.sent)


def test_source_line_disabled(cfg, sample_path):
    from fantabot.__main__ import run_replay

    _, notifier = run_replay(replace(cfg, show_source=False, show_absentees=False, top_flop_count=0), sample_path)
    assert not any("Fonte:" in t or "Indisponibili" in t or "Top" in t for _, _, t in notifier.sent)


# ---------------------------------------------------------------- formazioni e termine di invio
class LineupsSource:
    """Due partite: la prima alle 15:00, la seconda alle 18:00. Formazioni ufficiali 60' prima."""

    name = "SofaScore"

    def __init__(self, clock, first, publish_before=3600):
        self.clock = clock
        self.fx = [Fixture(1, 16, first, "notstarted", "Fiorentina", "Bologna"),
                   Fixture(2, 16, first + 3 * 3600, "notstarted", "Genoa", "Udinese")]
        self.publish_before = publish_before
        self.calls = 0

    def current_round(self):
        return 16

    def round_fixtures(self, rnd):
        return list(self.fx) if rnd == 16 else []

    def incidents(self, eid):
        return []

    def lineups(self, eid):
        self.calls += 1
        fx = next(f for f in self.fx if f.id == eid)
        if self.clock.now() < fx.start_ts - self.publish_before:
            return Lineups(False, TeamLineup(), TeamLineup())
        return Lineups(True, _full_side("H", "4-3-3"), _full_side("A", "4-4-2"))


def _lineups_engine(cfg, first, **kw):
    clock = SimClock(first - 3 * 3600)
    db = DB(":memory:")
    db.sync_chats([0], clock.now())
    provider = LineupsSource(clock, first, **kw)
    notifier = Collector(clock)
    return Engine(cfg, db, provider, notifier, clock), clock, db, notifier


def test_lineups_sent_only_before_deadline(cfg):
    first = _ts(cfg, "2026-12-20 15:00")
    engine, clock, db, notifier = _lineups_engine(cfg, first)
    _run(engine, clock, first + 4 * 3600)
    assert "2026/r16:lu1" in _keys(db) and "2026/r16:lu2" not in _keys(db)  # la seconda esce dopo il termine
    at = next(at for at, _, t in notifier.sent if "Formazioni ufficiali" in t)
    assert first - 3600 <= at < first - 3600 + 4 * 60
    assert engine.provider.calls < 15  # un controllo ogni 3 minuti, solo nella finestra


def test_lineups_published_after_deadline_not_sent(cfg):
    first = _ts(cfg, "2026-12-20 15:00")
    engine, clock, db, _ = _lineups_engine(replace(cfg, lineups_deadline=70), first)
    _run(engine, clock, first + 3600)
    assert not [k for k in _keys(db) if ":lu" in k]


def test_lineups_disabled(cfg):
    first = _ts(cfg, "2026-12-20 15:00")
    engine, clock, db, _ = _lineups_engine(replace(cfg, show_lineups=False), first)
    _run(engine, clock, first)
    assert not [k for k in _keys(db) if ":lu" in k]


# ---------------------------------------------------------------- fine giornata senza voti
class NoRatings:
    """Come il replay, ma con formazioni senza voti (es. LiveScore)."""

    name = "LiveScore"

    def __init__(self, inner):
        self.inner = inner

    def __getattr__(self, item):
        return getattr(self.inner, item)

    def lineups(self, eid):
        lu = self.inner.lineups(eid)
        if lu:
            for p in lu.home.players + lu.away.players:
                p.rating = None
        return lu


def test_round_end_without_ratings_waits_then_sends(cfg, sample_path):
    clock = SimClock(_ts(cfg, "2026-12-13 16:00"))
    provider = NoRatings(ReplayProvider(sample_path, clock))
    db = DB(":memory:")
    db.sync_chats([0], clock.now())
    notifier = Collector(clock)
    engine = Engine(cfg, db, provider, notifier, clock)
    _run(engine, clock, _ts(cfg, "2026-12-13 19:00"))
    times = {r["key"]: r["at"] for r in db.notifications(0)}
    assert times["2026/r15:end"] - times["fx16285120:ft"] >= 25 * 60  # ha aspettato i voti
    end = notifier.sent[-1][2]
    assert "terminata" in end and "Top" not in end and end.endswith("<code>Fonte: LiveScore</code>")


# ---------------------------------------------------------------- riepilogo admin
def test_admin_summary(cfg, sample_path):
    cfg2 = replace(cfg, admin_chat_id=999)
    start = _ts(cfg, "2026-12-13 16:00")
    clock = SimClock(start)
    db = DB(":memory:")
    db.sync_chats([0], start)
    db.meta_set("admin_summary_at", start - 3600)
    db.log_event(start - 1800, "update", "da 0.2.4 a 0.3.0")
    db.log_event(start - 1800, "start", "0.3.0")
    db.log_event(start - 600, "fallback_start", "HTTP 403")
    db.log_event(start - 600, "primary_error", "HTTP 403")
    db.log_event(start - 60, "fallback_end")
    notifier = Collector(clock)
    engine = Engine(cfg2, db, ReplayProvider(sample_path, clock), notifier, clock, admin_notifier=notifier)
    engine.provider.primary_name, engine.provider.secondary_name = "SofaScore", "LiveScore"
    _run(engine, clock, _ts(cfg, "2026-12-13 19:00"))
    admin = [t for _, chat, t in notifier.sent if chat == 999]
    assert len(admin) == 1 and "2026/r15:admin" in _keys(db, 999)
    text = admin[0]
    assert text.startswith("📊 <b>FantaBot · riepilogo 15ª giornata</b>")
    assert "✉️ Messaggi inviati: 2" in text  # resoconto Inter–Torino + fine giornata
    assert "🔁 LiveScore usato 1 volta, per 9 minuti in tutto" in text
    assert "⚠️ Errori di SofaScore: 1" in text
    assert "⬆️ Aggiornato da 0.2.4 a 0.3.0" in text and "🔄 Avvii del servizio: 1" in text
    # al giro successivo non si ripete
    _run(engine, clock, _ts(cfg, "2026-12-13 20:00"))
    assert len([1 for _, chat, _ in notifier.sent if chat == 999]) == 1
    assert int(db.meta_get("admin_summary_at")) > start


def test_admin_summary_open_fallback(cfg, sample_path):
    db = DB(":memory:")
    db.log_event(100, "fallback_start", "x")
    engine = Engine(cfg, db, ReplayProvider(sample_path, SimClock(0)), None, SimClock(0))
    engine.provider.primary_name, engine.provider.secondary_name = "SofaScore", "LiveScore"
    lines = engine._summary_lines(200, 200 + 3600)
    assert "🔁 LiveScore usato 1 volta, per 1 ora in tutto (in uso ora)" in lines


# ---------------------------------------------------------------- fonte di riserva
class Down:
    name = "SofaScore"

    def lineups(self, eid):
        raise ProviderBlocked("HTTP 403")


class Up:
    name = "LiveScore"

    def lineups(self, eid):
        return Lineups(False, TeamLineup(), TeamLineup())


def test_fallback_source_and_events():
    db = DB(":memory:")
    db.upsert_fixture(Fixture(-5, 16, 0, "notstarted", "A", "B"), 0)
    fb = FallbackProvider(Down(), Up(), db, now=lambda: 1000)
    assert fb.last_source == "SofaScore"
    fb.lineups(-5)
    assert fb.last_source == "LiveScore"
    db.upsert_fixture(Fixture(7, 16, 0, "notstarted", "C", "D"), 0)
    fb.secondary.find_event_id = lambda h, a: 70
    fb.lineups(7)
    assert fb.last_source == "LiveScore"
    assert [e["kind"] for e in db.events_between(0, 2000)] == ["fallback_start", "primary_error"]


def test_admin_summary_not_for_old_round_end(cfg, sample_path):
    # Aggiornamento alla 0.3.0 giorni dopo una fine giornata già inviata: nessun riepilogo arretrato
    start = _ts(cfg, "2026-12-13 16:00")
    clock = SimClock(start)
    db = DB(":memory:")
    db.sync_chats([0], start)
    notifier = Collector(clock)
    engine = Engine(replace(cfg, admin_summary=False), db, ReplayProvider(sample_path, clock), notifier, clock)
    _run(engine, clock, _ts(cfg, "2026-12-13 19:00"))
    assert "2026/r15:end" in _keys(db)
    clock.advance(2 * 86400)
    engine2 = Engine(replace(cfg, admin_chat_id=999), db, engine.provider, notifier, clock, admin_notifier=notifier)
    engine2.tick()
    assert not [1 for _, chat, _ in notifier.sent if chat == 999]
    assert db.notif_status(999, "2026/r15:admin") == "skipped"



# ---------------------------------------------------------------- link ai resoconti
def test_message_link():
    assert fmt.message_link(-1001234567890, 42) == "https://t.me/c/1234567890/42"
    assert fmt.message_link(-5418953550, 42) is None  # gruppo base: Telegram non ha link ai messaggi
    assert fmt.message_link(-1001234567890, None) is None


class IdCollector(Collector):
    def send(self, chat_id, text):
        super().send(chat_id, text)
        return 1000 + len(self.sent)


def test_round_end_links_to_reports(cfg, sample_path):
    start = _ts(cfg, "2026-12-11 00:00")
    clock = SimClock(start)
    db = DB(":memory:")
    db.sync_chats([-1001234567890, -5418953550], start)
    notifier = IdCollector(clock)
    engine = Engine(cfg, db, ReplayProvider(sample_path, clock), notifier, clock)
    _run(engine, clock, _ts(cfg, "2026-12-13 19:00"))
    sg, basic = -1001234567890, -5418953550
    ft = db.notif_msg_id(sg, "fx16285120:ft")
    assert ft and db.notif_msg_id(sg, "2026/r15:end")
    end_sg = next(t for _, c, t in notifier.sent if c == sg and "terminata" in t)
    end_basic = next(t for _, c, t in notifier.sent if c == basic and "terminata" in t)
    assert f'<a href="https://t.me/c/1234567890/{ft}">Inter 3–3 Torino</a>' in end_sg
    assert "<a " not in end_basic and "\nInter 3–3 Torino\n" in end_basic
    assert "Inter 3–3 Torino" in fmt.to_plain(end_sg) and "href" not in fmt.to_plain(end_sg)


def test_db_adds_msg_id_column(tmp_path):
    import sqlite3

    path = tmp_path / "old.sqlite3"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE notifications (chat_id INTEGER, key TEXT, status TEXT, at INTEGER, "
                 "PRIMARY KEY (chat_id, key))")
    conn.execute("INSERT INTO notifications VALUES (1, '2026/r15:end', 'sent', 5)")
    conn.commit()
    conn.close()
    db = DB(path)
    assert db.notif_status(1, "2026/r15:end") == "sent" and db.notif_msg_id(1, "2026/r15:end") is None
    db.mark(1, "fx1:ft", "sent", 6, 77)
    assert db.notif_msg_id(1, "fx1:ft") == 77
