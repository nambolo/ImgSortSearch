"""Bugsuche Runde 7: Rückgängig bei schreibgeschützten Bildern und gesperrten Sicherungen, Rettungskopie einer schon
gelöschten Kopie, kaputte Datei beim Aussortieren gerade gesperrt."""
import errno
import os
import stat
from pathlib import Path

import pytest

from imgsortsearch import dateipruefung, metabearbeiten, sortieren
from tests.conftest import mache_bild
from tests.test_bugsuche_sortieren_dubletten4 import _a, _lauf, _zurueck, braucht_exiftool
from tests.test_bugsuche_sortieren_dubletten6 import Laeufe, _client, _index, ohne_exiftool  # noqa: F401
from tests.test_bugsuche_sortieren_dubletten9 import _sortieren
from tests.test_dubletten import warte


@pytest.fixture
def wie_windows(monkeypatch):
    """Windows ersetzt und löscht keine schreibgeschützten Dateien, Linux schon."""
    def geschuetzt(p):
        return os.path.exists(p) and not os.stat(p).st_mode & stat.S_IWRITE

    replace, unlink = os.replace, os.unlink

    def neu_replace(a, b, **k):
        if geschuetzt(b):
            raise PermissionError(errno.EACCES, "Zugriff verweigert", str(a), None, str(b))
        return replace(a, b, **k)

    def neu_unlink(p, **k):
        if geschuetzt(p):
            raise PermissionError(errno.EACCES, "Zugriff verweigert", str(p))
        return unlink(p, **k)

    monkeypatch.setattr(os, "replace", neu_replace)
    monkeypatch.setattr(os, "unlink", neu_unlink)


# ---------------------------------------------------------------- Schreibgeschützte Bilder (von CD/DVD)

@braucht_exiftool
@pytest.mark.parametrize("modus", ["verschieben", "nur_taggen"])
def test_getaggtes_schreibgeschuetztes_bild_zurueck(tmp_path, wie_windows, modus):
    p = mache_bild(tmp_path / "a" / "x.jpg")
    original = p.read_bytes()
    os.chmod(p, 0o444)
    erg = _lauf(tmp_path, [_a(p)], modus=modus, ziel=str(tmp_path / "ziel"))
    assert erg["zaehler"]["ok"] == 1, erg["fehler"]
    e = _zurueck(erg)
    assert not e["fehlgeschlagen"] and p.read_bytes() == original
    assert not p.stat().st_mode & stat.S_IWRITE  # Schreibschutz wie vorher
    assert [x.name for x in tmp_path.rglob("x.jpg*")] == ["x.jpg"]


@braucht_exiftool
def test_metadaten_editor_bei_schreibgeschuetztem_bild_zurueck(tmp_path, wie_windows):
    p = mache_bild(tmp_path / "x.jpg")
    os.chmod(p, 0o444)
    exif, staende, laeufe = sortieren._Exiftool(), [], []
    try:
        for wert in ("Eins", "Zwei"):  # beim zweiten Mal liegt die Sicherung beim Protokoll
            staende.append(p.read_bytes())
            laeufe.append(metabearbeiten.schreiben(p, [{"schluessel": "IFD0:Artist", "wert": wert}],
                                                   tmp_path / "protokolle", 1, exif))
    finally:
        exif.schliessen()
    for stand, erg in zip(reversed(staende), reversed(laeufe)):
        assert not _zurueck(erg)["fehlgeschlagen"] and p.read_bytes() == stand


def test_schreibgeschuetzte_xmp_ergaenzen_und_zurueck(tmp_path, wie_windows, ohne_exiftool):  # noqa: F811
    p = mache_bild(tmp_path / "x.jpg")
    xmp = tmp_path / "x.jpg.xmp"
    xmp.write_text(sortieren.xmp_sidecar(_a(p, "Alt")), "utf-8")
    vorher = xmp.read_bytes()
    os.chmod(xmp, 0o444)
    erg = _lauf(tmp_path, [_a(p)], tags="sidecar")
    assert not erg["fehler"] and xmp.read_bytes() != vorher and not xmp.stat().st_mode & stat.S_IWRITE
    assert not _zurueck(erg)["fehlgeschlagen"] and xmp.read_bytes() == vorher
    # schon auf diesem Stand: die unnötige Sicherung kommt wieder weg
    assert not _lauf(tmp_path, [_a(p, "Alt")], tags="sidecar")["fehler"]


# ---------------------------------------------------------------- Metadaten lassen sich gerade nicht zurücksetzen

@braucht_exiftool
def test_bild_bleibt_bei_seiner_sicherung_bis_die_metadaten_zurueck_sind(tmp_path, monkeypatch):
    p = mache_bild(tmp_path / "a" / "x.jpg")
    b = mache_bild(tmp_path / "a" / "y.jpg", farbe=(0, 0, 200))
    film = tmp_path / "a" / "x.mov"
    film.write_bytes(b"film")
    original = p.read_bytes()
    erg = _lauf(tmp_path, [_a(p), _a(b)], modus="verschieben", ziel=str(tmp_path / "ziel"))
    neu = tmp_path / "ziel" / "Arbeit" / "x.jpg"
    replace = os.replace

    def gesperrt(a, b, **k):
        if Path(a).name == "x.jpg_original":
            raise PermissionError(errno.EACCES, "gesperrt", str(a))
        return replace(a, b, **k)

    with monkeypatch.context() as m:
        m.setattr(os, "replace", gesperrt)
        e = _zurueck(erg)
    # früher lag das Bild mit den Tags wieder am alten Platz, und der zweite Versuch galt als erledigt
    assert e["fehlgeschlagen"] and neu.exists() and not p.exists() and b.exists()
    assert not film.exists()  # der Film bleibt beim Bild
    e = _zurueck(erg)
    assert not e["fehlgeschlagen"] and p.read_bytes() == original and film.exists()
    assert not (tmp_path / "ziel").exists()


# ---------------------------------------------------------------- Kopien von Kopien

def _kaputt(pfad):
    d = mache_bild(pfad, groesse=(400, 300)).read_bytes()
    pfad.write_bytes(d[:int(len(d) * .7)])
    return pfad


def test_rettungskopie_einer_schon_geloeschten_kopie_geht_weg(zustand, tmp_path):
    q = Path(zustand.e["quellen"][0])
    original = _kaputt(q / "k" / "kaputt.jpg")
    c = _client(zustand)
    _index(c)
    kopieren = _sortieren(c, zustand, tmp_path, modus="kopieren", ziel=str(q / "z"))
    zustand.e.aktualisieren({"sortieren": {"ziel": str(tmp_path / "woanders")}})  # Kopien im Ziel kommen sonst nicht in den Index
    _index(c)
    c.post("/api/dateipruefung/starten", json={"modus": "gruendlich"})
    warte(lambda: not zustand.pruefung.status["laeuft"])
    kopie = next(x for x in c.get("/api/dateipruefung").json()["dateien"] if Path(x["pfad"]).is_relative_to(q / "z"))
    r = c.post("/api/dateipruefung/retten", json={"ids": [kopie["id"]]}).json()
    gerettet = Path(r["gerettet"][0]["ziel"])
    retten = zustand.db.eins("SELECT MAX(id) FROM protokolle")[0]
    for pid in (kopieren, retten):
        c.post(f"/api/protokolle/{pid}/rueckgaengig?echt=true").raise_for_status()
    assert original.exists() and not gerettet.exists()


@braucht_exiftool
def test_kopie_einer_getaggten_schon_geloeschten_kopie_geht_weg(tmp_path):
    p = mache_bild(tmp_path / "a" / "x.jpg")
    lauf = Laeufe()
    eins = lauf.dazu(_lauf(tmp_path, [_a(p)], modus="kopieren", ziel=str(tmp_path / "z1")))
    zwei = lauf.dazu(_lauf(tmp_path, [_a(tmp_path / "z1" / "Arbeit" / "x.jpg")], modus="kopieren", tags="keine",
                           ziel=str(tmp_path / "z2")))
    lauf.zurueck(eins)
    lauf.zurueck(zwei)
    assert p.exists() and not (tmp_path / "z1").exists() and not (tmp_path / "z2").exists()


# ---------------------------------------------------------------- Kaputte Dateien

@pytest.mark.parametrize("befund", ["gesperrt", "cloud"])
def test_gerade_gesperrte_datei_gilt_nicht_als_heil(zustand, monkeypatch, befund):
    q = Path(zustand.e["quellen"][0])
    pfade = [_kaputt(q / "k" / f"kaputt{n}.jpg") for n in (1, 2)]
    c = _client(zustand)
    _index(c)
    dateipruefung.Pruefung(zustand.db).ausfuehren()
    ids = {Path(x["pfad"]).name: x["id"] for x in c.get("/api/dateipruefung").json()["dateien"]}
    os.utime(pfade[0], (1.5e9, 1.5e9))  # seit der Prüfung geändert, muss also neu geprüft werden
    echt = dateipruefung.pruefen
    monkeypatch.setattr(dateipruefung, "pruefen", lambda p, modus="gruendlich": dict(
        dateipruefung._befund(befund), modus=modus) if p == pfade[0] else echt(p, modus))
    e = c.post("/api/dateipruefung/aussortieren", json={"ids": [ids["kaputt1.jpg"]]})
    assert e.status_code == 400 and "nicht prüfen" in e.json()["detail"]
    e = c.post("/api/dateipruefung/aussortieren", json={"ids": list(ids.values())}).json()
    assert e["erledigt"] == [ids["kaputt2.jpg"]] and e["in_ordnung"] == 0 and e["fehler_anzahl"] == 1
    assert pfade[0].exists() and not pfade[1].exists()
    # bleibt in der Liste, früher verschwand sie als „inzwischen in Ordnung“
    assert [x["id"] for x in c.get("/api/dateipruefung").json()["dateien"]] == [ids["kaputt1.jpg"]]
