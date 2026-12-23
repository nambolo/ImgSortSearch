"""Bugsuche Einlesen/Indexlauf/Analyse, Runde 8: PNG mit viel Text, Zielordner außerhalb der Quellen, Ausschalten im Lauf."""
import os
import shutil
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, PngImagePlugin

from imgsortsearch import dateipruefung, metadata, modelle
from conftest import FakeOCR, mache_bild

braucht_exiftool = pytest.mark.skipif(not shutil.which("exiftool"), reason="exiftool fehlt")


def _lauf(z):
    assert z.indexer.starten()
    z.indexer._thread.join(60)
    assert z.indexer.status["phase"] == "fertig", z.indexer.status


def _zeile(z, pfad):
    return z.db.eins("SELECT * FROM bilder WHERE pfad=?", (str(pfad),))


# ------------------------------------------------------------------ Bilder öffnen

def _png_mit_viel_text(pfad: Path) -> Path:
    info = PngImagePlugin.PngInfo()
    info.add_itxt("XML:com.adobe.xmp", "x" * 3_000_000, zip=True)
    Image.new("RGB", (60, 40), (20, 220, 20)).save(pfad, pnginfo=info)
    return pfad


def test_png_mit_viel_text_ist_nicht_kaputt(tmp_path):
    p = _png_mit_viel_text(tmp_path / "photoshop.png")
    assert modelle.bild_laden(p).size == (60, 40)
    assert dateipruefung.pruefen(p)["befund"] == "ok"


def test_frueher_als_kaputt_gemeldetes_png_wird_nachgeholt(zustand):
    p = _png_mit_viel_text(Path(zustand.e["quellen"][0]) / "photoshop.png")
    _lauf(zustand)
    i = _zeile(zustand, p)["id"]
    with zustand.db.verbindung() as v:  # Stand einer früheren Version
        v.execute("DELETE FROM meta WHERE schluessel='png_text_nochmal'")
        v.execute("UPDATE bilder SET fehler=?, schritt_clip=0 WHERE id=?", (f"{modelle.KEINE_VORSCHAU} {p.name}", i))
        v.execute("INSERT INTO dateipruefung (bild_id, befund, detail) VALUES (?, 'defekt', "
                  "'ValueError: Decompressed data too large for PngImagePlugin.MAX_TEXT_CHUNK')", (i,))
    _lauf(zustand)
    r = _zeile(zustand, p)
    assert r["fehler"] is None and r["schritt_clip"] == 1
    assert zustand.db.eins("SELECT 1 FROM dateipruefung WHERE bild_id=?", (i,)) is None


@braucht_exiftool
def test_jpeg_mit_raw_endung(tmp_path):
    Image.new("RGB", (60, 40), (20, 220, 20)).save(tmp_path / "a.dng", "JPEG")
    assert modelle.bild_laden(tmp_path / "a.dng").size == (60, 40)
    (tmp_path / "b.dng").write_bytes(b"kein Bild")
    with pytest.raises(ValueError, match=modelle.KEINE_VORSCHAU):
        modelle.bild_laden(tmp_path / "b.dng")


def test_messbild_mit_luecken_und_negativen_werten(tmp_path):
    a = np.linspace(-10, 10, 64 * 48, dtype=np.float32).reshape(48, 64)
    a[0, 0] = np.nan
    Image.fromarray(a).save(tmp_path / "waerme.tif")
    g = np.asarray(modelle.bild_laden(tmp_path / "waerme.tif"))
    assert g.min() == 0 and g.max() == 255 and 120 < g.mean() < 135


def test_nullpunkt_des_dateisystems_ist_kein_datum(tmp_path):
    p = mache_bild(tmp_path / "aus-zip.jpg")
    t = metadata.datetime(1980, 1, 1).timestamp()
    os.utime(p, (t, t))
    assert metadata.lies_metadaten([p])[0].datum is None


# ------------------------------------------------------------------ Zielordner

def _einsortiert(z, heim, name="a.jpg") -> tuple[int, Path]:
    """Bild wie nach dem Sortieren mit Verschieben: im Zielordner außerhalb der Bilder-Ordner, von Hand eingeordnet."""
    ziel = heim / "Sortiert"
    neu = ziel / "Arbeit" / name
    neu.parent.mkdir(parents=True, exist_ok=True)
    alt = Path(z.e["quellen"][0]) / name
    i = _zeile(z, alt)["id"]
    os.rename(alt, neu)
    with z.db.verbindung() as v:
        v.execute("UPDATE bilder SET pfad=?, kategorie_manuell='Arbeit' WHERE id=?", (str(neu), i))
    z.e.aktualisieren({"sortieren": {"ziel": str(ziel)}})
    return i, neu


def test_im_zielordner_geloeschtes_bild_faellt_aus_dem_index(zustand, heim):
    _lauf(zustand)
    i, a = _einsortiert(zustand, heim)
    j, b = _einsortiert(zustand, heim, "b.jpg")
    mache_bild(heim / "Sortiert" / "fremd.jpg")
    _lauf(zustand)
    assert _zeile(zustand, a)["id"] == i  # unverändert da
    a.unlink()
    _lauf(zustand)
    assert _zeile(zustand, a) is None and _zeile(zustand, b)["id"] == j
    assert _zeile(zustand, heim / "Sortiert" / "fremd.jpg") is None  # nichts Neues von dort


def test_abgezogener_zielordner_traegt_nichts_aus(zustand, heim):
    _lauf(zustand)
    _, a = _einsortiert(zustand, heim)
    os.rename(heim / "Sortiert", heim / "weg")
    _lauf(zustand)
    assert _zeile(zustand, a) is not None


def test_im_zielordner_verschobenes_und_geaendertes_bild(zustand, heim):
    _lauf(zustand)
    i, a = _einsortiert(zustand, heim)
    j, b = _einsortiert(zustand, heim, "b.jpg")
    neu = heim / "Sortiert" / "Projekt" / "a.jpg"
    neu.parent.mkdir()
    os.rename(a, neu)
    mache_bild(b, "Neue Kamera", farbe=(20, 20, 220), groesse=(900, 500))
    _lauf(zustand)
    r = _zeile(zustand, neu)
    assert (r["id"], r["kategorie_manuell"], r["schritt_clip"]) == (i, "Arbeit", 1)
    assert _zeile(zustand, b)["breite"] == 900


def test_von_hand_in_den_zielordner_innerhalb_der_quelle_gezogen(zustand):
    q = Path(zustand.e["quellen"][0])
    zustand.e.aktualisieren({"sortieren": {"ziel": str(q / "Sortiert")}})
    _lauf(zustand)
    i = _zeile(zustand, q / "c.jpg")["id"]
    neu = q / "Sortiert" / "Privat" / "c.jpg"
    neu.parent.mkdir(parents=True)
    os.rename(q / "c.jpg", neu)
    mache_bild(q / "Sortiert" / "kopie.jpg")
    _lauf(zustand)
    assert _zeile(zustand, neu)["id"] == i
    assert _zeile(zustand, q / "Sortiert" / "kopie.jpg") is None


# ------------------------------------------------------------------ Ausschalten während des Laufs

def test_schritt_waehrend_des_laufs_ausgeschaltet(zustand):
    q = Path(zustand.e["quellen"][0])
    for n in range(30):
        mache_bild(q / f"x{n:02d}.png", groesse=(50 + n, 40))
    zustand.e.aktualisieren({"clip": {"stapel": 2}, "ocr": {"modus": "alle"}})
    gelesen = []

    class Ocr(FakeOCR):
        def lesen(self, img):
            gelesen.append(1)
            if len(gelesen) == 3:
                zustand.e.aktualisieren({"ocr": {"modus": "aus"}})
            return "Text"
    zustand.m._ocr = Ocr()
    _lauf(zustand)
    assert len(gelesen) < 15
    assert zustand.db.eins("SELECT COUNT(*) FROM bilder WHERE schritt_clip=0 OR schritt_gesichter=0")[0] == 0


@pytest.mark.parametrize("aenderung, erwartet", [({"aktiv": False}, None), ({"stufe": "detailliert"}, "detailliert")])
def test_ausfuehrliche_beschreibung_waehrend_des_laufs_geaendert(zustand, monkeypatch, aenderung, erwartet):
    zustand.e.aktualisieren({"beschreibung": {"ausfuehrlich": {"aktiv": True, "stapel": 1}}})
    stufen = []

    class Besch:
        geraet_name = "Test"

        def beschreiben(self, bilder):
            stufen.append(zustand.e["beschreibung"]["ausfuehrlich"]["stufe"])
            if len(stufen) == 1:
                zustand.e.aktualisieren({"beschreibung": {"ausfuehrlich": aenderung}})
            return [("Ein Hund.", "A dog.", ["Ein Hund."]) for _ in bilder]
    monkeypatch.setattr(modelle, "ausfuehrlich_vorhanden", lambda m: True)
    monkeypatch.setattr(zustand.m, "ausfuehrlich", lambda: Besch())
    _lauf(zustand)
    fertig = [r[0] for r in zustand.db.abfrage("SELECT beschreibung_lang_modell FROM bilder WHERE schritt_lang=1")]
    assert len(fertig) == (1 if erwartet is None else 5)
    if erwartet:
        assert sum(k.endswith("/detailliert") for k in fertig) == 4
