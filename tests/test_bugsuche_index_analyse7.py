"""Bugsuche Einlesen/Indexlauf/Analyse, Runde 7: Papierkorb und eigener Datenordner im Bilder-Ordner, Datumsangaben."""
import os
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

import pytest
from PIL import Image

from imgsortsearch import indexer, metadata, sortieren
from conftest import mache_bild

braucht_exiftool = pytest.mark.skipif(not shutil.which("exiftool"), reason="exiftool fehlt")


def _lauf(z):
    assert z.indexer.starten()
    z.indexer._thread.join(60)
    assert z.indexer.status["phase"] == "fertig", z.indexer.status


def _namen(z):
    return {Path(r["pfad"]).name for r in z.db.abfrage("SELECT pfad FROM bilder")}


# ------------------------------------------------------------------ Dateisuche

@pytest.mark.parametrize("ordner", ["$RECYCLE.BIN/S-1-5-21", "$Recycle.Bin", "#recycle/Fotos", "System Volume Information"])
def test_papierkorb_nicht_einlesen(tmp_path, ordner):
    mache_bild(tmp_path / "a.jpg")
    mache_bild(tmp_path / ordner / "$RAB12CD.jpg")
    assert [p.name for p in metadata.finde_bilder(tmp_path)] == ["a.jpg"]


def test_geloeschtes_bild_kommt_nicht_aus_dem_papierkorb_zurueck(zustand):
    q = Path(zustand.e["quellen"][0])
    _lauf(zustand)
    ziel = q / "$RECYCLE.BIN" / "S-1-5-21" / "$RXYZ.jpg"
    ziel.parent.mkdir(parents=True)
    (q / "a.jpg").rename(ziel)
    _lauf(zustand)
    assert _namen(zustand) == {"b.jpg", "c.jpg", "d.jpg", "Screenshot_1.png"}


def test_eigener_datenordner_im_bilder_ordner(zustand, heim):
    """Programm liegt auf dem Laufwerk, das als Bilder-Ordner eingetragen ist: Vorschaubilder sind keine Bilder."""
    zustand.e.aktualisieren({"quellen": [str(heim)]})
    _lauf(zustand)
    assert list((heim / "daten" / "vorschau").rglob("*.jpg"))
    _lauf(zustand)
    assert _namen(zustand) == {"a.jpg", "b.jpg", "c.jpg", "d.jpg", "Screenshot_1.png"}


def test_frueher_eingelesene_vorschaubilder_fliegen_raus(zustand, heim):
    zustand.e.aktualisieren({"quellen": [str(heim)]})
    fremd = mache_bild(heim / "daten" / "vorschau" / "000" / "77.jpg")
    with zustand.db.verbindung() as v:
        v.execute("INSERT INTO bilder (pfad, groesse, mtime) VALUES (?,1,1)", (str(fremd),))
    _lauf(zustand)
    assert "77.jpg" not in _namen(zustand)


def test_python_umgebung_nicht_einlesen(tmp_path):
    mache_bild(tmp_path / "umgebung" / "Lib" / "logo.png")
    (tmp_path / "umgebung" / "pyvenv.cfg").write_text("")
    assert metadata.finde_bilder(tmp_path) == []


def test_jfif_wird_eingelesen_und_ist_jpeg(zustand):
    q = Path(zustand.e["quellen"][0])
    Image.new("RGB", (64, 48), (20, 220, 20)).save(q / "aus-dem-browser.jfif", "JPEG")
    _lauf(zustand)
    r = zustand.db.eins("SELECT * FROM bilder WHERE pfad LIKE '%.jfif'")
    assert r["schritt_clip"] == 1 and r["fehler"] is None
    assert ".jfif" in sortieren.EINBETTEN_ENDUNGEN
    assert "IPTC:Caption-Abstract" in sortieren.beschreibung_felder(Path("x.jfif"))


# ------------------------------------------------------------------ Datum

@pytest.mark.parametrize("name, erwartet", [
    ("WIN_20230514_12_34_56_Pro.jpg", datetime(2023, 5, 14, 12, 34, 56)),
    ("Screenshot 2023-05-14 at 9.34.56\u202fPM.png", datetime(2023, 5, 14, 21, 34, 56)),
    ("Screenshot 2023-05-14 at 10.34.56 PM.png", datetime(2023, 5, 14, 22, 34, 56)),
    ("Screenshot 2023-05-14 at 12.04.56 AM.png", datetime(2023, 5, 14, 0, 4, 56)),
    ("2023_05_14_12_34_56.jpg", datetime(2023, 5, 14, 12, 34, 56)),
    ("Scan 14.05.2023.jpg", datetime(2023, 5, 14)),
    ("FB_IMG_1684061234567.jpg", datetime.fromtimestamp(1684061234)),
    # wie bisher
    ("PXL_20230514_123456789.jpg", datetime(2023, 5, 14, 12, 34, 56)),
    ("IMG-20230514-WA0001.jpg", datetime(2023, 5, 14)),
    ("Bildschirmfoto 2023-05-14 um 12.34.56.png", datetime(2023, 5, 14, 12, 34, 56)),
    ("received_1684061234567890.jpg", None),
    ("1984061234567.jpg", None),  # läge in der Zukunft
    ("DSC_20191.jpg", None),
])
def test_datum_aus_dateiname(name, erwartet):
    assert metadata.datum_aus_dateiname(name) == erwartet


def test_datum_ohne_uhrzeit():
    assert metadata.parse_exif_datum("1965:07:20") == datetime(1965, 7, 20)
    assert metadata.parse_exif_datum("1965:07:20 10:11") == datetime(1965, 7, 20, 10, 11)
    assert metadata.parse_exif_datum("0000:00:00") is None


@braucht_exiftool
@pytest.mark.parametrize("feld", ["XMP-photoshop:DateCreated", "IPTC:DateCreated", "XMP-xmp:CreateDate"])
def test_eingetragenes_datum_von_scans(tmp_path, feld):
    p = mache_bild(tmp_path / "scan.jpg")
    subprocess.run(["exiftool", "-q", "-overwrite_original", f"-{feld}=1965:07:20", str(p)], check=True)
    info = metadata.lies_metadaten([p])[0]
    assert (info.datum, info.datum_quelle) == (datetime(1965, 7, 20), "exif")


def test_dateidatum_vor_1970_verliert_nicht_die_uebrigen_metadaten(tmp_path, monkeypatch):
    """Windows: datetime.fromtimestamp lehnt negative Zeiten mit OSError ab."""
    class Uhr(datetime):
        @classmethod
        def fromtimestamp(cls, t, tz=None):
            if t < 0:
                raise OSError(22, "Invalid argument")
            return super().fromtimestamp(t, tz)
    monkeypatch.setattr(metadata, "datetime", Uhr)
    p = mache_bild(tmp_path / "alt.jpg", "iPhone 13", gps=(48.1, 11.5))
    os.utime(p, (-86400 * 400,) * 2)
    info = metadata.lies_metadaten([p])[0]
    assert info.modell == "iPhone 13" and info.gps_lat and info.breite == 64
    assert info.datum is None


@braucht_exiftool
def test_datum_bei_vorhandenem_index_einmalig_nachgelesen(zustand):
    q = Path(zustand.e["quellen"][0])
    alt = mache_bild(q / "scan.jpg", datum="1965:07:20 10:00:00")
    kamera = mache_bild(q / "WIN_20230514_12_34_56_Pro.jpg")
    _lauf(zustand)
    assert zustand.db.meta(indexer.DATUM_STAND) == "fertig"
    # Stand eines Index von einer früheren Version
    with zustand.db.verbindung() as v:
        v.execute("DELETE FROM meta WHERE schluessel=?", (indexer.DATUM_STAND,))
        v.execute("UPDATE bilder SET datum='2020-01-01 00:00:00', datum_quelle='dateidatum' WHERE pfad IN (?,?)",
                  (str(alt), str(kamera)))
    _lauf(zustand)
    zeilen = {r["pfad"]: r for r in zustand.db.abfrage("SELECT * FROM bilder")}
    assert zeilen[str(alt)]["datum"] == "1965-07-20 10:00:00" and zeilen[str(alt)]["datum_quelle"] == "exif"
    assert zeilen[str(kamera)]["datum"] == "2023-05-14 12:34:56"
    assert zeilen[str(alt)]["schritt_clip"] == 1  # keine neue Analyse
    assert zustand.db.meta(indexer.DATUM_STAND) == "fertig"


@braucht_exiftool
def test_datum_nachlesen_wartet_auf_abgezogene_platte(zustand, heim):
    _lauf(zustand)
    with zustand.db.verbindung() as v:
        v.execute("DELETE FROM meta WHERE schluessel=?", (indexer.DATUM_STAND,))
    zustand.e.aktualisieren({"quellen": zustand.e["quellen"] + [str(heim / "abgezogen")]})
    _lauf(zustand)
    assert zustand.db.meta(indexer.DATUM_STAND) is None


# ------------------------------------------------------------------ Lauf

def test_neu_analysieren_waehrend_personen_zugeordnet_werden(zustand):
    """Beim Einordnen und Gruppieren Vorgemerktes blieb bis zum nächsten Lauf liegen."""
    _lauf(zustand)
    male = []

    def dazwischen():
        male.append(1)
        if len(male) == 1:
            with zustand.db.verbindung() as v:
                v.execute("UPDATE bilder SET schritt_clip=0, schritt_gesichter=0")
    zustand.indexer.nach_lauf.append(dazwischen)
    _lauf(zustand)
    assert zustand.indexer.nachzuholen() == 0
    assert len(male) == 2


def test_nichts_neues_ein_durchgang(zustand):
    male = []
    zustand.indexer.nach_lauf.append(lambda: male.append(1))
    _lauf(zustand)
    assert male == [1]
