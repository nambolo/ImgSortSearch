"""Bugsuche Backend 7 (2026-12-19): Sortieren/Rückgängig, Aussortieren, Programmende."""
import errno
import os
import threading
import time
from datetime import datetime
from pathlib import Path

import pytest

from imgsortsearch import app, dubletten, sortieren
from imgsortsearch.datenbank import Datenbank

from conftest import mache_bild


def _auftrag(p, kat="Privat"):
    return sortieren.Auftrag(pfad=p, kategorie=kat, datum=datetime(2024, 5, 1, 10), kamera="", tags=["Strand"],
                             personen=[])


# ---------------------------------------------------------------- Zielordner in einem Bilder-Ordner

@pytest.mark.parametrize("tags", ["keine", "sidecar", "einbetten"])
def test_kopieren_ziel_im_bilderordner_kopiert_kopien_nicht_noch_einmal(tmp_path, tags):
    """Der Zielordner liegt in einem Bilder-Ordner: beim zweiten Lauf stehen die Kopien selbst im Index.
    Früher endete jede mit „Ziel inzwischen belegt“ (bzw. mit Umbenennen entstanden Kopien von Kopien)."""
    if tags == "einbetten" and not sortieren.shutil.which("exiftool"):
        pytest.skip("exiftool fehlt")
    q = mache_bild(tmp_path / "Bilder" / "a.jpg")
    ziel = tmp_path / "Bilder" / "Sortiert"
    s = {"ziel": str(ziel), "modus": "kopieren", "tags": tags, "ordner": "{kategorie}"}
    erg = sortieren.ausfuehren([_auftrag(q)], s, tmp_path / "prot", echt=True)
    assert erg["zaehler"]["ok"] == 1
    kopie = ziel / "Privat" / "a.jpg"
    vorher = sorted(p.name for p in (ziel / "Privat").iterdir())
    erg = sortieren.ausfuehren([_auftrag(q), _auftrag(kopie)], s, tmp_path / "prot", echt=True)
    assert erg["fehler"] == [] and erg["zaehler"]["fehler"] == 0
    assert erg["zaehler"]["duplikat"] == 2
    assert sorted(p.name for p in (ziel / "Privat").iterdir()) == vorher
    # mit Umbenennen nach dem alten Namen: keine Kopie der Kopie
    s2 = dict(s, umbenennen=True, name="neu_{original}")
    erg = sortieren.ausfuehren([_auftrag(kopie)], s2, tmp_path / "prot", echt=False)
    assert erg["zaehler"]["duplikat"] == 1 and erg["zaehler"]["ok"] == 0


def test_kopieren_ziel_gleichnamig_daneben_zaehlt_nicht_als_drin(tmp_path):
    """„D:\\Fotos sortiert“ liegt nicht in „D:\\Fotos“, nur weil der Name gleich anfängt."""
    q = mache_bild(tmp_path / "Fotos sortiert" / "a.jpg")
    assert not sortieren._liegt_in(q, tmp_path / "Fotos")
    assert sortieren._liegt_in(q, tmp_path / "Fotos sortiert")
    assert not sortieren._liegt_in(q, None)


# ---------------------------------------------------------------- Verschieben über Laufwerke

def _anderes_laufwerk(monkeypatch):
    echt = os.rename

    def rename(a, b, *args, **kw):
        raise OSError(errno.EXDEV, "Invalid cross-device link")
    monkeypatch.setattr(sortieren.os, "rename", rename)
    return echt


def test_verschieben_original_gesperrt_laesst_keine_kopie_zurueck(tmp_path, monkeypatch):
    """Anderes Laufwerk, Original in einem Bildbetrachter offen (lässt sich nicht löschen): früher blieb die
    Kopie im Ziel liegen, ohne Eintrag im Protokoll, sodass Rückgängig sie nie wegräumte."""
    q = mache_bild(tmp_path / "q" / "a.jpg")
    inhalt = q.read_bytes()
    _anderes_laufwerk(monkeypatch)
    echt_unlink = os.unlink

    def unlink(p, *args, **kw):
        if Path(p) == q:
            raise PermissionError(errno.EACCES, "Der Prozess kann nicht auf die Datei zugreifen")
        return echt_unlink(p, *args, **kw)
    monkeypatch.setattr(sortieren.os, "unlink", unlink)
    ziel = tmp_path / "z"
    s = {"ziel": str(ziel), "modus": "verschieben", "tags": "keine", "ordner": "{kategorie}"}
    erg = sortieren.ausfuehren([_auftrag(q)], s, tmp_path / "prot", echt=True)
    assert erg["zaehler"]["fehler"] == 1
    assert q.read_bytes() == inhalt
    assert not (ziel / "Privat" / "a.jpg").exists()
    assert not list((ziel / "Privat").glob("*" + sortieren.TEIL_ENDUNG))


def test_verschieben_ueber_laufwerke_und_zurueck(tmp_path, monkeypatch):
    q = mache_bild(tmp_path / "q" / "a.jpg")
    inhalt, mtime = q.read_bytes(), q.stat().st_mtime_ns
    _anderes_laufwerk(monkeypatch)
    s = {"ziel": str(tmp_path / "z"), "modus": "verschieben", "tags": "keine", "ordner": "{kategorie}"}
    erg = sortieren.ausfuehren([_auftrag(q)], s, tmp_path / "prot", echt=True)
    assert erg["zaehler"]["ok"] == 1 and not q.exists()
    neu = tmp_path / "z" / "Privat" / "a.jpg"
    assert neu.read_bytes() == inhalt and neu.stat().st_mtime_ns == mtime
    r = sortieren.rueckgaengig(Path(erg["protokoll"]), echt=True)
    assert not r["fehlgeschlagen"] and q.read_bytes() == inhalt and not neu.exists()


def test_verschieben_ueberschreibt_nie(tmp_path):
    a = mache_bild(tmp_path / "a.jpg")
    b = mache_bild(tmp_path / "b.jpg", farbe=(1, 2, 3))
    inhalt = b.read_bytes()
    with pytest.raises(FileExistsError):
        sortieren._verschieben(a, b)
    assert a.exists() and b.read_bytes() == inhalt


# ---------------------------------------------------------------- Sehr viele Bilder

def test_datenbank_grenze_wie_unter_windows(tmp_path):
    db = Datenbank(tmp_path / "i.sqlite")
    with pytest.raises(Exception):
        db.abfrage(f"SELECT 1 WHERE 1 IN ({','.join('?' * 40000)})", list(range(40000)))


def test_aussortieren_mit_mehr_als_32766_bildern(tmp_path):
    """Patricks Index hat 264.000 Bilder; ein ganzes doppeltes Backup bringt leicht über 32.766 Kopien.
    So viele Werte in einer Abfrage lehnt SQLite unter Windows ab (Fehler 500 statt Aussortieren)."""
    db = Datenbank(tmp_path / "i.sqlite")
    n = 33000
    with db.verbindung() as v:
        v.executemany("INSERT INTO bilder (id, pfad) VALUES (?, ?)",
                      [(i, str(tmp_path / "weg" / f"{i}.jpg")) for i in range(1, n + 1)])
    echt = mache_bild(tmp_path / "weg" / f"{n}.jpg")
    erg = dubletten.bereinigen(db, list(range(1, n + 1)), set(), "quarantaene", tmp_path / "Q", tmp_path / "prot")
    assert erg["erledigt"] == [n]
    assert not echt.exists()


# ---------------------------------------------------------------- Programmende

class _Z:
    def __init__(self):
        self.sortier_stop, self.dubletten_stop, self.pruef_stop = (threading.Event() for _ in range(3))
        self.sortier_status = {"laeuft": True}
        self.aussortieren_lock = threading.Lock()
        self.retten_lock = threading.Lock()
        self.beenden = threading.Event()
        self.indexer = type("I", (), {"gestoppt": 0, "stoppen": lambda s: setattr(s, "gestoppt", s.gestoppt + 1)})()
        self.db, self.gesichert = None, []
        self.sicherung = type("S", (), {"bei_bedarf": lambda s, db, sofort: self.gesichert.append(sofort)})()


def _fertiger_thread():
    t = threading.Thread(target=lambda: None)
    t.start()
    return t


class _Server:
    should_exit = False


def test_fenster_zu_wartet_aufs_aktuelle_bild(tmp_path):
    """Fenster schließen während des Sortierens: den Lauf anhalten und das aktuelle Bild fertig machen lassen,
    statt mitten im Kopieren/Verschieben abzubrechen."""
    z = _Z()

    def sortierer():
        z.sortier_stop.wait(5)
        time.sleep(0.3)  # aktuelles Bild
        z.sortier_status["laeuft"] = False
    t = threading.Thread(target=sortierer)
    t.start()
    beginn = time.monotonic()
    app._beenden(z, _Server(), _fertiger_thread())
    assert z.sortier_stop.is_set() and z.dubletten_stop.is_set() and z.pruef_stop.is_set()
    assert not z.sortier_status["laeuft"] and time.monotonic() - beginn >= 0.25
    assert z.indexer.gestoppt == 2 and z.gesichert == [True]
    t.join()


def test_fenster_zu_wartet_nicht_ewig():
    z = _Z()
    beginn = time.monotonic()
    app._beenden(z, _Server(), _fertiger_thread(), warten=0.3)
    assert time.monotonic() - beginn < 3


# ---------------------------------------------------------------- Update

def test_update_vertraut_dem_programmordner():
    """Programmordner auf einer exFAT-Platte oder von einem anderen Benutzer: ohne safe.directory verweigert
    git jeden Befehl, und das Update meldete „Download von GitHub fehlgeschlagen (Internet?)“."""
    text = (Path(__file__).parent.parent / "update.ps1").read_text("utf-8")
    pos = text.index('$env:GIT_CONFIG_KEY_0   = "safe.directory"')
    assert '$env:GIT_CONFIG_COUNT   = "1"' in text and '$env:GIT_CONFIG_VALUE_0 = "*"' in text
    assert pos < text.index("& $git ")


def test_safe_directory_ueber_umgebung_wirkt(tmp_path):
    """Die Umgebungsvariablen zählen für git wie -c (geschützte Konfiguration)."""
    import shutil
    import subprocess
    git = shutil.which("git")
    if not git or not hasattr(os, "geteuid") or os.geteuid() != 0:
        pytest.skip("braucht git und root (fremder Besitzer)")
    subprocess.run([git, "init", "-q", str(tmp_path / "r")], check=True)
    shutil.chown(tmp_path / "r", "nobody")
    for p in (tmp_path / "r").rglob("*"):
        shutil.chown(p, "nobody")
    ohne = subprocess.run([git, "-C", str(tmp_path / "r"), "status"], capture_output=True, text=True)
    assert "dubious ownership" in ohne.stderr
    env = dict(os.environ, GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="safe.directory", GIT_CONFIG_VALUE_0="*")
    mit = subprocess.run([git, "-C", str(tmp_path / "r"), "status"], capture_output=True, text=True, env=env)
    assert mit.returncode == 0, mit.stderr
