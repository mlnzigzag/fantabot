"""Genera tests/data/round_sample.json: una giornata ridotta nel formato SofaScore reale.

I dati di Udinese–Frosinone sono quelli reali della 15ª giornata 26/27; le altre partite
combinano casi reali visti in altre gare (rigore, autogol, doppio giallo, rigore sbagliato,
cartellino all'allenatore, cambio per infortunio, cartellino annullato, decisioni VAR).
Rigenerare con: python tests/make_sample.py
"""
import json
from pathlib import Path


def p(name, short=None):
    return {"name": name, "shortName": short or name}


def team(name, short=None):
    return {"name": name, "shortName": short or name}


def event(eid, ts, status, home, away, hs=None, as_=None):
    e = {
        "id": eid,
        "startTimestamp": ts,
        "roundInfo": {"round": 15},
        "status": {"type": status},
        "homeTeam": home,
        "awayTeam": away,
    }
    if hs is not None:
        e["homeScore"] = {"current": hs}
        e["awayScore"] = {"current": as_}
    return e


def goal(t, home, player, assist=None, cls="regular", added=None):
    i = {"incidentType": "goal", "incidentClass": cls, "time": t, "isHome": home, "player": player}
    if assist:
        i["assist1"] = assist
    if added is not None:
        i["addedTime"] = added
    return i


def card(t, home, player, cls="yellow", added=None, **extra):
    i = {"incidentType": "card", "incidentClass": cls, "time": t, "isHome": home, "player": player,
         "playerName": player["name"] if player else None, "rescinded": False}
    if added is not None:
        i["addedTime"] = added
    i.update(extra)
    return i


def sub(t, home, pin, pout, cls="regular", added=None):
    i = {"incidentType": "substitution", "incidentClass": cls, "time": t, "isHome": home,
         "playerIn": pin, "playerOut": pout, "injury": cls == "injury"}
    if added is not None:
        i["addedTime"] = added
    return i


PERIODS = [
    {"incidentType": "period", "time": 90, "addedTime": 999, "text": "FT"},
    {"incidentType": "injuryTime", "time": 90, "addedTime": 0, "length": 6},
    {"incidentType": "period", "time": 45, "addedTime": 999, "text": "HT"},
]

udinese_frosinone = PERIODS + [
    card(90, False, p("Patrizio Masini", "P. Masini"), added=7),
    sub(90, False, p("Florian Grillitsch", "F. Grillitsch"), p("Farès Ghedjemis", "F. Ghedjemis"), added=5),
    sub(90, False, p("Gabriele Calvani", "G. Calvani"), p("Romano Schmid", "R. Schmid"), added=5),
    goal(90, False, p("Ilario Monterisi", "I. Monterisi"), p("Giacomo Calò", "G. Calò"), added=3),
    sub(86, True, p("Giulio Vinciati", "G. Vinciati"), p("Nicolò Zaniolo", "N. Zaniolo")),
    sub(86, True, p("Lennon Miller", "L. Miller"), p("Sandi Lovrić", "S. Lovrić")),
    card(85, True, p("Nicolò Zaniolo", "N. Zaniolo")),
    sub(82, True, p("Juan Arizala", "J. Arizala"), p("James Abankwah", "J. Abankwah")),
    card(81, True, p("James Abankwah", "J. Abankwah")),
    goal(75, True, p("Nicolò Zaniolo", "N. Zaniolo"), p("Mërgim Vojvoda", "M. Vojvoda")),
    sub(71, False, p("Antonio Raimondo", "A. Raimondo"), p("Tomáš Bobček", "T. Bobček")),
    sub(71, False, p("Seydou Fini", "S. Fini"), p("Alessio Zerbin", "A. Zerbin")),
    card(66, False, p("Omar Fayed", "O. Fayed")),
    sub(62, True, p("Lazar Jovanović", "L. Jovanović"), p("Hassane Kamara", "H. Kamara")),
    sub(59, False, p("Omar Fayed", "O. Fayed"), p("Giorgio Cittadini", "G. Cittadini")),
    card(56, False, p("Giorgio Cittadini", "G. Cittadini")),
    card(50, False, p("Gabriele Bracaglia", "G. Bracaglia")),
    card(42, False, p("Ilario Monterisi", "I. Monterisi")),
    goal(32, True, p("James Abankwah", "J. Abankwah")),
    goal(10, False, p("Romano Schmid", "R. Schmid"), p("Farès Ghedjemis", "F. Ghedjemis")),
    goal(3, False, p("Farès Ghedjemis", "F. Ghedjemis"), p("Alessio Zerbin", "A. Zerbin")),
    # cartellino all'allenatore (time=-5: SofaScore non dà il minuto a chi è fuori dal campo)
    {"incidentType": "card", "incidentClass": "yellow", "time": -5, "isHome": True,
     "playerName": "Kosta Runjaic", "manager": p("Kosta Runjaic", "K. Runjaic"), "rescinded": False},
]

inter_torino = PERIODS + [
    goal(90, True, p("Petar Sučić", "P. Sučić"), cls="penalty", added=4),
    card(84, False, p("Pietro Comuzzo", "P. Comuzzo"), cls="yellowRed"),
    {"incidentType": "inGamePenalty", "incidentClass": "missed", "time": 78, "isHome": False,
     "player": p("Che Adams", "C. Adams"), "description": "Saved"},
    {"incidentType": "varDecision", "incidentClass": "penaltyAwarded", "time": 77, "isHome": False,
     "player": p("Che Adams", "C. Adams"), "confirmed": False},
    goal(70, False, p("Nikola Vlašić", "N. Vlašić"), p("Che Adams", "C. Adams")),
    card(66, True, p("Nicolò Barella", "N. Barella"), rescinded=True),
    card(60, False, p("Pietro Comuzzo", "P. Comuzzo")),
    sub(55, True, p("Francesco Pio Esposito", "F. P. Esposito"), p("Marcus Thuram", "M. Thuram"), cls="injury"),
    goal(41, False, p("Christian Kabasele", "C. Kabasele"), cls="ownGoal"),
    goal(30, True, p("Lautaro Martínez", "L. Martínez"), p("Nicolò Barella", "N. Barella")),
    goal(12, False, p("Duván Zapata", "D. Zapata")),
    goal(5, True, p("Marcus Thuram", "M. Thuram"), p("Federico Dimarco", "F. Dimarco")),
    {"incidentType": "card", "incidentClass": "red", "time": -5, "isHome": False,
     "playerName": "Marco Baroni", "manager": p("Marco Baroni", "M. Baroni"), "rescinded": False},
]

lazio_roma = PERIODS + [
    goal(88, True, p("Mattia Zaccagni", "M. Zaccagni"), p("Matteo Guendouzi", "M. Guendouzi")),
    card(5, False, p("Randal Kolo Muani", "R. Kolo Muani"), cls="red"),
    goal(20, False, p("Artem Dovbyk", "A. Dovbyk")),
    goal(64, True, p("Taty Castellanos", "T. Castellanos")),
]

events = [
    event(16285124, 1797018300, "finished", team("Udinese"), team("Frosinone"), 2, 3),
    event(16285125, 1797161400, "finished", team("Lazio"), team("AS Roma", "Roma"), 2, 1),
    event(16285120, 1797170400, "finished", team("Inter"), team("Torino"), 3, 3),
    event(16285122, 1797277500, "postponed", team("Juventus"), team("Monza")),
]

data = {
    "round": 15,
    "season": 95836,
    "events": events,
    "incidents": {
        "16285124": udinese_frosinone,
        "16285125": lazio_roma,
        "16285120": inter_torino,
    },
}

out = Path(__file__).parent / "data" / "round_sample.json"
out.parent.mkdir(exist_ok=True)
out.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
print(f"Scritto {out}")
