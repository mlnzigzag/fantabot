import json
from zoneinfo import ZoneInfo

from fantabot import formatter as fmt
from fantabot.models import Fixture, Incident
from fantabot.providers.sofascore import parse_event, parse_incidents

TZ = ZoneInfo("Europe/Rome")


def _fx_and_inc(sample_path, idx, eid):
    data = json.loads(sample_path.read_text(encoding="utf-8"))
    return parse_event(data["events"][idx]), parse_incidents(data["incidents"][eid])


def test_duration_it():
    assert fmt.duration_it(120) == "2 ore"
    assert fmt.duration_it(60) == "1 ora"
    assert fmt.duration_it(35) == "35 minuti"
    assert fmt.duration_it(90) == "1 ora e 30 minuti"
    assert fmt.duration_it(1) == "1 minuto"


def test_match_report_sections(sample_path):
    fx, inc = _fx_and_inc(sample_path, 2, "16285120")
    text = fmt.match_report(fx, inc)
    assert text.startswith("🏁 <b>Inter 3–3 Torino</b>")
    assert "P. Sučić 90+4' (rig.)" in text
    assert "C. Kabasele 41' (aut.)" in text
    assert "C. Adams 78' (parato)" in text
    assert "P. Comuzzo 84' (doppio giallo)" in text
    assert "F. P. Esposito 55' (per M. Thuram, infortunio)" in text
    assert "M. Baroni" not in text  # cartellini staff nascosti di default
    # ordine sezioni
    order = [text.index(s) for s in ("Gol", "Rigori sbagliati", "Espulsi", "Ammoniti", "Subentrati")]
    assert order == sorted(order)


def test_match_report_options(sample_path):
    fx, inc = _fx_and_inc(sample_path, 2, "16285120")
    text = fmt.match_report(fx, inc, show_substitutions=False, show_staff_cards=True)
    assert "Subentrati" not in text
    assert "M. Baroni (all.)" in text  # minuto ignoto: niente minuto, niente "pre-gara"


def test_no_goals():
    fx = Fixture(1, 3, 0, "finished", "Cagliari", "Venezia", 0, 0)
    assert "⚽ Nessun gol" in fmt.match_report(fx, [])


def test_html_escaping():
    fx = Fixture(1, 3, 0, "finished", "A<b>", "B&C", 1, 0)
    inc = [Incident("goal", 10, None, True, "X<script>", "regular")]
    text = fmt.match_report(fx, inc)
    assert "A&lt;b&gt;" in text and "B&amp;C" in text and "X&lt;script&gt;" in text


def test_round_end_deferred():
    played = Fixture(1, 15, 1797018300, "finished", "Udinese", "Frosinone", 2, 3)
    postponed = Fixture(2, 15, 1797277500, "postponed", "Juventus", "Monza")
    recovery = Fixture(3, 15, 1799000000, "notstarted", "Genoa", "Lecce")
    text = fmt.round_end(15, [played], [postponed, recovery], TZ)
    assert "Udinese 2–3 Frosinone" in text
    assert "Juventus – Monza (rinviata)" in text
    assert "Genoa – Lecce (recupero " in text


def test_to_plain():
    assert fmt.to_plain("<b>A &amp; B</b>") == "A & B"


def test_sub_without_replacement():
    # Milan–Frosinone (12ª): Bîrligea esce infortunato all'82' a cambi esauriti
    raw = [{"incidentType": "substitution", "incidentClass": "injury", "injury": True, "time": 82,
            "isHome": False, "playerOut": {"name": "Daniel Bîrligea", "shortName": "D. Bîrligea"}}]
    inc = parse_incidents(raw)
    assert (inc[0].player, inc[0].player_out, inc[0].detail) == (None, "D. Bîrligea", "injury")
    fx = Fixture(16285098, 12, 0, "finished", "Milan", "Frosinone", 5, 1)
    text = fmt.match_report(fx, inc)
    assert "D. Bîrligea 82' (uscito per infortunio, senza sostituto)" in text
    assert "?" not in text


def test_bench_card_sofascore():
    # Sassuolo–Parma (16ª): Bernabé, sostituito al 59', ammonito per proteste; SofaScore dà time=-5
    raw = [
        {"incidentType": "card", "incidentClass": "yellow", "time": -5, "isHome": False,
         "player": {"name": "Adrián Bernabé", "shortName": "A. Bernabé"}, "reason": "Argument"},
        {"incidentType": "card", "incidentClass": "yellow", "time": 29, "isHome": False,
         "player": {"name": "Patrik Almqvist", "shortName": "P. Almqvist"}},
    ]
    inc = parse_incidents(raw)
    assert [(c.player, c.bench, c.staff) for c in inc] == [("P. Almqvist", False, False), ("A. Bernabé", True, False)]
    fx = Fixture(16285133, 16, 0, "finished", "Sassuolo", "Parma", 4, 1)
    text = fmt.match_report(fx, inc)  # SHOW_STAFF_CARDS=false: il giocatore in panchina si vede comunque
    assert "<i>Parma</i>: P. Almqvist 29', A. Bernabé (dalla panchina)" in text
    assert "pre-gara" not in text
