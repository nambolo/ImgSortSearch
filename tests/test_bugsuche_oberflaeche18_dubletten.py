"""Bugsuche Oberfläche 18: Dubletten, Kaputte Dateien, Sortieren (Runde 6)."""
import shutil

import pytest

from imgsortsearch import sortieren
from tests.conftest import mache_bild
from tests.test_bugsuche_sortieren_dubletten6 import _client, _index
from tests.test_dubletten import warte


@pytest.fixture
def client(zustand, heim):
    c = _client(zustand)
    q = heim / "bilder"
    for name, farbe in (("a", (220, 20, 20)), ("c", (20, 20, 220))):
        bild = mache_bild(q / f"{name}.jpg", farbe=farbe, groesse=(400, 300))
        shutil.copy2(bild, q / f"{name}_kopie.jpg")
    zustand.e.aktualisieren({"quellen": [str(q)]})
    _index(c)
    c.post("/api/dubletten/suchen")
    warte(lambda: not c.get("/api/dubletten").json()["status"]["laeuft"])
    return c


def _gruppen(c):
    return c.get("/api/dubletten?gruppen=true").json()["ergebnis"]["gruppen"]


def _gruppe_mit(c, name):
    return next((g for g in _gruppen(c) if any(b["name"] == name for b in g["bilder"])), None)


def test_geloeschte_datei_faellt_nach_dem_indexlauf_aus_den_gruppen(client, heim):
    """Die Gruppe blieb bis zum Neustart stehen, und „Gruppe bereinigen“ scheiterte jedes Mal wieder."""
    vorher = len(_gruppen(client))
    assert _gruppe_mit(client, "a.jpg")
    (heim / "bilder" / "a_kopie.jpg").unlink()
    _index(client)
    assert client.get("/api/dubletten").json()["ergebnis"]["anzahl"] == vorher - 1
    assert _gruppe_mit(client, "a.jpg") is None and _gruppe_mit(client, "c.jpg")


def test_im_explorer_verschobene_datei_bleibt_mit_neuem_pfad_in_der_gruppe(client, heim):
    neu = heim / "bilder" / "neu"
    neu.mkdir()
    shutil.move(heim / "bilder" / "a_kopie.jpg", neu / "a_kopie.jpg")
    _index(client)
    g = _gruppe_mit(client, "a.jpg")
    b = next(b for b in g["bilder"] if b["name"] == "a_kopie.jpg")
    assert b["ordner"] == str(neu)
    r = client.post("/api/dubletten/bereinigen", json={"gruppen": [
        {"nr": g["nr"], "behalten": [x["id"] for x in g["bilder"] if x is not b], "weg": [b["id"]]}]})
    assert r.status_code == 200 and r.json()["erledigt"] == [b["id"]]
    assert not (neu / "a_kopie.jpg").exists() and (heim / "bilder" / "a.jpg").exists()


def test_neu_vergebene_bildnummer_kommt_nicht_in_die_gruppe(client, zustand):
    """SQLite vergibt die Nummer eines gelöschten Bildes neu: das fremde Bild ist keine Dublette."""
    b = _gruppe_mit(client, "a.jpg")["bilder"][0]
    with zustand.db.verbindung() as v:
        v.execute("UPDATE bilder SET pfad=pfad||'x', groesse=groesse+1 WHERE id=?", (b["id"],))
    assert all(x["id"] != b["id"] for g in _gruppen(client) for x in g["bilder"])


def test_gruendlich_nach_schnell_kommt_zum_ende(client, heim):
    """Schnell gefundene kaputte Dateien prüft „Gründlich“ nicht noch einmal: es hieß trotzdem immer weiter „(3
    gründlich)“ von 4, und jeder Klick auf „Erneut prüfen“ startete einen leeren Lauf."""
    (heim / "bilder" / "a.jpg").write_bytes(b"")
    _index(client)
    for modus in ("schnell", "gruendlich"):
        client.post("/api/dateipruefung/starten", json={"modus": modus})
        warte(lambda: not client.get("/api/dateipruefung").json()["status"]["laeuft"])
        u = client.get("/api/dateipruefung").json()["ueberblick"]
        assert u["geprueft"] == u["gesamt"]
        assert u["nur_schnell"] == (u["gesamt"] - 1 if modus == "schnell" else 0)


@pytest.mark.parametrize("vorlage, grund", [("{foo}", "{foo} gibt es nicht"), ("{kategorie", "Klammern")])
def test_ungueltige_vorlage_auf_deutsch(vorlage, grund):
    with pytest.raises(ValueError, match="Ungültige Vorlage") as ex:
        sortieren._fuellen(vorlage, {"kategorie": "Privat"})
    assert grund in str(ex.value) and "expected" not in str(ex.value)
