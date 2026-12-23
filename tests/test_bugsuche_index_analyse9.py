"""Bugsuche Einlesen/Indexlauf/Analyse, Runde 9: ungewöhnliche Datumsangaben, plötzlich leerer Bilder-Ordner."""
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

import pytest

from imgsortsearch import indexer, metadata
from conftest import mache_bild

braucht_exiftool = pytest.mark.skipif(not shutil.which("exiftool"), reason="exiftool fehlt")


def _lauf(z):
    assert z.indexer.starten()
    z.indexer._thread.join(60)
    assert z.indexer.status["phase"] == "fertig", z.indexer.status


# ------------------------------------------------------------------ Datum

@pytest.mark.parametrize("text, erwartet", [
    ("2003/02/03 04:05:06", datetime(2003, 2, 3, 4, 5, 6)),
    ("2003: 2: 3  4: 5: 6", datetime(2003, 2, 3, 4, 5, 6)),
    ("2003.02.03 04.05.06", datetime(2003, 2, 3, 4, 5, 6)),
    ("2003:02:03 04:05:60", datetime(2003, 2, 3, 4, 5, 59)),
    ("2003:02:03 24:00:00", datetime(2003, 2, 3)),     # der Tag stimmt trotzdem
    ("1965:07:00 00:00:00", datetime(1965, 7, 1)),
    ("1965:00:00 00:00:00", datetime(1965, 1, 1)),
    ("1965:07", datetime(1965, 7, 1)),
    ("1965", datetime(1965, 1, 1)),
    (1965, datetime(1965, 1, 1)),                      # exiftool: bloßes Jahr als Zahl
    # wie bisher
    ("2003:02:03 04:05:06+02:00", datetime(2003, 2, 3, 4, 5, 6)),
    ("2003-02-03T04:05:06.123Z", datetime(2003, 2, 3, 4, 5, 6)),
    ("    :  :     :  :  ", None),
    ("0000:00:00 00:00:00", None),
    ("1970:01:01 00:00:00", None),
    ("2003:02:31 10:00:00", None),
    ("03.02.2003 04:05", None),
    ("9999:00:00", None),
    (0, None), (True, None), (12345678, None), ("Sommer 1965", None),
])
def test_ungewoehnliche_datumsangaben(text, erwartet):
    assert metadata.parse_exif_datum(text) == erwartet


@pytest.mark.parametrize("name, erwartet", [
    ("1965-07-20 Oma.jpg", datetime(1965, 7, 20)),
    ("Scan 20.07.1965.jpg", datetime(1965, 7, 20)),
    ("Scan_19870720.jpg", None),       # acht Ziffern: vor 1990 zu oft etwas anderes
    ("0711-1234-19.jpg", None),
])
def test_altes_datum_im_dateinamen(name, erwartet):
    assert metadata.datum_aus_dateiname(name) == erwartet


@braucht_exiftool
@pytest.mark.parametrize("angaben, erwartet", [
    # eingescannt 2019, Aufnahmedatum in Photoshop oder Lightroom eingetragen: bisher galt der Tag des Scannens
    (["-XMP-photoshop:DateCreated=1965:07:20", "-EXIF:CreateDate=2019:01:02 03:04:05"], datetime(1965, 7, 20)),
    (["-XMP-exif:DateTimeOriginal=1965", "-EXIF:CreateDate=2019:01:02 03:04:05"], datetime(1965, 1, 1)),
    # passt das genaue Datum zum ungenauen, gilt das genaue
    (["-XMP-photoshop:DateCreated=2019", "-EXIF:CreateDate=2019:01:02 03:04:05"], datetime(2019, 1, 2, 3, 4, 5)),
    (["-IPTC:DateCreated=2019:01:02", "-EXIF:CreateDate=2019:01:02 03:04:05"], datetime(2019, 1, 2, 3, 4, 5)),
    (["-XMP-photoshop:DateCreated=1965"], datetime(1965, 1, 1)),
])
def test_scan_mit_ungenauem_datum(tmp_path, angaben, erwartet):
    p = mache_bild(tmp_path / "scan.jpg")
    subprocess.run(["exiftool", "-q", "-overwrite_original", *angaben, str(p)], check=True)
    info = metadata.lies_metadaten([p])[0]
    assert (info.datum, info.datum_quelle) == (erwartet, "exif")


# ------------------------------------------------------------------ Bilder-Ordner plötzlich leer

@pytest.fixture
def nas(zustand, heim):
    """Zweiter Bilder-Ordner mit genug Bildern, eins davon von Hand eingeordnet."""
    q = heim / "nas"
    for i in range(indexer.LEER_AB):
        mache_bild(q / "2020" / f"n{i}.jpg", farbe=(20, 20, 200 + i))
    zustand.e.aktualisieren({"quellen": zustand.e["quellen"] + [str(q)]})
    _lauf(zustand)
    with zustand.db.verbindung() as v:
        v.execute("UPDATE bilder SET kategorie_manuell='Arbeit' WHERE pfad=?", (str(q / "2020" / "n0.jpg"),))
    return q


def _anzahl(z, q: Path) -> int:
    return sum(1 for r in z.db.abfrage("SELECT pfad FROM bilder") if r["pfad"].startswith(str(q)))


def test_leerer_bilder_ordner_traegt_nichts_aus(zustand, nas, heim):
    (nas / "2020").rename(heim / "abgezogen")
    (nas / "desktop.ini").write_text("")
    _lauf(zustand)
    assert _anzahl(zustand, nas) == indexer.LEER_AB
    assert any("ist leer" in f and str(nas) in f for f in zustand.indexer.status["fehler"])
    (heim / "abgezogen").rename(nas / "2020")  # wieder angesteckt
    _lauf(zustand)
    assert zustand.indexer.status["fehler"] == []
    r = zustand.db.eins("SELECT kategorie_manuell FROM bilder WHERE pfad=?", (str(nas / "2020" / "n0.jpg"),))
    assert r["kategorie_manuell"] == "Arbeit"


def test_wirklich_geloeschte_bilder_werden_weiter_ausgetragen(zustand, nas):
    for i in range(1, indexer.LEER_AB):  # nicht leer: eins ist noch da
        (nas / "2020" / f"n{i}.jpg").unlink()
    _lauf(zustand)
    assert _anzahl(zustand, nas) == 1


def test_leerer_ordner_in_einem_anderen_bilder_ordner(zustand, nas, heim):
    """Der Ordner darüber ist eingetragen und nicht leer: dann fehlen die Bilder wirklich."""
    zustand.e.aktualisieren({"quellen": [str(heim), str(nas)]})
    shutil.rmtree(nas / "2020")
    _lauf(zustand)
    assert _anzahl(zustand, nas) == 0


def test_alles_in_einen_anderen_bilder_ordner_verschoben(zustand, nas):
    ziel = Path(zustand.e["quellen"][0]) / "2020"
    (nas / "2020").rename(ziel)
    _lauf(zustand)
    assert _anzahl(zustand, nas) == 0 and _anzahl(zustand, ziel) == indexer.LEER_AB
    assert zustand.db.eins("SELECT kategorie_manuell FROM bilder WHERE pfad=?",
                           (str(ziel / "n0.jpg"),))["kategorie_manuell"] == "Arbeit"
