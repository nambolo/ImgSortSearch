"""Bugsuche Runde 5: zweiter Versuch beim Rückgängig (XMP-Kopien, Index), XMP-Datei bei voller Platte, gleich große
aber seitdem bearbeitete Dubletten, seltene TIFF-Arten, Retten progressiver JPEGs."""
import errno
import io
import os
import shutil
from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image

from imgsortsearch import dateipruefung, sortieren
from tests.conftest import mache_bild
from tests.test_bugsuche_sortieren_dubletten4 import _a, _lauf
from tests.test_bugsuche_sortieren_dubletten6 import VERSCHIEBEN, _client, _index, ohne_exiftool  # noqa: F401
from tests.test_dubletten import suchen, warte


# ---------------------------------------------------------------- Rückgängig, zweiter Versuch

def _xmp_kopie_halb_zurueck(tmp_path, monkeypatch):
    """Lauf 1 verschiebt, Lauf 2 kopiert mit XMP. Rückgängig von Lauf 2 kann die XMP-Kopie nicht löschen, danach wird
    Lauf 1 zurückgenommen: das Original der Kopie liegt nicht mehr dort, wo Lauf 2 es fand."""
    p = mache_bild(tmp_path / "a" / "x.jpg")
    Path(f"{p}.xmp").write_text(sortieren.xmp_sidecar(_a(p, "Alt")), "utf-8")
    eins = Path(_lauf(tmp_path, [_a(p, "M")], ziel=str(tmp_path / "m"), **VERSCHIEBEN)["protokoll"])
    zwei = Path(_lauf(tmp_path, [_a(tmp_path / "m" / "M" / "x.jpg", "Neu")], modus="kopieren", ziel=str(tmp_path / "z"),
                      tags="sidecar")["protokoll"])
    kopie = tmp_path / "z" / "Neu" / "x.jpg.xmp"
    loeschen = sortieren._loeschen

    def gesperrt(q):
        if Path(q) == kopie:
            raise PermissionError(errno.EACCES, "geöffnet")
        loeschen(q)
    with monkeypatch.context() as m:
        m.setattr(sortieren, "_loeschen", gesperrt)
        assert sortieren.rueckgaengig(zwei, echt=True, fruehere=[eins])["fehlgeschlagen"] == 1
    assert sortieren.rueckgaengig(eins, echt=True, spaetere=[zwei])["anzahl"] == 2
    return eins, zwei, kopie


def test_xmp_kopie_geht_weg_auch_wenn_das_original_schon_zurueck_ist(tmp_path, ohne_exiftool, monkeypatch):  # noqa: F811
    eins, zwei, kopie = _xmp_kopie_halb_zurueck(tmp_path, monkeypatch)
    e = sortieren.rueckgaengig(zwei, echt=True, fruehere=[eins])
    assert e["anzahl"] == 1 and not e["fehlgeschlagen"] and not (tmp_path / "z").exists()


def test_zwischendurch_bearbeitete_xmp_kopie_bleibt(tmp_path, ohne_exiftool, monkeypatch):  # noqa: F811
    eins, zwei, kopie = _xmp_kopie_halb_zurueck(tmp_path, monkeypatch)
    kopie.write_text("in Lightroom bearbeitet", "utf-8")
    sortieren.rueckgaengig(zwei, echt=True, fruehere=[eins])
    assert kopie.read_text("utf-8") == "in Lightroom bearbeitet"


def test_absturz_beim_rueckgaengig_index_erfaehrt_die_pfade(zustand, tmp_path, monkeypatch):
    c = _client(zustand)
    _index(c)
    vorher = {r["id"]: r["pfad"] for r in zustand.db.abfrage("SELECT id, pfad FROM bilder")}
    c.post("/api/sortieren/ausfuehren", json={"einstellungen": dict(VERSCHIEBEN, ziel=str(tmp_path / "ziel"),
                                                                    ordner="{kategorie}", umbenennen=False)})
    warte(lambda: not zustand.sortier_status["laeuft"])
    pid = zustand.sortier_status["protokoll_id"]
    datei = Path(zustand.db.eins("SELECT datei FROM protokolle WHERE id=?", (pid,))["datei"])
    # wie der Server, aber das Programm endet, bevor der Index die Pfade erfährt; ein Bild fehlt noch
    n = []
    sortieren.rueckgaengig(datei, echt=True, abbrechen=lambda: n.append(1) or len(n) > 2)
    e = c.post(f"/api/protokolle/{pid}/rueckgaengig?echt=true").json()
    assert not e["fehlgeschlagen"] and e["nicht_im_index"] == 0
    assert {r["id"]: r["pfad"] for r in zustand.db.abfrage("SELECT id, pfad FROM bilder")} == vorher


# ---------------------------------------------------------------- XMP-Datei, wenn etwas scheitert

def test_volle_platte_zerstoert_die_xmp_beim_taggen_nicht(tmp_path, ohne_exiftool, monkeypatch):  # noqa: F811
    p = mache_bild(tmp_path / "a" / "x.jpg")
    xmp = Path(f"{p}.xmp")
    xmp.write_text(sortieren.xmp_sidecar(_a(p, "Alt")), "utf-8")
    vorher = xmp.read_bytes()
    echt = Path.write_text

    def halb(self, text, *args, **kw):
        if ".xmp" in self.name:
            self.write_bytes(b"halb")
            raise OSError(errno.ENOSPC, "Platte voll")
        return echt(self, text, *args, **kw)
    with monkeypatch.context() as m:
        m.setattr(Path, "write_text", halb)
        e = _lauf(tmp_path, [_a(p, "Neu")], tags="sidecar")
    assert e["zaehler"]["fehler"] == 1 and xmp.read_bytes() == vorher
    assert sorted(x.name for x in (tmp_path / "a").iterdir()) == ["x.jpg", "x.jpg.xmp"]


def test_xmp_wie_vorher_wenn_das_protokoll_nicht_schreibbar_ist(tmp_path, ohne_exiftool, monkeypatch):  # noqa: F811
    p = mache_bild(tmp_path / "a" / "x.jpg")
    xmp = Path(f"{p}.xmp")
    xmp.write_text(sortieren.xmp_sidecar(_a(p, "Alt")), "utf-8")
    vorher = xmp.read_bytes()
    echt = sortieren.json.dumps

    def dumps(e, **kw):
        if isinstance(e, dict) and e.get("op") == "xmp_ergaenzt":
            raise OSError(errno.ENOSPC, "Platte voll")
        return echt(e, **kw)
    with monkeypatch.context() as m:
        m.setattr(sortieren.json, "dumps", dumps)
        e = _lauf(tmp_path, [_a(p, "Neu")], tags="sidecar")
    assert e["angehalten"] and xmp.read_bytes() == vorher


# ---------------------------------------------------------------- Dubletten: gleich groß, aber seitdem bearbeitet

def _dubletten(zustand):
    """Zwei exakt gleiche Bilder im Index, Gruppe aus der Suche."""
    quelle = Path(zustand.e["quellen"][0])
    a = mache_bild(quelle / "dub" / "a.jpg", farbe=(90, 20, 160))
    shutil.copy2(a, quelle / "dub" / "a - Kopie.jpg")
    c = _client(zustand)
    _index(c)
    return c, _gruppe(c)


def _gruppe(c):
    return next((g for g in suchen(c)["ergebnis"]["gruppen"] if "dub" in g["bilder"][0]["ordner"]
                 and g["art"] == "exakt"), None)


def _bearbeiten(pfad):
    """Inhalt anders, Größe gleich (z. B. Bewertung im Explorer)."""
    d = bytearray(Path(pfad).read_bytes())
    d[-3] ^= 1
    zeit = os.stat(pfad).st_mtime + 100
    Path(pfad).write_bytes(d)
    os.utime(pfad, (zeit, zeit))


def _bereinigen(c, g):
    return c.post("/api/dubletten/bereinigen", json={"gruppen": [
        {"nr": g["nr"], "behalten": [b["id"] for b in g["bilder"] if b["behalten"]],
         "weg": [b["id"] for b in g["bilder"] if not b["behalten"]]}]})


@pytest.mark.parametrize("welches", [True, False])
def test_gleich_grosse_bearbeitete_dublette_bleibt_liegen(zustand, welches):
    c, g = _dubletten(zustand)
    _bearbeiten(next(b["pfad"] for b in g["bilder"] if b["behalten"] is welches))
    r = _bereinigen(c, g)
    assert r.status_code == 400 and "verändert" in r.json()["detail"]
    assert all(Path(b["pfad"]).exists() for b in g["bilder"])


def test_nur_andere_zeit_wird_weiter_aussortiert(zustand):
    c, g = _dubletten(zustand)
    for b in g["bilder"]:
        os.utime(b["pfad"], (1.7e9, 1.7e9))
    r = _bereinigen(c, g)
    assert r.status_code == 200 and len(r.json()["erledigt"]) == 1


def test_erneute_suche_nimmt_nicht_die_alte_pruefsumme(zustand):
    c, g = _dubletten(zustand)
    alt = g["bilder"][0]["pfad"]
    vorher, zeit = Path(alt).read_bytes(), os.stat(alt).st_mtime
    _bearbeiten(alt)
    assert _gruppe(c) is None
    Path(alt).write_bytes(vorher)  # und die neue Prüfsumme blieb nicht am alten Stand hängen
    os.utime(alt, (zeit, zeit))
    assert _gruppe(c) is not None


# ---------------------------------------------------------------- Kaputte Dateien

def _rauschen():
    r = np.random.default_rng(1)
    return cv2.GaussianBlur(r.integers(0, 255, (300, 400, 3), np.uint8), (0, 0), 3)


@pytest.mark.parametrize("art", ["float32", "float64"])
def test_tiff_mit_kommazahlen_ist_nicht_kaputt(tmp_path, art):
    b = cv2.imencode(".tif", _rauschen().astype(art) / 255)[1].tobytes()
    p = tmp_path / "hdr.tif"
    p.write_bytes(b)
    assert dateipruefung.pruefen(p)["befund"] == "ok"
    p.write_bytes(b[:len(b) // 2])
    assert dateipruefung.pruefen(p)["befund"] in dateipruefung.BEFUNDE


def test_progressives_jpeg_an_jeder_stelle_abgeschnitten_laesst_sich_retten(tmp_path):
    puffer = io.BytesIO()
    Image.fromarray(_rauschen()).save(puffer, "JPEG", progressive=True)
    b = puffer.getvalue()
    p = tmp_path / "x.jpg"
    # auch mitten in einer Tabelle zwischen zwei Durchgängen
    stellen = [i + k for i in range(len(b) * 3 // 10, len(b) - 60) if b[i] == 0xFF and b[i + 1] in (0xC4, 0xDA)
               for k in (1, 3, 9)]
    assert len(stellen) >= 9
    for n in stellen:
        p.write_bytes(b[:n])
        e = dateipruefung.pruefen(p)
        assert e["befund"] == "abgeschnitten" and e["rettung"]["art"] == "teilweise", n
        ziel = Path(dateipruefung.retten(p)["ziel"])
        with Image.open(ziel) as img:
            assert np.asarray(img.convert("L")).std() > 2
        ziel.unlink()
