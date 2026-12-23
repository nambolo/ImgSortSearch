"""Bugsuche Einlesen/Indexlauf/Analyse, Runde 12: Ausrichtung während der Analyse, auf USB-Platten verschobene Ordner,
durchsichtige PNG ohne Alphakanal, Schlagwörter mit Leerzeichen."""
import os
import shutil
import threading
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw

from imgsortsearch import metadata, modelle
from conftest import FakeBeschreiber, FakeClip, FakeGesichter, _einheit, mache_bild

mit_exiftool = pytest.mark.skipif(not shutil.which("exiftool"), reason="exiftool fehlt")


def _lauf(z):
    assert z.indexer.starten()
    z.indexer._thread.join(60)
    assert z.indexer.status["phase"] == "fertig", z.indexer.status


# ------------------------------------------------------------------ Ausrichtung geändert, während das Bild analysiert wird

class Hochkant(FakeGesichter):
    """Ein Gesicht je Bild, seine Breite verrät die Ausrichtung des gesehenen Bildes."""

    def finde(self, img, max_kante=1600):
        return [{"x": 0, "y": 0, "w": img.width, "h": 10, "score": 0.95, "vektor": _einheit("p")}]


@mit_exiftool
def test_ausrichtung_waehrend_der_analyse_geaendert(zustand):
    from fastapi.testclient import TestClient
    from imgsortsearch.indexer import vorschau_pfad
    from imgsortsearch.server import erstelle_app

    q = Path(zustand.e["quellen"][0])
    p = mache_bild(q / "dreh.jpg", "X", "2025:01:01 10:00:00", groesse=(400, 200))
    zustand.m._gesichter = Hochkant()
    _lauf(zustand)
    bid = zustand.db.eins("SELECT id FROM bilder WHERE pfad=?", (str(p),))["id"]

    drin, weiter = threading.Event(), threading.Event()

    class Wartet(FakeClip):
        def bilder(self, bilder):
            drin.set()
            assert weiter.wait(30)
            return super().bilder(bilder)

    zustand.m._clip = Wartet()
    client = TestClient(erstelle_app(zustand), headers={"X-ImgSortSearch": "1"})
    assert client.post("/api/bilder/neu-analysieren", json={"ids": [bid]}).json()["gestartet"]
    assert drin.wait(30)  # das Bild ist schon quer geladen
    try:
        r = client.post(f"/api/bild/{bid}/metadaten",
                        json={"aenderungen": [{"schluessel": "IFD0:Orientation", "wert": "Rotate 90 CW"}]})
        assert r.status_code == 200 and r.json()["gespeichert"], r.text
    finally:
        weiter.set()
    zustand.indexer._thread.join(60)
    assert zustand.indexer.status["phase"] == "fertig", zustand.indexer.status
    g = zustand.db.eins("SELECT w, h FROM gesichter WHERE bild_id=?", (bid,))
    assert g["h"] == pytest.approx(10 / 400)  # Höhe des gedrehten Bildes, nicht 200
    with Image.open(vorschau_pfad(bid)) as v:
        assert v.height > v.width


@mit_exiftool
def test_ausrichtung_waehrend_der_ausfuehrlichen_beschreibung_geaendert(zustand, monkeypatch):
    from fastapi.testclient import TestClient
    from imgsortsearch.server import erstelle_app

    for alt in Path(zustand.e["quellen"][0]).iterdir():
        alt.unlink()
    p = mache_bild(Path(zustand.e["quellen"][0]) / "dreh.jpg", "X", "2025:01:01 10:00:00", groesse=(400, 200))
    drin, weiter = threading.Event(), threading.Event()

    class Lang:
        geraet_name = "Test"

        def beschreiben(self, bilder):
            drin.set()
            assert weiter.wait(30)
            return [(t, t, [t]) for t in ("Hoch." if b.height > b.width else "Quer." for b in bilder)]

    monkeypatch.setattr(modelle, "ausfuehrlich_vorhanden", lambda m: True)
    monkeypatch.setattr(type(zustand.m), "ausfuehrlich", lambda self: Lang())
    monkeypatch.setattr(type(zustand.m), "beschreiber", lambda self: FakeBeschreiber())
    zustand.e.aktualisieren({"beschreibung": {"ausfuehrlich": {"aktiv": True}}})
    assert zustand.indexer.starten()
    assert drin.wait(30)
    client = TestClient(erstelle_app(zustand), headers={"X-ImgSortSearch": "1"})
    bid = zustand.db.eins("SELECT id FROM bilder WHERE pfad=?", (str(p),))["id"]
    try:
        r = client.post(f"/api/bild/{bid}/metadaten",
                        json={"aenderungen": [{"schluessel": "IFD0:Orientation", "wert": "Rotate 90 CW"}]})
        assert r.status_code == 200 and r.json()["gespeichert"], r.text
    finally:
        weiter.set()
    zustand.indexer._thread.join(60)
    assert zustand.db.eins("SELECT beschreibung_lang FROM bilder WHERE id=?", (bid,))[0] == "Hoch."


# ------------------------------------------------------------------ auf eine USB-Platte verschobene Ordner

def _umziehen(z, versatz, zusaetzlich=False):
    q = Path(z.e["quellen"][0])
    p = mache_bild(q / "Urlaub" / "x.jpg", "X", "2025:01:01 10:00:00", groesse=(70, 50))
    os.utime(p, (1_700_000_001.5, 1_700_000_001.5))
    _lauf(z)
    alt = z.db.eins("SELECT id FROM bilder WHERE pfad=?", (str(p),))["id"]
    with z.db.verbindung() as v:
        v.execute("UPDATE bilder SET kategorie_manuell='Arbeit' WHERE id=?", (alt,))
    neu = q / "USB" / "Urlaub" / "x.jpg"
    neu.parent.mkdir(parents=True)
    shutil.move(p, neu)
    os.utime(neu, (1_700_000_001.5 + versatz,) * 2)
    if zusaetzlich:
        shutil.copy2(neu, neu.parent.parent / "x.jpg")
        (neu.parent.parent / "Urlaub2").mkdir()
        shutil.move(neu, neu.parent.parent / "Urlaub2" / "x.jpg")
        neu = neu.parent.parent / "Urlaub2" / "x.jpg"
    _lauf(z)
    r = z.db.eins("SELECT id, kategorie_manuell, mtime FROM bilder WHERE pfad=?", (str(neu),))
    return r["id"] == alt and r["kategorie_manuell"] == "Arbeit"


@pytest.mark.parametrize("versatz", [0, 0.5, -1.5, 2.0])  # FAT32 rundet die Zeit auf 2 Sekunden
def test_verschoben_mit_gerundeter_zeit(zustand, versatz):
    assert _umziehen(zustand, versatz)


def test_verschoben_mit_anderer_zeit_ist_neu(zustand):
    assert not _umziehen(zustand, 5)


def test_verschoben_mit_gerundeter_zeit_nur_eindeutig(zustand):
    assert not _umziehen(zustand, 0.5, zusaetzlich=True)


# ------------------------------------------------------------------ durchsichtige PNG ohne Alphakanal

@pytest.mark.parametrize("modus, grund, schrift", [("RGB", (0, 0, 0), (20, 20, 20)), ("L", 0, 20), ("1", 0, 1)])
def test_durchsichtige_farbe_wird_weiss(tmp_path, modus, grund, schrift):
    img = Image.new(modus, (200, 100), grund)
    ImageDraw.Draw(img).rectangle((10, 10, 50, 50), fill=schrift)
    img.save(tmp_path / "a.png", transparency=grund)
    a = np.asarray(modelle.bild_laden(tmp_path / "a.png"))
    assert a[-1, -1].tolist() == [255, 255, 255]
    assert a[30, 30].tolist() == ([255] * 3 if modus == "1" else [20] * 3)


# ------------------------------------------------------------------ Schlagwörter

@mit_exiftool
def test_schlagwoerter_ohne_leerzeichen_am_rand(tmp_path):
    import subprocess
    p = mache_bild(tmp_path / "a.jpg")
    subprocess.run(["exiftool", "-q", "-overwrite_original", "-XMP:Subject=  Strand ", "-XMP:Subject=Urlaub",
                    "-IPTC:Keywords=Strand", str(p)], check=True)
    assert metadata.lies_metadaten([p], exiftool=True)[0].schlagwoerter == ["Strand", "Urlaub"]


def test_zu_lange_transparenzangabe_macht_das_bild_nicht_kaputt(tmp_path):
    img = Image.new("P", (8, 8), 1)
    img.putpalette([1, 2, 3, 255, 0, 0])
    img.save(tmp_path / "a.png", transparency=b"\x00\xff" * 200)
    assert np.asarray(modelle.bild_laden(tmp_path / "a.png"))[0, 0].tolist() == [255, 0, 0]
