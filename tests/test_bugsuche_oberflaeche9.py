"""Bugsuche Oberfläche (2026-12-22, Personen und Themen): Einordnen-Stand, Handzuordnung bei Zusatzkategorien, Gesichterzahl."""
import threading
import time

import pytest
from fastapi.testclient import TestClient

from imgsortsearch import server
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


def einordnet(client):
    return client.get("/api/status").json()["einordnet"]


def test_status_meldet_neu_einordnen_bis_es_fertig_ist(client, zustand, monkeypatch):
    """Die Oberfläche lud die Themenzahlen fest nach 1,5 Sekunden neu: dauerte es länger, standen alte oder 0 da."""
    assert not einordnet(client)
    weiter = threading.Event()
    echt = server.alle_neu_einordnen
    monkeypatch.setattr(server, "alle_neu_einordnen", lambda *a, **k: (weiter.wait(10), echt(*a, **k)))
    client.post("/api/einstellungen", json={"themen": zustand.e["themen"]})
    assert einordnet(client)
    weiter.set()
    warte(lambda: einordnet(client))


def test_status_nach_fehler_beim_einordnen(client, zustand, monkeypatch):
    def kaputt(*a, **k):
        raise RuntimeError("Modell fehlt")
    monkeypatch.setattr(server, "alle_neu_einordnen", kaputt)
    client.post("/api/einstellungen", json={"themen": zustand.e["themen"]})
    warte(lambda: einordnet(client))


def test_handzuordnung_ueberlebt_zusatz_hin_und_zurueck(client, zustand):
    """Haken „zusätzlich“ gesetzt, gespeichert, wieder weggenommen: die Zuordnung von Hand war danach verloren."""
    a, b = [r["id"] for r in zustand.db.abfrage("SELECT id FROM bilder ORDER BY id LIMIT 2")]
    client.post("/api/bilder/kategorie", json={"ids": [a, b], "kategorie": "Arbeit"})
    kats = zustand.e["kategorien"]

    def zusatz(an):
        client.post("/api/einstellungen", json={"kategorien": [
            {**k, "zusatz": an} if k["name"] == "Arbeit" else k for k in kats]})
        warte(lambda: einordnet(client))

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
