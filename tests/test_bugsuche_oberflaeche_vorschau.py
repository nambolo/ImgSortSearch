"""Stand der Vorschaubilder: wechselt, sobald ein vorhandenes ersetzt oder entfernt wird. Themen, Karte, Dubletten und
Kaputte Dateien hängen ihn an die Bildadressen, sonst zeigte der Browser nach einer Dateiänderung das alte Bild."""
from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from conftest import FakeBeschreiber, FakeClip, FakeGesichter, FakeOCR, mache_bild
from imgsortsearch import indexer
from imgsortsearch.server import Zustand, erstelle_app

ROT, BLAU = (230, 20, 20), (20, 20, 230)


@pytest.fixture
def umgebung(tmp_path, monkeypatch):
    monkeypatch.setenv("IMGSORTSEARCH_HOME", str(tmp_path / "daten"))
    monkeypatch.setattr(indexer.Modelle, "clip_kennung", lambda self: "fake")
    z = Zustand()
    z.m._clip, z.m._gesichter, z.m._ocr, z.m._beschreiber = FakeClip(), FakeGesichter(), FakeOCR(), FakeBeschreiber()
    quelle = tmp_path / "bilder"
    quelle.mkdir()
    z.e.aktualisieren({"quellen": [str(quelle)]})
    c = TestClient(erstelle_app(z), headers={"x-imgsortsearch": "1"})
    return z, c, quelle


def _lauf(z) -> None:
    assert z.indexer.starten()
    z.indexer._thread.join(30)
    assert not z.indexer.status["laeuft"]


def _stand(c) -> str:
    """Alle Ansichten nennen denselben Stand."""
    werte = {c.get(a).json()["vorschau_stand"] for a in (
        "/api/status", "/api/themen", "/api/karte/punkte", "/api/dubletten", "/api/dateipruefung")}
    assert len(werte) == 1
    return werte.pop()


def test_stand_wechselt_nur_bei_ersetzten_vorschaubildern(umgebung):
    z, c, quelle = umgebung
    a = quelle / "a.jpg"
    mache_bild(a, "iPhone 13", "2023:05:05 12:00:00", (48.1, 11.5), ROT)
    _lauf(z)
    s1 = _stand(c)
    _lauf(z)  # nichts geändert: der Browser darf seine Bilder behalten
    assert _stand(c) == s1
    mache_bild(a, "iPhone 13", "2023:05:05 12:00:00", (48.1, 11.5), BLAU, (330, 240))
    _lauf(z)
    s2 = _stand(c)
    assert s2 != s1
    bild_id = z.db.eins("SELECT id FROM bilder")["id"]
    with Image.open(indexer.vorschau_pfad(bild_id)) as v:
        assert v.convert("RGB").getpixel((5, 5))[2] > 150


def test_stand_wechselt_wenn_nummern_neu_vergeben_werden(umgebung):
    z, c, quelle = umgebung
    a = quelle / "a.jpg"
    mache_bild(a, "iPhone 13", "2023:05:05 12:00:00", None, ROT)
    _lauf(z)
    s1 = _stand(c)
    indexer.bilder_entfernen(z.db, [z.db.eins("SELECT id FROM bilder")["id"]])
    s2 = _stand(c)
    assert s2 != s1
    assert c.post("/api/index/zuruecksetzen", json={"bestaetigt": True}).status_code == 200
    assert _stand(c) != s2


def test_stand_nach_neustart_anders():
    a, b = indexer.VorschauStand(), indexer.VorschauStand()
    b._start = f"{int(a._start, 16) + 1:x}"
    a.weiter()
    assert str(a) != str(b) and re.fullmatch(r"[0-9a-f]+-\d+", str(a))


def test_oberflaeche_nutzt_vorschau_nur_mit_stand():
    static = indexer.Path(indexer.__file__).parent / "static"
    for name in ("app.js", "karte.js"):
        text = (static / name).read_text(encoding="utf-8")
        for zeile in text.splitlines():
            for art in ("vorschau", "ansicht"):
                if f"/api/{art}/${{" in zeile:
                    assert re.search(r"[?&][vs]=\$\{|\?\$\{stand\}", zeile), f"{name}: Bildadresse ohne Stand: {zeile.strip()}"
