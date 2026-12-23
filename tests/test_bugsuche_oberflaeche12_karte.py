"""Funde der Oberflächensuche an Karte und Einstellungen (Runde 12)."""
from fastapi.testclient import TestClient

from imgsortsearch.server import erstelle_app

KOPF = {"x-imgsortsearch": "1"}


def test_nachholen_zaehlt_spaeter_eingeschaltete_gesichter(zustand):
    """Gesichtserkennung erst nach dem ersten Indexlauf eingeschaltet: die Statuszahl „offen“ blieb 0 und die
    Oberfläche meldete „Index ist aktuell“, obwohl bei allen Bildern die Gesichter fehlten."""
    with TestClient(erstelle_app(zustand)) as c:
        assert c.post("/api/einstellungen", json={"gesichter": {"aktiv": False}}, headers=KOPF).status_code == 200
        zustand.indexer.starten()
        zustand.indexer._thread.join(60)
        assert c.get("/api/index/nachholen").json() == {"anzahl": 0, "laeuft": False, "gemerkt": False}

        c.post("/api/einstellungen", json={"gesichter": {"aktiv": True}}, headers=KOPF)
        s = c.get("/api/status").json()
        assert s["offen"] == 0 and s["gesamt"] > 0
        assert c.get("/api/index/nachholen").json()["anzahl"] == zustand.indexer.db.eins(
            "SELECT COUNT(*) n FROM bilder WHERE fehler IS NULL")["n"]

        zustand.indexer.starten()
        zustand.indexer._thread.join(60)
        assert c.get("/api/index/nachholen").json()["anzahl"] == 0
