"""Automatische Sicherung von Personennamen und Kategorien, Wiederherstellung nach einem Schaden am Index."""
import sqlite3

import pytest
from fastapi.testclient import TestClient

from imgsortsearch import personen, sicherung
from imgsortsearch.datenbank import Datenbank, vektor_zu_blob
from imgsortsearch.server import Zustand, erstelle_app

from conftest import FakeBeschreiber, FakeClip, FakeGesichter, FakeOCR

KOPF = {"x-imgsortsearch": "1"}


def _lauf(z):
    z.indexer._lauf(None)
    assert z.indexer.status["phase"] == "fertig", z.indexer.status


def _id(z, name):
    return z.db.eins("SELECT id FROM bilder WHERE pfad LIKE ?", (f"%{name}",))["id"]


def _bearbeitet(z):
    """Index mit Name, Handkategorie, Zusatzkategorie und einem Protokoll."""
    _lauf(z)
    z.e.aktualisieren({"kategorien": [*z.e["kategorien"], {"name": "Familie", "art": "zusatz"}]}
                      if isinstance(z.e["kategorien"][0], dict) else {})
    pid = z.db.eins("SELECT person_id FROM gesichter WHERE person_id IS NOT NULL")[0]
    personen.umbenennen(z.db, pid, "Anna")
    with z.db.verbindung() as v:
        v.execute("UPDATE bilder SET kategorie_manuell='Arbeit' WHERE id=?", (_id(z, "b.jpg"),))
        v.execute("INSERT INTO bild_zusatz VALUES (?,?,1)", (_id(z, "a.jpg"), "Familie"))
        v.execute("INSERT INTO protokolle (datei, zeit, beschreibung) VALUES ('x.jsonl','2024','kopiert')")
    return pid


def _neustart(z):
    z.db.schliessen()
    n = Zustand()
    n.m._clip, n.m._gesichter, n.m._ocr, n.m._beschreiber = FakeClip(), FakeGesichter(), FakeOCR(), FakeBeschreiber()
    return n


def _pruefe_alles_da(n, pid):
    assert n.db.eins("SELECT name FROM personen WHERE id=?", (pid,))["name"] == "Anna"
    assert n.db.eins("SELECT kategorie_manuell k FROM bilder WHERE id=?", (_id(n, "b.jpg"),))["k"] == "Arbeit"
    assert n.db.eins("SELECT an FROM bild_zusatz WHERE bild_id=?", (_id(n, "a.jpg"),))["an"] == 1
    assert n.db.eins("SELECT COUNT(*) FROM protokolle")[0] == 1
    assert not n.db.abfrage("PRAGMA foreign_key_check")


def _schaden(index, art):
    if art == "fehlt":
        index.unlink()
    elif art == "leer":
        index.write_bytes(b"")
    elif art == "nullen":
        index.write_bytes(b"\0" * index.stat().st_size)
    else:  # Kopf heil, Inhalt überschrieben
        d = bytearray(index.read_bytes())
        d[4096:] = b"\xa5" * (len(d) - 4096)
        index.write_bytes(bytes(d))


@pytest.mark.parametrize("art", ["fehlt", "leer", "nullen", "inhalt"])
def test_schaden_wird_beim_start_behoben(zustand, heim, art):
    pid = _bearbeitet(zustand)
    assert zustand.sicherung.bei_bedarf(zustand.db)
    zustand.db.abfrage("PRAGMA wal_checkpoint(TRUNCATE)")
    zustand.db.schliessen()
    index = heim / "daten" / "index.sqlite"
    for p in (index.parent / "index.sqlite-wal", index.parent / "index.sqlite-shm"):
        p.unlink(missing_ok=True)
    _schaden(index, art)
    n = _neustart(zustand)
    _pruefe_alles_da(n, pid)
    if art != "fehlt":
        assert list(index.parent.glob("index-defekt-*/index.sqlite"))
    c = TestClient(erstelle_app(n), headers=KOPF)
    h = c.get("/api/status").json()["hinweis"]
    assert h["art"] == "wiederhergestellt" and "1 benannte Person und 2 Bilder" in h["text"]
    assert c.get("/api/bilder?q=Anna").json()["bilder"]  # schon vor dem Indexlauf zu finden

    _lauf(n)
    _pruefe_alles_da(n, pid)
    assert n.db.eins("SELECT COUNT(*) FROM bilder")[0] == 5
    assert not n.db.eins("SELECT COUNT(*) FROM bilder WHERE fehler IS NOT NULL OR datum IS NULL OR schritt_clip=0")[0]
    # beide Bilder der Person tragen wieder ihren Namen
    assert n.db.eins("SELECT COUNT(*) FROM gesichter WHERE person_id=?", (pid,))[0] == 2
    assert c.get("/api/status").json()["hinweis"] is None


def test_schaden_im_betrieb_wird_gemerkt(zustand, heim, monkeypatch):
    pid = _bearbeitet(zustand)
    assert zustand.sicherung.bei_bedarf(zustand.db)
    with pytest.raises(sqlite3.DatabaseError):
        with zustand.db.verbindung():
            raise sqlite3.DatabaseError("database disk image is malformed")
    assert zustand.db.beschaedigt
    c = TestClient(erstelle_app(zustand), headers=KOPF)
    assert c.get("/api/status").json()["hinweis"]["art"] == "beschaedigt"
    assert not zustand.sicherung.bei_bedarf(zustand.db, sofort=True)  # nie aus einem beschädigten Index
    # die Prüfung beim Start findet nichts: Index behalten
    merker = Datenbank.schaden_datei(heim / "daten" / "index.sqlite")
    assert merker.exists()
    n = _neustart(zustand)
    assert not merker.exists() and n.db.eins("SELECT COUNT(*) FROM bilder WHERE schritt_clip=1")[0] == 5
    # sie findet etwas: wiederherstellen
    n.db.schaden_merken(sqlite3.DatabaseError("database disk image is malformed"))
    monkeypatch.setattr(sicherung, "_heil", lambda index: False)
    n = _neustart(n)
    assert n.hinweis()["art"] == "wiederhergestellt"
    _pruefe_alles_da(n, pid)


def test_ohne_sicherung_aus_dem_beschaedigten_index_gerettet(zustand, monkeypatch):
    pid = _bearbeitet(zustand)
    zustand.db.schaden_merken(sqlite3.DatabaseError("database disk image is malformed"))
    monkeypatch.setattr(sicherung, "_heil", lambda index: False)
    _pruefe_alles_da(_neustart(zustand), pid)


def test_ohne_sicherung_und_unlesbar_bleibt_der_fehler(heim):
    ordner = heim / "daten"
    ordner.mkdir()
    (ordner / "index.sqlite").write_bytes(b"kein Index" * 1000)
    with pytest.raises(sqlite3.DatabaseError):
        sicherung.index_oeffnen(ordner)
    assert (ordner / "index.sqlite").read_bytes()[:4] == b"kein"  # unangetastet


def test_abgebrochene_wiederherstellung_beginnt_von_vorn(zustand, monkeypatch):
    pid = _bearbeitet(zustand)
    zustand.sicherung.bei_bedarf(zustand.db)
    zustand.db.abfrage("PRAGMA wal_checkpoint(TRUNCATE)")
    zustand.db.schliessen()
    _schaden(zustand.db.datei, "nullen")
    echt = sicherung._ersetzen

    def abbruch(quelle, ziel):
        if quelle.name == "neuer-index.sqlite":
            raise OSError("Strom weg")
        echt(quelle, ziel)
    monkeypatch.setattr(sicherung, "_ersetzen", abbruch)
    with pytest.raises(OSError):
        Zustand()
    monkeypatch.setattr(sicherung, "_ersetzen", echt)
    _pruefe_alles_da(_neustart(zustand), pid)


def test_erster_start_ohne_hinweis(zustand):
    assert zustand.hinweis() is None


def test_beschaedigte_sicherung_nimmt_die_davor(zustand):
    pid = _bearbeitet(zustand)
    s = zustand.sicherung
    s.sichern(zustand.db.datei)
    zustand.db.zuruecksetzen()
    s.sichern(zustand.db.datei)  # auf einmal alles weg: der volle Stand bleibt daneben liegen
    assert s.neueste()[1]["personen"] == 0 and len(s._alte()) == 1
    s.datei.write_bytes(b"kaputt")
    assert s.neueste()[1]["personen"] == 1
    zustand.db.schliessen()
    for p in zustand.db.datei.parent.glob("index.sqlite*"):
        p.unlink()
    n = _neustart(zustand)
    assert n.db.eins("SELECT name FROM personen WHERE id=?", (pid,))["name"] == "Anna"


def test_nur_bei_aenderung_und_mit_abstand(zustand):
    s, db = zustand.sicherung, zustand.db
    _bearbeitet(zustand)
    assert s.bei_bedarf(db) and not s.bei_bedarf(db)
    db.meta_setzen("x", "1")
    assert not s.bei_bedarf(db)          # erst nach dem Abstand
    assert s.bei_bedarf(db, sofort=True)  # beim Schließen gleich


def test_viele_gesichter_begrenzt_bestaetigte_immer(zustand, monkeypatch):
    monkeypatch.setattr(sicherung, "_GESICHTER", sicherung._GESICHTER.replace("rang <= 300", "rang <= 3"))
    import numpy as np
    with zustand.db.verbindung() as v:
        v.execute("INSERT INTO personen (id, name) VALUES (1,'Anna'),(2,NULL)")
        for i in range(1, 21):
            v.execute("INSERT INTO bilder (id, pfad) VALUES (?,?)", (i, f"/x/{i}.jpg"))
            v.execute("INSERT INTO gesichter (id, bild_id, vektor, person_id, person_fest, qualitaet) VALUES (?,?,?,?,?,?)",
                      (i, i, vektor_zu_blob(np.ones(4)), 1 if i <= 10 else 2, int(i in (1, 2)), i / 100))
    zustand.sicherung.sichern(zustand.db.datei)
    con = sqlite3.connect(zustand.sicherung.datei)
    assert [r[0] for r in con.execute("SELECT id FROM gesichter ORDER BY id")] == [1, 2, 8, 9, 10]
    assert con.execute("SELECT COUNT(*) FROM personen").fetchone()[0] == 1
    con.close()


def test_bild_ausserhalb_der_bilder_ordner_wird_eingelesen(zustand, heim):
    """In den Zielordner verschobene Bilder stehen im Index, liegen aber in keinem Bilder-Ordner."""
    _bearbeitet(zustand)
    alt = heim / "backup" / "b.jpg"
    neu = heim / "ziel" / "b.jpg"
    neu.parent.mkdir()
    alt.rename(neu)
    with zustand.db.verbindung() as v:
        v.execute("UPDATE bilder SET pfad=? WHERE pfad=?", (str(neu), str(alt)))
    zustand.sicherung.sichern(zustand.db.datei)
    zustand.db.schliessen()
    for p in zustand.db.datei.parent.glob("index.sqlite*"):
        p.unlink()
    n = _neustart(zustand)
    _lauf(n)
    r = n.db.eins("SELECT * FROM bilder WHERE pfad=?", (str(neu),))
    assert r["kategorie_manuell"] == "Arbeit" and r["schritt_clip"] == 1 and r["datum"]
