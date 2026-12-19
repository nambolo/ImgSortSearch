"""Bugsuche Oberfläche 7 (2026-12-19): Einstellungen (Bilder-Ordner), Kaputte Dateien (schon gerettet)."""

import pytest
from fastapi.testclient import TestClient

from imgsortsearch.server import erstelle_app
from test_dateipruefung import kaputt, pruefen  # noqa: F401  (Fixture)


@pytest.fixture
def client(zustand):
    c = TestClient(erstelle_app(zustand))
    c.headers["x-imgsortsearch"] = "1"
    return c


def test_relativer_bilder_ordner_abgelehnt(client, zustand):
    """Ein relativer Pfad hinge vom Startordner des Programms ab: neu hinzugefügt wird er abgelehnt."""
    vorher = list(zustand.e["quellen"])
    r = client.post("/api/einstellungen", json={"quellen": vorher + ["Bilder/Urlaub"]})
    assert r.status_code == 400 and "vollständiger Pfad" in r.json()["detail"]
    assert zustand.e["quellen"] == vorher


def test_alter_relativer_bilder_ordner_blockiert_speichern_nicht(client, zustand):
    """Steht aus älteren Versionen schon ein relativer Ordner in der Liste, muss Speichern weiter gehen."""
    zustand.e.aktualisieren({"quellen": zustand.e["quellen"] + ["alt/relativ"]})
    r = client.post("/api/einstellungen", json={"quellen": zustand.e["quellen"], "schwelle": 2.0})
    assert r.status_code == 200, r.text


def test_quarantaene_meldung_nennt_die_richtige_ansicht(client, zustand, heim):
    q = heim / "quarantaene"
    client.post("/api/einstellungen", json={"dubletten": {"quarantaene": str(q)}})
    r = client.post("/api/einstellungen", json={"quellen": zustand.e["quellen"] + [str(q / "neu")]})
    assert r.status_code == 400
    # der Quarantäne-Ordner wird in der Ansicht „Dubletten“ eingestellt, nicht in den Einstellungen
    assert "Ansicht „Dubletten“" in r.json()["detail"]


def test_kaputte_liste_kennt_gerettete_dateien(kaputt):
    """Nach dem Retten zeigt die Liste die Kopie: kein zweiter Retten-Knopf, keine Warnung beim Aussortieren."""
    c, q = kaputt
    d = pruefen(c)
    a = next(f for f in d["dateien"] if f["name"] == "IMG_0001.jpg")
    assert "gerettet" not in a
    r = c.post("/api/dateipruefung/retten", json={"ids": [a["id"]]}).json()
    ziel = r["gerettet"][0]["ziel"]
    liste = c.get("/api/dateipruefung").json()["dateien"]
    neu = next(f for f in liste if f["id"] == a["id"])
    assert neu["gerettet"] == ziel
    assert all("gerettet" not in f for f in liste if f["id"] != a["id"])


def test_geloeschte_rettungskopie_zaehlt_nicht(kaputt):
    from pathlib import Path
    c, q = kaputt
    d = pruefen(c)
    a = next(f for f in d["dateien"] if f["name"] == "IMG_0001.jpg")
    ziel = c.post("/api/dateipruefung/retten", json={"ids": [a["id"]]}).json()["gerettet"][0]["ziel"]
    Path(ziel).unlink()
    neu = next(f for f in c.get("/api/dateipruefung").json()["dateien"] if f["id"] == a["id"])
    assert "gerettet" not in neu
