"""Bugsuche Oberfläche 19: Dubletten, Kaputte Dateien, Sortieren (Runde 7)."""
import re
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
    for name in ("a", "b"):
        bild = mache_bild(q / f"{name}.jpg", groesse=(400, 300))
        bild.write_bytes(bild.read_bytes()[:-2000])
    mache_bild(q / "heil.jpg", farbe=(20, 20, 220))
    zustand.e.aktualisieren({"quellen": [str(q)]})
    _index(c)
    c.post("/api/dateipruefung/starten", json={"modus": "gruendlich"})
    warte(lambda: not c.get("/api/dateipruefung").json()["status"]["laeuft"])
    assert len(c.get("/api/dateipruefung").json()["dateien"]) == 2
    return c


def test_bisherige_funde_auch_waehrend_der_pruefung(client, zustand):
    """Nach dem Neuladen der Seite blieb die Liste bis zum Ende der Prüfung (Stunden) leer."""
    zustand.pruefung.status["laeuft"] = True
    try:
        assert client.get("/api/dateipruefung").json()["dateien"] is None  # beim Abfragen weiter nur der Fortschritt
        d = client.get("/api/dateipruefung?liste=true").json()
        assert d["status"]["laeuft"] and {x["name"] for x in d["dateien"]} == {"a.jpg", "b.jpg"}
    finally:
        zustand.pruefung.status["laeuft"] = False


def test_ist_in_ordnung_gilt_auch_waehrend_der_pruefung(client, zustand):
    bild = client.get("/api/dateipruefung").json()["dateien"][0]["id"]
    zustand.pruefung.status["laeuft"] = True
    try:
        assert client.post("/api/dateipruefung/in-ordnung", json={"ids": [bild]}).json()["geaendert"] == 1
        assert bild not in {x["id"] for x in client.get("/api/dateipruefung?liste=true").json()["dateien"]}
        assert client.post("/api/dateipruefung/aussortieren", json={"ids": [bild]}).status_code == 409
    finally:
        zustand.pruefung.status["laeuft"] = False


def test_oberflaeche_fuehrt_liste_und_vorschau_nach():
    """Während der Prüfung blieben „Ist in Ordnung“-Dateien angehakt stehen, und „Aussortieren“ fragte erst und lehnte
    dann ab. Die Sortiervorschau galt nach Indexlauf und neuer Kategorie weiter als aktuell."""
    ok = APP_JS[APP_JS.index('$("#k-ok").onclick'):APP_JS.index('$("#k-aussortieren").onclick')]
    assert "kaputtOhne(ids)" in ok
    assert re.search(r'#k-aussortieren"\)\.disabled = [^;]*KD\.laeuft', APP_JS)
    assert 'sortierVorschauVeraltet(1, "lief der Index")' in APP_JS
    assert len(re.findall(r"sortierVorschauVeraltet\([^)]*NEU_EINGEORDNET\)", APP_JS)) == 4
