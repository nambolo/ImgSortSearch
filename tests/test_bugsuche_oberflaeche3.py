"""Bugsuche 2026-12-09 (Oberfläche Suche/Personen/Themen/Detail): Komma in Namen, entfernte Kategorie."""
import time

import pytest
from fastapi.testclient import TestClient

from imgsortsearch.server import erstelle_app


@pytest.fixture
def client(zustand):
    c = TestClient(erstelle_app(zustand), headers={"X-ImgSortSearch": "1"}, raise_server_exceptions=False)
    assert c.post("/api/index/start").json()["gestartet"]
    for _ in range(600):
        if not c.get("/api/status").json()["index"]["laeuft"]:
            break
        time.sleep(0.05)
    return c


def test_thema_mit_komma_wird_abgelehnt(client):
    """„Auto, Motorrad“ stand als zwei Themen im Filter, der Sprung aus den Themen fand das Thema nicht."""
    themen = client.get("/api/einstellungen").json()["themen"]
    r = client.post("/api/einstellungen", json={"themen": [{"name": "Auto, Motorrad", "prompt": "auto"}] + themen})
    assert r.status_code == 400 and "Komma" in r.json()["detail"]
    assert client.get("/api/einstellungen").json()["themen"] == themen


def test_kategorie_mit_komma_wird_abgelehnt(client):
    kats = client.get("/api/einstellungen").json()["kategorien"]
    r = client.post("/api/einstellungen", json={"kategorien": kats + [{"name": "Natur, Tiere", "zusatz": True}]})
    assert r.status_code == 400


def test_entfernte_kategorie_gibt_von_hand_gesetzte_bilder_frei(client):
    """Bilder, die von Hand in eine später entfernte Kategorie gelegt wurden, blieben dort hängen."""
    kats = client.get("/api/einstellungen").json()["kategorien"]
    assert client.post("/api/einstellungen", json={"kategorien": kats + [{"name": "Familie"}]}).status_code == 200
    ids = [b["id"] for b in client.get("/api/bilder").json()["bilder"][:2]]
    client.post("/api/bilder/kategorie", json={"ids": ids, "kategorie": "Familie"})
    assert client.get("/api/status").json()["kategorien"].get("Familie") == 2
    assert client.post("/api/einstellungen", json={"kategorien": kats}).status_code == 200
    for _ in range(100):  # neu einordnen läuft im Hintergrund
        if "Familie" not in client.get("/api/status").json()["kategorien"]:
            break
        time.sleep(0.05)
    assert "Familie" not in client.get("/api/status").json()["kategorien"]
    for i in ids:
        assert client.get(f"/api/bild/{i}").json()["kategorie_manuell"] is None


def test_andere_kategorien_behalten_handzuordnung(client):
    kats = client.get("/api/einstellungen").json()["kategorien"]
    i = client.get("/api/bilder").json()["bilder"][0]["id"]
    client.post("/api/bilder/kategorie", json={"ids": [i], "kategorie": "Arbeit"})
    client.post("/api/einstellungen", json={"kategorien": kats + [{"name": "Familie"}]})
    assert client.get(f"/api/bild/{i}").json()["kategorie_manuell"] == "Arbeit"
