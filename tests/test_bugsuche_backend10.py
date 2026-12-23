"""Fehlersuche Runde 10: halb installierte Pakete, Beenden im Browser, Start, Protokolle, Programmstand."""
from __future__ import annotations

import json
import sqlite3
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from imgsortsearch import app, paketpruefung, sortieren, umzug, version

WURZEL = Path(__file__).resolve().parent.parent
KOPF = {"x-imgsortsearch": "1"}


# ---------------------------------------------------------------- Installation

def _paket(ordner: Path, name: str) -> Path:
    (ordner / name).mkdir(parents=True)
    (ordner / name / "__init__.py").write_text("")          # leer und darf es sein
    (ordner / name / "kern.py").write_text("x = 1\n")
    info = ordner / f"{name}-1.0.dist-info"
    info.mkdir()
    (info / "METADATA").write_text(f"Name: {name}\nVersion: 1.0\n")
    (info / "RECORD").write_text(f"{name}/__init__.py,sha256=a,0\n{name}/kern.py,sha256=b,6\n"
                                 f"{name}/__pycache__/kern.cpython-312.pyc,,\n../../Scripts/{name}.exe,sha256=c,9\n"
                                 f"{name}-1.0.dist-info/METADATA,sha256=d,20\n{name}-1.0.dist-info/RECORD,,\n")
    return info


@pytest.mark.parametrize("schaden", ["datei fehlt", "datei leer", "RECORD fehlt", "RECORD leer", "METADATA fehlt"])
def test_halb_installiertes_paket_wird_neu_installiert(tmp_path, schaden):
    """uv hielt es für installiert: install.bat half nie, das Programm startete nicht mehr."""
    heil, kaputt = _paket(tmp_path, "heil"), _paket(tmp_path, "kaputt")
    if schaden == "datei fehlt":
        (tmp_path / "kaputt" / "kern.py").unlink()
    elif schaden == "datei leer":
        (tmp_path / "kaputt" / "kern.py").write_text("")
    elif schaden == "RECORD leer":
        (kaputt / "RECORD").write_text("")
    else:
        (kaputt / schaden.split()[0]).unlink()
    assert paketpruefung.bereinigen(tmp_path) == ["kaputt-1.0"]
    assert heil.is_dir() and not kaputt.exists()
    assert paketpruefung.bereinigen(tmp_path) == []


def test_install_prueft_pakete_vor_dem_installieren():
    text = (WURZEL / "install.ps1").read_text("utf-8-sig")
    assert text.index("UmgebungReparieren\n") < text.index("paketpruefung.py") < text.index("pip install")
    assert text.count("ExiftoolLaeuft $exDir") >= 2


# ---------------------------------------------------------------- Start und Beenden

def test_beenden_nur_im_browser(zustand):
    from imgsortsearch.server import erstelle_app
    c = TestClient(erstelle_app(zustand), headers=KOPF)
    assert c.get("/api/version").json()["im_browser"] is False
    assert c.post("/api/beenden").status_code == 409 and not zustand.beenden.is_set()
    zustand.im_browser = True
    assert c.get("/api/version").json()["im_browser"] is True
    assert c.post("/api/beenden", headers={"x-imgsortsearch": ""}).status_code == 403  # fremde Webseite
    assert c.post("/api/beenden").status_code == 200 and zustand.beenden.is_set()


def test_zweiter_start_waehrend_das_erste_noch_startet(monkeypatch, tmp_path):
    """Riet nach 75 Sekunden zum Task-Manager, auch wenn das Programm nur einen großen Index umbaute."""
    monkeypatch.setenv("IMGSORTSEARCH_HOME", str(tmp_path))
    meldungen = []
    monkeypatch.setattr(app, "fehler_melden", meldungen.append)
    monkeypatch.setattr(app, "_instanz_sperren", lambda: None)
    app._instanz_merken(0)
    assert app._zeigen_oder_uebernehmen(warten=0) is None
    app._instanz_merken(1)  # gestartet, antwortet aber nicht
    assert app._zeigen_oder_uebernehmen(warten=0) is None
    assert "startet gerade noch" in meldungen[0] and "Task-Manager" not in meldungen[0]
    assert "Task-Manager" in meldungen[1]


@pytest.mark.parametrize("text, hinweis", [("attempt to write a readonly database", "schreibgeschützt"),
                                           ("unable to open database file", "schreibgeschützt"),
                                           ("database or disk is full", "Festplatte ist voll")])
def test_startfehler_der_datenbank(monkeypatch, tmp_path, text, hinweis):
    monkeypatch.setenv("IMGSORTSEARCH_HOME", str(tmp_path))
    assert hinweis in app._abhilfe(sqlite3.OperationalError(text))


# ---------------------------------------------------------------- Protokolle, Programmstand

@pytest.mark.parametrize("zeichen", ["\u2028", "\u2029", "\x85"])
def test_rueckgaengig_mit_zeilentrenner_im_dateinamen(tmp_path, zeichen):
    """Solche Namen entstehen beim Speichern aus dem Browser. Die Datei blieb beim Rückgängig liegen."""
    quelle, alt = tmp_path / f"a{zeichen}b.jpg", tmp_path / "alt"
    prot = tmp_path / "protokoll.jsonl"
    prot.write_text(json.dumps({"op": "verschoben", "quelle": str(quelle), "ziel": str(alt / quelle.name)},
                               ensure_ascii=False) + "\n", "utf-8")
    neu = tmp_path / "neu"
    neu.mkdir()
    (neu / quelle.name).write_bytes(b"bild")
    umzug._protokoll_anpassen(prot, [str(alt)], str(neu))  # Programmordner verschoben
    erg = sortieren.rueckgaengig(prot, echt=True)
    assert not erg["probleme"] and quelle.read_bytes() == b"bild"


def test_programmstand_nicht_aus_fremdem_projekt(tmp_path, monkeypatch):
    programm = tmp_path / "fremd" / "programm"
    programm.mkdir(parents=True)

    def git(ordner, *args):
        subprocess.run(["git", "-C", str(ordner), "-c", "user.name=x", "-c", "user.email=x@example.com", *args],
                       check=True, capture_output=True)
    for ordner in (programm.parent, programm):
        git(ordner, "init")
        git(ordner, "commit", "--allow-empty", "-m", ordner.name)
    monkeypatch.setattr(version, "WURZEL", programm)
    git_programm = version._git_programm()
    assert version._ueber_git(git_programm) is not None
    (programm / ".git" / "HEAD").unlink()  # beschädigt
    assert version._ueber_git(git_programm) is None
