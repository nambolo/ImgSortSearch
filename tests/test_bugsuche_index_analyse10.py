"""Bugsuche Einlesen/Indexlauf/Analyse, Runde 10: extrem schmale Bilder, Datum in der Zukunft, beschädigte Dateien."""
import errno
import os
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from imgsortsearch import metadata, modelle
from conftest import mache_bild


def _lauf(z):
    assert z.indexer.starten()
    z.indexer._thread.join(60)
    assert z.indexer.status["phase"] == "fertig", z.indexer.status


# ------------------------------------------------------------------ extrem schmale Bilder

@pytest.fixture
def ocr():
    o = modelle.OCR.__new__(modelle.OCR)
    o.backend, o._auto, o.groessen = "rapidocr", True, []

    def rapid(arr):
        o.groessen.append(arr.shape[:2])
        return [[None, "Text", 1.0]], None
    o._rapid = rapid
    return o


@pytest.mark.parametrize("groesse", [(2000, 1), (1, 2000), (2000, 7), (5, 2000), (2000, 12), (1, 1)])
def test_trennlinie_kommt_nicht_in_die_texterkennung(ocr, groesse):
    assert ocr.lesen(Image.new("RGB", groesse)) == ""
    assert not ocr.groessen


def test_hohes_schmales_bild_bekommt_einen_rand(ocr):
    """RapidOCR vergrößert die kurze Seite auf 736 Pixel, aus 20x2000 wurden 736x73600 (viele GB)."""
    assert ocr.lesen(Image.new("RGB", (20, 2000))) == "Text"
    assert ocr.groessen == [(2000, 500)]


@pytest.mark.parametrize("groesse", [(2000, 40), (500, 2000), (640, 480), (30, 20)])
def test_andere_bilder_unveraendert_in_die_texterkennung(ocr, groesse):
    ocr.lesen(Image.new("RGB", groesse))
    assert ocr.groessen == [groesse[::-1]]


@pytest.mark.parametrize("groesse, erwartet", [((2000, 1), (4, 1)), ((3, 2000), (3, 12)), ((2000, 200), (2000, 200))])
def test_bildmodell_bekommt_bei_trennlinien_nur_die_mitte(groesse, erwartet):
    clip = SimpleNamespace(preprocess=lambda b: b.size)
    assert modelle.ClipModell.vorbereiten(clip, Image.new("RGB", groesse)) == erwartet


# ------------------------------------------------------------------ Datum in der Zukunft

def test_datum_in_ferner_zukunft_gilt_nicht():
    jahr = datetime.now().year
    assert metadata.parse_exif_datum("2099:01:01 12:00:00") is None
    assert metadata.parse_exif_datum(f"{jahr + 1}:01:01 12:00:00") == datetime(jahr + 1, 1, 1, 12)
    assert metadata._bestes_datum(["2099:01:01 12:00:00", "2020:05:06 07:08:09"]) == datetime(2020, 5, 6, 7, 8, 9)
    assert metadata._aus_zeitstempel(datetime(2107, 12, 31).timestamp()) is None


def test_frueher_uebernommenes_zukunftsdatum_wird_berichtigt(zustand, heim):
    p = mache_bild(heim / "backup" / "IMG_20200506_070809.jpg", "iPhone 13", "2099:01:01 12:00:00")
    os.utime(p, (1_600_000_000, 1_600_000_000))
    _lauf(zustand)
    zeile = lambda: zustand.db.eins("SELECT datum, datum_quelle FROM bilder WHERE pfad=?", (str(p),))  # noqa: E731
    assert tuple(zeile()) == ("2020-05-06 07:08:09", "dateiname")
    with zustand.db.verbindung() as v:  # Stand einer früheren Fassung
        v.execute("UPDATE bilder SET datum='2099-01-01 12:00:00', datum_quelle='exif' WHERE pfad=?", (str(p),))
    _lauf(zustand)
    assert tuple(zeile()) == ("2020-05-06 07:08:09", "dateiname")


# ------------------------------------------------------------------ beschädigte Dateien

@pytest.fixture
def einval(monkeypatch):
    """Öffnen scheitert wie bei einer beschädigten Datei, deren Angaben an eine unmögliche Stelle zeigen."""
    def auf(pfad, *a, **k):
        raise OSError(errno.EINVAL, "Invalid argument")
    monkeypatch.setattr(modelle.Image, "open", auf)


def test_beschaedigte_datei_gilt_nicht_als_gesperrt(tmp_path, einval):
    p = mache_bild_roh(tmp_path / "a.jpg")
    with pytest.raises(ValueError):
        modelle.bild_laden(p)


def test_laufwerk_das_nicht_will_gilt_weiter_als_voruebergehend(tmp_path, einval, monkeypatch):
    p = mache_bild_roh(tmp_path / "a.jpg")
    monkeypatch.setattr(modelle, "_ganz_lesbar", lambda pfad: False)
    with pytest.raises(OSError) as ex:
        modelle.bild_laden(p)
    assert modelle.voruebergehend(ex.value)


def mache_bild_roh(p: Path) -> Path:
    p.write_bytes(b"\xff\xd8 kein Bild")
    return p


@pytest.mark.parametrize("wert, erwartet", [(4000, 4000), ("Canon", None), ("8 8 8", None), ("", None), (0, None),
                                            (4278190144, None), (None, None)])
def test_breite_ist_immer_eine_zahl(wert, erwartet):
    info = metadata.BildInfo(pfad=Path("a.jpg"))
    metadata._aus_exiftool(info, {"ImageWidth": wert, "ImageHeight": 3000})
    assert (info.breite, info.hoehe) == (erwartet, 3000)


# ------------------------------------------------------------------ Texterkennung mitten im Lauf umgestellt

@pytest.mark.parametrize("vorher, waehrend", [("text_bilder", "alle"), ("alle", "aus")])
def test_texterkennung_im_lauf_umgestellt(zustand, heim, monkeypatch, vorher, waehrend):
    """Der gerade laufende Stapel hakte seine Bilder nach der alten Einstellung ab, sie wurden nie mehr gelesen."""
    from fastapi.testclient import TestClient
    from imgsortsearch import indexer
    from imgsortsearch.server import erstelle_app
    c = TestClient(erstelle_app(zustand), headers={"x-imgsortsearch": "1"})

    def stelle(modus):
        assert c.post("/api/einstellungen", json={"ocr": {"modus": modus}}).status_code == 200
    stelle(vorher)
    gelesen = []
    zustand.m._ocr = SimpleNamespace(lesen=lambda img: gelesen.append(1) or "Text")
    umgestellt = []

    class Endungen(set):
        """Stellt genau zwischen der Entscheidung über ein Bild und dem Speichern um."""
        def __contains__(self, endung):
            if vorher == "text_bilder" and not umgestellt and endung == ".jpg":
                umgestellt.append(1)
                stelle(waehrend)
            return super().__contains__(endung)
    monkeypatch.setattr(indexer, "TEXT_ENDUNGEN", Endungen(indexer.TEXT_ENDUNGEN))
    text_stapel = indexer.Indexer._text_stapel

    def stapel(self, geladen, vek_map, *a):
        if vorher == "alle" and not umgestellt:
            umgestellt.append(1)
            stelle(waehrend)
        return text_stapel(self, geladen, dict.fromkeys(vek_map, 0.0), *a)  # 0: sieht nicht nach Text aus
    monkeypatch.setattr(indexer.Indexer, "_text_stapel", stapel)
    _lauf(zustand)
    assert umgestellt
    stelle("alle")
    _lauf(zustand)
    assert [r["ocr_text"] for r in zustand.db.abfrage("SELECT ocr_text FROM bilder")] == ["Text"] * 5
