"""Bugsuche Runde 4: gesperrte Dateien und volle Platte beim Sortieren und Rückgängig, nicht lesbare Dateien in der
Dublettensuche, abgeschnittene Animationen, heile Fassungen."""
import errno
import io
import os
import time
from datetime import datetime
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from imgsortsearch import dateipruefung, dubletten, sortieren
from tests.conftest import mache_bild
from tests.test_bugsuche_sortieren_dubletten4 import _a, _lauf
from tests.test_bugsuche_sortieren_dubletten6 import VERSCHIEBEN, Laeufe, _client, _index, ohne_exiftool  # noqa: F401
from tests.test_dubletten import warte


def _voll(monkeypatch):
    """shutil.copy2 schreibt nur eine halbe Datei: Platte voll."""
    def halb(q, z, **_):
        Path(z).write_bytes(b"halb")
        raise OSError(errno.ENOSPC, "Platte voll")
    monkeypatch.setattr(sortieren.shutil, "copy2", halb)


# ---------------------------------------------------------------- Rückgängig, zweiter Versuch

def test_volle_platte_zerstoert_die_xmp_beim_rueckgaengig_nicht(tmp_path, ohne_exiftool, monkeypatch):  # noqa: F811
    p = mache_bild(tmp_path / "a" / "x.jpg")
    xmp = Path(f"{p}.xmp")
    xmp.write_text(sortieren.xmp_sidecar(_a(p, "Alt")), "utf-8")
    vorher = xmp.read_bytes()
    prot = Path(_lauf(tmp_path, [_a(p, "Neu")], modus="nur_taggen", tags="sidecar")["protokoll"])
    getaggt = xmp.read_bytes()
    assert getaggt != vorher
    with monkeypatch.context() as m:
        _voll(m)
        m.setattr(sortieren.Path, "replace", lambda s, z: (_ for _ in ()).throw(OSError(errno.EXDEV, "Laufwerk")))
        assert sortieren.rueckgaengig(prot, echt=True)["fehlgeschlagen"] == 1
    assert xmp.read_bytes() == getaggt
    e = sortieren.rueckgaengig(prot, echt=True)
    assert e["anzahl"] == 1 and not e["fehlgeschlagen"] and xmp.read_bytes() == vorher


def test_gesperrte_xmp_kopie_geht_beim_zweiten_versuch_weg(tmp_path, ohne_exiftool, monkeypatch):  # noqa: F811
    p = mache_bild(tmp_path / "a" / "x.jpg")
    Path(f"{p}.xmp").write_text(sortieren.xmp_sidecar(_a(p, "Alt")), "utf-8")
    prot = Path(_lauf(tmp_path, [_a(p, "Neu")], modus="kopieren", ziel=str(tmp_path / "z"), tags="sidecar")["protokoll"])
    kopie = tmp_path / "z" / "Neu" / "x.jpg.xmp"
    assert "Neu" in kopie.read_text("utf-8")
    loeschen = sortieren._loeschen

    def gesperrt(q):
        if Path(q) == kopie:
            raise PermissionError(errno.EACCES, "geöffnet")
        loeschen(q)
    with monkeypatch.context() as m:
        m.setattr(sortieren, "_loeschen", gesperrt)
        assert sortieren.rueckgaengig(prot, echt=True)["fehlgeschlagen"] == 1
    e = sortieren.rueckgaengig(prot, echt=True)
    assert e["anzahl"] == 1 and not kopie.exists() and not (tmp_path / "z").exists()


def _gesperrt(monkeypatch, pfad):
    """Verschieben von ``pfad`` scheitert: in einem anderen Programm geöffnet."""
    echt = sortieren._verschieben

    def verschieben(q, z):
        if Path(q) == pfad:
            raise PermissionError(errno.EACCES, "geöffnet")
        echt(q, z)
    monkeypatch.setattr(sortieren, "_verschieben", verschieben)


def test_zweiter_versuch_verschiebt_kein_anderes_bild(tmp_path, monkeypatch):
    """Lauf 2 legt B dorthin, wo A herkam. Nach einem unvollständigen Rückgängig von Lauf 2 kommt A zurück; der zweite
    Versuch hielt A für B und schob es weg."""
    a = mache_bild(tmp_path / "a" / "Eins" / "x.jpg")
    b = mache_bild(tmp_path / "b" / "x.jpg", farbe=(0, 0, 200))
    d = mache_bild(tmp_path / "b" / "y.jpg", farbe=(0, 200, 0))
    vorher = {p: p.read_bytes() for p in (a, b, d)}
    lauf = Laeufe()
    lauf.dazu(_lauf(tmp_path, [_a(a, "Zwei"), _a(b, "Eins"), _a(d, "Eins")], ziel=str(tmp_path / "z"), **VERSCHIEBEN))
    z = tmp_path / "z" / "Eins"
    lauf.dazu(_lauf(tmp_path, [_a(z / "x.jpg", "Eins"), _a(z / "y.jpg", "Eins")], ziel=str(tmp_path / "a"), **VERSCHIEBEN))
    with monkeypatch.context() as m:
        _gesperrt(m, tmp_path / "a" / "Eins" / "y.jpg")
        assert lauf.zurueck(lauf.alle[1])["fehlgeschlagen"] == 1
    lauf.zurueck(lauf.alle[0])  # A und B sind wieder am Platz, y.jpg wartet auf Lauf 2
    assert a.read_bytes() == vorher[a] and b.read_bytes() == vorher[b]
    lauf.zurueck(lauf.alle[1])
    lauf.zurueck(lauf.alle[0])
    assert {p: p.read_bytes() for p in vorher if p.exists()} == vorher


def test_platz_inzwischen_belegt_haelt_den_lauf_offen(zustand, heim):
    c = _client(zustand)
    _index(c)
    c.post("/api/sortieren/ausfuehren", json={"einstellungen": {
        "modus": "verschieben", "tags": "keine", "umbenennen": False, "ziel": str(heim / "z"), "ordner": "{kategorie}"}})
    warte(lambda: not zustand.sortier_status["laeuft"])
    pid = zustand.sortier_status["protokoll_id"]
    alt = heim / "backup" / "a.jpg"
    alt.write_bytes(b"anderes Bild")
    r = c.post(f"/api/protokolle/{pid}/rueckgaengig?echt=true").json()
    assert r["fehlgeschlagen"] == 1 and r["anzahl"] == 4 and alt.read_bytes() == b"anderes Bild"
    assert not c.get("/api/protokolle").json()["protokolle"][0]["rueckgaengig"]
    alt.unlink()
    r = c.post(f"/api/protokolle/{pid}/rueckgaengig?echt=true").json()
    assert r["fehlgeschlagen"] == 0 and r["anzahl"] == 1 and alt.exists()
    assert c.get("/api/protokolle").json()["protokolle"][0]["rueckgaengig"]
    assert not list((heim / "daten" / "protokolle").glob("*.zurueck"))


def test_rest_inzwischen_geloescht_schliesst_den_lauf_ab(zustand, heim, monkeypatch):
    c = _client(zustand)
    _index(c)
    c.post("/api/sortieren/ausfuehren", json={"einstellungen": {
        "modus": "verschieben", "tags": "keine", "umbenennen": False, "ziel": str(heim / "z"), "ordner": "{kategorie}"}})
    warte(lambda: not zustand.sortier_status["laeuft"])
    pid = zustand.sortier_status["protokoll_id"]
    rest = next((heim / "z").rglob("a.jpg"))
    with monkeypatch.context() as m:
        _gesperrt(m, rest)
        assert c.post(f"/api/protokolle/{pid}/rueckgaengig?echt=true").json()["fehlgeschlagen"] == 1
    rest.unlink()  # im Explorer gelöscht
    r = c.post(f"/api/protokolle/{pid}/rueckgaengig?echt=true").json()
    assert r["anzahl"] == 0 and r["schon_zurueck"] == 4
    assert c.get("/api/protokolle").json()["protokolle"][0]["rueckgaengig"]


def test_ordner_frueherer_laeufe_bleiben_nicht_leer_stehen(tmp_path):
    a, b = mache_bild(tmp_path / "a" / "x.jpg"), mache_bild(tmp_path / "a" / "y.jpg", farbe=(0, 0, 200))
    lauf = Laeufe()
    for p in (a, b):
        lauf.dazu(_lauf(tmp_path, [_a(p)], ziel=str(tmp_path / "z"), **VERSCHIEBEN))
    for prot in list(lauf.alle):
        lauf.zurueck(prot)
    assert not lauf.offen and a.exists() and b.exists() and not (tmp_path / "z").exists()


def test_vorhandener_leerer_ordner_bleibt_beim_rueckgaengig(tmp_path):
    a = mache_bild(tmp_path / "a" / "x.jpg")
    (tmp_path / "z").mkdir()
    lauf = Laeufe()
    prot = lauf.dazu(_lauf(tmp_path, [_a(a)], ziel=str(tmp_path / "z"), **VERSCHIEBEN))
    lauf.zurueck(prot)
    assert a.exists() and list((tmp_path / "z").iterdir()) == []


# ---------------------------------------------------------------- Sortieren

def test_gesperrte_datei_wird_nicht_erst_kopiert(tmp_path, monkeypatch):
    p = mache_bild(tmp_path / "a" / "x.jpg")
    kopiert = []
    monkeypatch.setattr(sortieren.os, "rename", lambda *a: (_ for _ in ()).throw(PermissionError(errno.EACCES, "offen")))
    monkeypatch.setattr(sortieren, "_sicher_kopieren", lambda q, z: kopiert.append(q))
    with pytest.raises(PermissionError):
        sortieren._verschieben(p, tmp_path / "y.jpg")
    assert not kopiert and p.exists()


def test_gleiches_bild_nach_gescheitertem_ist_kein_duplikat(tmp_path, monkeypatch):
    a, b = mache_bild(tmp_path / "a" / "x.jpg"), tmp_path / "b" / "x.jpg"
    b.parent.mkdir()
    b.write_bytes(a.read_bytes())
    echt = sortieren._verschieben

    def gesperrt(q, z):
        if Path(q) == a:
            raise PermissionError(errno.EACCES, "geöffnet")
        echt(q, z)
    monkeypatch.setattr(sortieren, "_verschieben", gesperrt)
    e = _lauf(tmp_path, [_a(a), _a(b)], ziel=str(tmp_path / "z"), **VERSCHIEBEN)
    assert e["zaehler"]["fehler"] == 1 and e["zaehler"]["duplikat"] == 0 and e["zaehler"]["ok"] == 1
    assert (tmp_path / "z" / "Arbeit" / "x.jpg").exists() and not b.exists()


def test_falsches_namensschema_faellt_vor_dem_ersten_bild_auf(tmp_path):
    ohne, mit = mache_bild(tmp_path / "a" / "x.jpg"), mache_bild(tmp_path / "a" / "y.jpg", farbe=(0, 0, 200))
    auftraege = [_a(ohne), _a(mit)]
    auftraege[0].datum, auftraege[1].datum = None, datetime(2024, 1, 1)
    with pytest.raises(ValueError, match="Ungültige Vorlage"):
        _lauf(tmp_path, auftraege, ziel=str(tmp_path / "z"), umbenennen=True, name="{gibtsnicht}", **VERSCHIEBEN)
    assert ohne.exists() and mit.exists() and not (tmp_path / "z").exists()


# ---------------------------------------------------------------- Dubletten

def _zwei_gleiche(heim):
    a = mache_bild(heim / "backup" / "gleich.jpg", farbe=(90, 90, 10))
    b = heim / "backup" / "b" / "gleich.jpg"
    b.parent.mkdir()
    b.write_bytes(a.read_bytes())
    return a, b


def test_ergebnis_ist_da_sobald_die_suche_fertig_meldet(zustand, heim, monkeypatch):
    _zwei_gleiche(heim)
    c = _client(zustand)
    _index(c)
    echt = dubletten.pfade_auffrischen

    def langsam(db, erg):
        assert zustand.dubletten.status["laeuft"]
        time.sleep(0.3)
        echt(db, erg)
    monkeypatch.setattr(dubletten, "pfade_auffrischen", langsam)
    c.post("/api/dubletten/suchen")
    warte(lambda: not zustand.dubletten.status["laeuft"])
    assert zustand.dubletten.status["phase"] == "fertig"
    assert len(c.get("/api/dubletten?gruppen=true").json()["ergebnis"]["gruppen"]) == 1


def test_eine_unlesbare_datei_laesst_die_suche_nicht_scheitern(zustand, heim, monkeypatch):
    a, b = _zwei_gleiche(heim)
    c = _client(zustand)
    _index(c)
    echt = Path.exists

    def exists(self, *args, **kw):
        if self == b:
            raise OSError(errno.EIO, "Lesefehler")
        return echt(self, *args, **kw)
    monkeypatch.setattr(Path, "exists", exists)
    c.post("/api/dubletten/suchen")
    warte(lambda: not zustand.dubletten.status["laeuft"])
    assert zustand.dubletten.status["phase"] == "fertig", zustand.dubletten.status


def test_unlesbares_bild_zum_behalten_laesst_die_gruppe_in_ruhe(zustand, heim, monkeypatch):
    a, b = _zwei_gleiche(heim)
    c = _client(zustand)
    _index(c)
    c.post("/api/dubletten/suchen")
    warte(lambda: not zustand.dubletten.status["laeuft"])
    g = c.get("/api/dubletten?gruppen=true").json()["ergebnis"]["gruppen"][0]
    behalten = next(x for x in g["bilder"] if x["behalten"])
    echt = os.stat

    def stat(p, *args, **kw):
        if str(p) == behalten["pfad"]:
            raise OSError(errno.EIO, "Lesefehler")
        return echt(p, *args, **kw)
    with monkeypatch.context() as m:
        m.setattr(os, "stat", stat)
        r = c.post("/api/dubletten/bereinigen", json={"gruppen": [
            {"nr": g["nr"], "behalten": [behalten["id"]], "weg": [x["id"] for x in g["bilder"] if x is not behalten]}]})
    assert r.status_code == 400
    assert a.exists() and b.exists()


# ---------------------------------------------------------------- Kaputte Dateien

def _gif(tmp_path):
    r = np.random.default_rng(1)
    bilder = [Image.fromarray(r.integers(0, 255, (60, 80, 3), dtype=np.uint8)) for _ in range(4)]
    puffer = io.BytesIO()
    bilder[0].save(puffer, "GIF", save_all=True, append_images=bilder[1:])
    return puffer.getvalue()


def test_abgeschnittene_animation_wird_gefunden(tmp_path):
    d, p = _gif(tmp_path), tmp_path / "x.gif"
    for modus in ("schnell", "gruendlich"):
        for daten, soll in ((d, "ok"), (d + b"\0\0", "ok"), (d + b"Anhang", "ok"), (d[:-1], "ok"),
                            (d[:len(d) // 2], "abgeschnitten"), (d[:-200], "abgeschnitten")):
            p.write_bytes(daten)
            assert dateipruefung.pruefen(p, modus)["befund"] == soll, (modus, len(daten))


def test_geloeschte_fassung_verdeckt_die_heile_nicht(zustand, heim):
    kaputt = mache_bild(heim / "backup" / "foto.jpg", groesse=(400, 300))
    gross = mache_bild(heim / "backup" / "b" / "foto.jpg", farbe=(0, 0, 200), groesse=(800, 600))
    klein = mache_bild(heim / "backup" / "c" / "foto.jpg", farbe=(0, 200, 0), groesse=(200, 150))
    c = _client(zustand)
    _index(c)
    kaputt.write_bytes(b"")
    gross.unlink()
    c.post("/api/dateipruefung/starten", json={"modus": "gruendlich", "alles": True})
    warte(lambda: not zustand.pruefung.status["laeuft"])
    datei = next(x for x in c.get("/api/dateipruefung").json()["dateien"] if x["pfad"] == str(kaputt))
    assert datei["ersatz"] and datei["ersatz"]["pfad"] == str(klein)
