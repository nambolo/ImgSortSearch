"""Bugsuche Backend 9: Sortieren, Rückgängig, Dubletten, Metadaten in Dateien."""
import errno
import json
import os
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

import pytest
from PIL import Image

from imgsortsearch import dateipruefung, dubletten, metabearbeiten, sortieren
from tests.conftest import mache_bild

braucht_exiftool = pytest.mark.skipif(not shutil.which("exiftool"), reason="exiftool fehlt")


def _a(pfad, kategorie="Arbeit", **mehr):
    return sortieren.Auftrag(Path(pfad), kategorie, datetime(2024, 3, 1, 10), "Cam", [], [], bild_id=1, **mehr)


def _lauf(tmp_path, auftraege, echt=True, **s):
    e = dict({"modus": "nur_taggen", "tags": "einbetten", "umbenennen": False, "ordner": "{kategorie}"}, **s)
    return sortieren.ausfuehren(auftraege, e, tmp_path / "protokolle", echt=echt)


def _zurueck(erg):
    return sortieren.rueckgaengig(Path(erg["protokoll"]), echt=True)


def _exif(*args) -> str:
    return subprocess.run(["exiftool", *map(str, args)], capture_output=True).stdout.decode("utf-8", "replace").strip()


# ---------------------------------------------------------------- Rückgängig

@braucht_exiftool
def test_zweites_taggen_zurueck_behaelt_bearbeitung_dazwischen(tmp_path):
    p = mache_bild(tmp_path / "x.jpg")
    _lauf(tmp_path, [_a(p)])
    _exif("-overwrite_original", "-Artist=Von Hand", p)
    stand = p.read_bytes()
    erg = _lauf(tmp_path, [_a(p, "Privat")])
    assert erg["zaehler"]["ok"] == 1
    assert not _zurueck(erg)["probleme"]
    assert p.read_bytes() == stand


@braucht_exiftool
def test_taggen_nach_metadaten_editor_zurueck(tmp_path):
    p = mache_bild(tmp_path / "x.jpg")
    original = p.read_bytes()
    exif = sortieren._Exiftool()
    try:
        ed = metabearbeiten.schreiben(p, [{"schluessel": "IFD0:Artist", "wert": "Editor"}], tmp_path / "protokolle",
                                      1, exif)
    finally:
        exif.schliessen()
    stand = p.read_bytes()
    eins = _lauf(tmp_path, [_a(p)])
    zwei = _lauf(tmp_path, [_a(p, "Privat")])
    _zurueck(zwei)
    _zurueck(eins)
    assert p.read_bytes() == stand
    _zurueck(ed)
    assert p.read_bytes() == original


@braucht_exiftool
def test_sicherung_eines_anderen_bildes_mit_gleichem_namen(tmp_path):
    """Zweiter Lauf: Bild 1 zieht aus, Bild 2 zieht unter demselben Namen ein, daneben liegt noch die Sicherung
    von Bild 1. Rückgängig setzte früher den Inhalt von Bild 1 in Bild 2 ein."""
    a = mache_bild(tmp_path / "a" / "x.jpg", farbe=(200, 0, 0))
    b = mache_bild(tmp_path / "b" / "x.jpg", farbe=(0, 0, 200))
    vorher = {a: a.read_bytes(), b: b.read_bytes()}
    z, s = tmp_path / "z", {"modus": "verschieben", "ziel": str(tmp_path / "z")}
    eins = _lauf(tmp_path, [_a(a, "Arbeit"), _a(b, "Privat")], **s)
    zwei = _lauf(tmp_path, [_a(z / "Arbeit" / "x.jpg", "Unklar"), _a(z / "Privat" / "x.jpg", "Arbeit")], **s)
    assert zwei["zaehler"]["ok"] == 2
    for erg in (zwei, eins):
        assert not _zurueck(erg)["probleme"]
    assert {p: p.read_bytes() for p in vorher} == vorher


@braucht_exiftool
def test_rueckgaengig_legt_verschobenes_bild_nicht_doppelt_an(tmp_path):
    p = mache_bild(tmp_path / "q" / "x.jpg")
    original = p.read_bytes()
    eins = _lauf(tmp_path, [_a(p)])
    zwei = _lauf(tmp_path, [_a(p)], modus="verschieben", tags="keine", ziel=str(tmp_path / "z"))
    r = _zurueck(eins)
    assert not p.exists() and str(p) in r["uebersprungen"]
    assert sortieren.haengt_an(Path(zwei["protokoll"]), r["uebersprungen"]) == 1
    _zurueck(zwei)
    _zurueck(eins)
    assert p.read_bytes() == original


def test_rueckgaengig_xmp_mit_bild_weitergewandert(tmp_path):
    p = mache_bild(tmp_path / "q" / "x.jpg")
    eins = _lauf(tmp_path, [_a(p)], tags="sidecar")
    zwei = _lauf(tmp_path, [_a(p)], modus="verschieben", tags="keine", ziel=str(tmp_path / "z"))
    r = _zurueck(eins)
    assert sortieren.haengt_an(Path(zwei["protokoll"]), r["uebersprungen"]) == 1


@braucht_exiftool
def test_kopie_ohne_tags_nach_bearbeitung_bleibt(tmp_path):
    p = mache_bild(tmp_path / "x.jpg")
    p.write_bytes(p.read_bytes()[:20])  # exiftool lehnt sie ab, kopiert wird sie trotzdem
    erg = _lauf(tmp_path, [_a(p)], modus="kopieren", ziel=str(tmp_path / "z"))
    assert erg["zaehler"]["fehler"] == 1
    kopie = tmp_path / "z" / "Arbeit" / "x.jpg"
    mache_bild(kopie, farbe=(1, 2, 3))
    _zurueck(erg)
    assert kopie.exists()


def test_rueckgaengig_laufwerk_abgezogen_bleibt_offen(tmp_path, monkeypatch):
    p = mache_bild(tmp_path / "x.jpg")
    erg = _lauf(tmp_path, [_a(p)], modus="verschieben", tags="keine", ziel=str(tmp_path / "z"))
    monkeypatch.setattr(sortieren, "_laufwerk_da", lambda x: False)
    r = _zurueck(erg)
    assert r["fehlgeschlagen"] == 1 and "nicht angeschlossen" in r["probleme"][0]
    monkeypatch.undo()
    assert _zurueck(erg)["fehlgeschlagen"] == 0 and p.exists()


# ---------------------------------------------------------------- Fehler unterwegs

def _exists_mit_fehler(monkeypatch, name):
    alt = Path.exists

    def exists(self, **kw):
        if self.name == name:
            raise PermissionError(errno.EACCES, "Zugriff verweigert")
        return alt(self, **kw)

    monkeypatch.setattr(Path, "exists", exists)


def test_sortieren_datei_ohne_zugriff_haelt_lauf_nicht_auf(tmp_path, monkeypatch):
    a, b = mache_bild(tmp_path / "a.jpg"), mache_bild(tmp_path / "b.jpg", farbe=(1, 2, 3))
    _exists_mit_fehler(monkeypatch, "a.jpg")
    erg = _lauf(tmp_path, [_a(a), _a(b)], modus="verschieben", tags="keine", ziel=str(tmp_path / "z"))
    assert erg["zaehler"]["ok"] == 1 and erg["zaehler"]["fehler"] == 1


class _VolleplatteDatei:
    """Protokolldatei, die nach ``erlaubt`` Zeilen „Platte voll“ meldet."""

    def __init__(self, datei, erlaubt):
        self.datei, self.erlaubt = datei, erlaubt

    def write(self, text):
        if self.erlaubt <= 0:
            raise OSError(errno.ENOSPC, "Kein Platz")
        self.erlaubt -= 1
        self.datei.write(text)

    def flush(self):
        self.datei.flush()

    def close(self):
        self.datei.close()


def _platte_voll(monkeypatch, modul, erlaubt):
    def oeffnen(datei, modus="r", *a, **kw):
        f = open(datei, modus, *a, **kw)
        return _VolleplatteDatei(f, erlaubt) if str(datei).endswith(".jsonl") and modus == "a" else f

    monkeypatch.setattr(modul, "open", oeffnen, raising=False)


@pytest.mark.parametrize("modus", ["verschieben", "kopieren"])
def test_protokoll_nicht_schreibbar_nichts_ohne_eintrag(tmp_path, monkeypatch, modus):
    bilder = [mache_bild(tmp_path / "q" / f"{i}.jpg", farbe=(i * 40, 9, 9)) for i in range(5)]
    _platte_voll(monkeypatch, sortieren, 4)  # start, zwei Ordner, eine Datei (bzw. Kopie ohne "stand")
    erg = _lauf(tmp_path, [_a(p) for p in bilder], modus=modus, tags="keine", ziel=str(tmp_path / "z"))
    assert erg["angehalten"] and "Protokoll" in erg["fehler"][0]
    assert len(list((tmp_path / "z").rglob("*.jpg"))) == 1
    monkeypatch.undo()
    _zurueck(erg)
    assert all(p.exists() for p in bilder) and not list((tmp_path / "z").rglob("*.jpg"))


def _im_index(z, pfade):
    ids = []
    with z.db.verbindung() as v:
        for p in pfade:
            st = p.stat()
            ids.append(v.execute("INSERT INTO bilder (pfad, groesse, mtime) VALUES (?,?,?)",
                                 (str(p), st.st_size, st.st_mtime)).lastrowid)
    return ids


def test_aussortieren_protokoll_nicht_schreibbar(zustand, tmp_path, monkeypatch):
    bilder = [mache_bild(tmp_path / "q2" / f"{i}.jpg", farbe=(i * 40, 9, 9)) for i in range(4)]
    ids = _im_index(zustand, bilder)
    # start, die Ordner bis zum Ziel, dann genau eine Datei
    ordner = 2 + len(bilder[0].parent.parts)
    _platte_voll(monkeypatch, dubletten, 1 + ordner + 1)
    erg = dubletten.bereinigen(zustand.db, ids, set(), "quarantaene", tmp_path / "quar", tmp_path / "protokolle")
    assert "Protokoll" in erg["fehler"][0]
    assert sum(not p.exists() for p in bilder) == len(erg["erledigt"]) == 1
    monkeypatch.undo()
    _zurueck(erg)
    assert all(p.exists() for p in bilder)


def test_aussortieren_datei_ohne_zugriff(zustand, tmp_path, monkeypatch):
    bilder = [mache_bild(tmp_path / "q2" / n, farbe=f) for n, f in (("k.jpg", (1, 1, 1)), ("l.jpg", (99, 1, 1)))]
    ids = _im_index(zustand, bilder)
    _exists_mit_fehler(monkeypatch, "k.jpg")
    erg = dubletten.bereinigen(zustand.db, ids, set(), "quarantaene", tmp_path / "quar", tmp_path / "protokolle")
    assert erg["erledigt"] == [ids[1]] and len(erg["fehler"]) == 1


def test_dubletten_pfade_nach_sortieren_waehrend_der_suche(zustand, tmp_path):
    p = mache_bild(tmp_path / "neu" / "k.jpg")
    i, = _im_index(zustand, [p])
    b = {"id": i, "pfad": "/alt/k.jpg", "name": "k.jpg", "ordner": "/alt", "groesse": p.stat().st_size}
    fremd = dict(b, groesse=1)  # Nummer gehört inzwischen einer anderen Datei
    dubletten.pfade_auffrischen(zustand.db, {"gruppen": [{"bilder": [b, fremd]}]})
    assert b["pfad"] == str(p) and b["ordner"] == str(p.parent) and fremd["pfad"] == "/alt/k.jpg"


# ---------------------------------------------------------------- Namen

def test_zweites_umbenennen_verdoppelt_datum_nicht(tmp_path):
    p = mache_bild(tmp_path / "IMG_2.jpg")
    s = {"umbenennen": True, "name": "{datum:%Y-%m-%d}_{original}", "tags": "keine"}
    _lauf(tmp_path, [_a(p)], **s)
    neu = tmp_path / "2024-03-01_IMG_2.jpg"
    assert neu.exists()
    assert _lauf(tmp_path, [_a(neu)], **s)["zaehler"]["unveraendert"] == 1
    _lauf(tmp_path, [_a(neu)], modus="verschieben", ziel=str(tmp_path / "z"), **s)
    assert (tmp_path / "z" / "Arbeit" / "2024-03-01_IMG_2.jpg").exists()


@pytest.mark.parametrize("echt", [False, True])
def test_viele_gleiche_namen(tmp_path, echt):
    """Gleiche Bilder werden auch unter durchnummerierten Namen erkannt, jedes Ziel wird nur einmal angesehen."""
    q = []
    for i in range(60):
        p = tmp_path / "q" / f"{i}.jpg"
        p.parent.mkdir(exist_ok=True)
        p.write_bytes(b"x" * 10 + bytes([i // 2]))  # je zwei gleich, alle gleich groß
        q.append(_a(p))
    aufrufe = []
    alt = Path.exists
    with pytest.MonkeyPatch.context() as m:
        m.setattr(Path, "exists", lambda self, **kw: aufrufe.append(1) or alt(self, **kw))
        erg = _lauf(tmp_path, q, echt=echt, modus="kopieren", tags="keine", ziel=str(tmp_path / "z"),
                    umbenennen=True, name="{datum:%Y}")
    assert erg["zaehler"]["ok"] == 30 and erg["zaehler"]["duplikat"] == 30
    assert len(aufrufe) < 60 * 45  # vorher quadratisch in der Zahl der Bilder
    if echt:
        namen = {p.name for p in (tmp_path / "z" / "Arbeit").iterdir()}
        assert namen == {"2024.jpg"} | {f"2024_{n}.jpg" for n in range(2, 31)}


def test_freigewordener_name_wird_wieder_benutzt(tmp_path):
    a = mache_bild(tmp_path / "2024.jpg", farbe=(1, 2, 3))
    b, c = mache_bild(tmp_path / "b.jpg", farbe=(90, 2, 3)), mache_bild(tmp_path / "c.jpg", farbe=(9, 200, 3))
    merker, belegt = sortieren._Belegungen(), {}
    assert sortieren._freier_pfad(a, b, belegt, None, merker) == (tmp_path / "2024_2.jpg", False)
    os.rename(a, tmp_path / "weg.jpg")
    merker.frei_geworden(a)
    assert sortieren._freier_pfad(a, c, belegt, None, merker) == (a, False)


# ---------------------------------------------------------------- Metadaten

@braucht_exiftool
@pytest.mark.parametrize("mit_editor", [False, True])
def test_alte_iptc_umlaute_bleiben_lesbar(tmp_path, mit_editor):
    p = mache_bild(tmp_path / "x.jpg")
    _exif("-overwrite_original", "-charset", "iptc=Latin", "-IPTC:City=München", "-IPTC:Keywords=Größe", p)
    original = p.read_bytes()
    if mit_editor:
        exif = sortieren._Exiftool()
        try:
            erg = metabearbeiten.schreiben(p, [{"schluessel": "IPTC:Headline", "wert": "Köln"}],
                                           tmp_path / "protokolle", 1, exif)
        finally:
            exif.schliessen()
        assert _exif("-s3", "-IPTC:Headline", p) == "Köln"
    else:
        erg = _lauf(tmp_path, [_a(p)])
        assert _exif("-s3", "-IPTC:Keywords", p) == "Größe, Arbeit"
    assert _exif("-s3", "-IPTC:City", p) == "München"
    _zurueck(erg)
    assert p.read_bytes() == original


@braucht_exiftool
def test_editor_abgelehnte_aenderung_laesst_datei_unveraendert(tmp_path):
    p = mache_bild(tmp_path / "x.jpg")
    _exif("-overwrite_original", "-charset", "iptc=Latin", "-IPTC:City=München", p)
    original = p.read_bytes()
    exif = sortieren._Exiftool()
    try:
        erg = metabearbeiten.schreiben(p, [{"schluessel": "IPTC:DateCreated", "wert": "kein Datum"}],
                                       tmp_path / "protokolle", 1, exif)
    except ValueError:
        erg = {"protokoll": None}
    finally:
        exif.schliessen()
    assert erg["protokoll"] is None
    assert p.read_bytes() == original and not Path(str(p) + "_original").exists()


@braucht_exiftool
@pytest.mark.parametrize("mit_editor", [False, True])
def test_beschreibung_in_anderer_sprache_bleibt(tmp_path, mit_editor):
    p = mache_bild(tmp_path / "x.jpg")
    _exif("-overwrite_original", "-XMP-dc:Description-x-default=SONY DSC", "-XMP-dc:Description-de=Von Hand", p)
    if mit_editor:
        exif = sortieren._Exiftool()
        try:
            metabearbeiten.schreiben(p, [{"schluessel": "XMP-dc:Description", "wert": "Neu"}],
                                     tmp_path / "protokolle", 1, exif)
        finally:
            exif.schliessen()
    else:
        _lauf(tmp_path, [_a(p, beschreibung="Neu")])
    d = json.loads(_exif("-json", "-XMP-dc:all", p))[0]
    assert d["Description"] == "Neu" and d["Description-de"] == "Von Hand"


def test_retten_mit_zu_grossen_metadaten(tmp_path, monkeypatch):
    p = tmp_path / "x.jpg"
    Image.effect_noise((400, 300), 60).convert("RGB").save(p, quality=90)
    p.write_bytes(p.read_bytes()[:-3000])
    teil = dateipruefung._jpeg_lesbarer_teil

    def mit_exif(d, kante=512):
        img = teil(d, kante)
        img.info["exif"] = b"Exif\0\0" + b"x" * 70000
        return img

    monkeypatch.setattr(dateipruefung, "_jpeg_lesbarer_teil", mit_exif)
    assert Path(dateipruefung.retten(p)["ziel"]).exists()
