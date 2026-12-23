"""Bugsuche 2026-12-23 (Runde 6): Suche, Personen, Kategorien, Karte."""
import threading
import time

import pytest

from imgsortsearch import orte
from test_bugsuche_suche_personen_karte9 import bild, client, gesicht, ids  # noqa: F401


@pytest.fixture(scope="module")
def liste():
    return orte.Ortsliste()


def _warten(bedingung):
    ende = time.time() + 10
    while not bedingung():
        assert time.time() < ende, "zu lange gewartet"
        time.sleep(0.02)


@pytest.mark.parametrize("lat, lon, stadt, nicht", [
    (48.573, 7.815, "Offenburg", "Straßburg"),  # Kehl
    (46.505, 13.578, "Tarvisio", "Villach"),
    (43.7384, 7.4246, "Monte-Carlo", "Nizza")])
def test_stadt_nicht_aus_dem_nachbarland(liste, lat, lon, stadt, nicht):
    """Fotos aus Kehl standen im Ortsfilter unter "Straßburg", die aus Monaco unter "Nizza"."""
    o = liste.ort(lat, lon)
    assert o["stadt"] == stadt and nicht not in o["text"]
    assert nicht in o["such"]  # über die Suche weiter zu finden


@pytest.mark.parametrize("lat, lon, land, frage", [
    (37.5665, 126.978, "Südkorea", "Südkorea"), (55.7558, 37.6173, "Russland", "Russland"),
    (40.758, -73.9855, "USA", "Vereinigte Staaten"), (25.033, 121.565, "Taiwan", "Taiwan"),
    (51.5007, -0.1246, "Vereinigtes Königreich", "Großbritannien"), (41.9022, 12.4539, "Vatikanstadt", "Rom"),
    (35.34, 25.13, "Griechenland", "Kreta"), (34.05, -118.24, "USA", "California")])
def test_laender_und_regionen_unter_gebraeuchlichem_namen(liste, lat, lon, land, frage):
    """Amtliche Namen wie "Russische Föderation" fand niemand, und bei "Korea, Republik" zeigte die Karte "Republik"."""
    o = liste.ort(lat, lon)
    assert o["land"] == land and frage in o["such"]
    assert o["text"].split(", ")[-1] == land  # so liest die Karte das Land
    assert len(set(o["text"].split(", "))) == len(o["text"].split(", "))


def test_kein_land_mit_komma(liste):
    for cc, amtlich in liste.laender.items():
        assert ", " not in orte.LAND_NAMEN.get(cc, amtlich) or cc not in liste.cc, cc
    assert set(orte.REGION_NAMEN) <= set(liste.regionen)


def test_frankreich_hat_die_heutigen_regionen(liste):
    assert liste.ort(48.58, 7.75)["text"] == "Straßburg, Grand Est, Frankreich"


def test_suche_nach_land_im_index(client, zustand):
    bild(zustand.db, 1)
    bild(zustand.db, 2)
    with zustand.db.verbindung() as v:
        v.execute("UPDATE bilder SET gps_lat=55.7558, gps_lon=37.6173 WHERE id=1")
    orte.orte_zuordnen(zustand.db)
    assert ids(client, q="Russland", art="text") == {1}
    assert ids(client, ort="land:Russland") == {1}


def _regel(zustand):
    zustand.e.aktualisieren({"regeln": [{"name": "Anna", "beschreibung_enthaelt": ["Anna"], "kategorie": "Privat",
                                         "gewicht": 5}], "arbeitszeit": {"aktiv": False}, "themen": []})


def test_regel_mit_personennamen_greift_gleich(client, zustand):
    """Die Regel sah einen neuen Namen erst beim nächsten Einordnen."""
    db = zustand.db
    bild(db, 1)
    gesicht(db, 1, "Ben")
    _regel(zustand)
    kat = lambda: db.eins("SELECT kategorie_auto FROM bilder WHERE id=1")[0]  # noqa: E731
    pid = db.eins("SELECT id FROM personen")[0]
    kopf = {"x-imgsortsearch": "1"}
    assert client.post(f"/api/personen/{pid}/name", json={"name": "Anna"}, headers=kopf).status_code == 200
    _warten(lambda: kat() == "Privat")
    assert client.post(f"/api/personen/{pid}/name", json={"name": "Ben"}, headers=kopf).status_code == 200
    _warten(lambda: kat() == "Unklar")


def test_viele_korrekturen_ordnen_nicht_jedes_mal_alles_neu_ein(client, zustand, monkeypatch):
    db = zustand.db
    bild(db, 1)
    gesicht(db, 1, "Ben")
    _regel(zustand)
    laeufe, frei = [], threading.Event()

    def einordnen():
        laeufe.append(1)
        frei.wait(10)
    monkeypatch.setattr(zustand, "neu_einordnen", einordnen)
    pid = db.eins("SELECT id FROM personen")[0]
    try:
        for i in range(8):
            client.post(f"/api/personen/{pid}/name", json={"name": f"N{i}"}, headers={"x-imgsortsearch": "1"})
            if i == 0:
                _warten(lambda: laeufe)
    finally:
        frei.set()
    _warten(lambda: len(laeufe) == 2)
    time.sleep(0.1)
    assert len(laeufe) == 2


def test_regel_mit_personennamen_nach_dem_indexlauf(zustand):
    """Eingeordnet wird vor dem Gruppieren: neu erkannte Bilder von Anna trafen die Regel erst beim nächsten Lauf."""
    db = zustand.db
    for i in (1, 2, 3):
        bild(db, i)
        gesicht(db, i, "Anna")
    with db.verbindung() as v:  # Bild 3: gerade erkannt, noch niemandem zugeordnet
        v.execute("UPDATE gesichter SET vektor=(SELECT vektor FROM gesichter WHERE bild_id=1)")
        v.execute("UPDATE gesichter SET person_id=NULL, person_fest=0 WHERE bild_id=3")
    db.suchtext_aktualisieren_viele([1, 2, 3])
    _regel(zustand)
    zustand.neu_einordnen()
    kat = lambda: db.eins("SELECT kategorie_auto FROM bilder WHERE id=3")[0]  # noqa: E731
    assert kat() == "Unklar"
    zustand._personen_zuordnen()
    assert kat() == "Privat"


def test_ortsfilter_zeigt_so_viele_bilder_wie_angegeben(client, zustand):
    """"Neustadt (1)" zeigte auch Bilder aus Stadtteilen anderer Städte, die ebenfalls Neustadt heißen."""
    for i, (name, stadt) in enumerate([("Neustadt", "Neustadt"), ("Neustadt", "Dresden"), ("Dresden", "Dresden")], 1):
        bild(zustand.db, i)
        with zustand.db.verbindung() as v:
            v.execute("UPDATE bilder SET ort_name=?, ort_stadt=?, ort_land='Deutschland' WHERE id=?", (name, stadt, i))
    for o in client.get("/api/filter").json()["orte"]:
        assert len(ids(client, ort=f"ort:{o['name']}")) == o["anzahl"], o
