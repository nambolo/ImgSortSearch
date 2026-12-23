"""Bugsuche Oberfläche 11 (2026-12-22): Dubletten mit fehlenden Dateien, Rückgängig ohne Wirkung, Gerettetes nach
dem Sortieren, leerer Index, Dublettensuche und Sortieren nicht gleichzeitig."""
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from imgsortsearch import papierkorb
from imgsortsearch.server import erstelle_app
from test_bugsuche_oberflaeche8 import bereinigen, client, gruppe_mit_a, sortieren  # noqa: F401  (Fixture)
from test_dateipruefung import kaputt, pruefen  # noqa: F401  (Fixture)


def laeufe(c):
    return c.get("/api/protokolle").json()["protokolle"]


def zurueck(c, pid, echt=True):
    r = c.post(f"/api/protokolle/{pid}/rueckgaengig?echt={'true' if echt else 'false'}")
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.parametrize("behalten_fehlt", [False, True])
def test_dublette_fehlt_auf_der_platte(client, zustand, heim, behalten_fehlt):  # noqa: F811
    """Im Explorer verschoben: die Gruppe scheiterte bei jedem Versuch wieder und blieb stehen."""
    g = gruppe_mit_a(client)
    b = next(b for b in g["bilder"] if bool(b["behalten"]) == behalten_fehlt)
    Path(b["pfad"]).rename(heim / "woanders.jpg")
    r = bereinigen(client, g)
    if behalten_fehlt:
        assert r.status_code == 400 and b["pfad"] in r.json()["detail"]
        assert all(Path(x["pfad"]).exists() for x in g["bilder"] if x is not b)  # die übrige Fassung bleibt
    else:
        assert r.json()["erledigt"] == [] and r.json()["fehlen"] == 1
        assert "nicht mehr vorhanden" in r.json()["fehler"][0]
    gruppen = client.get("/api/dubletten?gruppen=true").json()["ergebnis"]["gruppen"]
    assert all(x["id"] != b["id"] for gg in gruppen for x in gg["bilder"])
    # im Index bleibt das Bild bis zum nächsten Lauf (der erkennt verschobene Dateien)
    assert zustand.db.eins("SELECT 1 FROM bilder WHERE id=?", (b["id"],))


def test_schon_bereinigte_gruppe_verstaendlich(client):  # noqa: F811
    """Zweites Fenster mit alter Liste: bisher „Nicht gefunden: 22“."""
    g = gruppe_mit_a(client)
    assert bereinigen(client, g).status_code == 200
    r = bereinigen(client, g)
    assert r.status_code == 400 and "Schon bereinigt" in r.json()["detail"]


def test_kopieren_zurueck_erst_nach_spaeterem_verschieben(client, zustand, heim):  # noqa: F811
    """Originale wurden nach dem Kopieren verschoben: das Kopieren galt als rückgängig gemacht, alle Kopien blieben
    liegen, und der Knopf war weg."""
    sortieren(client, zustand, modus="kopieren", umbenennen=False, ziel=str(heim / "z1"), ordner="{kategorie}")
    sortieren(client, zustand, modus="verschieben", umbenennen=False, ziel=str(heim / "z2"), ordner="{kategorie}")
    spaeter, frueher = laeufe(client)[:2]
    v = zurueck(client, frueher["id"], echt=False)
    assert v["anzahl"] == 0 and "zuerst den späteren Lauf" in v["probleme"][0]
    zurueck(client, frueher["id"])
    assert not laeufe(client)[1]["rueckgaengig"]
    zurueck(client, spaeter["id"])
    zurueck(client, frueher["id"])
    assert all(p["rueckgaengig"] for p in laeufe(client)[:2])
    assert not (heim / "z1").exists() and not (heim / "z2").exists()


def test_geleerter_papierkorb_gilt_nicht_als_zurueckgeholt(client, zustand, heim, monkeypatch):  # noqa: F811
    monkeypatch.setattr(papierkorb, "verfuegbar", lambda: True)
    monkeypatch.setattr(papierkorb, "hineinlegen", lambda p: Path(p).rename(heim / "im-korb.jpg"))
    monkeypatch.setattr(papierkorb, "herausholen", lambda p, **_: False)
    g = gruppe_mit_a(client)
    r = client.post("/api/dubletten/bereinigen", json={"ziel": "papierkorb", "gruppen": [
        {"nr": g["nr"], "behalten": [b["id"] for b in g["bilder"] if b["behalten"]],
         "weg": [b["id"] for b in g["bilder"] if not b["behalten"]]}]})
    assert len(r.json()["erledigt"]) == 1
    pid = laeufe(client)[0]["id"]
    erg = zurueck(client, pid)
    assert erg["anzahl"] == 0 and erg["verloren"] == 1
    assert not laeufe(client)[0]["rueckgaengig"]


def test_gerettet_bleibt_nach_sortieren_bekannt(kaputt, zustand, heim):  # noqa: F811
    """Nach dem Verschieben bot die Liste „Retten“ erneut an und legte eine zweite Kopie an."""
    c, q = kaputt
    a = next(f for f in pruefen(c)["dateien"] if f["name"] == "IMG_0001.jpg")
    c.post("/api/dateipruefung/retten", json={"ids": [a["id"]]})

    def stand():
        return next(f for f in c.get("/api/dateipruefung").json()["dateien"] if f["id"] == a["id"])
    vorher = stand()["gerettet"]
    sortieren(c, zustand, modus="verschieben", umbenennen=False, ziel=str(heim / "z"), ordner="{kategorie}")
    assert stand()["pfad"].startswith(str(heim / "z")) and Path(stand()["gerettet"]).exists()
    r = c.post("/api/dateipruefung/retten", json={"ids": [a["id"]]}).json()
    assert r["gerettet"] == [] and "schon gerettet" in r["fehler"][0]
    zurueck(c, laeufe(c)[0]["id"])
    assert stand()["pfad"] == a["pfad"] and stand()["gerettet"] == vorher


def test_ersetzte_datei_wird_gemeldet(kaputt):  # noqa: F811
    c, q = kaputt
    ids = [f["id"] for f in pruefen(c)["dateien"]]
    (q / "urlaub" / "IMG_0002.jpg").write_bytes((q / "gut.jpg").read_bytes())
    r = c.post("/api/dateipruefung/aussortieren", json={"ids": ids, "ziel": "quarantaene"}).json()
    assert len(r["erledigt"]) == len(ids) - 1 and r["in_ordnung"] == 1


def test_leerer_index(zustand):
    """„Keine Dubletten“ hieß es auch, wenn noch gar kein Bild eingelesen war."""
    c = TestClient(erstelle_app(zustand), headers={"X-ImgSortSearch": "1"})
    for pfad in ("/api/dubletten/suchen", "/api/dateipruefung/starten"):
        r = c.post(pfad, json={})
        assert r.status_code == 400 and "noch keine Bilder" in r.json()["detail"]
    assert not zustand.dubletten.status["laeuft"] and not zustand.pruefung.status["laeuft"]


def test_dublettensuche_und_verschieben_sperren_sich(client, zustand, heim):  # noqa: F811
    s = {"modus": "nur_taggen", "tags": "keine", "umbenennen": True, "name": "neu_{original}"}
    zustand.dubletten.status["laeuft"] = True
    r = client.post("/api/sortieren/ausfuehren", json={"einstellungen": s})
    assert r.status_code == 409 and "Dublettensuche" in r.json()["detail"]
    zustand.dubletten.status["laeuft"] = False
    assert not zustand.sortier_status["laeuft"]
    zustand.sortier_status["laeuft"] = True
    assert client.post("/api/dubletten/suchen").status_code == 409
    zustand.sortier_status["laeuft"] = False
    assert not zustand.dubletten.status["laeuft"]
