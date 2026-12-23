"""Bugsuche Runde 6: von außen bearbeitete Bilder beim Sortieren, Taggen und Aussortieren, „Ist in Ordnung“ nach dem
Taggen, Kopien und Ordner nach Rückgängig in anderer Reihenfolge, Lesefehler vor dem Aussortieren."""
import os
from pathlib import Path

import pytest

from imgsortsearch import dateipruefung, sortieren
from tests.conftest import mache_bild
from tests.test_bugsuche_sortieren_dubletten4 import _a, _lauf, braucht_exiftool
from tests.test_bugsuche_sortieren_dubletten6 import VERSCHIEBEN, Laeufe, _client, _index
from tests.test_dubletten import warte


def _sortieren(c, z, tmp_path, **s):
    e = c.post("/api/sortieren/ausfuehren", json={"einstellungen": dict(
        {"modus": "verschieben", "ziel": str(tmp_path / "ziel"), "ordner": "{kategorie}", "umbenennen": False,
         "tags": "keine"}, **s)})
    assert e.status_code == 200, e.text
    warte(lambda: not z.sortier_status["laeuft"])
    assert not z.sortier_status["ergebnis"]["fehler"]
    return z.sortier_status["protokoll_id"]


def _zurueck(c, pid):
    e = c.post(f"/api/protokolle/{pid}/rueckgaengig?echt=true").json()
    assert e["anzahl"] and not e["fehlgeschlagen"], e
    return e


def _bild(z, name):
    return dict(z.db.eins("SELECT * FROM bilder WHERE pfad LIKE ?", (f"%{name}",)))


def _gelesen(c, z, monkeypatch):
    """Indexlauf; liefert die Namen der neu eingelesenen Dateien."""
    erg, echt = [], z.indexer._metadaten_lesen

    def spion(pfade, *a, **k):
        erg.extend(Path(p).name for p in pfade)
        return echt(pfade, *a, **k)
    with monkeypatch.context() as m:
        m.setattr(z.indexer, "_metadaten_lesen", spion)
        _index(c)
    return erg


def _bearbeiten(pfad):
    """In einem anderen Programm geändert: neuer Inhalt, neue Zeit."""
    zeit = os.stat(pfad).st_mtime + 500
    mache_bild(Path(pfad), farbe=(10, 90, 10), groesse=(80, 40))
    os.utime(pfad, (zeit, zeit))


# ---------------------------------------------------------------- Von außen bearbeitet, dann sortiert

def test_bearbeitetes_bild_wird_nach_dem_verschieben_neu_eingelesen(zustand, tmp_path, monkeypatch):
    c = _client(zustand)
    _index(c)
    _bearbeiten(_bild(zustand, "a.jpg")["pfad"])
    pid = _sortieren(c, zustand, tmp_path)
    assert _gelesen(c, zustand, monkeypatch) == ["a.jpg"] and _bild(zustand, "a.jpg")["breite"] == 80
    assert _gelesen(c, zustand, monkeypatch) == []
    _bearbeiten(_bild(zustand, "b.jpg")["pfad"])
    _zurueck(c, pid)  # ebenso beim Zurücklegen
    assert _gelesen(c, zustand, monkeypatch) == ["b.jpg"]


@braucht_exiftool
def test_bearbeitetes_bild_wird_nach_dem_taggen_neu_eingelesen(zustand, tmp_path, monkeypatch):
    c = _client(zustand)
    _index(c)
    _bearbeiten(_bild(zustand, "a.jpg")["pfad"])
    _sortieren(c, zustand, tmp_path, modus="nur_taggen", tags="einbetten")
    assert _gelesen(c, zustand, monkeypatch) == ["a.jpg"]


@braucht_exiftool
def test_bearbeitetes_bild_wird_nach_dem_metadaten_editor_neu_eingelesen(zustand, monkeypatch):
    c = _client(zustand)
    _index(c)
    b = _bild(zustand, "a.jpg")
    _bearbeiten(b["pfad"])
    e = c.post(f"/api/bild/{b['id']}/metadaten", json={"aenderungen": [{"schluessel": "XMP-dc:Title", "wert": "T"}]})
    assert e.status_code == 200, e.text
    assert _gelesen(c, zustand, monkeypatch) == ["a.jpg"]


def test_bearbeitetes_bild_behaelt_kategorie_nach_aussortieren_und_rueckgaengig(zustand, monkeypatch):
    c = _client(zustand)
    _index(c)
    b = _bild(zustand, "a.jpg")
    with zustand.db.verbindung() as v:
        v.execute("UPDATE bilder SET kategorie_manuell='Privat' WHERE id=?", (b["id"],))
    Path(b["pfad"]).write_bytes(Path(b["pfad"]).read_bytes()[:-200])  # beim Bearbeiten abgeschnitten
    zeit = b["mtime"] + 500
    os.utime(b["pfad"], (zeit, zeit))
    c.post("/api/dateipruefung/starten", json={"modus": "gruendlich"})
    warte(lambda: not zustand.pruefung.status["laeuft"])
    e = c.post("/api/dateipruefung/aussortieren", json={"ids": [b["id"]], "ziel": "quarantaene"}).json()
    assert e["erledigt"] == [b["id"]]
    _zurueck(c, e["protokoll_id"])
    assert _bild(zustand, "a.jpg")["kategorie_manuell"] == "Privat"
    assert _gelesen(c, zustand, monkeypatch) == ["a.jpg"]  # die Bearbeitung selbst wird bemerkt
    assert _bild(zustand, "a.jpg")["kategorie_manuell"] == "Privat"


# ---------------------------------------------------------------- „Ist in Ordnung“

@braucht_exiftool
def test_in_ordnung_bleibt_nach_verschieben_mit_tags_und_zurueck(zustand, tmp_path):
    c = _client(zustand)
    _index(c)
    b = _bild(zustand, "a.jpg")
    c.post("/api/dateipruefung/starten", json={"modus": "gruendlich"})
    warte(lambda: not zustand.pruefung.status["laeuft"])
    with zustand.db.verbindung() as v:
        v.execute("UPDATE dateipruefung SET befund='luecke' WHERE bild_id=?", (b["id"],))
    dateipruefung.als_ok_markieren(zustand.db, [b["id"]])
    pid = _sortieren(c, zustand, tmp_path, tags="einbetten")
    assert _bild(zustand, "a.jpg")["groesse"] != b["groesse"] and not zustand.pruefung.offen("gruendlich")
    _zurueck(c, pid)
    assert _bild(zustand, "a.jpg")["groesse"] == b["groesse"] and not zustand.pruefung.offen("gruendlich")


# ---------------------------------------------------------------- Rückgängig in anderer Reihenfolge

def test_kopie_einer_kopie_geht_weg_wenn_die_erste_schon_zurueck_ist(tmp_path):
    p = mache_bild(tmp_path / "a" / "x.jpg")
    Path(f"{p}.xmp").write_text("lightroom", "utf-8")
    lauf, kopieren = Laeufe(), {"modus": "kopieren", "tags": "keine"}
    eins = lauf.dazu(_lauf(tmp_path, [_a(p)], ziel=str(tmp_path / "z1"), **kopieren))
    zwei = lauf.dazu(_lauf(tmp_path, [_a(tmp_path / "z1" / "Arbeit" / "x.jpg")], ziel=str(tmp_path / "z2"), **kopieren))
    lauf.zurueck(eins)
    lauf.zurueck(zwei)
    assert not lauf.offen and p.exists() and not (tmp_path / "z1").exists() and not (tmp_path / "z2").exists()


def test_kopie_einer_kopie_bleibt_wenn_das_bild_seitdem_anders_ist(tmp_path):
    p = mache_bild(tmp_path / "a" / "x.jpg")
    lauf, kopieren = Laeufe(), {"modus": "kopieren", "tags": "keine"}
    eins = lauf.dazu(_lauf(tmp_path, [_a(p)], ziel=str(tmp_path / "z1"), **kopieren))
    zwei = lauf.dazu(_lauf(tmp_path, [_a(tmp_path / "z1" / "Arbeit" / "x.jpg")], ziel=str(tmp_path / "z2"), **kopieren))
    _bearbeiten(p)
    lauf.zurueck(eins)
    lauf.zurueck(zwei)
    assert (tmp_path / "z2" / "Arbeit" / "x.jpg").exists()


def _titel(c, bild_id, wert):
    assert c.post(f"/api/bild/{bild_id}/metadaten",
                  json={"aenderungen": [{"schluessel": "XMP-dc:Title", "wert": wert}]}).status_code == 200


@braucht_exiftool
def test_kopie_geht_weg_wenn_verschieben_und_metadaten_davor_schon_zurueck_sind(zustand, tmp_path):
    c = _client(zustand)
    _index(c)
    eins = _sortieren(c, zustand, tmp_path)
    b = _bild(zustand, "a.jpg")
    _titel(c, b["id"], "T")
    zwei = zustand.db.eins("SELECT MAX(id) FROM protokolle")[0]
    drei = _sortieren(c, zustand, tmp_path, modus="kopieren", ziel=str(tmp_path / "kopien"))
    for pid in (eins, zwei, drei):
        _zurueck(c, pid)
    assert not (tmp_path / "kopien").exists() and not (tmp_path / "ziel").exists()


@braucht_exiftool
def test_leerer_ordner_verschwindet_wenn_die_sicherung_ihn_festhielt(zustand, tmp_path):
    c = _client(zustand)
    _index(c)
    eins = _sortieren(c, zustand, tmp_path)
    _titel(c, _bild(zustand, "a.jpg")["id"], "T")
    zwei = zustand.db.eins("SELECT MAX(id) FROM protokolle")[0]
    _zurueck(c, eins)
    _zurueck(c, zwei)
    assert not (tmp_path / "ziel").exists()


# ---------------------------------------------------------------- Kaputte Dateien

@pytest.mark.parametrize("heil", [True, False])
def test_lesefehler_wird_vor_dem_aussortieren_noch_einmal_geprueft(zustand, monkeypatch, heil):
    """Wackelkontakt oder Netzwerkfehler bei der Prüfung: die heile Datei darf nicht in die Quarantäne."""
    c = _client(zustand)
    _index(c)
    b = _bild(zustand, "a.jpg")
    c.post("/api/dateipruefung/starten", json={"modus": "gruendlich"})
    warte(lambda: not zustand.pruefung.status["laeuft"])
    with zustand.db.verbindung() as v:
        v.execute("UPDATE dateipruefung SET befund='unlesbar' WHERE bild_id=?", (b["id"],))
    if not heil:
        monkeypatch.setattr(dateipruefung, "pruefen", lambda p, m="": dict(dateipruefung._befund("unlesbar"), modus=m))
    e = c.post("/api/dateipruefung/aussortieren", json={"ids": [b["id"]], "ziel": "quarantaene"})
    assert e.status_code == (400 if heil else 200) and Path(b["pfad"]).exists() == heil
