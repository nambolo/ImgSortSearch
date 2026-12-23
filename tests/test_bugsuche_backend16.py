"""Bugsuche Installation, Update, Start, Datenbank und Sicherung, Runde 8."""
import time

import pytest
from fastapi.testclient import TestClient

from imgsortsearch import metadata
from imgsortsearch.server import Zustand, erstelle_app
from tests.test_bugsuche_backend15 import KOPF, _nach_verlust, _pfade, _sortieren


def _zuruecksetzen(z):
    r = TestClient(erstelle_app(z), headers=KOPF).post("/api/index/zuruecksetzen", json={"bestaetigt": True})
    assert r.status_code == 200, r.text
    assert z.db.eins("SELECT COUNT(*) FROM bilder")[0] == 0


def _zuruecknehmen(z):
    c = TestClient(erstelle_app(z), headers=KOPF)
    lauf = c.get("/api/protokolle").json()["protokolle"][0]["id"]
    assert c.post(f"/api/protokolle/{lauf}/rueckgaengig?echt=true").json()["anzahl"]


@pytest.mark.parametrize("ziel", ["sortiert", "backup/sortiert"])
def test_einsortierte_bilder_kommen_nach_dem_zuruecksetzen_wieder(zustand, heim, ziel):
    """Im Zielordner nimmt der Indexlauf nichts Unbekanntes auf: nach "Index zurücksetzen" fehlten sie für immer."""
    zustand.indexer._lauf(None)
    _sortieren(zustand, heim / ziel)
    vorher = _pfade(zustand)
    assert len(vorher) == 5 and all("sortiert" in p for p in vorher)
    _zuruecksetzen(zustand)
    _zuruecksetzen(zustand)  # noch einmal, ohne Indexlauf dazwischen
    zustand.indexer._lauf(None)
    assert _pfade(zustand) == vorher
    assert zustand.db.meta("einsortiert_offen") == "{}"


def test_zielordner_beim_indexlauf_nicht_angeschlossen(zustand, heim):
    zustand.indexer._lauf(None)
    _sortieren(zustand, heim / "sortiert")
    vorher = _pfade(zustand)
    _zuruecksetzen(zustand)
    (heim / "sortiert").rename(heim / "weg")
    zustand.indexer._lauf(None)
    assert not _pfade(zustand)
    (heim / "weg").rename(heim / "sortiert")
    zustand.indexer._lauf(None)
    assert _pfade(zustand) == vorher


def test_zuruecksetzen_und_dann_index_verloren(zustand, heim):
    zustand.indexer._lauf(None)
    _sortieren(zustand, heim / "sortiert")
    vorher = _pfade(zustand)
    _zuruecksetzen(zustand)
    zustand.sicherung.sichern(zustand.db.datei)
    assert _pfade(_nach_verlust(zustand, heim)) == vorher


def test_neuanfang_mit_anderen_ordnern_ohne_die_alten_bilder(zustand, heim):
    zustand.indexer._lauf(None)
    _sortieren(zustand, heim / "sortiert")
    _zuruecksetzen(zustand)
    (heim / "andere").mkdir()
    zustand.e.aktualisieren({"quellen": [str(heim / "andere")], "sortieren": {"ziel": str(heim / "neu")}})
    zustand.indexer._lauf(None)
    assert not _pfade(zustand)


@pytest.mark.parametrize("weg", ["zurueckgesetzt", "verloren"])
def test_kopien_am_platz_frueher_verschobener_bilder_bleiben_draussen(zustand, heim, weg):
    """Verschoben, zurückgenommen, dann kopiert: im Zielordner liegen Kopien unter denselben Namen. Die Protokolle nannten sie
    noch als verschoben, und jedes Bild stand danach doppelt im Index."""
    zustand.indexer._lauf(None)
    vorher = _pfade(zustand)
    _sortieren(zustand, heim / "sortiert")
    _zuruecknehmen(zustand)
    _sortieren(zustand, heim / "sortiert", "kopieren")
    assert any((heim / "sortiert").rglob("*.jpg"))
    if weg == "verloren":
        assert _pfade(_nach_verlust(zustand, heim)) == vorher
    else:
        _zuruecksetzen(zustand)
        zustand.indexer._lauf(None)
        assert _pfade(zustand) == vorher


def test_nach_teilweisem_rueckgaengig_noch_einmal_verschoben(zustand, heim, monkeypatch):
    """Ein nur teilweise zurückgenommener Lauf behält seinen Merker. Später wieder an denselben Platz Verschobenes galt als
    zurückgenommen und fehlte nach der Wiederherstellung."""
    zustand.indexer._lauf(None)
    alt = sorted(_pfade(zustand))[0]
    _sortieren(zustand, heim / "sortiert")
    vorher = _pfade(zustand)
    with open(alt, "wb") as f:  # Platz belegt: dieses eine Bild kann nicht zurück
        f.write(b"anderes")
    _zuruecknehmen(zustand)
    (heim / alt).unlink()
    zustand.indexer._lauf(None)
    _sortieren(zustand, heim / "sortiert")
    assert _pfade(zustand) == vorher
    _zuruecksetzen(zustand)
    zustand.indexer._lauf(None)
    assert _pfade(zustand) == vorher


@pytest.mark.skipif(not metadata.exiftool_verfuegbar(), reason="exiftool fehlt")
def test_zweimal_getaggt_beide_laeufe_lassen_sich_abschliessen(zustand, heim):
    """Beide Läufe teilen sich eine Sicherung. Der spätere setzte alles zurück, der frühere meldete danach "hat keine Dateien
    verändert" und blieb für immer offen."""
    zustand.indexer._lauf(None)
    vorher = {p: p.read_bytes() for p in (heim / "backup").rglob("*.jpg")}
    zustand.e.aktualisieren({"sortieren": {"beschreibung": "keine"}})
    c = TestClient(erstelle_app(zustand), headers=KOPF)
    for kategorie in ("Privat", "Arbeit"):
        ids = [r["id"] for r in zustand.db.abfrage("SELECT id FROM bilder")]
        assert c.post("/api/bilder/kategorie", json={"ids": ids, "kategorie": kategorie}).status_code == 200
        _sortieren(zustand, heim / "sortiert", "nur_taggen", tags="einbetten")
    assert any(p.read_bytes() != inhalt for p, inhalt in vorher.items())
    for _ in range(2):
        lauf = next(p["id"] for p in c.get("/api/protokolle").json()["protokolle"] if not p["rueckgaengig"])
        c.post(f"/api/protokolle/{lauf}/rueckgaengig?echt=true")
    assert all(p["rueckgaengig"] for p in c.get("/api/protokolle").json()["protokolle"])
    assert {p: p.read_bytes() for p in vorher} == vorher


def _von_hand(z):
    """Pfad -> Kategorie von Hand"""
    return {r["pfad"]: r["kategorie_manuell"] for r in z.db.abfrage("SELECT pfad, kategorie_manuell FROM bilder")}


def _mit_kategorie(z):
    z.indexer._lauf(None)
    with z.db.verbindung() as v:
        v.execute("UPDATE bilder SET kategorie_manuell='Privat'")


def test_kategorien_nach_verschieben_zuruecknehmen_verschieben(zustand, heim, monkeypatch):
    """Seit der Sicherung verschoben, ganz zurückgenommen und woandershin verschoben: der erste Lauf führte auf eine falsche
    Fährte, und alles von Hand Eingegebene war nach der Wiederherstellung weg."""
    _mit_kategorie(zustand)
    zustand.sicherung.sichern(zustand.db.datei)
    monkeypatch.setattr(zustand.sicherung, "bei_bedarf", lambda *a, **k: False)
    _sortieren(zustand, heim / "eins")
    _zuruecknehmen(zustand)
    for p in (heim / "daten" / "protokolle").glob("*.zurueck"):
        p.unlink()
    time.sleep(1.1)  # Läufe in derselben Sekunde haben keine feste Reihenfolge
    _sortieren(zustand, heim / "zwei")
    vorher = _von_hand(zustand)
    assert len(vorher) == 5 and set(vorher.values()) == {"Privat"} and all("zwei" in p for p in vorher)
    assert _von_hand(_nach_verlust(zustand, heim)) == vorher


def test_kategorien_wenn_am_alten_platz_wieder_eine_kopie_liegt(zustand, heim, monkeypatch):
    _mit_kategorie(zustand)
    _sortieren(zustand, heim / "eins")
    zustand.sicherung.sichern(zustand.db.datei)
    monkeypatch.setattr(zustand.sicherung, "bei_bedarf", lambda *a, **k: False)
    time.sleep(1.1)
    _sortieren(zustand, heim / "zwei")
    time.sleep(1.1)
    _sortieren(zustand, heim / "eins", "kopieren")
    vorher = _von_hand(zustand)
    assert len(vorher) == 5 and all("zwei" in p for p in vorher)
    assert _von_hand(_nach_verlust(zustand, heim)) == vorher
