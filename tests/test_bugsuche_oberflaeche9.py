"""Bugsuche Oberfläche (2026-12-22, Personen und Themen): Handzuordnung bei Zusatzkategorien, Gesichterzahl."""
import time

import pytest
from fastapi.testclient import TestClient

from imgsortsearch.server import erstelle_app


def warte(laeuft):
    for _ in range(400):
        if not laeuft():
            return
        time.sleep(0.05)
    raise AssertionError("hängt")


@pytest.fixture
def client(zustand):
    c = TestClient(erstelle_app(zustand))
    c.headers["x-imgsortsearch"] = "1"
    c.post("/api/index/start")
    warte(lambda: zustand.indexer.status["laeuft"])
    return c


def test_handzuordnung_ueberlebt_zusatz_hin_und_zurueck(client, zustand):
    """Haken „zusätzlich“ gesetzt, gespeichert, wieder weggenommen: die Zuordnung von Hand war danach verloren."""
    a, b = [r["id"] for r in zustand.db.abfrage("SELECT id FROM bilder ORDER BY id LIMIT 2")]
    client.post("/api/bilder/kategorie", json={"ids": [a, b], "kategorie": "Arbeit"})
    kats = zustand.e["kategorien"]

    def zusatz(an):
        vorher = zustand.einordnungen
        client.post("/api/einstellungen", json={"kategorien": [
            {**k, "zusatz": an} if k["name"] == "Arbeit" else k for k in kats]})
        warte(lambda: zustand.einordnungen == vorher)

    zusatz(True)
    assert "Arbeit" in client.get(f"/api/bild/{a}").json()["zusatz"]
    client.post("/api/bilder/kategorie", json={"ids": [b], "kategorie": "Privat"})
    zusatz(False)
    assert client.get(f"/api/bild/{a}").json()["kategorie_manuell"] == "Arbeit"
    assert client.get(f"/api/bild/{b}").json()["kategorie_manuell"] == "Privat"  # spätere Wahl geht vor
    assert client.get(f"/api/bild/{a}").json()["zusatz"] == []


def test_gesichter_einer_person_mit_gesamtzahl(client):
    """Gezeigt werden höchstens 600 Gesichter, Titel und Rückfrage nannten diese Zahl als Gesamtzahl."""
    p = client.get("/api/personen").json()["personen"][0]
    r = client.get(f"/api/personen/{p['id']}/gesichter").json()
    assert r["gesamt"] == len(r["gesichter"]) == 2
