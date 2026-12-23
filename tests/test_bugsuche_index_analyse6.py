"""Bugsuche Einlesen, Indexlauf und Analyse, Runde 6."""
import errno
import os
import shutil
import subprocess
import threading
from datetime import datetime
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFont

from conftest import FakeClip, mache_bild
from imgsortsearch import indexer, metadata, modelle
from imgsortsearch.klassifizierung import einordnen, regel_trifft

exiftool_noetig = pytest.mark.skipif(not shutil.which("exiftool"), reason="exiftool fehlt")


def _lauf(z):
    z.indexer.starten()
    z.indexer._thread.join(60)
    assert not z.indexer.status["laeuft"]
    assert z.indexer.status["phase"] == "fertig", z.indexer.status
    return z.indexer.status


def _sql(z, sql, *par):
    with z.db.verbindung() as v:
        v.execute(sql, par)


# ------------------------------------------------------------ Verschobene Dateien

def test_umbenannter_ordner_behaelt_namen_und_kategorien(zustand):
    q = Path(zustand.e["quellen"][0])
    mache_bild(q / "Urlaub" / "x.jpg", datum="2024:01:01 10:00:00", farbe=(20, 20, 220))
    _lauf(zustand)
    alt = dict(zustand.db.eins("SELECT id FROM bilder WHERE pfad LIKE '%x.jpg'"))["id"]
    _sql(zustand, "UPDATE bilder SET kategorie_manuell='Arbeit' WHERE id=?", alt)
    gesicht = zustand.db.eins("SELECT id FROM gesichter WHERE bild_id=?", (alt,))["id"]
    os.rename(q / "Urlaub", q / "Italien")
    gelesen = []
    echt = zustand.indexer._metadaten_lesen
    zustand.indexer._metadaten_lesen = lambda p: (gelesen.extend(p), echt(p))
    _lauf(zustand)
    r = zustand.db.eins("SELECT * FROM bilder WHERE pfad LIKE '%x.jpg'")
    assert (r["id"], r["kategorie_manuell"], r["pfad"]) == (alt, "Arbeit", str(q / "Italien" / "x.jpg"))
    assert "italien" in r["suchtext"] and "urlaub" not in r["suchtext"]
    assert zustand.db.eins("SELECT id FROM gesichter WHERE bild_id=?", (alt,))["id"] == gesicht
    assert not gelesen
    assert zustand.pfad_umzug == [(alt, str(q / "Urlaub" / "x.jpg"), str(q / "Italien" / "x.jpg"))]


def test_verschoben_nur_eindeutig(zustand):
    """Zwei gleiche Dateien: über den Ordnernamen zuordnen, sonst wie bisher neu aufnehmen statt zu raten."""
    q = Path(zustand.e["quellen"][0])
    for o in ("A", "B"):
        p = mache_bild(q / "alt" / o / "y.jpg")
        os.utime(p, (1.7e9, 1.7e9))
    _lauf(zustand)
    _sql(zustand, "UPDATE bilder SET kategorie_manuell=CASE WHEN pfad LIKE '%/A/%' THEN 'Arbeit' ELSE 'Privat' END "
                  "WHERE pfad LIKE '%y.jpg'")
    os.rename(q / "alt", q / "neu")
    _lauf(zustand)
    erg = {Path(r["pfad"]).parent.name: r["kategorie_manuell"]
           for r in zustand.db.abfrage("SELECT * FROM bilder WHERE pfad LIKE '%y.jpg'")}
    assert erg == {"A": "Arbeit", "B": "Privat"}
    os.rename(q / "neu" / "A", q / "neu" / "C")
    os.rename(q / "neu" / "B", q / "neu" / "D")
    _lauf(zustand)
    zeilen = zustand.db.abfrage("SELECT * FROM bilder WHERE pfad LIKE '%y.jpg'")
    assert len(zeilen) == 2 and all(r["kategorie_manuell"] is None for r in zeilen)


def test_ersetzte_datei_ist_nicht_verschoben(zustand):
    q = Path(zustand.e["quellen"][0])
    _lauf(zustand)
    (q / "a.jpg").unlink()
    mache_bild(q / "neu" / "a.jpg", farbe=(1, 2, 3), groesse=(90, 70))
    alt = zustand.db.eins("SELECT id FROM bilder WHERE pfad LIKE '%a.jpg'")["id"]
    _sql(zustand, "UPDATE bilder SET kategorie_manuell='Arbeit' WHERE id=?", alt)
    _lauf(zustand)
    assert zustand.db.eins("SELECT kategorie_manuell FROM bilder WHERE pfad LIKE '%a.jpg'")[0] is None


# ------------------------------------------------------------ Einlesen

def test_datei_waehrend_des_lesens_noch_geschrieben(zustand, monkeypatch):
    """Die Metadaten stammen von der halben Datei: der nächste Lauf muss sie noch einmal lesen."""
    q = Path(zustand.e["quellen"][0])
    echt = metadata.lies_metadaten

    def lesen(pfade, **kw):
        erg = echt(pfade, **kw)
        if any(p.name == "a.jpg" for p in pfade):
            mache_bild(q / "a.jpg", "SM-A546B", "2020:02:02 10:00:00", groesse=(200, 100))
            os.utime(q / "a.jpg", (1.6e9, 1.6e9))
        return erg
    monkeypatch.setattr(metadata, "lies_metadaten", lesen)
    _lauf(zustand)
    monkeypatch.setattr(metadata, "lies_metadaten", echt)
    _lauf(zustand)
    assert zustand.db.eins("SELECT datum FROM bilder WHERE pfad LIKE '%a.jpg'")[0].startswith("2020-02-02")


def test_neuer_ordner_waehrend_des_laufs(zustand, heim):
    neu = heim / "zweiter"
    mache_bild(neu / "n.jpg", farbe=(20, 220, 20))
    echt, einmal = zustand.indexer.analysieren, []

    def analysieren(schritte=None):
        if not einmal:
            einmal.append(1)
            zustand.e.aktualisieren({"quellen": [*zustand.e["quellen"], str(neu)]})
            assert not zustand.indexer.starten()
        return echt(schritte)
    zustand.indexer.analysieren = analysieren
    _lauf(zustand)
    r = zustand.db.eins("SELECT schritt_clip FROM bilder WHERE pfad LIKE '%n.jpg'")
    assert r and r["schritt_clip"] == 1


@exiftool_noetig
def test_schlagwort_mit_kommazahl(tmp_path):
    p = mache_bild(tmp_path / "k.jpg")
    subprocess.run(["exiftool", "-q", "-overwrite_original", "-XMP:Subject=1.10", "-Model=2.50", "-GPSLatitude=48.5",
                    "-GPSLatitudeRef=N", "-GPSLongitude=9.25", "-GPSLongitudeRef=W", str(p)], check=True)
    i = metadata.lies_metadaten([p], exiftool=True)[0]
    assert i.schlagwoerter == ["1.10"] and i.modell == "2.50"
    assert (type(i.gps_lat), i.gps_lat, i.gps_lon) == (float, 48.5, -9.25)


# ------------------------------------------------------------ RAW

def _exiftool_ersatz(monkeypatch, ausgabe):
    monkeypatch.setattr(modelle.shutil, "which", lambda n: "/exiftool")
    monkeypatch.setattr(modelle.subprocess, "run", ausgabe)


def test_raw_haengt_ist_voruebergehend(tmp_path, monkeypatch):
    p = tmp_path / "a.nef"
    p.write_bytes(b"x" * 100)
    aufrufe = []

    def haengt(*a, **kw):
        aufrufe.append(1)
        raise subprocess.TimeoutExpired("exiftool", 60)
    _exiftool_ersatz(monkeypatch, haengt)
    with pytest.raises(OSError) as ex:
        modelle.bild_laden(p)
    assert modelle.voruebergehend(ex.value) and len(aufrufe) == 1


def test_raw_gesperrt_ist_voruebergehend(tmp_path, monkeypatch):
    p = tmp_path / "a.nef"
    p.write_bytes(b"x" * 100)
    _exiftool_ersatz(monkeypatch, lambda *a, **kw: subprocess.CompletedProcess(a, 1, b"", b"Error opening file"))

    def gesperrt(*a, **kw):
        raise PermissionError(errno.EACCES, "gesperrt")
    monkeypatch.setattr("builtins.open", gesperrt)
    with pytest.raises(PermissionError):
        modelle.bild_laden(p)


def test_raw_pfad_geht_als_utf8_an_exiftool(tmp_path, monkeypatch):
    p = tmp_path / "Čeština 日本.nef"
    p.write_bytes(b"x" * 100)
    aufrufe = []

    def run(befehl, **kw):
        aufrufe.append((befehl, kw["input"].decode("utf-8")))
        return subprocess.CompletedProcess(befehl, 0, b"", b"")
    _exiftool_ersatz(monkeypatch, run)
    with pytest.raises(ValueError, match="Keine Vorschau"):
        modelle.bild_laden(p)
    assert all(str(p) not in b and "filename=utf8" in e and e.endswith(str(p)) for b, e in aufrufe)


@exiftool_noetig
def test_raw_nach_dem_nachladen_von_exiftool(zustand, monkeypatch):
    """Ohne exiftool gescheiterte RAW-Bilder kommen dran, sobald es da ist."""
    q = Path(zustand.e["quellen"][0])
    mache_bild(q / "vorschau.jpg", farbe=(20, 220, 20))
    mache_bild(q / "r.tif", farbe=(20, 220, 20))
    subprocess.run(["exiftool", "-q", "-overwrite_original",
                    "-DateTimeOriginal=2019:05:05 05:05:05", str(q / "r.tif")], check=True)
    os.rename(q / "r.tif", q / "r.dng")
    echt = shutil.which
    monkeypatch.setattr(shutil, "which", lambda n, *a, **k: None if n == "exiftool" else echt(n, *a, **k))
    _lauf(zustand)
    assert "nicht unterstützt" in zustand.db.eins("SELECT fehler FROM bilder WHERE pfad LIKE '%r.dng'")[0]
    monkeypatch.setattr(shutil, "which", echt)
    echt_run = subprocess.run

    def run(args, **k):  # exiftool kann hier keine Vorschau einbetten: nur diese Ausgabe ersetzen
        if b"-b" in (k.get("input") or b"").split(b"\n"):
            return subprocess.CompletedProcess(args, 0, (q / "vorschau.jpg").read_bytes())
        return echt_run(args, **k)
    monkeypatch.setattr(subprocess, "run", run)
    _lauf(zustand)
    r = zustand.db.eins("SELECT * FROM bilder WHERE pfad LIKE '%r.dng'")
    assert r["fehler"] is None and r["schritt_clip"] == 1 and r["datum"].startswith("2019-05-05")


# ------------------------------------------------------------ Grafikkarte rechnet falsch

def _clip(texte):
    m = modelle.ClipModell.__new__(modelle.ClipModell)
    m._rechen_lock, m._text_cache, m._text_cache_lock = threading.RLock(), modelle.OrderedDict(), threading.Lock()
    m.geraet, m.geraet_name, m._modelle, m._texte = "gpu", "GPU", (), lambda t: texte(m, t)
    return m


def test_textvektoren_nan_von_der_karte():
    m = _clip(lambda m, t: np.full((len(t), 4), np.nan if m.geraet != "cpu" else 0.5, np.float32))
    assert np.isfinite(m.texte(["hund"])).all()
    assert "Grafikkarte fehlgeschlagen" in m.geraet_name


def test_gespeicherte_nan_textvektoren_neu_berechnen(zustand):
    _sql(zustand, "INSERT INTO textvektoren VALUES ('hund','k',?)", np.full(32, np.nan, np.float16).tobytes())
    assert zustand.db.textvektoren(["hund"], "k") is None
    assert np.isfinite(zustand.db.textvektoren(["hund"], "k", FakeClip())).all()
    assert np.isfinite(zustand.db.textvektoren(["hund"], "k")).all()


@pytest.mark.parametrize("auf_gpu", [{"det"}, {"det", "rec"}])
def test_gesichter_nan_von_der_karte(auf_gpu):
    class Sitzung:
        def __init__(self, wert):
            self.wert = wert

        def run(self, _, eingabe):
            return [np.full(3, self.wert, np.float32)]
    m = modelle.GesichtsModell.__new__(modelle.GesichtsModell)
    m.det, m.det_in, m.rec_in, m._auf_gpu, m._dateien = Sitzung(np.nan), "x", "x", set(auf_gpu), ("d", "r")
    m.geraet_name = "DirectML"
    m._sitzung = lambda pfad: Sitzung(1.0)
    assert np.isfinite(m._ausfuehren("det", None)[0]).all()
    # auch wenn das zweite Modell auf der Karte bleibt: der nächste Lauf muss es wieder versuchen
    assert "Grafikkarte fehlgeschlagen" in m.geraet_name


# ------------------------------------------------------------ Uhrzeit unbekannt

def _e():
    return {"kategorien": [{"name": "Arbeit"}, {"name": "Privat"}], "inhalt": {}, "schwelle": 0.5,
            "arbeitszeit": {"aktiv": True, "wochentage": [1, 2, 3, 4, 5], "von": "07:30", "bis": "17:30"}}


@pytest.mark.parametrize("datum,kategorie", [
    ("2023-05-15 00:00:00", "Unklar"),   # Montag, nur der Tag bekannt
    ("2023-05-14 00:00:00", "Privat"),   # Sonntag: sicher Freizeit
    ("2023-05-15 00:00:01", "Privat"), ("2023-05-15 10:00:00", "Arbeit")])
def test_nur_der_tag_bekannt(datum, kategorie):
    z = {"datum": datum, "datum_quelle": "dateiname", "pfad": "IMG-20230515-WA0001.jpg"}
    assert einordnen(z, None, _e())["kategorie"] == kategorie


def test_regel_uhrzeit_ohne_bekannte_uhrzeit():
    z = {"datum": "2023-05-15 00:00:00", "datum_quelle": "dateiname"}
    assert not regel_trifft({"uhrzeit": "22:00-06:00"}, z)
    assert regel_trifft({"wochentage": [1]}, z)
    assert datetime.fromisoformat(z["datum"]).isoweekday() == 1


# ------------------------------------------------------------ Lange Bildschirmfotos

def _langes_bild(pfad, hoehe=9000):
    img = Image.new("RGB", (1080, hoehe), "white")
    d, f = ImageDraw.Draw(img), ImageFont.load_default(size=30)
    n = 0
    for y in range(40, hoehe - 60, 90):
        d.text((40, y), f"Nachricht {n}", fill="black", font=f)
        n += 1
    img.save(pfad)
    return img


def test_abschnitte_vollstaendig_und_zwischen_den_zeilen(tmp_path):
    img = _langes_bild(tmp_path / "lang.png")
    teile = modelle.abschnitte(img)
    assert len(teile) > 3 and sum(t.height for t in teile) == img.height
    for t in teile:  # kein Schnitt durch eine Zeile
        a = np.asarray(t.convert("L"))
        assert a[0].min() == 255 and a[-1].min() == 255
    assert np.array_equal(np.concatenate([np.asarray(t) for t in teile]), np.asarray(img))


def test_langes_bildschirmfoto_in_voller_groesse_gelesen(zustand):
    q = Path(zustand.e["quellen"][0])
    _langes_bild(q / "Screenshot_lang.png")

    class OCR:
        def __init__(self):
            self.groessen = []

        def lesen(self, img):
            self.groessen.append(img.size)
            return "Text"
        lesen_lang = modelle.OCR.lesen_lang
    zustand.m._ocr = ocr = OCR()
    _lauf(zustand)
    assert sum(1 for b, _ in ocr.groessen if b == 1080) > 3
    assert zustand.db.eins("SELECT ocr_text FROM bilder WHERE pfad LIKE '%lang.png'")[0].startswith("Text Text")


# ------------------------------------------------------------ Vorgemerkt während der ausführlichen Beschreibungen

def test_vorgemerkt_waehrend_der_beschreibungen(zustand, monkeypatch):
    monkeypatch.setattr(modelle, "ausfuehrlich_vorhanden", lambda m: True)
    zustand.e.aktualisieren({"beschreibung": {"ausfuehrlich": {"aktiv": True}}})
    n = []

    class Besch:
        geraet_name = "CPU"

        def beschreiben(self, bilder):
            n.append(len(bilder))
            if len(n) == 3:  # letzter Stapel: der Nutzer merkt zwei schon fertige Bilder vor
                _sql(zustand, "UPDATE bilder SET schritt_lang=0 WHERE pfad LIKE '%d.jpg'")
                _sql(zustand, "UPDATE bilder SET schritt_clip=0 WHERE pfad LIKE '%b.jpg'")
            return [("Hund.", "Dog.", ["Hund."]) for _ in bilder]
    monkeypatch.setattr(indexer.Modelle, "ausfuehrlich", lambda self: Besch())
    _lauf(zustand)
    assert zustand.db.eins("SELECT COUNT(*) FROM bilder WHERE schritt_lang=0 OR schritt_clip=0")[0] == 0
    assert sum(n) == 6


def test_gescheiterte_beschreibung_laedt_das_modell_nur_einmal(zustand, monkeypatch):
    monkeypatch.setattr(modelle, "ausfuehrlich_vorhanden", lambda m: True)
    zustand.e.aktualisieren({"beschreibung": {"ausfuehrlich": {"aktiv": True}}})
    geladen = []

    class Besch:
        geraet_name = "CPU"

        def beschreiben(self, bilder):
            raise RuntimeError("kaputt")

    def laden(self):
        geladen.append(1)
        return Besch()
    monkeypatch.setattr(indexer.Modelle, "ausfuehrlich", laden)
    _lauf(zustand)
    assert len(geladen) == 1
