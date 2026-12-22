"""Bugsuche Oberfläche Suche 2 (2026-12-22): Metadaten-Editor (Schlagwörter, Zeilenumbrüche, Zahlen), eine Hauptkategorie."""
import shutil
import subprocess

import pytest

from conftest import mache_bild
from imgsortsearch import metabearbeiten, sortieren
from imgsortsearch.klassifizierung import einordnen

braucht_exiftool = pytest.mark.skipif(not shutil.which("exiftool"), reason="exiftool fehlt")


@pytest.fixture
def exif():
    e = sortieren._Exiftool()
    yield e
    e.schliessen()


def _feld(p, exif, schluessel):
    return next((f for f in metabearbeiten.felder(p, exif) if f["schluessel"] == schluessel), None)


@braucht_exiftool
def test_einzelnes_schlagwort_erweitern(tmp_path, exif):
    """Mit erst einem Schlagwort galt das Feld nicht als Liste: „Urlaub, Strand“ wurde ein einziges Schlagwort."""
    p = mache_bild(tmp_path / "a.jpg")
    subprocess.run(["exiftool", "-q", "-overwrite_original", "-XMP-dc:Subject=Urlaub", "-IPTC:Keywords=Urlaub", str(p)], check=True)
    for s in ("XMP-dc:Subject", "IPTC:Keywords"):
        f = _feld(p, exif, s)
        assert f["wert"] == "Urlaub" and f["liste"]
        metabearbeiten.schreiben(p, [{"schluessel": s, "wert": "Urlaub, Strand", "liste": f["liste"]}], tmp_path / "prot", 1, exif)
        assert exif.lesen_json([f"-{s}", str(p)])[s.split(":")[1]] == ["Urlaub", "Strand"]


@braucht_exiftool
def test_schlagwort_mit_komma_bleibt_eins(tmp_path, exif):
    p = mache_bild(tmp_path / "a.jpg")
    subprocess.run(["exiftool", "-q", "-overwrite_original", "-XMP-dc:Subject=Berlin, Mitte", str(p)], check=True)
    f = _feld(p, exif, "XMP-dc:Subject")
    assert f["wert"] == '"Berlin, Mitte"' and f["liste"]
    # neben anderen Schlagwörtern: früher zerfiel es beim Speichern in „Berlin“ und „Mitte“
    metabearbeiten.schreiben(p, [{"schluessel": "XMP-dc:Subject", "wert": f["wert"] + ", Urlaub", "liste": True}],
                             tmp_path / "prot", 1, exif)
    assert exif.lesen_json(["-XMP-dc:Subject", str(p)])["Subject"] == ["Berlin, Mitte", "Urlaub"]
    assert _feld(p, exif, "XMP-dc:Subject")["wert"] == '"Berlin, Mitte", Urlaub'


@pytest.mark.parametrize("eintraege", [["a", "b"], ["Berlin, Mitte", "x"], ['"Zitat"', "y"], ['5" Rohr', "z"],
                                       ['a "b", c', "ü"]])
def test_liste_hin_und_zurueck(eintraege):
    assert metabearbeiten._liste_teile(metabearbeiten._liste_text(eintraege)) == eintraege


def test_liste_von_hand_getippt():
    teile = metabearbeiten._liste_teile
    assert teile("a,b , ,c,") == ["a", "b", "c"]
    assert teile('"offen, b') == ['"offen', "b"]  # Anführungszeichen nicht geschlossen: wörtlich
    assert teile("") == []


@braucht_exiftool
def test_exif_schlagwoerter_vollstaendig(tmp_path, exif):
    """XPKeywords ist ein einziger Text: als Liste geschrieben blieb nur der letzte Eintrag übrig."""
    p = mache_bild(tmp_path / "a.jpg")
    metabearbeiten.schreiben(p, [{"schluessel": "IFD0:XPKeywords", "wert": "a, b", "liste": True}], tmp_path / "prot", 1, exif)
    assert _feld(p, exif, "IFD0:XPKeywords")["wert"] == "a, b"


@braucht_exiftool
def test_zeilenumbrueche_bleiben(tmp_path, exif):
    p = mache_bild(tmp_path / "a.jpg")
    text = 'Preis $5 @home "q" 50% &lt; C:\\neu\n\nZweite Zeile ü'
    metabearbeiten.schreiben(p, [{"schluessel": "XMP-dc:Description", "wert": text.replace("\n", "\r\n")},
                                 {"schluessel": "IPTC:Caption-Abstract", "wert": "a & b"},
                                 {"schluessel": "XMP-dc:Subject", "wert": "x & y, z", "liste": True}], tmp_path / "prot", 1, exif)
    assert _feld(p, exif, "XMP-dc:Description")["wert"] == text
    assert _feld(p, exif, "IPTC:Caption-Abstract")["wert"] == "a & b"
    assert _feld(p, exif, "XMP-dc:Subject")["wert"] == "x & y, z"


@braucht_exiftool
def test_zahl_als_text_unveraendert(tmp_path, exif):
    p = mache_bild(tmp_path / "a.jpg")
    subprocess.run(["exiftool", "-q", "-overwrite_original", "-IFD0:Software=1.10", str(p)], check=True)
    assert _feld(p, exif, "IFD0:Software")["wert"] == "1.10"


def test_eine_hauptkategorie_zaehlt_bildinhalt():
    """Mit nur einer Hauptkategorie war der Vorsprung des Bildinhalts immer 0: alles blieb „Unklar“."""
    e = {"kategorien": [{"name": "Privat"}], "inhalt": {"aktiv": True, "gewicht": 3}, "schwelle": 1.4,
         "arbeitszeit": {"aktiv": False}, "regeln": []}
    z = {"pfad": "a.jpg", "datum": None}
    assert einordnen(z, {"tags": ["Strand"], "kategorien": {"Privat": 0.98}}, e)["kategorie"] == "Privat"
    assert einordnen(z, {"tags": ["Beleg"], "kategorien": {"Privat": 0.1}}, e)["kategorie"] == "Unklar"
