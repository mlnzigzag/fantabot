"""LiveScore: parsing (dati ridotti dalle risposte reali del 19/12/2026) e fallback da SofaScore."""
from datetime import datetime, timezone

import pytest

from fantabot.db import DB
from fantabot.models import Fixture, Incident
from fantabot.providers.base import ProviderBlocked, ProviderError
from fantabot.providers.fallback import FallbackProvider
from fantabot.providers.livescore import (
    assign_rounds, current_round_from, parse_esd, parse_event, parse_incidents, parse_status, team_key,
)


def ev(eid, esd, t1, t2, rnd="16", eps="NS", esid=1, tr1=None, tr2=None):
    return {"Eid": str(eid), "Esd": esd, "Eps": eps, "Esid": esid, "ErnInf": rnd,
            "T1": [{"Nm": t1}], "T2": [{"Nm": t2}], "Tr1": tr1, "Tr2": tr2}


def pl(it, minute, nm, pn, fn="", ln="", **kw):
    return {"IT": it, "Min": minute, "Nm": nm, "Pn": pn, "Fn": fn, "Ln": ln, **kw}


# Frosinone–Lazio 2–6 (16ª): estratto degli incidenti reali
FRO_LAZ = {"Incs": {
    "1": [
        pl(43, 8, 1, "T. Bobček", NoP=False),
        {"Min": 29, "Nm": 2, "Sc": [0, 1], "Incs": [
            pl(36, 29, 2, "F. Dele-Bashiru", "Fisayo", "Dele-Bashiru", Sc=[0, 1]),
            pl(63, 29, 2, "G. Isaksen", "Gustav", "Isaksen", Sc=[0, 1])]},
    ],
    "2": [
        pl(36, 46, 2, "N. Rovella", Sc=[0, 2]),
        pl(37, 82, 1, "A. Raimondo", Sc=[1, 6]),
        pl(62, 85, 1, "R. Schmid", IR="no_goal"),
    ],
}}
FRO_LAZ_LINEUPS = {"Subs": {"2": [
    pl(5, 48, 2, "D. Frattesi", "Davide", "Frattesi", ID="18091", IDo="906"),
    pl(4, 48, 2, "F. Dele-Bashiru", ID="906", IDo="18091"),
]}}

# Inter–Torino 3–3 (15ª): doppio giallo e giallo all'allenatore
INT_TOR = {"Incs": {"2": [
    pl(43, 62, 2, "P. Comuzzo", NoP=False),
    pl(43, 62, 2, "Ignazio Abate", NoP=True, PosA=10),
    pl(44, 84, 2, "P. Comuzzo", NoP=False),
    pl(43, 90, 1, "D. Spence", MinEx=2, NoP=False),
]}}


# ---------------------------------------------------------------- parsing
def test_esd_is_utc():
    # /stage/.../0: Frosinone–Lazio alle 18:30 italiane = 17:30 UTC
    assert parse_esd(20261218173000) == int(datetime(2026, 12, 18, 17, 30, tzinfo=timezone.utc).timestamp())


@pytest.mark.parametrize("eps,esid,expected", [
    ("NS", 1, "notstarted"), ("FT", 6, "finished"), ("AET", None, "finished"), ("HT", 3, "inprogress"),
    ("67'", 2, "inprogress"), ("Postp.", None, "postponed"), ("Canc.", None, "canceled"), (None, 6, "finished"),
])
def test_status(eps, esid, expected):
    assert parse_status(eps, esid) == expected


def test_event_names_like_sofascore():
    fx = parse_event(ev(1785450, 20261213113000, "Lazio", "AS Roma", "15", "FT", 6, "2", "1"))
    assert (fx.id, fx.round, fx.status, fx.home, fx.away, fx.home_score, fx.away_score) == \
        (1785450, 15, "finished", "Lazio", "Roma", 2, 1)


def test_team_key():
    assert team_key("AS Roma") == team_key("Roma")
    assert team_key("AC Milan") == team_key("Milan")
    assert team_key("Como 1907") == team_key("Como")
    assert team_key("Inter") != team_key("Torino")


def test_goals_assists_cards():
    inc = parse_incidents(FRO_LAZ, FRO_LAZ_LINEUPS)
    goals = [i for i in inc if i.kind == "goal"]
    assert [(g.player, g.minute, g.detail, g.assist, g.is_home) for g in goals] == [
        ("F. Dele-Bashiru", 29, "regular", "G. Isaksen", False),
        ("N. Rovella", 46, "regular", None, False),
        ("A. Raimondo", 82, "penalty", None, True),
    ]
    assert [i.kind for i in inc] == ["card", "goal", "goal", "sub", "goal"]  # ordine cronologico, VAR scartato


def test_subs_from_lineups():
    sub = [i for i in parse_incidents(FRO_LAZ, FRO_LAZ_LINEUPS) if i.kind == "sub"]
    assert [(s.player, s.player_out, s.minute, s.is_home) for s in sub] == [("D. Frattesi", "F. Dele-Bashiru", 48, False)]


def test_full_names():
    inc = parse_incidents(FRO_LAZ, FRO_LAZ_LINEUPS, names="full")
    assert inc[1].player == "Fisayo Dele-Bashiru" and inc[1].assist == "Gustav Isaksen"
    assert inc[0].player == "T. Bobček"  # senza Fn/Ln resta il nome breve


def test_cards_staff_and_added_time():
    cards = parse_incidents(INT_TOR)
    assert [(c.player, c.detail, c.staff, c.added) for c in cards] == [
        ("P. Comuzzo", "yellow", False, None),
        ("Ignazio Abate", "yellow", True, None),
        ("P. Comuzzo", "yellowRed", False, None),
        ("D. Spence", "yellow", False, 2),
    ]


def test_own_goal_real():
    # Milan–Frosinone 5–1 (12ª): autogol di Calvani (Frosinone), Nm=1 e Sc=[1,0] -> sotto il Milan
    raw = {"Incs": {"1": [pl(39, 4, 1, "G. Calvani", Sc=[1, 0]), pl(36, 25, 2, "P. Masini", Sc=[1, 1])]}}
    own, other = parse_incidents(raw)
    assert (own.detail, own.is_home, own.player) == ("own", True, "G. Calvani")
    assert (other.detail, other.is_home) == ("regular", False)


def test_missed_penalty_without_outcome():
    # Lecce–Atalanta (13ª): IR="VAR" non è l'esito del rigore, e il punteggio Sc non cambia
    raw = {"Incs": {"2": [pl(38, 78, 2, "F. Kessie", IR="VAR", Sc=[1, 2])]}}
    missed = parse_incidents(raw)
    assert [(m.kind, m.player, m.detail, m.is_home) for m in missed] == [("missed_penalty", "F. Kessie", "", False)]


def test_own_goal_assigned_by_score():
    # Autogol di un giocatore di casa (Nm=1): il punteggio dice che beneficia la squadra ospite.
    raw = {"Incs": {"1": [pl(36, 10, 1, "A", Sc=[1, 0]), pl(39, 20, 1, "B", Sc=[1, 1])]}}
    own = [i for i in parse_incidents(raw) if i.detail == "own"][0]
    assert own.is_home is False


def test_rounds_deduced_for_unlabeled_events():
    events = [
        ev(1, 20261213113000, "Lazio", "AS Roma", "15"),
        ev(2, 20261213170000, "Parma", "Fiorentina", "Regular Season"),
        ev(3, 20261218173000, "Frosinone", "Lazio", "16"),
        ev(4, 20261219140000, "Sassuolo", "Parma", "16"),
    ]
    assert assign_rounds(events) == {"1": 15, "2": 15, "3": 16, "4": 16}


def test_current_round_ignores_late_recovery():
    events = [ev(i, 20261213140000, f"A{i}", f"B{i}", "15") for i in range(3)]
    events += [ev(10 + i, 20261219140000, f"C{i}", f"D{i}", "16") for i in range(3)]
    events += [ev(20, 20261223180000, "X", "Y", "10")]  # recupero della 10ª fissato più avanti
    events += [ev(30 + i, 20270102140000, f"E{i}", f"F{i}", "17") for i in range(3)]
    rounds = assign_rounds(events)
    now = int(datetime(2026, 12, 20, 12, tzinfo=timezone.utc).timestamp())
    assert current_round_from(events, rounds, now) == 16


# ---------------------------------------------------------------- fallback
class Fake:
    def __init__(self, fixtures, incidents=None, fail=False):
        self.fixtures = fixtures
        self.inc = incidents or {}
        self.fail = fail
        self.calls = 0

    def _check(self):
        self.calls += 1
        if self.fail:
            raise ProviderBlocked("HTTP 403")

    def current_round(self):
        self._check()
        return 16

    def round_fixtures(self, rnd):
        self._check()
        return [f for f in self.fixtures if f.round == rnd]

    def incidents(self, event_id):
        self._check()
        return self.inc[event_id]

    def find_event_id(self, home, away):
        key = (team_key(home), team_key(away))
        return next((f.id for f in self.fixtures if (team_key(f.home), team_key(f.away)) == key), None)


GOAL = Incident(kind="goal", minute=4, added=None, is_home=True, player="T. Noslin", detail="regular")


@pytest.fixture
def setup():
    db = DB(":memory:")
    now = {"t": 1_000_000}
    sofa = Fake([Fixture(16285125, 16, 1_000_000, "inprogress", "Lazio", "Roma")])
    live = Fake([Fixture(1785450, 16, 1_000_000, "finished", "Lazio", "Roma", 2, 1),
                 Fixture(1785499, 16, 1_000_000, "notstarted", "Milan", "Como")],
                {1785450: [GOAL]})
    alerts = []
    prov = FallbackProvider(sofa, live, db, now=lambda: now["t"], on_switch=alerts.append)
    for f in prov.round_fixtures(16):
        db.upsert_fixture(f, now["t"])
    return db, now, sofa, live, prov, alerts


def test_primary_used_when_ok(setup):
    db, now, sofa, live, prov, alerts = setup
    assert prov.current_round() == 16
    assert live.calls == 0 and not alerts


def test_fallback_keeps_primary_ids(setup):
    db, now, sofa, live, prov, alerts = setup
    sofa.fail = True
    fixtures = {f.home: f for f in prov.round_fixtures(16)}
    assert fixtures["Lazio"].id == 16285125            # abbinata: id e nomi SofaScore
    assert fixtures["Lazio"].status == "finished" and fixtures["Lazio"].home_score == 2
    assert fixtures["Milan"].id == -1785499            # mai vista da SofaScore: id provvisorio
    assert prov.incidents(16285125) == [GOAL]          # cercata su LiveScore per squadre
    assert not alerts                                  # un errore isolato: nessun avviso


def test_alert_from_second_failure(setup):
    db, now, sofa, live, prov, alerts = setup
    sofa.fail = True
    prov.current_round()
    now["t"] += 61
    prov.current_round()
    now["t"] += 121
    prov.current_round()
    assert len(alerts) == 1 and "Uso LiveScore" in alerts[0]


def test_primary_paused_then_retried(setup):
    db, now, sofa, live, prov, alerts = setup
    sofa.fail = True
    prov.round_fixtures(16)
    now["t"] += 61
    prov.round_fixtures(16)                             # secondo errore: avviso
    calls = sofa.calls
    prov.round_fixtures(16)
    assert sofa.calls == calls                          # in pausa: niente richieste a SofaScore
    now["t"] += 121
    sofa.fail = False
    prov.round_fixtures(16)
    assert sofa.calls == calls + 1 and not prov.using_secondary
    assert "di nuovo raggiungibile" in alerts[-1]


def test_provisional_ids_removed_when_primary_returns(setup):
    db, now, sofa, live, prov, alerts = setup
    sofa.fail = True
    for f in prov.round_fixtures(16):
        db.upsert_fixture(f, now["t"])
    assert db.get_fixture(-1785499) is not None
    now["t"] += 61
    sofa.fail = False
    sofa.fixtures.append(Fixture(16285132, 16, 1_000_000, "notstarted", "Milan", "Como"))
    prov.round_fixtures(16)
    assert db.get_fixture(-1785499) is None


def test_both_down_raises(setup):
    db, now, sofa, live, prov, alerts = setup
    sofa.fail = live.fail = True
    with pytest.raises(ProviderError):
        prov.current_round()


def test_secondary_only_without_primary(setup):
    """check/preview --source livescore: nessuna fonte principale."""
    db, now, sofa, live, prov, alerts = setup
    only = FallbackProvider(None, live, db, now=lambda: now["t"], force_secondary=True)
    assert only.current_round() == 16
    assert {f.id for f in only.round_fixtures(16)} == {16285125, -1785499}
    assert only.incidents(16285125) == [GOAL]


def test_sub_out_without_replacement():
    lineups = {"Subs": {"2": [
        pl(5, 62, 2, "D. Bîrligea", ID="36364", IDo="63638"),
        pl(4, 62, 2, "G. Kvernadze", ID="63638", IDo="36364"),
        pl(4, 82, 2, "D. Bîrligea", ID="36364", IDo=None),  # uscita senza ingresso
    ]}}
    subs = parse_incidents({}, lineups)
    assert [(s.player, s.player_out, s.minute) for s in subs] == [
        ("D. Bîrligea", "G. Kvernadze", 62), (None, "D. Bîrligea", 82)]


def test_provisional_report_survives_primary_return(setup):
    """Partita vista solo da LiveScore e finita: quando SofaScore torna, il resoconto non si perde."""
    db, now, sofa, live, prov, alerts = setup
    sofa.fail = True
    live.fixtures[1] = Fixture(1785499, 16, 1_000_000, "inprogress", "Milan", "Como")
    for f in prov.round_fixtures(16):
        db.upsert_fixture(f, now["t"])
    live.fixtures[1] = Fixture(1785499, 16, 1_000_000, "finished", "Milan", "Como", 1, 0)
    now["t"] += 61
    for f in prov.round_fixtures(16):
        assert db.upsert_fixture(f, now["t"]) == (f.id == -1785499)   # fine rilevata sull'id provvisorio
    db.mark(5, "fx-1785499:ft", "sent", now["t"])                     # resoconto già inviato a una chat
    now["t"] += 121
    sofa.fail = False
    sofa.fixtures.append(Fixture(16285132, 16, 1_000_000, "finished", "Milan", "Como", 1, 0))
    for f in prov.round_fixtures(16):
        db.upsert_fixture(f, now["t"])
    adopted = db.get_fixture(16285132)
    assert db.get_fixture(-1785499) is None
    assert adopted.finished_seen_at is not None                        # i resoconti mancanti partono
    assert db.notif_status(5, "fx16285132:ft") == "sent"               # e chi l'ha già ricevuto non lo riceve due volte
    assert db.notif_status(5, "fx-1785499:ft") is None


def test_sofascore_season_refresh():
    from fantabot.providers.sofascore import SofaScoreProvider

    p = SofaScoreProvider.__new__(SofaScoreProvider)
    p.tournament_id, p._season_id, p._season_fixed = 23, 95836, False
    answers = {"/unique-tournament/23/seasons": {"seasons": [{"id": 99999}, {"id": 95836}]},
               "/unique-tournament/23/season/99999/rounds": {"currentRound": {"round": 1}}}
    p._get = answers.get
    assert p.current_round() == 1 and p.season_id == 99999
    p._season_id, p._season_fixed = 95836, True                        # SOFASCORE_SEASON_ID impostato
    answers["/unique-tournament/23/season/95836/rounds"] = {"currentRound": {"round": 38}}
    assert p.current_round() == 38 and p.season_id == 95836


def test_bench_card_is_not_staff():
    # Sassuolo–Parma (16ª): Bernabé (PosA 3, maglia 10) ammonito al 72' dopo essere uscito al 59'
    raw = {"Incs": {"2": [pl(43, 72, 2, "Adrián Bernabé", NoP=True, PosA=3, Pnum=10),
                          pl(43, 62, 2, "Ignazio Abate", NoP=True, PosA=10)]}}
    bench, coach = sorted(parse_incidents(raw), key=lambda c: -c.minute)
    assert (bench.player, bench.minute, bench.bench, bench.staff) == ("Adrián Bernabé", 72, True, False)
    assert (coach.staff, coach.bench) == (True, False)
