"""Bugsuche Installation, Update, Start, Datenbank und Sicherung, Runde 4."""
import errno
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from imgsortsearch import app, modelle, sicherung
from imgsortsearch.einstellungen import Einstellungen

WURZEL = Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------- Datenbank und Sicherung

def _index_mit_person(ordner):
    db, s = sicherung.index_oeffnen(ordner)
    sicherung.dateipruefung.schema(db)
    with db.verbindung() as v:
        v.execute("INSERT INTO bilder (id, pfad, kategorie_manuell) VALUES (7, '/x/7.jpg', 'Arbeit')")
        v.execute("INSERT INTO personen (id, name) VALUES (1, 'Anna')")
        v.execute("INSERT OR REPLACE INTO meta VALUES ('nummer_bilder', '900')")
    s.sichern(db.datei)
    db.schliessen()


@pytest.mark.skipif(not os.path.isdir("/proc/self/fd"), reason="offene Dateien nur unter Linux zu sehen")
def test_beschaedigter_index_ist_beim_beiseitelegen_nicht_mehr_offen(tmp_path, monkeypatch):
    """Windows verschiebt keine offene Datei: die Wiederherstellung scheiterte bei jedem Start."""
    _index_mit_person(tmp_path)
    index = tmp_path / "index.sqlite"
    index.write_bytes(b"x" * 100 + index.read_bytes()[100:])
    offen = []
    ersetzen = sicherung._ersetzen

    def pruefen(quelle, ziel):
        for n in os.listdir("/proc/self/fd"):
            try:
                if os.readlink(f"/proc/self/fd/{n}") == str(quelle):
                    offen.append(quelle.name)
            except OSError:
                pass
        ersetzen(quelle, ziel)
    monkeypatch.setattr(sicherung, "_ersetzen", pruefen)
    db, _ = sicherung.index_oeffnen(tmp_path)
    assert offen == []
    assert db.eins("SELECT name FROM personen WHERE id=1")[0] == "Anna"
    assert int(db.meta("nummer_bilder")) >= 900  # Bildnummern auch danach nicht noch einmal vergeben
    db.schliessen()


# ---------------------------------------------------------------- Einstellungen

def test_einstellungen_beschaedigt_und_platte_voll(tmp_path, monkeypatch):
    datei = tmp_path / "einstellungen.json"
    e = Einstellungen(datei)
    e.aktualisieren({"quellen": ["D:/Bilder"]})
    e.aktualisieren({"port": 9000})
    datei.write_bytes(b"")

    def voll(self, werte):
        raise OSError(errno.ENOSPC, "voll")
    with monkeypatch.context() as m:
        m.setattr(Einstellungen, "_schreiben", voll)
        e = Einstellungen(datei)
        assert e["quellen"] == ["D:/Bilder"]
        with pytest.raises(OSError):
            e.aktualisieren({"port": 9001})
    assert Einstellungen(datei)["quellen"] == ["D:/Bilder"]
    assert json.loads(datei.read_text("utf-8"))["quellen"] == ["D:/Bilder"]


# ---------------------------------------------------------------- Start

def test_startfehler_noch_offen(heim, monkeypatch):
    gemeldet = []

    def melden(text):
        gemeldet.append(text)
        if len(gemeldet) == 1:  # Meldung steht noch da, der Nutzer klickt noch einmal auf start.bat
            assert app._zeigen_oder_uebernehmen() is None
    from imgsortsearch import server

    def kaputt(self):
        raise RuntimeError("kaputt")
    monkeypatch.setattr(server.Zustand, "__init__", kaputt)
    monkeypatch.setattr(app, "fehler_melden", melden)
    monkeypatch.setattr(sys, "argv", ["imgsortsearch"])
    assert app.starten() == 1
    assert "konnte nicht starten" in gemeldet[0] and "noch offen" in gemeldet[1]


# ---------------------------------------------------------------- Modelle

def test_beschaedigtes_gesichtsmodell_wird_neu_geladen(heim, monkeypatch):
    pytest.importorskip("onnxruntime")
    onnx = pytest.importorskip("onnx")
    pytest.importorskip("cv2")
    from onnx import TensorProto, helper
    x, y = (helper.make_tensor_value_info(n, TensorProto.FLOAT, [1]) for n in "xy")
    m = helper.make_model(helper.make_graph([helper.make_node("Identity", ["x"], ["y"])], "g", [x], [y]),
                          opset_imports=[helper.make_opsetid("", 13)], ir_version=8)
    ordner = modelle.modell_ordner() / "buffalo_l"
    ordner.mkdir()
    for n in modelle.GESICHT_DATEIEN:
        (ordner / n).write_bytes(bytes(5000))
    geladen = []

    def laden(urls, ziel, stopp=None):
        import zipfile
        geladen.append(ziel)
        with zipfile.ZipFile(ziel, "w") as z:
            for n in modelle.GESICHT_DATEIEN:
                z.writestr(n, m.SerializeToString())
        return ziel
    monkeypatch.setattr(modelle, "lade_datei", laden)
    assert modelle.GesichtsModell().det_in == "x"
    assert len(geladen) == 1
    onnx.checker.check_model(onnx.load(str(ordner / modelle.GESICHT_DATEIEN[0])))


def test_download_mit_falschem_inhalt_wird_verworfen(heim, monkeypatch):
    richtig, falsch = b"a" * 50, b"a" * 30 + bytes(20)
    inhalt = [falsch, richtig]
    monkeypatch.setattr(modelle, "_teil_laden", lambda url, teil, *a, **k: teil.write_bytes(inhalt.pop(0)))
    d, ziel = modelle.ModellDownload(), modelle.modell_ordner() / "model.safetensors"
    summe = hashlib.sha256(richtig).hexdigest()
    with pytest.raises(RuntimeError, match="beschädigt"):
        d._datei_laden("u", ziel, 50, 0, summe)
    assert not list(ziel.parent.iterdir())  # auch kein Teil, der fortgesetzt würde
    d._datei_laden("u", ziel, 50, 0, summe)
    assert ziel.read_bytes() == richtig


# ---------------------------------------------------------------- update.ps1

def _git(ordner, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=ordner, check=True, capture_output=True)


@pytest.mark.skipif(not shutil.which("pwsh"), reason="PowerShell fehlt")
def test_update_ersetzt_genullte_dateien(tmp_path, monkeypatch):
    """Nach einem Stromausfall: Datei voller Nullen, Größe und Zeit wie vorher. git hielt sie für unverändert."""
    quelle, prog, bin_ = tmp_path / "quelle", tmp_path / "prog", tmp_path / "bin"
    for p in (quelle / "imgsortsearch", prog, bin_, tmp_path / "home"):
        p.mkdir(parents=True)
    (bin_ / "git.exe").symlink_to(shutil.which("git"))
    (bin_ / "powershell").write_text('#!/bin/sh\necho "AUFRUF $*"\n')
    (bin_ / "powershell").chmod(0o755)
    for n in ("update.ps1", "install.ps1", ".gitignore"):
        shutil.copy(WURZEL / n, quelle)
    (quelle / "imgsortsearch" / "app.py").write_text("print('hallo')\n")
    _git(quelle, "init", "-q", "-b", "main")
    _git(quelle, "add", "-A")
    _git(quelle, "commit", "-qm", "eins")
    shutil.copy(WURZEL / "update.ps1", prog)
    umg = dict(os.environ, HOME=str(tmp_path / "home"), PATH=f"{bin_}{os.pathsep}{os.environ['PATH']}",
               DOTNET_SYSTEM_GLOBALIZATION_INVARIANT="1")
    for k, w in ((f"url.{quelle}.insteadOf", "https://github.com/nambolo/ImgSortSearch.git"),
                 ("core.trustctime", "false")):  # wie unter Windows, dort ist es die Zeit des Anlegens
        subprocess.run(["git", "config", "--global", k, w], env=umg, check=True)

    def update():
        return subprocess.run(["pwsh", "-NoProfile", "-File", str(prog / "update.ps1")], env=umg, input="\n", text=True,
                              capture_output=True, timeout=100).stdout
    assert "Aktualisiert auf" in update()
    datei = prog / "imgsortsearch" / "app.py"
    alt = datei.stat().st_mtime_ns - 5_000_000_000
    os.utime(datei, ns=(alt, alt))
    assert "Schon auf dem neuesten Stand" in update()
    datei.write_bytes(bytes(datei.stat().st_size))
    os.utime(datei, ns=(alt, alt))
    # und die gemerkte Grafikkarten-Wahl ist leer: install.ps1 lehnte sie ab
    (prog / "umgebung" / "venv" / "Scripts").mkdir(parents=True)
    (prog / "umgebung" / "venv" / "Scripts" / "python.exe").touch()
    (prog / "umgebung" / "beschleunigung-wunsch.txt").touch()
    (prog / "umgebung" / "beschleunigung.txt").write_text("directml")
    aus = update()
    assert datei.read_text() == "print('hallo')\n"
    assert "install.ps1 -OhneModelle" in aus and "-Beschleunigung directml" in aus and "Update abgeschlossen" in aus
