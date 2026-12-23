"""Bugsuche Installation, Update, Start, Datenbank und Sicherung, Runde 5."""
import base64
import hashlib
import json
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from imgsortsearch import app, modelle, paketpruefung, sicherung
from imgsortsearch.datenbank import Datenbank
from imgsortsearch.einstellungen import Einstellungen
from imgsortsearch.indexer import Modelle
from imgsortsearch.server import Zustand, erstelle_app

KOPF = {"x-imgsortsearch": "1"}
WURZEL = Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------- Datenbank und Sicherung

def test_lauf_nach_der_letzten_sicherung_bleibt_ruecknehmbar(zustand, heim, monkeypatch):
    """Bilder sortiert, danach (vor der nächsten Sicherung) geht der Index kaputt: der Lauf fehlte in der Liste."""
    zustand.indexer._lauf(None)
    with zustand.db.verbindung() as v:
        v.execute("INSERT INTO personen (name, fest) VALUES ('Anna', 1)")
    zustand.sicherung.sichern(zustand.db.datei)
    # Stromausfall, bevor am Ende des Laufs gesichert wird
    monkeypatch.setattr(zustand.sicherung, "bei_bedarf", lambda *a, **k: False)
    c = TestClient(erstelle_app(zustand), headers=KOPF)
    vorher = sorted(p.name for p in (heim / "backup").iterdir())
    r = c.post("/api/sortieren/ausfuehren", json={"einstellungen": {"ziel": str(heim / "ziel"), "modus": "verschieben", "tags": "keine"}})
    assert r.status_code == 200, r.text
    for _ in range(200):
        if not zustand.sortier_status["laeuft"]:
            break
        time.sleep(0.05)
    assert not list((heim / "backup").glob("*.jpg"))
    zustand.db.schliessen()
    for p in (heim / "daten").glob("index.sqlite*"):
        p.unlink()

    neu = Zustand()
    c = TestClient(erstelle_app(neu), headers=KOPF)
    laeufe = c.get("/api/protokolle").json()["protokolle"]
    assert [x["beschreibung"].split(",")[0] for x in laeufe] == ["Sortiert"]
    erg = c.post(f"/api/protokolle/{laeufe[0]['id']}/rueckgaengig?echt=true").json()
    assert not erg["fehlgeschlagen"]
    assert sorted(p.name for p in (heim / "backup").iterdir()) == vorher


def test_nachgetragen_wird_nur_was_fehlt(tmp_path):
    db = Datenbank(tmp_path / "index.sqlite")
    ordner = tmp_path / "protokolle"
    ordner.mkdir()

    def schreiben(name, *eintraege):
        (ordner / name).write_text("\n".join(json.dumps(e) for e in eintraege) + '\n{"op": "ver', "utf-8")
    schreiben("protokoll-1.jsonl", {"op": "kopie", "zeit": "2026-12-01T10:00:00"})  # vor der Sicherung
    schreiben("protokoll-2.jsonl", {"op": "kopie", "zeit": "2026-12-03T10:00:00"})  # schon eingetragen
    schreiben("kaputt-3.jsonl", {"op": "verschoben", "zeit": "2026-12-05T10:00:00"}, {"op": "verschoben", "zeit": "2026-12-05T10:00:01"})
    schreiben("protokoll-4.jsonl", {"op": "eingebettet", "pruefsumme": "ab", "ziel": "/x/a.jpg", "zeit": "2026-12-04T10:00:00"})
    schreiben("gerettet-umzug.jsonl", {"op": "umzug", "zeit": "2026-12-05T10:00:00"})
    with db.verbindung() as v:
        v.execute("INSERT INTO protokolle (datei, zeit, beschreibung) VALUES ('D:\\alt\\protokolle\\protokoll-2.jsonl', 'x', 'da')")
    sicherung._laeufe_nachtragen(db, ordner, "2026-12-02T00:00:00")
    assert [r["beschreibung"] for r in db.abfrage("SELECT beschreibung FROM protokolle ORDER BY id")] == [
        "da", "Metadaten bearbeitet: a.jpg", "Kaputte Dateien aussortiert, 2 Einträge"]
    db.schliessen()


def test_merker_bleibt_wenn_die_pruefung_nicht_moeglich_war(tmp_path, monkeypatch):
    """Datei beim Start gesperrt: der Schaden galt als erledigt, obwohl nichts geprüft wurde."""
    db, _ = sicherung.index_oeffnen(tmp_path)
    db.schaden_merken(sqlite3.DatabaseError("database disk image is malformed"))
    db.schliessen()
    merker = Datenbank.schaden_datei(tmp_path / "index.sqlite")
    connect = sqlite3.connect

    def gesperrt(*a, **k):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(sicherung.sqlite3, "connect", gesperrt)
    assert sicherung._heil(tmp_path / "index.sqlite") is None
    monkeypatch.setattr(sicherung.sqlite3, "connect", connect)
    monkeypatch.setattr(sicherung, "_heil", lambda index: None)
    db, _ = sicherung.index_oeffnen(tmp_path)
    db.schliessen()
    assert merker.exists()
    monkeypatch.undo()
    db, _ = sicherung.index_oeffnen(tmp_path)
    db.schliessen()
    assert not merker.exists()


def test_schaden_beim_verbinden_zum_schreiben_wird_gemerkt(tmp_path):
    db = Datenbank(tmp_path / "index.sqlite")
    db.abfrage("PRAGMA wal_checkpoint(TRUNCATE)")
    db.schliessen()
    db.datei.write_bytes(b"x" * 100 + db.datei.read_bytes()[100:])
    with pytest.raises(sqlite3.DatabaseError):
        db.meta_setzen("a", "b")
    assert db.beschaedigt and Datenbank.schaden_datei(db.datei).exists()


# ---------------------------------------------------------------- Einstellungen, Start

def test_einstellungen_kurz_gesperrt(tmp_path, monkeypatch):
    datei = tmp_path / "einstellungen.json"
    Einstellungen(datei).aktualisieren({"quellen": ["D:/Bilder"]})
    lesen, n = Path.read_text, []

    def gesperrt(self, *a, **k):
        n.append(1)
        if len(n) < 3:
            raise PermissionError(13, "gesperrt")
        return lesen(self, *a, **k)
    monkeypatch.setattr(Path, "read_text", gesperrt)
    assert Einstellungen(datei)["quellen"] == ["D:/Bilder"]


def test_abhilfe_bei_genullten_programmdateien(heim):
    assert "update.bat" in app._abhilfe(SyntaxError("source code string cannot contain null bytes"))


def test_start_bat_prueft_ob_sich_das_programm_laden_laesst():
    """pythonw.exe schweigt: fehlte ein Paket oder war eine Datei beschädigt, tat ein Doppelklick gar nichts."""
    text = (WURZEL / "start.bat").read_text("ascii")
    assert text.index("-c pass") < text.index('-c "import imgsortsearch.app"') < text.index('start ""')
    subprocess.run([sys.executable, "-c", "import imgsortsearch.app"], cwd=WURZEL, check=True)


# ---------------------------------------------------------------- Pakete und Modelle nach einem Stromausfall

def test_genullte_paketdatei_wird_erkannt(tmp_path):
    def paket(name, inhalt, auf_platte):
        (tmp_path / name).mkdir()
        (tmp_path / name / "__init__.py").write_bytes(auf_platte)
        info = tmp_path / f"{name}-1.0.dist-info"
        info.mkdir()
        (info / "METADATA").write_text("Name: x")
        summe = base64.urlsafe_b64encode(hashlib.sha256(inhalt).digest()).decode().rstrip("=")
        (info / "RECORD").write_text(f"{name}/__init__.py,sha256={summe},{len(inhalt)}\n{name}-1.0.dist-info/RECORD,,\n")
    paket("heil", b"import os\n" * 20, b"import os\n" * 20)
    paket("nullen", bytes(200), bytes(200))  # so ausgeliefert
    paket("kaputt", b"import os\n" * 20, bytes(200))
    assert paketpruefung.bereinigen(tmp_path) == ["kaputt-1.0"]


def test_genullte_modelldatei_wird_neu_geladen(heim, monkeypatch):
    repo = modelle.modell_ordner() / "hf" / "models--a--b"
    for p, inhalt in (("snapshots/1/model.safetensors", bytes(500)), ("snapshots/1/config.json", b"{}"),
                      (".no_exist/1/x.json", b"")):
        (repo / p).parent.mkdir(parents=True, exist_ok=True)
        (repo / p).write_bytes(inhalt)
    versuche = []

    def laden(*a):
        versuche.append(1)
        if (repo / "snapshots/1/model.safetensors").exists():
            raise RuntimeError("header too large")
        return "modell"
    monkeypatch.setattr(modelle, "Beschreiber", laden)
    m = Modelle(Einstellungen())
    assert m.beschreiber() == "modell" and len(versuche) == 2 and not m.fehler
    assert (repo / "snapshots/1/config.json").exists() and (repo / ".no_exist/1/x.json").exists()

    def offline(*a):
        versuche.append(1)
        raise RuntimeError("offline")
    monkeypatch.setattr(modelle, "Beschreiber", offline)
    m = Modelle(Einstellungen())
    versuche.clear()
    assert m.beschreiber() is None and len(versuche) == 1 and "offline" in m.fehler["beschreiber"]
