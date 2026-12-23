"""Bugsuche Einlesen/Indexlauf/Analyse, Runde 11: Datum aus Dateinamen, Umlaute in Schlagwörtern, unbrauchbare Bilder."""
import os
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

import pytest

from imgsortsearch import metadata
from conftest import FakeClip, mache_bild

mit_exiftool = pytest.mark.skipif(not shutil.which("exiftool"), reason="exiftool fehlt")


def _lauf(z):
    assert z.indexer.starten()
    z.indexer._thread.join(60)
    assert z.indexer.status["phase"] == "fertig", z.indexer.status


def _schreiben(p, *argumente):
    subprocess.run(["exiftool", "-q", "-overwrite_original", *argumente, str(p)], check=True)
    os.utime(p, (1.7e9, 1.7e9))
    return p


# ------------------------------------------------------------------ Datum aus dem Dateinamen

GENAU = datetime(2023, 5, 14, 12, 34, 56)


@pytest.mark.parametrize("name, erwartet", [
    ("photo_1@14-05-2023_12-34-56.jpg", GENAU),
    ("Foto 14.05.23, 12 34 56.jpg", GENAU),
    ("Foto 14.05.23 12 34 56.jpg", GENAU),
    ("Photo 14-05-2023, 12 34 56.jpg", GENAU),
    ("2023-05-14 12 34 56.jpg", GENAU),
    ("Bildschirmfoto am 14.05.2023 um 12.34.56.png", GENAU),
    ("14.05.2023_123456.jpg", GENAU),
    ("Screenshot_2023_0514_123456.png", GENAU),
    ("Screenshot 2023-05-14 at 9.34.56 p.m..png", datetime(2023, 5, 14, 21, 34, 56)),
    ("Screenshot 2023-05-14 at 12.34.56 a.m..png", datetime(2023, 5, 14, 0, 34, 56)),
    # zwei Tage, keine Uhrzeit
    ("20230514-20230515.jpg", datetime(2023, 5, 14)),
    ("20230514_202305.jpg", datetime(2023, 5, 14, 20, 23, 5)),
    ("IMG_20230514_123456_789.jpg", GENAU),
    ("IMG_20230514123456789.jpg", GENAU),
    # Tag und Monat nicht eindeutig oder kein Datum
    ("bild 05-14-2023.jpg", None),
    ("Foto 14.13.23, 12 34 56.jpg", None),
    ("Nr 14.05.23, 12 34 56.jpg", None),
])
def test_datum_aus_dateiname(name, erwartet):
    assert metadata.datum_aus_dateiname(name) == erwartet


# ------------------------------------------------------------------ weitere Datumsangaben in der Datei

@mit_exiftool
@pytest.mark.parametrize("endung, argumente", [
    ("png", ["-PNG:CreationTime=2012:03:04 05:06:07"]),
    ("jpg", ["-XMP-exif:DateTimeDigitized=2012:03:04 05:06:07"]),
    ("jpg", ["-EXIF:ModifyDate=2012:03:04 05:06:07", "-Make=Sony"]),
])
def test_weitere_datumsangaben(tmp_path, endung, argumente):
    p = _schreiben(mache_bild(tmp_path / f"a.{endung}"), *argumente)
    info = metadata.lies_metadaten([p], exiftool=True)[0]
    assert (info.datum, info.datum_quelle) == (datetime(2012, 3, 4, 5, 6, 7), "exif")


@mit_exiftool
def test_zuletzt_geaendert_zaehlt_nur_mit_kamera_und_nach_dem_dateinamen(tmp_path):
    ohne = _schreiben(mache_bild(tmp_path / "a.jpg"), "-Make=", "-Model=", "-EXIF:ModifyDate=2012:03:04 05:06:07")
    name = _schreiben(mache_bild(tmp_path / "IMG_20230514_123456.jpg"), "-Make=Sony", "-EXIF:ModifyDate=2024:03:04 05:06:07")
    infos = metadata.lies_metadaten([ohne, name], exiftool=True)
    assert infos[0].datum_quelle == "dateidatum"
    assert (infos[1].datum, infos[1].datum_quelle) == (GENAU, "dateiname")


# ------------------------------------------------------------------ Umlaute in Schlagwörtern

@pytest.mark.parametrize("wort", ["München", "Größe", "ÄÖÜ äöü ß", "Áí", "Łódź", "日本", "Café", "Strand", "Ã"])
def test_umlaute_retten(wort):
    assert metadata.umlaute_retten(wort) == wort
    falsch = "".join(bytes([b]).decode("cp1252", "ignore") or chr(b) for b in wort.encode("utf-8"))
    assert metadata.umlaute_retten(falsch) == wort


@mit_exiftool
def test_iptc_schlagwort_in_utf8_ohne_vermerk(zustand):
    p = mache_bild(Path(zustand.e["quellen"][0]) / "iptc.jpg")
    _schreiben(p, "-charset", "iptc=latin1", "-IPTC:Keywords=MÃ¼nchen", "-XMP:Subject=München")
    _lauf(zustand)
    z = zustand.db.eins("SELECT id, schlagwoerter, suchtext FROM bilder WHERE pfad=?", (str(p),))
    assert z["schlagwoerter"] == "München" and "munchen" in z["suchtext"]

    # Index von früher: einmalig berichtigt, ohne die Datei neu zu lesen
    with zustand.db.verbindung() as v:
        v.execute("DELETE FROM meta WHERE schluessel='schlagwort_umlaute'")
        v.execute("UPDATE bilder SET schlagwoerter='MÃ¼nchen, München, Strand', suchtext='alt' WHERE id=?", (z["id"],))
    _lauf(zustand)
    z = zustand.db.eins("SELECT schlagwoerter, suchtext, schritt_clip FROM bilder WHERE id=?", (z["id"],))
    assert z["schlagwoerter"] == "München, Strand" and "munchen" in z["suchtext"]


# ------------------------------------------------------------------ Analyse

class ClipMitUnbrauchbaren(FakeClip):
    """Scheitert an allen Bildern, die genau 33 Pixel breit sind."""

    def bilder(self, bilder):
        if any(getattr(b, "width", 0) == 33 for b in bilder):
            raise RuntimeError("unbrauchbar")
        return super().bilder(bilder)


def test_zwei_unbrauchbare_bilder_brechen_nicht_jeden_lauf_ab(zustand):
    q = zustand.e["quellen"][0]
    zustand.m._clip = ClipMitUnbrauchbaren()
    for n in ("x1.jpg", "x2.jpg"):
        mache_bild(Path(q) / n, groesse=(33, 40))
    _lauf(zustand)  # der erste Lauf analysiert alle anderen
    _lauf(zustand)  # jetzt sind nur noch die beiden offen
    offen = [r["pfad"] for r in zustand.db.abfrage("SELECT pfad FROM bilder WHERE schritt_clip=0 ORDER BY pfad")]
    assert [Path(p).name for p in offen] == ["x1.jpg", "x2.jpg"]


def test_kaputtes_modell_bricht_weiter_ab(zustand):
    class Kaputt(FakeClip):
        def bilder(self, bilder):
            raise RuntimeError("Treiber")
    zustand.m._clip = Kaputt()
    assert zustand.indexer.starten()
    zustand.indexer._thread.join(60)
    assert zustand.indexer.status["phase"] == "fehler" and "Treiber" in zustand.indexer.status["meldung"]


@pytest.mark.parametrize("stapel", [0, -3])
def test_unmoegliche_stapelgroesse(zustand, stapel):
    zustand.e.werte["clip"]["stapel"] = stapel
    _lauf(zustand)
    assert not zustand.db.eins("SELECT COUNT(*) FROM bilder WHERE schritt_clip=0 AND fehler IS NULL")[0]
