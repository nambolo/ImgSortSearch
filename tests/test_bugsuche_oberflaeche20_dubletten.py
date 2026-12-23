"""Bugsuche Oberfläche 20: Dubletten, Kaputte Dateien, Sortieren (Runde 8)."""
from pathlib import Path

import pytest

from tests.conftest import mache_bild
from tests.test_bugsuche_sortieren_dubletten6 import _client, _index
from tests.test_dubletten import warte

APP_JS = (Path(__file__).parents[1] / "imgsortsearch" / "static" / "app.js").read_text("utf-8")


@pytest.fixture
def client(zustand, heim):
    c = _client(zustand)
    q = heim / "bilder"
    gross = mache_bild(q / "gross.jpg", groesse=(800, 600))
    (q / "kopie").mkdir()
    (q / "kopie" / "gross.jpg").write_bytes(gross.read_bytes())
    mache_bild(q / "heil.jpg", farbe=(20, 20, 220))
    zustand.e.aktualisieren({"quellen": [str(q)]})
    _index(c)
    c.post("/api/dateipruefung/starten", json={"modus": "gruendlich"})
    warte(lambda: not c.get("/api/dateipruefung").json()["status"]["laeuft"])
    return c


def _suchen(c):
    c.post("/api/dubletten/suchen")
    warte(lambda: not c.get("/api/dubletten").json()["status"]["laeuft"])
    return _gruppe(c)


def _gruppe(c):
    gruppen = c.get("/api/dubletten?gruppen=true").json()["ergebnis"]["gruppen"]
    assert len(gruppen) == 1
    return gruppen[0]


def test_in_ordnung_gilt_auch_fuer_die_dubletten(client, zustand):
    """Nach „Ist in Ordnung“ stand bei den Dubletten weiter „beschädigt“, und der Vorschlag sortierte das Bild aus."""
    vorher = _suchen(client)
    fehlalarm = vorher["behalten"]
    with zustand.db.verbindung() as v:
        v.execute("UPDATE dateipruefung SET befund='defekt' WHERE bild_id=?", (fehlalarm,))
    g = _suchen(client)
    assert g["behalten"] != fehlalarm and [b["id"] for b in g["bilder"] if b["beschaedigt"]] == [fehlalarm]

    assert client.post("/api/dateipruefung/in-ordnung", json={"ids": [fehlalarm]}).json()["geaendert"] == 1
    g = _gruppe(client)
    assert g["behalten"] == fehlalarm and not any(b["beschaedigt"] for b in g["bilder"])
    zustand.dubletten_ergebnis, zustand.dubletten_geladen = None, False  # auch nach einem Neustart
    assert _gruppe(client)["behalten"] == fehlalarm


def test_status_meldet_neue_und_zurueckgenommene_laeufe(client):
    """Ein zweites Fenster merkte erst beim Wechsel der Ansicht, dass aussortiert oder zurückgenommen wurde."""
    def stand():
        return client.get("/api/status").json()["laeufe"]
    g = _suchen(client)
    start = stand()
    assert stand() == start
    weg = [b["id"] for b in g["bilder"] if not b["behalten"]]
    r = client.post("/api/dubletten/bereinigen", json={"ziel": "quarantaene", "gruppen": [
        {"nr": g["nr"], "behalten": [g["behalten"]], "weg": weg}]}).json()
    nachher = stand()
    assert nachher != start
    client.post(f"/api/protokolle/{r['protokoll_id']}/rueckgaengig?echt=true")
    assert stand() not in (start, nachher)
    assert "s.laeufe !== S.laeufe" in APP_JS


def test_rueckgaengig_knopf_wird_wieder_frei():
    """Blieb ein Lauf nach „Rückgängig“ offen (Datei gesperrt), sah die Liste unverändert aus und wurde nicht neu
    gezeichnet: der Knopf für den zweiten Versuch stand für immer gesperrt auf „Wird zurückgenommen …“."""
    teil = APP_JS[APP_JS.index("S.zurueckLaeuft = +b.dataset.p"):APP_JS.index("rueckgaengig?echt=true")]
    assert "protokollHtml = null" in teil


def test_anhalten_sperrt_nicht_den_naechsten_lauf():
    """Kam die Antwort erst nach dem Ende des Laufs, blieb „Wird angehalten …“ beim nächsten Lauf stehen."""
    teil = APP_JS[APP_JS.index('$("#s-anhalten").onclick'):APP_JS.index("let protokollNr")]
    assert teil.index("Wird angehalten") < teil.index("/api/sortieren/stop")
