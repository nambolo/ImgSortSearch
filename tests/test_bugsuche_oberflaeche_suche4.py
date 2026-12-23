"""Bugsuche Oberfläche Suche 4 (2026-12-23): Kopieren meldet nur Dateien, die es noch gibt."""
import sys

from fastapi.testclient import TestClient

from conftest import mache_bild
from imgsortsearch import zwischenablage
from imgsortsearch.server import erstelle_app


def test_kopieren_zaehlt_fehlende_nicht_mit(zustand, tmp_path, monkeypatch):
    da, weg = mache_bild(tmp_path / "da.jpg"), tmp_path / "weg.jpg"
    with zustand.db.verbindung() as v:
        ids = [v.execute("INSERT INTO bilder (pfad, groesse, mtime) VALUES (?,1,1)", (str(p),)).lastrowid for p in (da, weg)]
    kopiert = []
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(zwischenablage, "_cf_hdrop_setzen", kopiert.extend)
    c = TestClient(erstelle_app(zustand), headers={"X-ImgSortSearch": "1"}, raise_server_exceptions=False)
    r = c.post("/api/bilder/kopieren", json={"ids": ids}).json()
    assert r == {"kopiert": 1, "fehlen": 1, "zuviel": 0}
    assert kopiert == [str(da.resolve())]
