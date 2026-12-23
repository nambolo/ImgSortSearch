"""Bugsuche 2026-12-23 (Runde 5): Suche, Personen, Kategorien, Karte."""
import threading

import pytest

from imgsortsearch import orte, personen
from imgsortsearch.datenbank import normalisiere
from test_bugsuche_suche_personen_karte9 import bild, client, gesicht, ids  # noqa: F401


@pytest.fixture(scope="module")
def liste():
    return orte.Ortsliste()


@pytest.mark.parametrize("lat, lon, stadt", [
    (45.757, 4.852, "Lyon"), (45.772, 4.853, "Lyon"),  # vorher "Lyon 03", "Lyon 06"
    (43.78, 11.28, "Florenz"),                         # vorher "Campo di Marte"
    # eigene Städte neben einer größeren bleiben, was sie sind
    (50.1, 8.77, "Offenbach"), (49.477, 10.99, "Fürth"), (49.48, 8.44, "Ludwigshafen am Rhein"), (52.4, 13.06, "Potsdam")])
def test_bezirke_zaehlen_zu_ihrer_stadt(liste, lat, lon, stadt):
    assert liste.ort(lat, lon)["stadt"] == stadt


def test_grossstadt_knapp_ausserhalb_verdraengt_die_nahe_stadt_nicht(liste):
    """Cicciano: Neapel liegt etwas weiter als 25 km weg und gewann trotzdem, dann blieb gar keine Stadt übrig."""
    assert liste.ort(40.96, 14.54)["stadt"] == "Caserta"


def test_orte_nach_geaenderter_ortssuche_einmal_neu(zustand):
    db = zustand.db
    bild(db, 1)
    with db.verbindung() as v:
        v.execute("UPDATE bilder SET gps_lat=45.757, gps_lon=4.852 WHERE id=1")
    orte.orte_zuordnen(db)
    with db.verbindung() as v:  # Stand einer älteren Version
        v.execute("UPDATE bilder SET ort_stadt='Lyon 03' WHERE id=1")
        v.execute("DELETE FROM meta WHERE schluessel='orte_stand'")
    assert orte.orte_zuordnen(db) == 1
    assert db.eins("SELECT ort_stadt FROM bilder WHERE id=1")[0] == "Lyon"
    assert orte.orte_zuordnen(db) == 0


def test_doppelname_mit_leerzeichen_neben_gleichem_vornamen(client, zustand):
    """Gab es außer Anna-Lena noch eine Anna, fand "Anna Lena" gar nichts."""
    for i, name in enumerate(["Anna-Lena Groß", "Anna", "Ben"], 1):
        bild(zustand.db, i)
        gesicht(zustand.db, i, name)
    assert ids(client, q="Anna Lena") == {1}
    assert ids(client, q="anna lena gross") == {1}
    assert ids(client, q="Anna-Lena") == {1}
    assert ids(client, q="Anna") == {2}


def test_doppelname_oder_zwei_personen(client, zustand):
    """Heißen auch zwei Personen Anna und Lena, sind beide Lesarten gemeint."""
    for i in (1, 2, 3, 4):
        bild(zustand.db, i)
    gesicht(zustand.db, 1, "Anna-Lena")
    gesicht(zustand.db, 2, "Anna")
    gesicht(zustand.db, 3, "Lena")
    gesicht(zustand.db, 4, "Anna")
    gesicht(zustand.db, 4, "Lena")
    assert ids(client, q="Anna Lena") == {1, 4}


@pytest.mark.parametrize("name, frage", [("O’Brien", "O'Brien"), ("O'Brien", "O’Brien"), ("Anna-Lena", "Anna\u2011Lena")])
def test_typografische_zeichen(client, zustand, name, frage):
    bild(zustand.db, 1)
    bild(zustand.db, 2)
    gesicht(zustand.db, 1, name)
    gesicht(zustand.db, 2, "Anna")
    assert ids(client, q=frage) == {1}
    assert normalisiere(name) == normalisiere(frage)


@pytest.mark.parametrize("funktion, pfad, daten", [
    ("umbenennen", "/api/personen/{a}/name", lambda a, b, g: {"name": "Cleo"}),
    ("zusammenfuehren", "/api/personen/zusammenfuehren", lambda a, b, g: {"ziel": a, "quellen": [b]}),
    ("vorschlag_anwenden", "/api/personen/vorschlag", lambda a, b, g: {"ziel": a, "ja": [b], "nein": []}),
    ("verschieden_merken", "/api/personen/verschieden", lambda a, b, g: {"a": a, "b": b}),
    ("zuweisen", "/api/gesichter/zuweisen", lambda a, b, g: {"gesichter": [g], "person": b}),
    ("nicht_diese_person", "/api/gesichter/nicht-diese-person", lambda a, b, g: {"gesichter": [g], "person": a}),
    ("kein_gesicht", "/api/gesichter/kein-gesicht", lambda a, b, g: {"gesichter": [g]})])
def test_zwischen_pruefen_und_aendern_kommt_nichts_dazwischen(client, zustand, monkeypatch, funktion, pfad, daten):
    """Löste ein Neugruppieren die Person genau dazwischen auf, gab es einen Serverfehler (FOREIGN KEY)."""
    db = zustand.db
    for i, name in enumerate(["Anna", "Ben"], 1):
        bild(db, i)
        gesicht(db, i, name)
    a, b = (db.eins("SELECT id FROM personen WHERE name=?", (n,))[0] for n in ("Anna", "Ben"))
    g = db.eins("SELECT id FROM gesichter WHERE person_id=?", (a,))[0]
    echt, frei = getattr(personen, funktion), []

    def beobachtet(*args, **kw):
        def versuch():
            frei.append(db.schreib_lock.acquire(blocking=False))
            if frei[-1]:
                db.schreib_lock.release()
        f = threading.Thread(target=versuch)
        f.start()
        f.join()
        return echt(*args, **kw)
    monkeypatch.setattr(personen, funktion, beobachtet)
    assert client.post(pfad.format(a=a), json=daten(a, b, g)).status_code == 200
    assert frei == [False]
