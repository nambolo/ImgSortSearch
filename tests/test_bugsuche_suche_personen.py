"""Nächtliche Bugsuche 2026-12-05: Suche, Themen, Personen."""
import time
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from conftest import _einheit, mache_bild
from imgsortsearch import personen
from imgsortsearch.server import erstelle_app


def warte(c, max_s=30):
    for _ in range(max_s * 20):
        if not c.get("/api/status").json()["index"]["laeuft"]:
            return
        time.sleep(0.05)
    raise AssertionError("läuft noch")


@pytest.fixture
def client(zustand):
    c = TestClient(erstelle_app(zustand), headers={"X-ImgSortSearch": "1"}, raise_server_exceptions=False)
    assert c.post("/api/index/start").json()["gestartet"]
    warte(c)
    return c


def namen(c, **params):
    return [Path(b["pfad"]).name for b in c.get("/api/bilder", params=params).json()["bilder"]]


def _anna(client):
    pid = client.get("/api/personen").json()["personen"][0]["id"]
    client.post(f"/api/personen/{pid}/name", json={"name": "Anna"})
    return pid


def test_alle_themen_geloescht_raeumt_themenfilter_auf(client, zustand):
    """Wurden alle Themen gelöscht, blieben die alten Themen bei den Bildern stehen (Filter, Suchtext)."""
    assert client.get("/api/filter").json()["themen"]
    zustand.e.aktualisieren({"themen": []})
    client.post("/api/einordnen")
    assert client.get("/api/filter").json()["themen"] == []
    assert {r["tags"] for r in zustand.db.abfrage("SELECT tags FROM bilder")} == {""}
    assert namen(client, q="whiteboard", art="text") == []


def test_geloeschtes_thema_verschwindet_auch_ohne_bildmodell(client, zustand):
    """Ohne Bildvektoren (z. B. Modell fehlt) werden alte Themen behalten, gelöschte aber entfernt."""
    with zustand.db.verbindung() as v:
        v.execute("UPDATE bilder SET clip=NULL")
    zustand.db.clip_vergessen()
    zustand.e.aktualisieren({"themen": [t for t in zustand.e["themen"] if t["name"] != "Hund"]})
    client.post("/api/einordnen")
    tags = {r["tags"] for r in zustand.db.abfrage("SELECT tags FROM bilder")}
    assert tags == {"Whiteboard", "Strand", ""}
    assert [t["name"] for t in client.get("/api/filter").json()["themen"]] == ["Whiteboard", "Strand"]


def test_name_mit_satzzeichen(client):
    """ "Anna," wurde nicht als Name erkannt: die Bedeutungssuche mischte fremde Bilder bei."""
    _anna(client)
    assert set(namen(client, q="Anna,")) == {"c.jpg", "d.jpg"}
    assert set(namen(client, q="„Anna“")) == {"c.jpg", "d.jpg"}


def test_ganzer_name_schlaegt_wortanfang(zustand):
    """ "Jan" fand auch alle Bilder von Jana und Janine. Ein Wortanfang ("Jan" ohne Person Jan) bleibt erlaubt."""
    db = zustand.db
    with db.verbindung() as v:
        jan = v.execute("INSERT INTO personen (name) VALUES ('Jan')").lastrowid
        jana = v.execute("INSERT INTO personen (name) VALUES ('Jana Berg')").lastrowid
        for i, pid in enumerate((jan, jana)):  # Personen ohne Gesichter zählen bei der Suche nicht
            bild = v.execute("INSERT INTO bilder (pfad) VALUES (?)", (f"/x/{i}.jpg",)).lastrowid
            v.execute("INSERT INTO gesichter (bild_id, vektor, person_id) VALUES (?, x'00', ?)", (bild, pid))
    assert personen.namen_treffer(db, "jan") == ([jan], "", True)
    assert personen.namen_treffer(db, "Jana") == ([jana], "", True)
    assert personen.namen_treffer(db, "ber strand") == ([jana], "strand", False)
    with db.verbindung() as v:
        v.execute("DELETE FROM personen WHERE id=?", (jan,))
    assert personen.namen_treffer(db, "jan")[0] == [jana]


def test_veraltete_personen_geben_verstaendliche_meldung(client, zustand):
    """Nach einem Neugruppieren im Hintergrund gibt es angezeigte Personen nicht mehr:
    früher Serverfehler (500) oder eine Umbenennung, die still ins Leere ging."""
    pid = client.get("/api/personen").json()["personen"][0]["id"]
    g = [r["id"] for r in zustand.db.abfrage("SELECT id FROM gesichter")]
    for pfad, daten in (("/api/gesichter/zuweisen", {"gesichter": g[:1], "person": 999}),
                        ("/api/personen/999/name", {"name": "Anna"}),
                        ("/api/personen/zusammenfuehren", {"ziel": pid, "quellen": [999]}),
                        ("/api/personen/zusammenfuehren", {"ziel": 999, "quellen": [pid]}),
                        ("/api/personen/verschieden", {"a": pid, "b": 999}),
                        ("/api/personen/vorschlag", {"ziel": 999, "ja": [], "nein": [pid]})):
        r = client.post(pfad, json=daten)
        assert r.status_code == 409, (pfad, r.status_code)
        assert "neu laden" in r.json()["detail"]
    # nichts verändert
    assert client.get("/api/personen").json()["personen"][0] == {**client.get("/api/personen").json()["personen"][0],
                                                                 "id": pid, "name": None}
    assert {r["person_id"] for r in zustand.db.abfrage("SELECT person_id FROM gesichter")} == {pid}


def test_personensuche_mit_filter_findet_auch_hinter_den_ersten_2000(client, zustand, heim):
    """Mit Filter wurden nur die 2000 ähnlichsten Gesichter gefiltert: eine Person mit vielen Bildern
    (man selbst) fand für ein bestimmtes Jahr fast nichts."""
    db = zustand.db
    v_a = _einheit("person-a")
    bild = db.eins("SELECT id FROM bilder WHERE pfad LIKE '%c.jpg'")["id"]
    with db.verbindung() as v:
        for i in range(2100):  # 2100 sehr ähnliche Gesichter auf Bildern aus 2020
            bid = v.execute("INSERT INTO bilder (pfad, datum) VALUES (?, '2020:01:01 10:00:00')",
                            (str(heim / f"viel/{i}.jpg"),)).lastrowid
            v.execute("INSERT INTO gesichter (bild_id, x, y, w, h, score, vektor, modell) VALUES (?,0,0,1,1,1,?,?)",
                      (bid, (v_a * 1.0).astype(np.float16).tobytes(), personen.GESICHT_KENNUNG))
    datei = (heim / "backup" / "c.jpg").read_bytes()
    alle = client.post("/api/personensuche", files={"datei": ("c.jpg", datei)}).json()
    assert alle["gesamt"] == 2000  # ohne Filter wie bisher höchstens 2000
    r = client.post("/api/personensuche", params={"jahr": "2024"}, files={"datei": ("c.jpg", datei)}).json()
    assert {b["name"] for b in r["bilder"]} == {"c.jpg", "d.jpg"}
    assert db.eins("SELECT datum FROM bilder WHERE id=?", (bild,))["datum"].startswith("2024")
    # Gesicht mit negativer Nummer: das größte, keine Überraschung
    assert client.post("/api/personensuche", params={"gesicht": -1},
                       files={"datei": ("c.jpg", datei)}).json()["gewaehlt"] == 0
