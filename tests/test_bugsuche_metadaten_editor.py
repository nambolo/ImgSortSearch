"""Bugsuche Oberfläche 7 (2026-12-19): Metadaten-Editor (mehrfach bearbeiten, ungültige Werte)."""
import errno
import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from conftest import mache_bild
from imgsortsearch import metabearbeiten, sortieren

braucht_exiftool = pytest.mark.skipif(not shutil.which("exiftool"), reason="exiftool fehlt")


def sha(p: Path) -> str:
    return hashlib.sha1(p.read_bytes()).hexdigest()


def lies(p: Path, feld: str):
    out = subprocess.run(["exiftool", "-json", "-G1", f"-{feld}", str(p)], capture_output=True, check=True).stdout
    return json.loads(out)[0].get(feld)


@pytest.fixture
def exif():
    e = sortieren._Exiftool()
    yield e
    e.schliessen()


@braucht_exiftool
def test_zweite_bearbeitung_einzeln_rueckgaengig(tmp_path, exif):
    """Rückgängig der zweiten Bearbeitung nahm früher auch die erste zurück (gemeinsame Sicherung _original)."""
    p = mache_bild(tmp_path / "bilder" / "a.jpg", "SM-A546B", "2024:03:01 10:00:00")
    prot = tmp_path / "prot"
    vorher = sha(p)
    e1 = metabearbeiten.schreiben(p, [{"schluessel": "XMP-dc:Title", "wert": "Erster"}], prot, 1, exif)
    stand1 = sha(p)
    e2 = metabearbeiten.schreiben(p, [{"schluessel": "XMP-dc:Title", "wert": "Zweiter"}], prot, 1, exif)
    assert e1["protokoll"] and e2["protokoll"] and e1["protokoll"] != e2["protokoll"]
    assert lies(p, "XMP-dc:Title") == "Zweiter"
    # erst die ältere: übersprungen, die neuere Änderung bleibt
    r = sortieren.rueckgaengig(Path(e1["protokoll"]), echt=True)
    assert r["probleme"] and lies(p, "XMP-dc:Title") == "Zweiter"
    # die neuere: nur sie wird zurückgenommen
    r = sortieren.rueckgaengig(Path(e2["protokoll"]), echt=True)
    assert not r["probleme"] and r["anzahl"] == 1
    assert sha(p) == stand1 and lies(p, "XMP-dc:Title") == "Erster"
    assert not Path(e2["protokoll"]).with_suffix(".sicherungen").exists()  # Zwischensicherung verbraucht
    # danach die ältere: zurück zum Original
    r = sortieren.rueckgaengig(Path(e1["protokoll"]), echt=True)
    assert not r["probleme"] and r["anzahl"] == 1
    assert sha(p) == vorher and not Path(str(p) + "_original").exists()


@braucht_exiftool
def test_ungueltiger_wert_gilt_nicht_als_gespeichert(tmp_path, exif):
    p = mache_bild(tmp_path / "a.jpg", "SM-A546B", "2024:03:01 10:00:00")
    vorher = sha(p)
    e = metabearbeiten.schreiben(p, [{"schluessel": "ExifIFD:DateTimeOriginal", "wert": "kaputt"}],
                                 tmp_path / "prot", 1, exif)
    assert e["protokoll"] is None and any("date" in w.lower() for w in e["warnungen"])
    assert sha(p) == vorher and not Path(str(p) + "_original").exists()
    # auch bei schon vorhandener eigener Sicherung bleibt keine Zwischensicherung liegen
    e1 = metabearbeiten.schreiben(p, [{"schluessel": "XMP-dc:Title", "wert": "T"}], tmp_path / "prot", 1, exif)
    assert e1["protokoll"]
    e2 = metabearbeiten.schreiben(p, [{"schluessel": "ExifIFD:DateTimeOriginal", "wert": "kaputt"}],
                                  tmp_path / "prot", 1, exif)
    assert e2["protokoll"] is None
    assert not list((tmp_path / "prot").glob("*.sicherungen"))


@braucht_exiftool
def test_ohne_iptc_feld_keine_iptc_eintraege(tmp_path, exif):
    p = mache_bild(tmp_path / "a.jpg", "SM-A546B", "2024:03:01 10:00:00")
    metabearbeiten.schreiben(p, [{"schluessel": "XMP-dc:Title", "wert": "T"}], tmp_path / "prot", 1, exif)
    out = subprocess.run(["exiftool", "-json", "-IPTC:all", str(p)], capture_output=True, check=True).stdout
    assert not [k for k in json.loads(out)[0] if k != "SourceFile"]
    metabearbeiten.schreiben(p, [{"schluessel": "IPTC:Caption-Abstract", "wert": "Grüße"}], tmp_path / "prot", 1, exif)
    assert lies(p, "IPTC:Caption-Abstract") == "Grüße"


def test_zurueckholen_ueber_laufwerke(tmp_path, monkeypatch):
    """Zwischensicherung beim Protokoll (anderes Laufwerk als das Bild): kopieren statt umbenennen."""
    ziel, sich = tmp_path / "bild.jpg", tmp_path / "prot" / "bild.jpg"
    sich.parent.mkdir()
    ziel.write_bytes(b"neu")
    sich.write_bytes(b"alt")
    echt, gescheitert = os.replace, []

    def replace(von, target):
        if von == sich:
            gescheitert.append(1)
            raise OSError(errno.EXDEV, os.strerror(errno.EXDEV))
        return echt(von, target)
    monkeypatch.setattr(os, "replace", replace)
    sortieren._zurueckholen(sich, ziel)
    assert gescheitert
    assert ziel.read_bytes() == b"alt" and not sich.exists()
    assert not list(tmp_path.glob("*.imgsortsearch-zurueck"))
