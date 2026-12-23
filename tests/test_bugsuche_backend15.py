"""Bugsuche Installation, Update, Start, Datenbank und Sicherung, Runde 7."""
import errno
import sqlite3
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from imgsortsearch.server import Zustand, erstelle_app

KOPF = {"x-imgsortsearch": "1"}


def _sortieren(z, ziel, modus="verschieben", tags="keine"):
    c = TestClient(erstelle_app(z), headers=KOPF)
    r = c.post("/api/sortieren/ausfuehren", json={"einstellungen": {"ziel": str(ziel), "modus": modus, "tags": tags}})
    assert r.status_code == 200, r.text
    for _ in range(400):
        if not z.sortier_status["laeuft"]:
            return c
        time.sleep(0.05)
    raise AssertionError("Sortieren hängt")


def _pfade(z):
    return {r["pfad"] for r in z.db.abfrage("SELECT pfad FROM bilder WHERE fehler IS NULL")}


def _nach_verlust(z, heim):
    """Index weg, Programm neu gestartet, Indexlauf fertig."""
    z.db.schliessen()
    for p in (heim / "daten").glob("index.sqlite*"):
        p.unlink()
    neu = Zustand()
    neu.m._clip, neu.m._gesichter, neu.m._ocr, neu.m._beschreiber = z.m._clip, z.m._gesichter, z.m._ocr, z.m._beschreiber
    neu.indexer._lauf(None)
    return neu


@pytest.mark.parametrize("ziel", ["sortiert", "backup/sortiert"])
def test_einsortierte_bilder_stehen_nach_wiederherstellung_wieder_im_index(zustand, heim, ziel):
    """Im Zielordner nimmt der Indexlauf nichts Unbekanntes auf: Bilder ohne Namen oder Kategorie von Hand fehlten für immer."""
    zustand.indexer._lauf(None)
    _sortieren(zustand, heim / ziel)
    vorher = _pfade(zustand)
    assert len(vorher) == 5 and all("sortiert" in p for p in vorher)
    neu = _nach_verlust(zustand, heim)
    assert _pfade(neu) == vorher


def test_einsortierte_bilder_aus_protokollen_wenn_die_sicherung_sie_nicht_kennt(zustand, heim, monkeypatch):
    zustand.indexer._lauf(None)
    monkeypatch.setattr(zustand.sicherung, "e", None)  # wie eine Sicherung der vorigen Programmversion
    _sortieren(zustand, heim / "sortiert")
    vorher = _pfade(zustand)
    neu = _nach_verlust(zustand, heim)
    assert _pfade(neu) == vorher
    # zurückgenommen: wieder nur an den alten Plätzen, nichts doppelt
    c = TestClient(erstelle_app(neu), headers=KOPF)
    pid = c.get("/api/protokolle").json()["protokolle"][0]["id"]
    assert c.post(f"/api/protokolle/{pid}/rueckgaengig?echt=true").json()["anzahl"]
    neu.sicherung.e = None
    neu.sicherung.sichern(neu.db.datei)
    assert _pfade(_nach_verlust(neu, heim)) == {str(p) for p in (heim / "backup").rglob("*.*")}


def test_kopien_kommen_durch_die_wiederherstellung_nicht_in_den_index(zustand, heim):
    zustand.indexer._lauf(None)
    vorher = _pfade(zustand)
    _sortieren(zustand, heim / "sortiert", "kopieren")
    assert _pfade(_nach_verlust(zustand, heim)) == vorher


def test_neuer_zielordner_loest_eine_sicherung_aus(zustand, heim):
    """Welche Bilder dazugehören, hängt vom Zielordner ab: geändert wird dabei nur die Einstellungsdatei, nicht der Index."""
    zustand.indexer._lauf(None)
    assert zustand.sicherung.bei_bedarf(zustand.db, sofort=True)
    assert not zustand.sicherung.bei_bedarf(zustand.db, sofort=True)
    zustand.e.aktualisieren({"sortieren": {"ziel": str(heim / "backup")}})
    assert zustand.sicherung.bei_bedarf(zustand.db, sofort=True)


def test_lauf_ohne_eingaben_von_hand_laesst_sich_nach_verlust_zuruecknehmen(zustand, heim, monkeypatch):
    zustand.sicherung.sichern(zustand.db.datei)  # noch ganz leer
    zustand.indexer._lauf(None)
    vorher = _pfade(zustand)
    monkeypatch.setattr(zustand.sicherung, "bei_bedarf", lambda *a, **k: False)
    _sortieren(zustand, heim / "sortiert")
    neu = _nach_verlust(zustand, heim)
    c = TestClient(erstelle_app(neu), headers=KOPF)
    laeufe = c.get("/api/protokolle").json()["protokolle"]
    assert len(laeufe) == 1
    c.post(f"/api/protokolle/{laeufe[0]['id']}/rueckgaengig?echt=true")
    assert _pfade(neu) == vorher


def test_volle_platte_wird_verstaendlich_gemeldet(zustand, monkeypatch):
    from imgsortsearch import app

    c = TestClient(erstelle_app(zustand), headers=KOPF, raise_server_exceptions=False)
    zustand.indexer._lauf(None)
    monkeypatch.setattr(zustand.db, "verbindung", _wirft(sqlite3.OperationalError("database or disk is full")))
    r = c.post("/api/bilder/kategorie", json={"ids": [1], "kategorie": "Privat"})
    assert r.status_code == 500 and "kein Platz mehr" in r.json()["detail"]
    monkeypatch.setattr(zustand.e, "_schreiben", _wirft(OSError(errno.ENOSPC, "No space left on device")))
    r = c.post("/api/einstellungen", json={"schwelle": 2.0})
    assert r.status_code == 500 and "kein Platz mehr" in r.json()["detail"]
    # Beim Start meldet SQLite die volle Platte als Lese- oder Schreibfehler
    frei = [0]
    monkeypatch.setattr(app.shutil, "disk_usage", lambda p: SimpleNamespace(free=frei[0]))
    assert "Festplatte ist voll" in app._abhilfe(sqlite3.OperationalError("disk I/O error"))
    frei[0] = 10**12
    assert "angeschlossen" in app._abhilfe(sqlite3.OperationalError("disk I/O error"))


def _wirft(ex):
    def f(*a, **k):
        raise ex
    return f
