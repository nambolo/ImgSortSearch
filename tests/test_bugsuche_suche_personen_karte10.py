"""Bugsuche 2026-12-23 (Runde 2 von 3): Suche, Personen, Kategorien, Karte."""
import io
import threading
import time

import numpy as np
import pytest
from PIL import Image

from conftest import _einheit
from imgsortsearch import klassifizierung, orte, personen
from imgsortsearch.datenbank import vektor_zu_blob
from imgsortsearch.indexer import bilder_entfernen
from imgsortsearch.modelle import GESICHT_KENNUNG
from test_bugsuche_suche_personen_karte9 import bild, client, gesicht, ids  # noqa: F401


def nahe(v, s, seed):
    """Einheitsvektor (512 Werte) mit Ähnlichkeit s zu v."""
    r = np.random.default_rng(seed).normal(size=len(v))
    r -= (r @ v) * v
    return s * v + np.sqrt(1 - s * s) * r / np.linalg.norm(r)


def richtung(seed):
    v = np.random.default_rng(seed).normal(size=512)
    return v / np.linalg.norm(v)


def gesichter(db, vektoren, person=None, fest=0):
    """Je Vektor ein eigenes Bild mit einem Gesicht."""
    gids = []
    for v in vektoren:
        with db.verbindung() as con:
            b = con.execute("INSERT INTO bilder (pfad) VALUES (?)", (f"/g/{time.monotonic_ns()}.jpg",)).lastrowid
            gids.append(con.execute(
                "INSERT INTO gesichter (bild_id, x, y, w, h, score, qualitaet, modell, vektor, person_id, person_fest) "
                "VALUES (?,.1,.1,.2,.2,.9,.9,?,?,?,?)", (b, GESICHT_KENNUNG, vektor_zu_blob(v), person, fest)).lastrowid)
    return gids


def person_von(db, gids):
    return {db.eins("SELECT person_id FROM gesichter WHERE id=?", (g,))[0] for g in gids}


@pytest.fixture
def geschwister(zustand):
    """Anna und ihr Bruder sehen sich ähnlich (Zentren 0,6). Vier Bruder-Gesichter wurden bei Anna abgelehnt."""
    anna = richtung(1)
    bruder = nahe(anna, 0.6, 2)
    with zustand.db.verbindung() as v:
        pid = v.execute("INSERT INTO personen (name, fest) VALUES ('Anna', 1)").lastrowid
    gesichter(zustand.db, [nahe(anna, 0.9, i) for i in range(10, 16)], pid, 1)
    weg = gesichter(zustand.db, [nahe(bruder, 0.9, i) for i in range(20, 24)], pid)
    personen.nicht_diese_person(zustand.db, weg)
    return pid, bruder, weg


def test_abgelehnte_gesichter_bilden_eigene_person(zustand, geschwister):
    """Die abgelehnten Gesichter gehörten nach dem Gruppieren zu niemandem und fehlten in der Übersicht."""
    pid, _, weg = geschwister
    personen.neu_gruppieren(zustand.db)
    neu = person_von(zustand.db, weg)
    assert len(neu) == 1 and neu.isdisjoint({None, pid})


def test_neue_fotos_des_abgelehnten_kommen_nicht_zurueck(zustand, geschwister):
    pid, bruder, weg = geschwister
    neue = gesichter(zustand.db, [nahe(bruder, 0.9, i) for i in range(30, 40)])
    personen.neu_gruppieren(zustand.db)
    neu = person_von(zustand.db, weg + neue)
    assert len(neu) == 1 and neu.isdisjoint({None, pid})


def test_abgelehnte_gruppe_wird_nicht_vorgeschlagen(zustand, geschwister):
    personen.neu_gruppieren(zustand.db)
    assert personen.vorschlaege(zustand.db)["gruppen"] == []


def test_nummern_werden_nicht_neu_vergeben(client, zustand):
    """Eine veraltete Ansicht benannte sonst eine fremde Person oder korrigierte ein fremdes Gesicht."""
    db = zustand.db
    a, b = gesichter(db, [richtung(1), richtung(2)])
    p1 = personen.zuweisen(db, [a], name="Anna")
    p2 = personen.zuweisen(db, [b], name="Ben")
    personen.zusammenfuehren(db, p1, [p2])
    assert personen.zuweisen(db, [b], name="Carl") not in (p1, p2)
    assert client.post(f"/api/personen/{p2}/name", json={"name": "X"}).status_code == 409

    bid = db.eins("SELECT bild_id FROM gesichter WHERE id=?", (b,))[0]
    fund = {"x": 1, "y": 1, "w": 2, "h": 2, "score": .9, "vektor": richtung(3)}
    for _ in range(2):
        vorher = db.eins("SELECT MAX(id) FROM gesichter")[0]
        zustand.indexer._gesichter_speichern(bid, [fund], 10, 10, GESICHT_KENNUNG)
        assert [r[0] for r in db.abfrage("SELECT id FROM gesichter WHERE bild_id=?", (bid,))] == [vorher + 1]
    bilder_entfernen(db, [bid])
    c = db.eins("SELECT bild_id FROM gesichter")[0]
    zustand.indexer._gesichter_speichern(c, [fund], 10, 10, GESICHT_KENNUNG)
    assert db.eins("SELECT MAX(id) FROM gesichter")[0] == vorher + 2


def test_neu_erkanntes_letztes_gesicht_wird_gruppiert(zustand):
    """Gleiche Nummer, gleiche Anzahl: das Gruppieren nach dem Lauf hielt den Index für unverändert."""
    db = zustand.db
    anna = richtung(1)
    with db.verbindung() as v:
        pid = v.execute("INSERT INTO personen (name, fest) VALUES ('Anna', 1)").lastrowid
    gesichter(db, [nahe(anna, .9, i) for i in range(5)], pid, 1)
    letztes, = gesichter(db, [richtung(9)])
    personen.neu_gruppieren(db)
    bid = db.eins("SELECT bild_id FROM gesichter WHERE id=?", (letztes,))[0]
    zustand.indexer._gesichter_speichern(bid, [{"x": 1, "y": 1, "w": 2, "h": 2, "score": .9,
                                                "vektor": nahe(anna, .9, 77)}], 10, 10, GESICHT_KENNUNG)
    personen.neu_gruppieren(db, nur_wenn_geaendert=True)
    assert db.eins("SELECT person_id FROM gesichter WHERE bild_id=?", (bid,))[0] == pid


@pytest.mark.parametrize("name, frage", [("Hans Peter", "Hans-Peter"), ("Anna-Lena", "Lena"), ("Anna-Lena", "Anna Lena"),
                                         ("Anna-Lena", "Anna-Lena")])
def test_namen_mit_bindestrich(client, zustand, name, frage):
    for i in (1, 2):
        bild(zustand.db, i)
    gesicht(zustand.db, 1, name)
    gesicht(zustand.db, 2, "Otto")
    assert ids(client, q=frage) == {1}


def test_kurzer_name_zeigt_nicht_den_doppelnamen(client, zustand):
    for i, n in ((1, "Jan"), (2, "Jan-Peter")):
        bild(zustand.db, i)
        gesicht(zustand.db, i, n)
    assert ids(client, q="Jan") == {1}
    assert ids(client, q="Jan-Peter") == {2}


def test_suche_mit_sehr_langem_text(client, zustand):
    bild(zustand.db, 1)
    r = client.get("/api/bilder", params={"q": " ".join(f"w{i}" for i in range(3000)), "art": "text"})
    assert r.status_code == 200 and r.json()["gesamt"] == 0


def test_nullzeichen_in_metadaten_verdeckt_nicht_den_rest(client, zustand):
    """SQLite vergleicht nur bis zum Nullzeichen: Themen, Namen und Text dahinter waren nicht zu finden."""
    bild(zustand.db, 1)
    with zustand.db.verbindung() as v:
        v.execute("UPDATE bilder SET modell='SM' || char(0) || 'x', ocr_text='Rechnung' WHERE id=1")
    zustand.db.suchtext_aktualisieren(1)
    assert ids(client, q="Rechnung", art="text") == {1}


def test_suche_mit_transparentem_foto(client, zustand, monkeypatch):
    """Durchsichtige Flächen wie beim Einlesen behandeln, sonst findet ein Bild sich selbst nicht."""
    gesehen = []
    echt = zustand.m._clip.bilder
    monkeypatch.setattr(zustand.m._clip, "bilder", lambda b: gesehen.append(b[0].getpixel((5, 5))) or echt(b))
    puffer = io.BytesIO()
    Image.new("RGBA", (40, 40), (0, 0, 0, 0)).save(puffer, "PNG")
    r = client.post("/api/suche-mit-bild", files={"datei": ("logo.png", puffer.getvalue())})
    pfad = zustand.db.datei.parent / "logo.png"
    pfad.write_bytes(puffer.getvalue())
    from imgsortsearch.modelle import bild_laden
    assert r.status_code == 200 and gesehen == [bild_laden(pfad).getpixel((5, 5))]
    assert client.post("/api/suche-mit-bild", files={"datei": ("x.jpg", b"kein Bild")}).status_code == 400


def test_regel_mit_unbrauchbarem_gewicht():
    e = {"kategorien": [{"name": "Arbeit"}, {"name": "Privat"}], "inhalt": {"aktiv": False}, "arbeitszeit": {"aktiv": False},
         "regeln": [{"pfad_enthaelt": ["firma"], "kategorie": "Arbeit", "gewicht": g} for g in (None, "viel", [1])]
         + [{"pfad_enthaelt": ["firma"], "kategorie": ["Arbeit"]},
            {"pfad_enthaelt": ["firma"], "kategorie": "Privat", "gewicht": "2"}]}
    assert klassifizierung.einordnen({"pfad": "/firma/a.jpg"}, None, e)["kategorie"] == "Privat"


def test_ohne_netz_warten_kacheln_nicht_nacheinander(tmp_path):
    """Jede wartende Kachel lief selbst in die Zeitüberschreitung, die Oberfläche stand so lange."""
    versuche = []

    def holen(url):
        versuche.append(url)
        time.sleep(0.1)
        raise TimeoutError("timed out")
    k = orte.Kacheln(tmp_path, holen)
    faeden = [threading.Thread(target=k.kachel, args=(5, x, 1, True)) for x in range(8)]
    [f.start() for f in faeden]
    [f.join() for f in faeden]
    assert len(versuche) <= 2


def test_ortsname_nicht_aus_altem_standort(zustand, monkeypatch):
    """Standort im Metadaten-Editor geändert, während im Hintergrund die Ortsnamen eingetragen werden."""
    db = zustand.db
    for t in threading.enumerate():  # das Nachtragen beim Start käme sonst manchmal zuvor
        if "_nachtragen" in t.name:
            t.join(30)
    bild(db, 1)
    with db.verbindung() as v:
        v.execute("UPDATE bilder SET gps_lat=48.137, gps_lon=11.575 WHERE id=1")
    liste = orte.ortsliste()

    class Dazwischen:
        def ort(self, lat, lon):
            if lat < 50:
                with db.verbindung() as v:
                    v.execute("UPDATE bilder SET gps_lat=53.55, gps_lon=9.99 WHERE id=1")
                monkeypatch.setattr(orte, "ortsliste", lambda: liste)
                orte.orte_zuordnen(db, nur=[1])
            return liste.ort(lat, lon)
    monkeypatch.setattr(orte, "ortsliste", Dazwischen)
    orte.orte_zuordnen(db)
    assert db.eins("SELECT ort_stadt FROM bilder WHERE id=1")[0] == "Hamburg"
