"""Bugsuche 2026-12-23 (Runde 3 von 3): Suche, Personen, Kategorien, Karte."""
import numpy as np
import pytest

from conftest import FakeClip, _einheit, mache_bild
from imgsortsearch import klassifizierung, personen
from imgsortsearch.datenbank import normalisiere, vektor_zu_blob
from imgsortsearch.indexer import bilder_entfernen
from test_bugsuche_suche_personen_karte9 import bild, client, gesicht, ids  # noqa: F401
from test_bugsuche_suche_personen_karte10 import gesichter, nahe, person_von, richtung


@pytest.fixture
def familie(zustand):
    """Bild 1: Anna Müller. Bild 2: Anna Schmidt und Ben Müller. Bild 3: Anna Müller und Ben Müller."""
    for i, namen in {1: ["Anna Müller"], 2: ["Anna Schmidt", "Ben Müller"], 3: ["Anna Müller", "Ben Müller"]}.items():
        bild(zustand.db, i)
        for n in namen:
            gesicht(zustand.db, i, n)


@pytest.mark.parametrize("frage, erwartet", [
    ("Anna Müller", {1, 3}), ("Müller Anna", {1, 3}), ("Anna Schmidt", {2}), ("Anna", {1, 2, 3}),
    ("Anna Müller Ben", {3}), ("Anna Ben Müller", {2, 3}), ("Anna Schmidt und Ben Müller", {2}), ("Anna Ben", {2, 3})])
def test_vorname_und_nachname_meinen_eine_person(client, familie, frage, erwartet):
    assert ids(client, q=frage) == erwartet


def test_doppelname_oder_zwei_personen(client, zustand):
    for i, namen in {1: ["Hans Peter"], 2: ["Hans", "Peter"], 3: ["Hans"], 4: ["Hans", "Peter Lang"]}.items():
        bild(zustand.db, i)
        for n in namen:
            gesicht(zustand.db, i, n)
    assert ids(client, q="Hans Peter") == {1, 2}


def test_begriff_neben_namen_geht_unveraendert_ans_bildmodell(client, zustand, monkeypatch):
    bild(zustand.db, 1, clip=_einheit("strand"))
    gesicht(zustand.db, 1, "Anna")
    gefragt = []
    monkeypatch.setattr(FakeClip, "texte", lambda self, t: gefragt.extend(t) or np.stack([_einheit("strand")] * len(t)))
    assert ids(client, q="Anna beim „Frühstück“ draußen") == {1}
    assert gefragt == ["„Frühstück“ draußen"]


@pytest.mark.parametrize("ort, frage", [("Łódź", "Lodz"), ("Tromsø", "tromso"), ("Alaçatı", "Alacati"),
                                        ("Straße", "strasse"), ("Tromsø", "Tromsø")])
def test_sonderbuchstaben_ohne_akzent(client, zustand, ort, frage):
    bild(zustand.db, 1, pfad=f"/bilder/{ort}/1.jpg")
    assert ids(client, q=frage, art="text") == {1}
    assert normalisiere("ẞ") == "ss"


def test_falsch_gerechneter_bildvektor_stoert_die_suche_nicht(client, zustand):
    strand = _einheit("strand")
    bild(zustand.db, 1, clip=strand)
    bild(zustand.db, 2, clip=nahe(strand, 0.5, 1))  # weit hinter dem besten: gehört nicht zu den Treffern
    bild(zustand.db, 3, clip=np.full(len(strand), np.nan))
    assert ids(client, q="strand", art="bedeutung") == {1}


def test_falsch_gerechnetes_gesicht_kommt_zu_niemandem(zustand):
    anna = richtung(1)
    with zustand.db.verbindung() as v:
        pid = v.execute("INSERT INTO personen (name, fest) VALUES ('Anna', 1)").lastrowid
    gut = gesichter(zustand.db, [nahe(anna, 0.9, i) for i in range(10, 14)], pid, 1)
    frei = gesichter(zustand.db, [nahe(anna, 0.9, 20)])
    kaputt = gesichter(zustand.db, [np.full(512, np.nan)])
    personen.neu_gruppieren(zustand.db)
    assert person_von(zustand.db, gut + frei) == {pid}
    assert person_von(zustand.db, kaputt) == {None}


def test_ablehnen_in_veralteter_ansicht(client, zustand):
    bild(zustand.db, 1)
    bild(zustand.db, 2)
    g = gesicht(zustand.db, 1, "Anna")
    ben = zustand.db.eins("SELECT person_id FROM gesichter WHERE id=?", (gesicht(zustand.db, 2, "Ben"),))[0]
    anna = zustand.db.eins("SELECT person_id FROM gesichter WHERE id=?", (g,))[0]
    r = client.post("/api/gesichter/nicht-diese-person", json={"gesichter": [g], "person": ben})
    assert r.status_code == 409
    assert person_von(zustand.db, [g]) == {anna}
    assert client.post("/api/gesichter/nicht-diese-person", json={"gesichter": [g], "person": anna}).status_code == 200
    assert person_von(zustand.db, [g]) == {None}


def test_bildnummern_werden_nicht_neu_vergeben(zustand, heim):
    db, ordner = zustand.db, heim / "backup"
    zustand.indexer.dateien_einlesen()
    alte = {r["pfad"]: r["id"] for r in db.abfrage("SELECT id, pfad FROM bilder")}
    weg = max(alte, key=alte.get)
    bilder_entfernen(db, [alte[weg]])
    mache_bild(ordner / "neu.jpg", farbe=(1, 2, 3))
    zustand.indexer.dateien_einlesen()
    jetzt = {r["pfad"]: r["id"] for r in db.abfrage("SELECT id, pfad FROM bilder")}
    assert alte[weg] not in jetzt.values()
    assert {p: i for p, i in jetzt.items() if p in alte and p != weg} == {p: i for p, i in alte.items() if p != weg}
    # geänderte Datei behält ihre Nummer
    mache_bild(ordner / "a.jpg", farbe=(9, 9, 9), groesse=(200, 100))
    zustand.indexer.dateien_einlesen()
    assert db.eins("SELECT id FROM bilder WHERE pfad=?", (str(ordner / "a.jpg"),))[0] == jetzt[str(ordner / "a.jpg")]


@pytest.mark.parametrize("uhrzeit", ["18:00-24:00", "18–24"])
def test_regel_bis_mitternacht(uhrzeit):
    regel = {"uhrzeit": uhrzeit}
    assert klassifizierung.regel_trifft(regel, {"datum": "2024-03-12 23:59:30"})
    assert not klassifizierung.regel_trifft(regel, {"datum": "2024-03-12 17:59:00"})
    az = {"von": "18:00", "bis": "24:00", "wochentage": [2]}
    assert klassifizierung.in_arbeitszeit(klassifizierung.datetime(2024, 3, 12, 23, 0), az)
