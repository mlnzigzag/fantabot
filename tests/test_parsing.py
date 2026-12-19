import json

from fantabot.providers.sofascore import parse_event, parse_incidents


def _sample(sample_path):
    return json.loads(sample_path.read_text(encoding="utf-8"))


def test_parse_event(sample_path):
    fx = parse_event(_sample(sample_path)["events"][1])
    assert fx.id == 16285125
    assert fx.round == 15
    assert fx.status == "finished"
    assert fx.away == "Roma"  # shortName preferito a name ("AS Roma")
    assert (fx.home_score, fx.away_score) == (2, 1)


def test_parse_event_without_score(sample_path):
    fx = parse_event(_sample(sample_path)["events"][3])
    assert fx.status == "postponed"
    assert fx.home_score is None


def test_incidents_sorted_and_filtered(sample_path):
    inc = parse_incidents(_sample(sample_path)["incidents"]["16285124"])
    kinds = {i.kind for i in inc}
    assert kinds == {"goal", "card", "sub"}  # period / injuryTime scartati
    keys = [i.sort_key for i in inc]
    assert keys == sorted(keys)  # SofaScore li manda in ordine inverso


def test_goal_assist_and_added_time(sample_path):
    inc = parse_incidents(_sample(sample_path)["incidents"]["16285124"])
    last_goal = [i for i in inc if i.kind == "goal"][-1]
    assert last_goal.player == "I. Monterisi"
    assert last_goal.assist == "G. Calò"
    assert (last_goal.minute, last_goal.added) == (90, 3)


def test_full_names(sample_path):
    inc = parse_incidents(_sample(sample_path)["incidents"]["16285124"], names="full")
    assert any(i.player == "Nicolò Zaniolo" for i in inc)


def test_special_cases(sample_path):
    inc = parse_incidents(_sample(sample_path)["incidents"]["16285120"])
    goals = [i for i in inc if i.kind == "goal"]
    assert {g.detail for g in goals} == {"regular", "penalty", "own"}
    missed = [i for i in inc if i.kind == "missed_penalty"]
    assert len(missed) == 1 and missed[0].detail == "Saved"
    cards = [i for i in inc if i.kind == "card"]
    assert not any(c.player == "N. Barella" for c in cards)  # rescinded=true scartato
    staff = [c for c in cards if c.staff]
    assert len(staff) == 1 and staff[0].player == "M. Baroni"
    assert any(c.detail == "yellowRed" for c in cards)
    sub = [i for i in inc if i.kind == "sub"][0]
    assert (sub.player, sub.player_out, sub.detail) == ("F. P. Esposito", "M. Thuram", "injury")
    assert not any(i.kind not in {"goal", "card", "sub", "missed_penalty"} for i in inc)  # varDecision scartato
