"""Bugsuche 2026-12-22 (Runde 1 von 3): Suche mit Filtern, Namen, Personen, Karte."""
import threading
import time

import numpy as np
import pytest
from fastapi.testclient import TestClient

from conftest import _einheit
from imgsortsearch import klassifizierung, orte, personen
from imgsortsearch.datenbank import vektor_zu_blob
from imgsortsearch.modelle import GESICHT_KENNUNG
from imgsortsearch.server import erstelle_app


@pytest.fixture
def client(zustand):
    return TestClient(erstelle_app(zustand), headers={"X-ImgSortSearch": "1"}, raise_server_exceptions=False)


def bild(db, i, datum="2020-01-01 10:00:00", clip=None, pfad=None):
    with db.verbindung() as v:
        v.execute("INSERT INTO bilder (id, pfad, datum, clip, schritt_clip) VALUES (?,?,?,?,1)",
                  (i, pfad or f"/bilder/{i}.jpg", datum, None if clip is None else vektor_zu_blob(clip)))
    db.clip_vergessen()
    db.suchtext_aktualisieren(i)


def gesicht(db, bild_id, name):
    pid = personen._person_mit_namen(db, name)
    with db.verbindung() as v:
        pid = pid[0] if pid else v.execute("INSERT INTO personen (name, fest) VALUES (?, 1)", (name,)).lastrowid
        gid = v.execute("INSERT INTO gesichter (bild_id, x, y, w, h, score, qualitaet, modell, vektor, person_id, "
                        "person_fest) VALUES (?,.1,.1,.2,.2,.9,.9,?,?,?,1)",
                        (bild_id, GESICHT_KENNUNG, vektor_zu_blob(_einheit(name)), pid)).lastrowid
    db.suchtext_aktualisieren(bild_id)
    return gid


def ids(c, **params):
    r = c.get("/api/bilder", params={"limit": 2000, **params})
    assert r.status_code == 200, r.text
    return {b["id"] for b in r.json()["bilder"]}


def aehnlich_wie(v, s, seed):
    """Einheitsvektor mit Ähnlichkeit s zu v."""
    r = np.random.default_rng(seed).normal(size=len(v))
    r -= (r @ v) * v
    return s * v + np.sqrt(1 - s * s) * r / np.linalg.norm(r)


@pytest.fixture
def viele_straende(zustand):
    """700 Strandbilder von 2021 passen etwas besser als die 20 von 2012."""
    strand = _einheit("strand")
    with zustand.db.verbindung() as v:
        v.executemany("INSERT INTO bilder (id, pfad, datum, clip, schritt_clip, suchtext) VALUES (?,?,?,?,1,'')",
                      [(i, f"/b/{i}.jpg", "2021-07-01 10:00:00" if i <= 700 else "2012-07-01 10:00:00",
                        vektor_zu_blob(aehnlich_wie(strand, 0.95 if i <= 700 else 0.93, i))) for i in range(1, 721)])
    zustand.db.clip_vergessen()
    return set(range(701, 721))


def test_bedeutungssuche_filtert_vor_dem_kuerzen(client, viele_straende):
    """Mit Jahresfilter blieben nur die Treffer, die unter den 600 besten des ganzen Index waren: hier keiner."""
    assert ids(client, q="strand", jahr="2012") == viele_straende
    assert ids(client, q="strand", jahr="2012", art="bedeutung") == viele_straende
    assert len(ids(client, q="strand")) == 600


def test_name_mit_begriff_filtert_vor_dem_kuerzen(client, zustand, viele_straende):
    with zustand.db.verbindung() as v:
        v.execute("INSERT INTO personen (id, name, fest) VALUES (1, 'Anna', 1)")
        v.execute("INSERT INTO gesichter (bild_id, vektor, modell, person_id) SELECT id, x'0000', 'x', 1 FROM bilder")
    assert ids(client, q="Anna strand", jahr="2012") == viele_straende


def test_filter_ohne_gute_treffer_zeigt_kein_rauschen(client, zustand, viele_straende):
    """Der Abstand zählt weiter zum besten Bild überhaupt: ein Jahr ohne Strand bleibt leer."""
    bild(zustand.db, 900, "2005-01-01 10:00:00", aehnlich_wie(_einheit("strand"), 0.4, 900))
    assert ids(client, q="strand", jahr="2005") == set()


@pytest.mark.parametrize("frage", ["Anna Ben", "Anna und Ben", "Anna & Ben", "Anna + Ben", "Anna - Ben", "Anna mit Ben"])
def test_zwei_namen_mit_verbindungswort(client, zustand, frage):
    for i in (1, 2, 3):
        bild(zustand.db, i)
    for i, n in ((1, "Anna"), (2, "Anna"), (2, "Ben"), (3, "Ben"), (1, "Mitra")):
        gesicht(zustand.db, i, n)
    assert ids(client, q=frage) == ids(client, q=frage, art="text") == {2}


def test_name_am_ort_und_name_mit_klammer(client, zustand):
    for i, p in ((1, "/bilder/Strand/1.jpg"), (2, "/bilder/2.jpg"), (3, "/bilder/3.jpg")):
        bild(zustand.db, i, pfad=p)
    for i, n in ((1, "Anna"), (2, "Anna"), (3, "Oma (Inge)")):
        gesicht(zustand.db, i, n)
    assert ids(client, q="Anna am Strand", art="text") == {1}
    assert personen.namen_treffer(zustand.db, "Inge")[2] is True
    assert ids(client, q="Inge") == {3}


def test_name_der_ein_fuellwort_ist_bleibt_suchbar(client, zustand):
    bild(zustand.db, 1)
    gesicht(zustand.db, 1, "An")
    assert ids(client, q="An") == {1}
    assert personen.namen_treffer(zustand.db, "und") == ([], "", False)


def test_textsuche_ueberspringt_einzelne_zeichen(client, zustand):
    bild(zustand.db, 1, pfad="/bilder/Rechnung Angebot.jpg")
    bild(zustand.db, 2, pfad="/bilder/A&B.jpg")
    assert ids(client, q="Rechnung & Angebot", art="text") == {1}
    assert ids(client, q="&", art="text") == {2}  # allein gesucht zählt das Zeichen


def test_korrektur_an_veralteten_gesichtern_wird_gemeldet(client, zustand):
    """Neu analysiert: die alten Gesichtsnummern gibt es nicht mehr. Vorher "ok" und eine leere neue Person."""
    bild(zustand.db, 1)
    gid = gesicht(zustand.db, 1, "Anna")
    for pfad, mehr in (("zuweisen", {"name": "Neu"}), ("kein-gesicht", {}), ("nicht-diese-person", {})):
        r = client.post(f"/api/gesichter/{pfad}", json={"gesichter": [gid, 999], **mehr})
        assert r.status_code == 409 and "neu laden" in r.json()["detail"]
    assert [r["name"] for r in zustand.db.abfrage("SELECT name FROM personen")] == ["Anna"]
    assert client.post("/api/gesichter/zuweisen", json={"gesichter": [gid, gid], "name": "Neu"}).status_code == 200


def test_zusatzkategorie_trotz_entferntem_bild(client, zustand):
    zustand.e.aktualisieren({"kategorien": [{"name": "Arbeit"}, {"name": "Natur", "zusatz": True}]})
    bild(zustand.db, 1)
    r = client.post("/api/bilder/zusatz", json={"ids": [1, 999], "kategorie": "Natur", "an": True})
    assert r.status_code == 200
    assert ids(client, kategorie="Natur") == {1}


def test_geloeschte_kategorie_nicht_setzbar(client, zustand):
    bild(zustand.db, 1)
    assert client.post("/api/bilder/kategorie", json={"ids": [1], "kategorie": "Weg"}).status_code == 400
    for kat in ("Arbeit", "Unklar", None):
        assert client.post("/api/bilder/kategorie", json={"ids": [1], "kategorie": kat}).status_code == 200


def test_themen_ansicht_nach_modellwechsel(client, zustand):
    from imgsortsearch.indexer import lade_themen
    lade_themen(zustand.db, zustand.e, zustand.m, laden=True)
    bild(zustand.db, 1, clip=np.ones(16))  # Bildvektor eines anderen Modells
    r = client.get("/api/themen")
    assert r.status_code == 200 and all(t["anzahl"] == 0 for t in r.json()["themen"])


def test_schwelle_null_teilt_nicht_durch_null():
    e = {"kategorien": [{"name": "Arbeit"}, {"name": "Privat"}], "inhalt": {"aktiv": False}, "schwelle": 0,
         "arbeitszeit": {"aktiv": False}, "regeln": [{"pfad_enthaelt": ["firma"], "kategorie": "Privat"}]}
    assert klassifizierung.einordnen({"pfad": "/a.jpg"}, None, e)["kategorie"] == "Unklar"
    erg = klassifizierung.einordnen({"pfad": "/firma/a.jpg"}, None, e)
    assert (erg["kategorie"], erg["sicherheit"]) == ("Privat", 1.0)


def test_gleiche_kachel_gleichzeitig(tmp_path):
    def holen(url):
        time.sleep(0.02)
        return b"\x89PNG" + b"x" * 200_000
    for lauf in range(10):
        k, erg = orte.Kacheln(tmp_path / str(lauf), holen), []

        def hole():
            try:
                erg.append(k.kachel(3, 1, 1, True)[:4])
            except Exception as ex:
                erg.append(ex)
        faeden = [threading.Thread(target=hole) for _ in range(6)]
        [f.start() for f in faeden]
        [f.join() for f in faeden]
        assert erg == [b"\x89PNG"] * 6
        assert not list(k.ordner.rglob("*.tmp"))


def test_defekte_kachel_wird_neu_geholt(tmp_path):
    k = orte.Kacheln(tmp_path, lambda url: b"\x89PNGneu")
    k.pfad(3, 1, 1).parent.mkdir(parents=True)
    k.pfad(3, 1, 1).write_bytes(b"\0" * 100)
    assert k.kachel(3, 1, 1, online=False) is None
    assert k.kachel(3, 1, 1, online=True) == b"\x89PNGneu"
