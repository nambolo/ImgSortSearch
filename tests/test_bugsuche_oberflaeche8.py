"""Bugsuche Oberfläche 8 (2026-12-22): Dubletten nach dem Sortieren, leeres Namensschema."""
import shutil
import time

import pytest
from fastapi.testclient import TestClient

from imgsortsearch.server import erstelle_app


@pytest.fixture
def client(zustand, heim):
    q = heim / "backup"
    (q / "kopien").mkdir()
    shutil.copy2(q / "a.jpg", q / "kopien" / "a.jpg")
    c = TestClient(erstelle_app(zustand))
    c.headers["x-imgsortsearch"] = "1"
    c.post("/api/index/start")
    warte(lambda: zustand.indexer.status["laeuft"])
    c.post("/api/dubletten/suchen")
    warte(lambda: zustand.dubletten.status["laeuft"] or zustand.dubletten_ergebnis is None)
    return c


def warte(laeuft):
    for _ in range(400):
        if not laeuft():
            return
        time.sleep(0.05)
    raise AssertionError("hängt")


def sortieren(client, zustand, **einstellungen):
    s = {"modus": "nur_taggen", "tags": "keine", "umbenennen": True, "name": "neu_{original}", **einstellungen}
    r = client.post("/api/sortieren/ausfuehren", json={"einstellungen": s})
    assert r.status_code == 200, r.text
    warte(lambda: zustand.sortier_status["laeuft"])
    return zustand.sortier_status["ergebnis"]


def gruppe_mit_a(client):
    gruppen = client.get("/api/dubletten?gruppen=true").json()["ergebnis"]["gruppen"]
    return next(g for g in gruppen if g["art"] == "exakt" and any("a.jpg" in b["name"] for b in g["bilder"]))


def bereinigen(client, g):
    behalten = [b["id"] for b in g["bilder"] if b["behalten"]]
    weg = [b["id"] for b in g["bilder"] if not b["behalten"]]
    return client.post("/api/dubletten/bereinigen", json={"ziel": "quarantaene", "gruppen": [
        {"nr": g["nr"], "behalten": behalten, "weg": weg}]})


@pytest.mark.parametrize("neustart", [False, True])
def test_dubletten_nach_umbenennen_bereinigen(client, zustand, neustart):
    if neustart:  # Ergebnis liegt nur auf der Platte, die Ansicht wurde noch nicht geöffnet
        zustand.dubletten_ergebnis, zustand.dubletten_geladen = None, False
    erg = sortieren(client, zustand)
    assert erg["pfade_geaendert"] is True
    g = gruppe_mit_a(client)
    assert {b["name"] for b in g["bilder"]} == {"neu_a.jpg"}
    r = bereinigen(client, g)
    assert r.status_code == 200, r.text
    assert len(r.json()["erledigt"]) == 1 and not r.json()["fehler"]


def test_dubletten_nach_verschieben_und_rueckgaengig(client, zustand, heim):
    vorher = {b["pfad"] for b in gruppe_mit_a(client)["bilder"]}
    sortieren(client, zustand, modus="verschieben", umbenennen=False, ziel=str(heim / "ziel"), ordner="{kategorie}")
    # die zweite, bytegleiche Fassung bleibt als „schon vorhanden“ an ihrem Platz
    assert sum(b["pfad"].startswith(str(heim / "ziel")) for b in gruppe_mit_a(client)["bilder"]) == 1
    pid = client.get("/api/protokolle").json()["protokolle"][0]["id"]
    assert client.post(f"/api/protokolle/{pid}/rueckgaengig?echt=true").status_code == 200
    g = gruppe_mit_a(client)
    assert {b["pfad"] for b in g["bilder"]} == vorher
    assert bereinigen(client, g).status_code == 200


def test_nach_der_suche_bearbeitet_bleibt_auch_nach_umbenennen_liegen(client, zustand):
    """Der neue Pfad wird übernommen, die Größe von der Suche nicht: eine veränderte Kopie bleibt liegen."""
    weg = next(b for b in gruppe_mit_a(client)["bilder"] if not b["behalten"])
    with open(weg["pfad"], "ab") as f:
        f.write(b"bearbeitet")
    sortieren(client, zustand)
    r = bereinigen(client, gruppe_mit_a(client))
    assert not (r.status_code == 200 and r.json()["erledigt"])
    assert "Seit der Suche verändert" in r.text


def test_kopieren_meldet_keine_geaenderten_pfade(client, zustand, heim):
    erg = sortieren(client, zustand, modus="kopieren", umbenennen=False, ziel=str(heim / "ziel"))
    assert erg["pfade_geaendert"] is False


def test_leeres_namensschema_abgelehnt(client):
    for name in ("", "   "):
        r = client.post("/api/sortieren/vorschau", json={"einstellungen": {
            "modus": "nur_taggen", "tags": "keine", "umbenennen": True, "name": name}})
        assert r.status_code == 400 and "Namensschema" in r.json()["detail"]
