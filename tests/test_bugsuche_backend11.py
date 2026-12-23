"""Bugsuche Installation, Update, Start, Datenbank, Runde 3: Sicherung und Wiederherstellung nach einem Schaden."""
import errno
import shutil
import sqlite3

import pytest
from fastapi.testclient import TestClient

from imgsortsearch import app, sicherung
from imgsortsearch.datenbank import Datenbank
from imgsortsearch.metadata import BildInfo
from imgsortsearch.server import erstelle_app

KOPF = {"x-imgsortsearch": "1"}


def _mit_name(ordner):
    ordner.mkdir(parents=True, exist_ok=True)
    db, s = sicherung.index_oeffnen(ordner)
    with db.verbindung() as v:
        v.execute("INSERT INTO personen (id, name, fest) VALUES (1, 'Anna', 1)")
    s.sichern(db.datei)
    return db, s


@pytest.mark.parametrize("art", ["fehlt", "leer"])
def test_index_weg_aber_wal_noch_da(tmp_path, art):
    """Nach einem Absturz liegt neben der verschwundenen Index-Datei noch index.sqlite-wal: es entstand still ein leerer
    Index, und die nächste Sicherung überschrieb die Namen."""
    db, _ = _mit_name(tmp_path / "lebt")
    kopie = tmp_path / "abgestuerzt"
    shutil.copytree(tmp_path / "lebt", kopie)
    db.schliessen()
    index = kopie / "index.sqlite"
    assert (kopie / "index.sqlite-wal").stat().st_size
    if art == "fehlt":
        index.unlink()
    else:
        index.write_bytes(b"")
    neu, _ = sicherung.index_oeffnen(kopie)
    assert neu.eins("SELECT name FROM personen")["name"] == "Anna"
    assert neu.meta("wiederhergestellt")
    neu.schliessen()


def test_abbruch_beim_beiseitelegen_vergisst_den_schaden_nicht(tmp_path, monkeypatch):
    db, _ = _mit_name(tmp_path)
    db.schaden_merken(sqlite3.DatabaseError("database disk image is malformed"))
    db.schliessen()
    echt, heil = sicherung._ersetzen, sicherung._heil
    monkeypatch.setattr(sicherung, "_heil", lambda index: False)
    verschoben = []

    def abbruch(quelle, ziel):
        if verschoben:
            raise OSError("Strom weg")
        verschoben.append(quelle.name)
        echt(quelle, ziel)
    monkeypatch.setattr(sicherung, "_ersetzen", abbruch)
    with pytest.raises(OSError):
        sicherung.index_oeffnen(tmp_path)
    monkeypatch.setattr(sicherung, "_ersetzen", echt)
    monkeypatch.setattr(sicherung, "_heil", heil)
    neu, _ = sicherung.index_oeffnen(tmp_path)
    assert neu.meta("wiederhergestellt") and neu.eins("SELECT name FROM personen")["name"] == "Anna"
    assert not Datenbank.schaden_datei(tmp_path / "index.sqlite").exists()
    neu.schliessen()


def test_schaden_bei_den_bildvektoren_wird_gemerkt(zustand):
    """Die Suche meldete "bitte neu starten", der Start fand aber keinen Merker und behob nichts."""
    zustand.indexer._lauf(None)
    index = zustand.db.datei
    zustand.db.abfrage("PRAGMA wal_checkpoint(TRUNCATE)")
    blob = zustand.db.eins("SELECT rootpage FROM sqlite_master WHERE name='bilder'")[0]
    zustand.db.schliessen()
    seite = 4096
    with open(index, "rb+") as f:
        f.seek((blob - 1) * seite)
        f.write(b"\xa5" * seite)
    zustand.db.clip_vergessen()
    with pytest.raises(sqlite3.DatabaseError):
        zustand.db.clip_matrix()
    assert zustand.db.beschaedigt and Datenbank.schaden_datei(index).exists()
    c = TestClient(erstelle_app(zustand), headers=KOPF, raise_server_exceptions=False)
    assert c.get("/api/sicherung").status_code == 200


def test_schaden_beim_speichern_der_metadaten_wird_gemerkt(zustand, heim, monkeypatch):
    """Je Bild abgefangen, galt ein beschädigter Index als Fehler in den Metadaten jedes einzelnen Bildes."""
    with zustand.db.verbindung() as v:
        v.execute("CREATE TRIGGER kaputt BEFORE INSERT ON bilder BEGIN "
                  "SELECT RAISE(ABORT, 'database disk image is malformed'); END")
    with pytest.raises(sqlite3.DatabaseError):
        zustand.indexer._metadaten_speichern([BildInfo(heim / "backup" / "a.jpg")])
    assert zustand.db.beschaedigt


@pytest.mark.parametrize("ex, text", [
    (sqlite3.OperationalError("database is locked"), "anderes Programm"),
    (sqlite3.OperationalError("disk I/O error"), "Lese- oder Schreibfehler"),
    (sqlite3.OperationalError("database or disk is full"), "Festplatte ist voll"),
    (OSError(errno.ENOSPC, "No space left on device"), "Festplatte ist voll"),
])
def test_startfehler_mit_abhilfe(heim, ex, text):
    assert text in app._abhilfe(ex)
