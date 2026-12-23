"""Bugsuche Oberfläche 17: Dubletten, Kaputte Dateien, Sortieren (Runde 5)."""
import re
import shutil
from pathlib import Path

import pytest

from imgsortsearch import dateipruefung, dubletten, sortieren
from tests.conftest import mache_bild
from tests.test_bugsuche_sortieren_dubletten6 import _client, _index
from tests.test_dubletten import warte

APP_JS = Path(__file__).parents[1] / "imgsortsearch" / "static" / "app.js"


@pytest.fixture
def client(zustand, heim):
    c = _client(zustand)
    q = heim / "bilder"
    a = mache_bild(q / "a.jpg", groesse=(400, 300))
    zustand.e.aktualisieren({"quellen": [str(q)]})
    shutil.copy2(a, q / "b.jpg")
    _index(c)
    return c


def _stand(c):
    """Was die Oberfläche während eines Laufs zu sehen bekommt."""
    return {"protokolle": c.get("/api/protokolle").json()["protokolle"],
            "dubletten": c.get("/api/dubletten").json()["arbeitet"],
            "kaputt": c.get("/api/dateipruefung").json()["arbeitet"]}


def _mitschreiben(monkeypatch, c, modul, name, gesehen):
    alt = getattr(modul, name)

    def neu(*a, **k):
        gesehen.append(_stand(c))
        return alt(*a, **k)
    monkeypatch.setattr(modul, name, neu)


def test_laufendes_aussortieren_und_rueckgaengig_sind_sichtbar(client, monkeypatch):
    """Während des Aussortierens stand unter „Bisherige Läufe“ „abgebrochen“ mit einem Knopf „Rückgängig“."""
    c, gesehen = client, []
    c.post("/api/dubletten/suchen")
    warte(lambda: not c.get("/api/dubletten").json()["status"]["laeuft"])
    g = c.get("/api/dubletten?gruppen=true").json()["ergebnis"]["gruppen"][0]
    ids = [b["id"] for b in g["bilder"]]
    _mitschreiben(monkeypatch, c, dubletten, "_verschieben", gesehen)
    r = c.post("/api/dubletten/bereinigen", json={"gruppen": [{"nr": g["nr"], "behalten": ids[:1], "weg": ids[1:]}]})
    assert r.status_code == 200 and gesehen
    p = gesehen[0]["protokolle"][0]
    assert p["laeuft"] and p["aussortieren"] and p["beschreibung"].endswith("läuft …")
    assert "aussortiert" in gesehen[0]["dubletten"] and gesehen[0]["kaputt"] == gesehen[0]["dubletten"]

    danach = _stand(c)
    assert danach["dubletten"] is None and "laeuft" not in danach["protokolle"][0]
    gesehen.clear()
    _mitschreiben(monkeypatch, c, sortieren, "_verschieben", gesehen)
    c.post(f"/api/protokolle/{p['id']}/rueckgaengig?echt=true")
    assert gesehen[0]["protokolle"][0]["zurueck_laeuft"] and "rückgängig" in gesehen[0]["dubletten"]
    assert _stand(c)["dubletten"] is None


def test_laufendes_retten_ist_sichtbar(client, heim, monkeypatch):
    c, gesehen = client, []
    for n in "ab":
        p = heim / "bilder" / f"{n}.jpg"
        p.write_bytes(p.read_bytes()[:-(p.stat().st_size // 3)])
    c.post("/api/dateipruefung/starten", json={"modus": "gruendlich"})
    warte(lambda: not c.get("/api/dateipruefung").json()["status"]["laeuft"])
    ids = [x["id"] for x in c.get("/api/dateipruefung").json()["dateien"]]
    assert len(ids) == 2
    _mitschreiben(monkeypatch, c, dateipruefung, "retten", gesehen)
    assert len(c.post("/api/dateipruefung/retten", json={"ids": ids}).json()["gerettet"]) == 2
    assert gesehen[0]["protokolle"] == [] and "gerettet" in gesehen[0]["kaputt"]
    assert gesehen[1]["protokolle"][0]["aussortieren"]
    assert _stand(c)["kaputt"] is None
    assert c.get("/api/protokolle").json()["protokolle"][0]["beschreibung"].endswith("2 Dateien")


def test_ziel_ist_eine_datei(client, heim):
    """Die Vorschau versprach, dass alles klappt, der Lauf scheiterte dann an jedem Bild."""
    datei = heim / "bilder" / "a.jpg"
    for ziel in (datei, datei / "darin"):
        for was in ("vorschau", "ausfuehren"):
            r = client.post(f"/api/sortieren/{was}", json={"einstellungen": {"ziel": str(ziel), "modus": "kopieren"}})
            assert r.status_code == 400 and "ist eine Datei" in r.json()["detail"]
    neu = heim / "gibt" / "es" / "noch nicht"
    r = client.post("/api/sortieren/vorschau", json={"einstellungen": {"ziel": str(neu), "modus": "kopieren"}})
    assert r.status_code == 200 and not neu.exists()


def test_doppelklick_haengt_nicht_an_neu_gezeichneten_kacheln():
    """Der erste Klick zeichnet die Dubletten neu; „dblclick“ kam danach nie an."""
    js = APP_JS.read_text("utf-8")
    assert not re.search(r'\$\("#d-gruppen"\)\.addEventListener\("dblclick"', js)
    assert "ev.detail === 2 && D.klick === id" in js
