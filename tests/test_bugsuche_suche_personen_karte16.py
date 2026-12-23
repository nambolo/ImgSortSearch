"""Bugsuche 2026-12-24 (Runde 8): Suche, Personen, Kategorien, Karte."""
import gzip
import unicodedata

import pytest

from imgsortsearch import indexer, orte, personen
from test_bugsuche_suche_personen_karte9 import bild, client, gesicht, ids  # noqa: F401
from test_bugsuche_suche_personen_karte14 import _regel, _warten


# ------------------------------------------------------------------ Orte

@pytest.fixture(scope="module")
def liste():
    return orte.Ortsliste()


@pytest.mark.parametrize("lat, lon, stadt", [
    (40.7831, -73.9712, "New York"),    # Manhattan
    (40.6782, -73.9442, "New York"),    # Brooklyn
    (40.6413, -73.7781, "New York"),    # Flughafen JFK
    (36.1147, -115.1728, "Las Vegas"),  # Strip, in der Liste "Paradise"
    (52.4200, 13.1700, "Berlin"),       # Wannsee, näher an Potsdam
    (52.4042, 13.0385, "Potsdam"),
    (1.3400, 103.7100, "Singapur"),     # Jurong
    (22.3193, 114.1694, "Hongkong"),    # Mong Kok
    (31.7767, 35.2345, "Jerusalem"),    # Klagemauer, stand unter "Battir"
    (43.7398, 7.4273, "Monaco")])
def test_stadtteile_zaehlen_zu_ihrer_stadt(liste, lat, lon, stadt):
    assert liste.ort(lat, lon)["stadt"] == stadt


@pytest.mark.parametrize("lat, lon, text", [
    (43.9360, 12.4470, "San Marino"),   # vorher "San Marino, Borgo Maggiore": die Karte liest das Land hinter dem Komma
    (49.6100, 6.1300, "Luxemburg"),
    (22.2783, 114.1747, "Hongkong"),
    (43.7398, 7.4273, "Monte-Carlo, Monaco")])
def test_ort_mit_dem_namen_seines_landes(liste, lat, lon, text):
    assert liste.ort(lat, lon)["text"] == text


@pytest.mark.parametrize("lat, lon, region", [
    (51.1079, 17.0385, "Niederschlesien"), (45.0809, 13.6387, "Istrien"), (66.5039, 25.7294, "Lappland"),
    (27.9158, 34.3300, "Südsinai"), (50.0865, 14.4114, "Prag")])
def test_regionen_auf_deutsch(liste, lat, lon, region):
    assert liste.ort(lat, lon)["region"] == region


def test_zugeordnete_stadtteile_stehen_in_der_liste(liste):
    """Ein Tippfehler im Schlüssel bliebe sonst still ohne Wirkung."""
    with gzip.open(orte.ORTE_ORDNER / "orte.tsv.gz", "rt", encoding="utf-8") as f:
        bekannt = {tuple(z.split("\t")[2:5]) for z in f}
    assert not set(orte.TEIL_VON) - bekannt
    assert set(orte.STADT_REGION.values()) <= {liste.namen[i] for i in liste.gehoert_zu.values()}
    # Regionen ohne Eintrag in regionen.json sind erlaubt, das Land muss es geben
    assert {k.split(".")[0] for k in orte.REGION_NAMEN} <= set(liste.cc)


# ------------------------------------------------------------------ Suche nach Namen

@pytest.fixture
def abgekuerzt(zustand):
    for i, name in enumerate(("Thomas M.", "Thomas K.", "Anna K"), 1):
        bild(zustand.db, i, pfad=f"/m/{i}.jpg")  # "m" und "k" stehen auch in Pfad und Kamera
        gesicht(zustand.db, i, name)


@pytest.mark.parametrize("frage, erwartet", [
    ("Thomas M", {1}), ("Thomas M.", {1}), ("Thomas K", {2}), ("Thomas", {1, 2}), ("Anna K.", {3}), ("Anna.", {3}),
    ("Anna…", {3})])
def test_abgekuerzter_nachname(client, abgekuerzt, frage, erwartet):  # noqa: F811
    assert ids(client, q=frage) == erwartet


@pytest.mark.parametrize("frage, da", [
    ("Urlaub am Strand.", True), ("strand…", True), ("„Strand.“", True), ("St. Gallen", True), ("strand.jpg", True),
    ("St. Moritz", False), ("strand.png", False)])
def test_punkt_am_satzende(client, zustand, frage, da):  # noqa: F811
    bild(zustand.db, 1, pfad="/Urlaub am See/St. Gallen/strand.jpg")
    assert ids(client, q=frage, art="text") == ({1} if da else set())


def test_name_mit_zerlegtem_umlaut_ist_dieselbe_person(zustand):
    """Aus einem Dateinamen vom Mac kopiert: sieht gleich aus, wurde aber eine zweite Person."""
    for i in (1, 2):
        bild(zustand.db, i)
    a, b = gesicht(zustand.db, 1, "Jürgen"), gesicht(zustand.db, 2, "Ben")
    personen.zuweisen(zustand.db, [b], name=unicodedata.normalize("NFD", "Jürgen"))
    p = {r["person_id"] for r in zustand.db.abfrage("SELECT person_id FROM gesichter WHERE id IN (?,?)", (a, b))}
    assert len(p) == 1


# ------------------------------------------------------------------ Regeln

def _kat(z):
    return z.db.eins("SELECT kategorie_auto FROM bilder WHERE id=1")[0]


def test_name_waehrend_des_indexlaufs_zaehlt_fuer_regeln(client, zustand):  # noqa: F811
    """Benannt, während der Lauf nach dem Einordnen noch Gesichter gruppiert: die Regel griff erst beim nächsten Lauf."""
    bild(zustand.db, 1)
    gesicht(zustand.db, 1, "Ben")
    _regel(zustand)
    zustand.neu_einordnen()
    personen.neu_gruppieren(zustand.db, zustand.e.werte)
    pid = zustand.db.eins("SELECT id FROM personen")[0]
    zustand.indexer.status["laeuft"] = True
    try:
        client.post(f"/api/personen/{pid}/name", json={"name": "Anna"})
        assert _kat(zustand) == "Unklar"
        zustand._personen_zuordnen()
    finally:
        zustand.indexer.status["laeuft"] = False
    assert _kat(zustand) == "Privat"


def test_regel_auf_zusatzkategorie(client, zustand):  # noqa: F811
    """Zusatzkategorien stehen im Suchtext: von Hand gesetzt oder gelöscht, muss die Regel sie gleich berücksichtigen."""
    bild(zustand.db, 1)
    _regel(zustand)
    kats = zustand.e["kategorien"]
    zustand.e.aktualisieren({"kategorien": [*kats, {"name": "Anna", "zusatz": True}]})
    client.post("/api/bilder/zusatz", json={"ids": [1], "kategorie": "Anna", "an": True})
    _warten(lambda: _kat(zustand) == "Privat")
    zustand.e.aktualisieren({"kategorien": kats})
    indexer.alle_neu_einordnen(zustand.db, zustand.e, zustand.m)  # ein Durchgang muss reichen
    assert _kat(zustand) == "Unklar"
