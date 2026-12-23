"""Bugsuche Einlesen, Indexlauf und Analyse, Runde 5."""
import errno
import io
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from conftest import FakeClip, mache_bild
from imgsortsearch import indexer, metadata, modelle

exiftool_noetig = pytest.mark.skipif(not shutil.which("exiftool"), reason="exiftool fehlt")


def _lauf(z):
    z.indexer.starten()
    z.indexer._thread.join(60)
    assert not z.indexer.status["laeuft"]
    return z.indexer.status


# ------------------------------------------------------------ Einlesen

def test_platte_waehrend_der_suche_angesteckt(zustand, heim, monkeypatch):
    """Beim Suchen noch nicht da, gleich danach schon: die Bilder dürfen nicht ausgetragen werden."""
    zwei = heim / "platte"
    mache_bild(zwei / "x.jpg", datum="2024:01:01 10:00:00")
    zustand.e.aktualisieren({"quellen": [*zustand.e["quellen"], str(zwei)]})
    _lauf(zustand)
    zustand.db._con().execute("UPDATE bilder SET kategorie_manuell='Privat' WHERE pfad LIKE '%x.jpg'")
    zustand.db._con().commit()
    echt, gefragt = os.path.isdir, []

    def isdir(p):
        if str(p) == str(zwei) and not gefragt:
            gefragt.append(1)
            return False
        return echt(p)
    monkeypatch.setattr(indexer.os.path, "isdir", isdir)
    _lauf(zustand)
    assert gefragt
    r = zustand.db.eins("SELECT kategorie_manuell FROM bilder WHERE pfad LIKE '%x.jpg'")
    assert r and r["kategorie_manuell"] == "Privat"


def test_zeitumstellung_auf_fat_analysiert_nicht_neu(zustand):
    _lauf(zustand)
    pfad = zustand.db.eins("SELECT pfad FROM bilder WHERE pfad LIKE '%a.jpg'")["pfad"]
    b = zustand.db.eins("SELECT pfad FROM bilder WHERE pfad LIKE '%b.jpg'")["pfad"]
    st = os.stat(pfad)
    os.utime(pfad, (st.st_atime, st.st_mtime + 3600))
    os.utime(b, (st.st_atime, st.st_mtime + 5000))  # wirklich geändert
    gelesen = []
    echt = zustand.indexer._metadaten_lesen
    zustand.indexer._metadaten_lesen = lambda p: (gelesen.extend(p), echt(p))
    _lauf(zustand)
    assert [p.name for p in gelesen] == ["b.jpg"]
    assert abs(zustand.db.eins("SELECT mtime FROM bilder WHERE pfad=?", (pfad,))[0] - st.st_mtime - 3600) < 1


@pytest.mark.skipif(os.name == "nt", reason="Dateiname nur unter Linux so anlegbar")
def test_dateiname_nicht_als_utf8_darstellbar(zustand):
    import json
    q = Path(zustand.e["quellen"][0])
    os.rename(mache_bild(q / "e.jpg"), os.fsencode(q) + b"/kaputt\xff.jpg")
    st = _lauf(zustand)
    assert st["phase"] == "fertig", st
    assert zustand.db.eins("SELECT COUNT(*) FROM bilder WHERE schritt_clip=1")[0] == 5
    json.dumps(st, ensure_ascii=False).encode("utf-8")  # die Statusanzeige muss es senden können


@pytest.mark.parametrize("text,jahr", [("1965:07:04 12:00:00", 1965), ("1979:06:01 08:00:00", 1979),
                                       ("2024:03:12 10:15", 2024), ("2024:03:12 10:15+01:00", 2024)])
def test_alte_und_kurze_datumsangaben(text, jahr):
    assert metadata.parse_exif_datum(text).year == jahr


@pytest.mark.parametrize("text", ["0000:00:00 00:00:00", "1970:01:01 00:00:00", "1904:01:01 00:00:00",
                                  "1969:12:31 23:00:00", "0001:01:01 00:00:00", ""])
def test_ungestellte_uhr_ist_kein_datum(text):
    assert metadata.parse_exif_datum(text) is None


@exiftool_noetig
@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="nur Linux")
def test_haengende_datei_wird_spaeter_nachgeholt(zustand, monkeypatch):
    monkeypatch.setattr(metadata.ExiftoolLeser, "ZEITLIMIT", 1.5)
    q = Path(zustand.e["quellen"][0])
    gut = mache_bild(q.parent / "vorlage.jpg", "iPhone 13", "2020:05:05 10:00:00", farbe=(20, 220, 20))
    f = q / "cloud.jpg"
    os.mkfifo(f)
    # die Suche soll die hängende und die spätere Datei mit gleicher Größe und gleichem Datum sehen (OneDrive)
    stand = gut.stat()
    echt_finden = metadata.finde_bilder_mit_stat
    monkeypatch.setattr(metadata, "finde_bilder_mit_stat", lambda *a, **k: [
        (p, stand.st_size, stand.st_mtime) if p.name == "cloud.jpg" else (p, g, m) for p, g, m in echt_finden(*a, **k)])
    _lauf(zustand)
    r = zustand.db.eins("SELECT fehler FROM bilder WHERE pfad=?", (str(f),))
    assert r["fehler"] == indexer.HAENGT
    zustand.db._con().execute("UPDATE bilder SET groesse=?, mtime=? WHERE pfad=?", (stand.st_size, stand.st_mtime, str(f)))
    zustand.db._con().commit()
    _lauf(zustand)  # hängt noch
    assert zustand.db.eins("SELECT fehler FROM bilder WHERE pfad=?", (str(f),))["fehler"] == indexer.HAENGT
    f.unlink()
    shutil.copy2(gut, f)
    _lauf(zustand)
    r = zustand.db.eins("SELECT fehler, datum, schritt_clip FROM bilder WHERE pfad=?", (str(f),))
    assert r["fehler"] is None and r["datum"].startswith("2020-05-05") and r["schritt_clip"] == 1


@exiftool_noetig
@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="nur Linux")
def test_anhalten_wartet_nicht_auf_haengende_datei(zustand):
    os.mkfifo(Path(zustand.e["quellen"][0]) / "haengt.jpg")
    zustand.indexer.starten()
    ende = time.time() + 20
    while zustand.indexer.status["phase"] != "metadaten" and time.time() < ende:
        time.sleep(0.05)
    time.sleep(1)
    zustand.indexer.stoppen()
    t = time.time()
    zustand.indexer._thread.join(30)
    assert time.time() - t < 15 and not zustand.indexer.status["laeuft"]  # Zeitlimit wäre 60 s
    assert zustand.indexer.status["phase"] == "angehalten"


# ------------------------------------------------------------ Bilder laden

def test_laufwerksfehler_macht_bild_nicht_kaputt(zustand, monkeypatch):
    echt = Image.open
    defekt = [True]

    def oeffnen(p, *a, **k):
        if defekt[0] and str(p).endswith("a.jpg"):
            raise OSError(errno.EIO, "Netzwerkname nicht mehr verfügbar")
        return echt(p, *a, **k)
    monkeypatch.setattr(modelle.Image, "open", oeffnen)
    _lauf(zustand)
    r = zustand.db.eins("SELECT fehler, schritt_clip FROM bilder WHERE pfad LIKE '%a.jpg'")
    assert r["fehler"] is None and r["schritt_clip"] == 0
    defekt[0] = False
    _lauf(zustand)
    assert zustand.db.eins("SELECT schritt_clip FROM bilder WHERE pfad LIKE '%a.jpg'")[0] == 1


def test_abgeschnittenes_bild_ist_nicht_voruebergehend(tmp_path):
    p = mache_bild(tmp_path / "a.jpg", groesse=(800, 600))
    p.write_bytes(p.read_bytes()[:1500])
    with pytest.raises(Exception) as ex, Image.open(p) as img:
        img.load()
    assert not modelle.voruebergehend(ex.value)


@exiftool_noetig
@pytest.mark.parametrize("drehung", [1, 3, 6, 8])
def test_raw_vorschau_wird_gedreht(tmp_path, monkeypatch, drehung):
    """Vergleich mit dem, was Pillow aus derselben Drehung an einem normalen Bild macht."""
    quer = Image.new("RGB", (80, 40), (220, 20, 20))
    quer.paste((20, 20, 220), (40, 0, 80, 40))
    puffer = io.BytesIO()
    quer.save(puffer, "JPEG", quality=95)
    pfad = tmp_path / "a.dng"
    Image.new("RGB", (8, 4)).save(tmp_path / "a.tif")
    (tmp_path / "a.tif").rename(pfad)
    subprocess.run(["exiftool", "-q", "-overwrite_original", "-n", f"-Orientation={drehung}", str(pfad)], check=True)
    echt = subprocess.run

    def run(args, **k):  # exiftool kann hier keine Vorschau einbetten: nur diese Ausgabe ersetzen
        befehle = k.get("input", b"").split(b"\n")
        if b"-b" in befehle:
            return subprocess.CompletedProcess(args, 0, b"kein Bild" if b"-JpgFromRaw" in befehle else puffer.getvalue())
        return echt(args, **k)
    monkeypatch.setattr(modelle.subprocess, "run", run)
    img = modelle.bild_laden(pfad)
    exif = Image.Exif()
    exif[274] = drehung
    soll = tmp_path / "soll.jpg"
    quer.save(soll, exif=exif, quality=95)
    ref = modelle.bild_laden(soll)
    assert img.size == ref.size
    assert np.abs(np.asarray(img, int) - np.asarray(ref, int)).max() < 12
    assert (metadata.gedrehte_bilder([pfad]) == {pfad}) == (drehung != 1)


@exiftool_noetig
def test_raw_drehung_wird_einmal_nachgeholt(zustand, monkeypatch):
    q = Path(zustand.e["quellen"][0])
    for name, d in (("hoch.dng", 6), ("quer.dng", 1)):
        Image.new("RGB", (8, 4), (20, 220, 20)).save(q / "t.tif")
        (q / "t.tif").rename(q / name)
        subprocess.run(["exiftool", "-q", "-overwrite_original", "-n", f"-Orientation={d}", str(q / name)], check=True)
    monkeypatch.setattr(indexer.modelle, "bild_laden", lambda p, max_kante=None: Image.new("RGB", (8, 4), (20, 220, 20)))
    _lauf(zustand)
    zustand.db._con().execute("DELETE FROM meta WHERE schluessel='raw_drehung'")  # Index einer älteren Version
    zustand.db._con().commit()
    analysiert = []
    echt = zustand.indexer._bild_vorbereiten
    monkeypatch.setattr(zustand.indexer, "_bild_vorbereiten", lambda z, *a: (analysiert.append(Path(z["pfad"]).name), echt(z, *a))[1])
    _lauf(zustand)
    assert analysiert == ["hoch.dng"]
    _lauf(zustand)
    assert analysiert == ["hoch.dng"]


# ------------------------------------------------------------ Modelle

def test_ein_bild_bricht_die_bildanalyse_nicht_ab(zustand):
    class Clip(FakeClip):
        def bilder(self, bilder):
            if any(b.getpixel((0, 0))[1] > 150 for b in bilder):
                raise RuntimeError("Bild passt nicht")
            return super().bilder(bilder)
    zustand.m._clip = Clip()
    for _ in range(2):  # auch wenn nur noch das eine Bild offen ist
        st = _lauf(zustand)
        assert st["phase"] == "fertig" and any("b.jpg" in f for f in st["fehler"])
    offen = zustand.db.abfrage("SELECT pfad, fehler, schritt_gesichter FROM bilder WHERE schritt_clip=0")
    assert [Path(r["pfad"]).name for r in offen] == ["b.jpg"] and offen[0]["fehler"] is None


def test_bildmodell_ganz_kaputt_bricht_ab(zustand):
    class Clip(FakeClip):
        def bilder(self, bilder):
            raise RuntimeError("Treiber")
    zustand.m._clip = Clip()
    assert _lauf(zustand)["phase"] == "fehler"


def test_vorbereiten_scheitert_bild_nicht_kaputt(zustand):
    class Clip(FakeClip):
        def vorbereiten(self, bild):
            raise RuntimeError("DefaultCPUAllocator: not enough memory")
    zustand.m._clip = Clip()
    _lauf(zustand)
    assert zustand.db.eins("SELECT COUNT(*) FROM bilder WHERE schritt_clip=1 AND fehler IS NULL")[0] == 5


def test_nan_von_der_grafikkarte_weicht_auf_prozessor_aus():
    m = object.__new__(modelle.ClipModell)
    m._rechen_lock, m.geraet, m.model = threading.RLock(), "privateuseone:0", None
    m._bilder = lambda b: np.full((len(b), 4), 0.5 if m.geraet == "cpu" else np.nan, dtype=np.float32)
    assert np.isfinite(m.bilder([1, 2])).all()
    assert m.geraet == "cpu" and "fehlgeschlagen" in m.geraet_name


def test_naechster_lauf_versucht_die_grafikkarte_wieder(zustand, monkeypatch):
    zustand.m._clip.geraet_name = "CPU (Grafikkarte fehlgeschlagen: out of memory)"
    monkeypatch.setattr(modelle, "ClipModell", lambda *a: FakeClip())
    alt = zustand.m._clip
    assert _lauf(zustand)["phase"] == "fertig"
    assert zustand.m._clip is not alt
    neu = zustand.m._clip
    _lauf(zustand)
    assert zustand.m._clip is neu


def test_ausfuehrlich_ein_schlechtes_bild(zustand, monkeypatch):
    class Besch:
        geraet_name, aufrufe = "Test", 0

        def beschreiben(self, bilder):
            Besch.aufrufe += 1
            if any(b.getpixel((0, 0))[1] > 150 for b in bilder):
                raise RuntimeError("Bild passt nicht")
            return [("Ein Hund.", "A dog.", ["Ein Hund."]) for _ in bilder]
    monkeypatch.setattr(modelle, "ausfuehrlich_vorhanden", lambda m: True)
    monkeypatch.setattr(indexer.Modelle, "ausfuehrlich", lambda self: Besch())
    zustand.e.aktualisieren({"beschreibung": {"ausfuehrlich": {"aktiv": True, "stapel": 2}}})
    _lauf(zustand)
    assert zustand.db.eins("SELECT COUNT(*) FROM bilder WHERE beschreibung_lang='Ein Hund.'")[0] == 4
    n = Besch.aufrufe
    _lauf(zustand)
    assert Besch.aufrufe == n  # das große Modell wird dafür nicht bei jedem Lauf neu geladen


def test_download_nach_abbrechen_gleich_wieder_starten(heim, monkeypatch):
    d = modelle.ModellDownload("http://127.0.0.1:9")
    laeufe = []

    def lauf(modell):
        laeufe.append(modell)
        d._stop.wait(10)
        d.status["laeuft"] = False
    monkeypatch.setattr(d, "_lauf", lauf)
    m = "microsoft/Florence-2-base"
    assert d.starten(m) and not d.starten(m)
    d.abbrechen()
    assert d.starten(m) and d.status["laeuft"]
    assert laeufe == [m, m]
    d.abbrechen()
    d.warten(5)
