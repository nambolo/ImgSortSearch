"""Bugsuche 2026-12-07: Einlesen, Analyse, Suche, Personen."""
import time

import pytest
from fastapi.testclient import TestClient

from imgsortsearch import klassifizierung, personen
from imgsortsearch.server import erstelle_app


def warte(c, max_s=30):
    for _ in range(max_s * 20):
        s = c.get("/api/status").json()
        if not s["index"]["laeuft"]:
            return s
        time.sleep(0.05)
    raise AssertionError("läuft noch")


@pytest.fixture
def client(zustand):
    c = TestClient(erstelle_app(zustand), headers={"X-ImgSortSearch": "1"}, raise_server_exceptions=False)
    assert c.post("/api/index/start").json()["gestartet"]
    warte(c)
    return c


def _anzahl(zustand, name):
    return zustand.db.eins("SELECT anzahl_gesichter FROM bilder WHERE pfad LIKE ?", (f"%{name}",))[0]


def test_kein_gesicht_zaehlt_nicht_mehr_fuer_regeln(client, zustand):
    """'Kein Gesicht' ließ die Gesichtszahl stehen: Regeln 'mit Gesichtern' und die Anzeige zählten es weiter."""
    gid = zustand.db.eins("SELECT g.id FROM gesichter g JOIN bilder b ON b.id=g.bild_id WHERE b.pfad LIKE '%c.jpg'")[0]
    assert _anzahl(zustand, "c.jpg") == 1
    zustand.e.aktualisieren({"regeln": [{"name": "Leute", "mit_gesichtern": True, "kategorie": "Privat",
                                         "gewicht": 1}]})
    client.post("/api/einordnen")
    assert "Leute" in zustand.db.eins("SELECT gruende FROM bilder WHERE pfad LIKE '%c.jpg'")[0]

    assert client.post("/api/gesichter/kein-gesicht", json={"gesichter": [gid]}).status_code == 200
    assert _anzahl(zustand, "c.jpg") == 0
    bild = next(b for b in client.get("/api/bilder").json()["bilder"] if b["name"] == "c.jpg")
    assert bild["gesichter"] == 0
    for _ in range(100):  # Regeln werden im Hintergrund neu angewendet
        if "Leute" not in zustand.db.eins("SELECT gruende FROM bilder WHERE pfad LIKE '%c.jpg'")[0]:
            break
        time.sleep(0.05)
    assert "Leute" not in zustand.db.eins("SELECT gruende FROM bilder WHERE pfad LIKE '%c.jpg'")[0]

    # doch ein Gesicht (von Hand einer Person zugewiesen): zählt wieder
    client.post("/api/gesichter/zuweisen", json={"gesichter": [gid], "name": "Anna"})
    assert _anzahl(zustand, "c.jpg") == 1


def test_bild_waehrend_der_analyse_entfernt_bricht_lauf_nicht_ab(zustand):
    """Dubletten/Kaputte aussortiert, während der Index läuft: die Texterkennung brach den Lauf ab."""
    from imgsortsearch.indexer import bilder_entfernen
    ix = zustand.indexer
    ix.starten()
    while ix.status["laeuft"]:
        time.sleep(0.05)
    z = dict(zustand.db.eins("SELECT id, pfad, schritt_clip, schritt_ocr, schritt_gesichter, schritt_beschreibung "
                             "FROM bilder WHERE pfad LIKE '%c.jpg'"))
    from imgsortsearch import modelle
    img = modelle.bild_laden(z["pfad"])
    bilder_entfernen(zustand.db, [z["id"]])
    z["schritt_ocr"] = z["schritt_gesichter"] = 0
    zustand.e.aktualisieren({"ocr": {"modus": "alle"}})
    from imgsortsearch.indexer import Zeitmessung
    ix._text_stapel([(z, img)], {}, zustand.m._ocr, Zeitmessung())  # vorher: TypeError
    ix._gesichter_stapel([(z, img)], zustand.m._gesichter, Zeitmessung())
    assert zustand.db.eins("SELECT COUNT(*) FROM gesichter WHERE bild_id=?", (z["id"],))[0] == 0
    assert not any("FOREIGN KEY" in f for f in ix.status["fehler"])


def test_ausgesetzter_schritt_bleibt_im_nachlauf_aus(zustand):
    """Gesichtserkennung nach 5 Fehlern ausgesetzt: der Nachlauf für vorgemerkte Bilder fing wieder an."""
    versuche = []

    class Kaputt:
        def finde(self, img, max_kante=1600):
            versuche.append(1)
            if len(versuche) == 5:  # während des Laufs wird ein Bild zum Neu-Analysieren vorgemerkt
                with zustand.db.verbindung() as v:
                    v.execute("UPDATE bilder SET schritt_clip=0 WHERE pfad LIKE '%a.jpg'")
            raise RuntimeError("Grafikkarte weg")

    zustand.m._gesichter = Kaputt()
    zustand.e.aktualisieren({"clip": {"stapel": 1}})
    zustand.indexer.starten()
    while zustand.indexer.status["laeuft"]:
        time.sleep(0.05)
    assert len(versuche) == 5
    assert any("ausgesetzt" in f for f in zustand.indexer.status["fehler"])
    assert zustand.db.eins("SELECT COUNT(*) FROM bilder WHERE schritt_clip=0")[0] == 0  # Nachlauf lief
    assert zustand.db.eins("SELECT COUNT(*) FROM bilder WHERE schritt_gesichter=0")[0] > 0  # bleibt offen


@pytest.mark.parametrize("regel", [
    {"uhrzeit": "8-17:30x"},
    {"gps": {"lon": 11.5}},
    {"gps": "Büro"},
    {"wochentage": "Mo"},
])
def test_fehlerhafte_regel_bricht_einordnen_nicht_ab(regel):
    z = {"datum": "2024-03-12 10:15:00", "datum_quelle": "exif", "gps_lat": 48.1, "gps_lon": 11.5}
    assert klassifizierung.regel_trifft(regel, z) is False


def test_uhrzeit_ohne_fuehrende_null():
    z = {"datum": "2024-03-12 10:15:00", "datum_quelle": "exif"}
    assert klassifizierung.regel_trifft({"uhrzeit": "8:00-17:30"}, z)
    assert klassifizierung.regel_trifft({"uhrzeit": "8-11"}, z)
    assert not klassifizierung.regel_trifft({"uhrzeit": "11.30-17"}, z)


def test_status_zahlen_passen_zum_laufende(zustand, monkeypatch):
    """Endete der Lauf mitten in /api/status, kam 'fertig' mit den alten (gedrosselt gezählten) Zahlen."""
    c = TestClient(erstelle_app(zustand), headers={"X-ImgSortSearch": "1"})
    echte = zustand.db.zahlen

    def zahlen(zusatz, drosseln=False):
        erg = echte(zusatz, drosseln)
        zustand.indexer.status["laeuft"] = False  # Lauf endet genau jetzt
        return erg

    zustand.indexer.status["laeuft"] = True
    zustand.db.zahlen(["x"])  # Zählung von vor dem Lauf im Zwischenspeicher
    monkeypatch.setattr(zustand.db, "zahlen", zahlen)
    s = c.get("/api/status").json()
    assert s["index"]["laeuft"] is True  # dann fragt die Oberfläche gleich noch einmal
