"""Funde der Oberflächensuche an Karte und Einstellungen (Runde 14)."""
import json

from fastapi.testclient import TestClient

from imgsortsearch.server import erstelle_app

KOPF = {"x-imgsortsearch": "1"}


def _lauf(zustand):
    zustand.indexer.starten()
    zustand.indexer._thread.join(60)


def _gesichter(c, an):
    assert c.post("/api/einstellungen", json={"gesichter": {"aktiv": an}}, headers=KOPF).status_code == 200


def test_nachholen_bleibt_bis_zum_naechsten_lauf_gemerkt(zustand):
    """Nach dem Neuladen oder einem Neustart hieß es wieder „Index ist aktuell“, obwohl die Gesichter fehlten."""
    with TestClient(erstelle_app(zustand)) as c:
        _gesichter(c, False)
        _lauf(zustand)
        assert c.get("/api/index/nachholen").json()["gemerkt"] is False
        _gesichter(c, True)
        n = c.get("/api/index/nachholen").json()
        assert n["gemerkt"] is True and n["anzahl"] > 0
        _lauf(zustand)
        assert c.get("/api/index/nachholen").json() == {"anzahl": 0, "laeuft": False, "gemerkt": False}


def test_waehrend_des_laufs_eingeschaltet_bleibt_gemerkt(zustand):
    with TestClient(erstelle_app(zustand)) as c:
        _gesichter(c, False)
        zustand.indexer.nach_lauf.append(lambda: _gesichter(c, True))
        _lauf(zustand)
        assert c.get("/api/index/nachholen").json()["gemerkt"] is True


def test_geschlossener_hinweis_laesst_neu_einlesen_stehen(zustand):
    """Hinweis nach dem Wiederherstellen weggeklickt: links stand sofort „Index ist aktuell“."""
    zustand.db.meta_setzen("wiederhergestellt", json.dumps({"zeit": "2026-12-23T06:00:00", "personen": 1, "bilder": 2}))
    with TestClient(erstelle_app(zustand)) as c:
        s = c.get("/api/status").json()
        assert s["hinweis"]["art"] == "wiederhergestellt" and s["neu_einlesen"]
        c.post("/api/sicherung/gelesen", headers=KOPF)
        s = c.get("/api/status").json()
        assert s["hinweis"] is None and s["neu_einlesen"]
        _lauf(zustand)
        assert not c.get("/api/status").json()["neu_einlesen"]


def test_status_meldet_neue_sicherung(zustand):
    with TestClient(erstelle_app(zustand)) as c:
        vorher = c.get("/api/status").json()["sicherungen"]
        zustand.db.meta_setzen("x", "1")
        assert zustand.sicherung.bei_bedarf(zustand.db, sofort=True)
        assert c.get("/api/status").json()["sicherungen"] == vorher + 1
