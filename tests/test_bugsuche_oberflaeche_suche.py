"""Bugsuche 2026-12-07 (Oberfläche Suche/Personen/Themen): Sortierung bei der Suche per Foto."""
import io
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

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


def foto(farbe):
    puffer = io.BytesIO()
    Image.new("RGB", (50, 50), farbe).save(puffer, "JPEG")
    return {"datei": ("ref.jpg", puffer.getvalue(), "image/jpeg")}


def namen(antwort):
    return [Path(b["pfad"]).name for b in antwort["bilder"]]


def test_suche_mit_bild_beachtet_sortierung(client):
    """Die Sortierauswahl wurde bei der Suche per Foto angezeigt, aber still übergangen."""
    # Blau: c.jpg (17.03.) und d.jpg (18.03.) sind gleich ähnlich
    auf = namen(client.post("/api/suche-mit-bild?sortierung=datum_auf", files=foto((10, 10, 240))).json())
    ab = namen(client.post("/api/suche-mit-bild?sortierung=datum_ab", files=foto((10, 10, 240))).json())
    assert auf.index("c.jpg") < auf.index("d.jpg")
    assert ab.index("d.jpg") < ab.index("c.jpg")
    name = namen(client.post("/api/suche-mit-bild?sortierung=name", files=foto((10, 10, 240))).json())
    assert name == sorted(name, key=str.lower)


def test_personensuche_beachtet_sortierung(client):
    auf = namen(client.post("/api/personensuche?sortierung=datum_auf", files=foto((10, 10, 240))).json())
    ab = namen(client.post("/api/personensuche?sortierung=datum_ab", files=foto((10, 10, 240))).json())
    assert auf == ["c.jpg", "d.jpg"] and ab == ["d.jpg", "c.jpg"]


def test_suche_mit_bild_standard_bleibt_aehnlichste_zuerst(client):
    r = namen(client.post("/api/suche-mit-bild", files=foto((240, 10, 10))).json())
    # Rot: a.jpg und der Screenshot passen am besten (gleicher Bildvektor), vor allen anderen
    assert set(r[:2]) == {"a.jpg", "Screenshot_1.png"}
