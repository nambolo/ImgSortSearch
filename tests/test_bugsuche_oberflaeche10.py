"""Funde der Oberflächensuche an Karte und Einstellungen (Runde 10)."""
import time

from fastapi.testclient import TestClient

from imgsortsearch.server import erstelle_app

KOPF = {"x-imgsortsearch": "1"}


def test_status_meldet_fertige_neueinordnung(zustand):
    """Nach „Speichern“ in den Einstellungen wird im Hintergrund neu eingeordnet. Die Oberfläche erfährt über
    den Zähler, wann das fertig ist, sonst zeigte die Trefferliste weiter die alten Kategorien."""
    with TestClient(erstelle_app(zustand)) as c:
        zustand.indexer.starten()
        zustand.indexer._thread.join(60)
        vorher = c.get("/api/status").json()["einordnungen"]
        assert c.post("/api/einstellungen", json={"schwelle": 4}, headers=KOPF).status_code == 200
        ende = time.time() + 20
        while c.get("/api/status").json()["einordnungen"] == vorher and time.time() < ende:
            time.sleep(0.05)
        assert c.get("/api/status").json()["einordnungen"] == vorher + 1


def test_kartenbilder_nicht_im_browser_aufheben(zustand):
    """Mit max-age zeigte die Karte Kartenbilder nach „Gespeicherte Kartenbilder löschen“ weiter an."""
    p = zustand.kacheln.pfad(3, 4, 2)
    p.parent.mkdir(parents=True)
    p.write_bytes(b"\x89PNG\r\n\x1a\n")
    with TestClient(erstelle_app(zustand)) as c:
        r = c.get("/api/karte/kachel/3/4/2.png")
        assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
        assert c.post("/api/karte/leeren", headers=KOPF).status_code == 200
        assert c.get("/api/karte/kachel/3/4/2.png").status_code == 404
