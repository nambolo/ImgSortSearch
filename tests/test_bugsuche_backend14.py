"""Bugsuche Installation, Update, Start, Datenbank und Sicherung, Runde 6."""
import io
import json
import time
import zipfile

import pytest
from fastapi.testclient import TestClient

from imgsortsearch import modelle
from imgsortsearch.einstellungen import Einstellungen
from imgsortsearch.server import Zustand, erstelle_app
from imgsortsearch.sicherung import NUMMERN_LUECKE

KOPF = {"x-imgsortsearch": "1"}


def _sortieren(z, c, ziel):
    r = c.post("/api/sortieren/ausfuehren", json={"einstellungen": {"ziel": str(ziel), "modus": "verschieben", "tags": "keine"}})
    assert r.status_code == 200, r.text
    for _ in range(400):
        if not z.sortier_status["laeuft"]:
            return
        time.sleep(0.05)
    raise AssertionError("Sortieren hängt")


def _index_verlieren(z, heim):
    z.db.schliessen()
    for p in (heim / "daten").glob("index.sqlite*"):
        p.unlink()


def _hand(z):
    return {r["id"]: r["pfad"] for r in z.db.abfrage("SELECT id, pfad FROM bilder WHERE kategorie_manuell='Familie'")}


@pytest.fixture
def markiert(zustand):
    zustand.indexer._lauf(None)
    with zustand.db.verbindung() as v:
        v.execute("UPDATE bilder SET kategorie_manuell='Familie'")
    zustand.sicherung.sichern(zustand.db.datei)
    return zustand


def test_nach_der_sicherung_verschobene_bilder_behalten_ihre_kategorie(markiert, heim, monkeypatch):
    """Stromausfall mitten im Sortieren: die Sicherung kennt nur die alten Pfade, der Indexlauf hielt die Bilder für gelöscht."""
    c = TestClient(erstelle_app(markiert), headers=KOPF)
    monkeypatch.setattr(markiert.sicherung, "bei_bedarf", lambda *a, **k: False)
    _sortieren(markiert, c, heim / "ziel")
    erwartet = _hand(markiert)
    assert erwartet and all(str(heim / "ziel") in p for p in erwartet.values())
    _index_verlieren(markiert, heim)
    assert _hand(Zustand()) == erwartet


def test_halb_zurueckgenommener_lauf_nach_wiederherstellung(markiert, heim, monkeypatch):
    c = TestClient(erstelle_app(markiert), headers=KOPF)
    vorher = _hand(markiert)
    _sortieren(markiert, c, heim / "ziel")  # sichert am Ende: die Sicherung kennt die Pfade im Ziel
    monkeypatch.setattr(markiert.sicherung, "bei_bedarf", lambda *a, **k: False)
    pid = c.get("/api/protokolle").json()["protokolle"][0]["id"]
    assert not c.post(f"/api/protokolle/{pid}/rueckgaengig?echt=true").json()["fehlgeschlagen"]
    _index_verlieren(markiert, heim)
    neu = Zustand()
    assert _hand(neu) == vorher
    # ohne Sicherung blieb der Merker: der Lauf lässt sich noch abschließen
    c = TestClient(erstelle_app(neu), headers=KOPF)
    c.post(f"/api/protokolle/{pid}/rueckgaengig?echt=true")
    assert c.get("/api/protokolle").json()["protokolle"][0]["rueckgaengig"] == 1


def test_zurueckgenommener_lauf_bleibt_es_nach_wiederherstellung(markiert, heim):
    c = TestClient(erstelle_app(markiert), headers=KOPF)
    vorher = _hand(markiert)
    _sortieren(markiert, c, heim / "ziel")
    lauf = c.get("/api/protokolle").json()["protokolle"][0]
    c.post(f"/api/protokolle/{lauf['id']}/rueckgaengig?echt=true")
    assert not list((heim / "daten" / "protokolle").glob("*.zurueck"))
    _index_verlieren(markiert, heim)
    neu = Zustand()
    c = TestClient(erstelle_app(neu), headers=KOPF)
    assert [p["rueckgaengig"] for p in c.get("/api/protokolle").json()["protokolle"]] == [1]
    assert _hand(neu) == vorher


def test_wiederherstellung_vergibt_keine_nummern_doppelt(markiert, heim):
    """Seit der Sicherung angelegte Personen und Bilder stehen mit Nummer noch in Protokollen: nicht neu vergeben."""
    hoechste = markiert.db.eins("SELECT MAX(id) FROM bilder")[0]
    _index_verlieren(markiert, heim)
    neu = Zustand()
    for t in ("personen", "gesichter", "bilder"):
        assert int(neu.db.meta(f"nummer_{t}")) >= NUMMERN_LUECKE
    assert neu.db.eins("SELECT MAX(id) FROM bilder")[0] == hoechste  # vorhandene bleiben, wie sie waren


def test_unlesbares_protokoll_verhindert_die_wiederherstellung_nicht(markiert, heim):
    ordner = heim / "daten" / "protokolle"
    ordner.mkdir(exist_ok=True)
    (ordner / "protokoll-x.jsonl").write_text(
        json.dumps({"op": "verschoben", "quelle": ["a"], "ziel": 5, "zeit": "2999-01-01T00:00:00"}), "utf-8")
    vorher = _hand(markiert)
    _index_verlieren(markiert, heim)
    assert _hand(Zustand()) == vorher


def test_verschwundene_einstellungsdatei_kommt_aus_dem_vorigen_stand(tmp_path):
    e = Einstellungen(tmp_path / "einstellungen.json")
    e.aktualisieren({"quellen": ["D:\\Fotos"]})
    e.aktualisieren({"port": 9000})
    e.datei.unlink()
    assert Einstellungen(e.datei)["quellen"] == ["D:\\Fotos"]
    assert e.datei.exists()


def test_luecken_im_gesichtsmodell_archiv_werden_neu_geladen(tmp_path, monkeypatch):
    """Nullen mitten im Archiv (Stromausfall beim Laden): zlib meldete einen Fehler, das Archiv blieb für immer liegen."""
    monkeypatch.setattr(modelle, "modell_ordner", lambda: tmp_path)
    puffer = io.BytesIO()
    with zipfile.ZipFile(puffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for n in modelle.GESICHT_DATEIEN:
            zf.writestr(n, bytes(i * i % 251 for i in range(50000)))
    daten = bytearray(puffer.getvalue())
    daten[60:200] = b"\xff" * 140
    archiv = tmp_path / "buffalo_l" / "buffalo_l.zip"

    def laden(_urls, ziel):
        ziel.write_bytes(daten)
        return ziel
    monkeypatch.setattr(modelle, "lade_datei", laden)
    with pytest.raises(RuntimeError, match="unbrauchbar"):
        modelle.gesichtsmodelle_laden()
    assert not archiv.exists()
