"""Bugsuche 2026-12-22: Änderungen des Nutzers, während im Hintergrund gerechnet wird, Namen ohne Gesichter,
Schreibweise der Ordner unter Windows, gesperrte Dateien, beschädigte Bilddrehung, Vorschaubilder."""
import asyncio
import io
import os
import threading
import time

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from conftest import _einheit, mache_bild
from imgsortsearch import indexer, modelle, personen
from imgsortsearch.datenbank import vektor_zu_blob
from imgsortsearch.modelle import GESICHT_KENNUNG
from imgsortsearch.server import erstelle_app


def warte(c, max_s=30):
    for _ in range(max_s * 20):
        s = c.get("/api/status").json()
        if not s["index"]["laeuft"]:
            return s
        time.sleep(0.05)
    raise AssertionError("läuft noch")


@pytest.fixture
def c(zustand):
    return TestClient(erstelle_app(zustand), headers={"X-ImgSortSearch": "1"}, raise_server_exceptions=False)


def _index(c):
    c.post("/api/index/start")
    return warte(c)


def _gesicht(db, seed: str, person=None, fest=0) -> int:
    with db.verbindung() as v:
        n = v.execute("SELECT COUNT(*) FROM bilder").fetchone()[0]
        bild = v.execute("INSERT INTO bilder (pfad) VALUES (?)", (f"/x/{n}.jpg",)).lastrowid
        return v.execute("INSERT INTO gesichter (bild_id, x, y, w, h, score, qualitaet, modell, vektor, person_id, "
                         "person_fest, ignoriert) VALUES (?,0,0,.1,.1,.9,.9,?,?,?,?,0)",
                         (bild, GESICHT_KENNUNG, vektor_zu_blob(_einheit(seed)), person, fest)).lastrowid


def _person_von(db, gid):
    return db.eins("SELECT person_id FROM gesichter WHERE id=?", (gid,))[0]


def _waehrend_des_gruppierens(monkeypatch, aktion):
    """``aktion`` einmal mitten im Gruppieren ausführen (nach dem Lesen, vor dem Speichern)."""
    echt, getan = personen.gruppen_vereinen, []

    def dazwischen(*a, **kw):
        if not getan:
            getan.append(1)
            aktion()
        return echt(*a, **kw)
    monkeypatch.setattr(personen, "gruppen_vereinen", dazwischen)


# ---------------------------------------------------------- Gruppieren gleichzeitig mit Korrekturen

def test_zuweisen_waehrend_des_gruppierens_bleibt(zustand, monkeypatch):
    db = zustand.db
    gs = [_gesicht(db, "p") for _ in range(4)]
    _waehrend_des_gruppierens(monkeypatch, lambda: personen.zuweisen(db, [gs[0]], name="Anna"))
    personen.neu_gruppieren(db)
    anna = db.eins("SELECT id FROM personen WHERE name='Anna'")[0]
    assert _person_von(db, gs[0]) == anna
    # beim nächsten Mal wird die Korrektur berücksichtigt, auch mit nur_wenn_geaendert
    personen.neu_gruppieren(db, nur_wenn_geaendert=True)
    assert {_person_von(db, g) for g in gs} == {anna}


def test_benennen_waehrend_des_gruppierens_behaelt_die_gesichter(zustand, monkeypatch):
    db = zustand.db
    with db.verbindung() as v:
        alt = v.execute("INSERT INTO personen (name) VALUES (NULL)").lastrowid
    # eine alte automatische Gruppe aus zwei Personen: das Gruppieren teilt sie auf
    gs = [_gesicht(db, "p", alt) for _ in range(3)] + [_gesicht(db, "q", alt) for _ in range(3)]
    _waehrend_des_gruppierens(monkeypatch, lambda: personen.umbenennen(db, alt, "Ben"))
    personen.neu_gruppieren(db)
    assert {_person_von(db, g) for g in gs} == {alt}


def test_zusammenfuehren_waehrend_des_gruppierens_kein_absturz(zustand, monkeypatch):
    db = zustand.db
    with db.verbindung() as v:
        a, b = (v.execute("INSERT INTO personen (name, fest) VALUES (?,1)", (n,)).lastrowid for n in ("Anna", "Ben"))
    _gesicht(db, "p", a, 1), _gesicht(db, "q", b, 1)
    frei = _gesicht(db, "q")
    # das freie Gesicht soll zu Ben, den es beim Speichern nicht mehr gibt
    _waehrend_des_gruppierens(monkeypatch, lambda: personen.zusammenfuehren(db, a, [b]))
    personen.neu_gruppieren(db)
    personen.neu_gruppieren(db, nur_wenn_geaendert=True)
    assert _person_von(db, frei) == a


def test_zusammenfuehren_vergisst_ablehnung_eigener_gesichter(zustand):
    """Gesicht bei B abgelehnt und Anna zugewiesen, danach B mit Anna vereint: es ist jetzt Annas Gesicht und
    darf nicht als Gegenbeispiel für Anna gelten."""
    db = zustand.db
    b = personen.zuweisen(db, [_gesicht(db, "q")])
    g = _gesicht(db, "p", b)
    personen.nicht_diese_person(db, [g])
    anna = personen.zuweisen(db, [g], name="Anna")
    assert personen.zusammenfuehren(db, anna, [b]) == anna
    neu = _gesicht(db, "p")
    personen.neu_gruppieren(db)
    assert _person_von(db, neu) == anna


# ---------------------------------------------------------- Einordnen und Suchtext gleichzeitig

def test_einordnen_mit_alten_einstellungen_ueberschreibt_neue_nicht(c, zustand, monkeypatch):
    """Zweimal kurz nacheinander gespeichert: das erste, langsamere Einordnen lief weiter und schrieb am Ende
    die Kategorien nach den alten Einstellungen über die neuen."""
    _index(c)
    zustand.e.aktualisieren({"arbeitszeit": {"aktiv": False}, "schwelle": 0.5})
    echt, drin, weiter = indexer.einordnen, threading.Event(), threading.Event()

    def langsam(*a):
        if threading.current_thread().name == "alt" and not drin.is_set():
            drin.set()
            weiter.wait(2)
        return echt(*a)
    monkeypatch.setattr(indexer, "einordnen", langsam)
    lauf = lambda: indexer.alle_neu_einordnen(zustand.db, zustand.e, zustand.m)  # noqa: E731
    alt = threading.Thread(target=lauf, name="alt")
    alt.start()
    assert drin.wait(5)
    zustand.e.aktualisieren({"themen": [dict(t, kategorie="Privat") for t in zustand.e["themen"]]})
    neu = threading.Thread(target=lauf, name="neu")
    neu.start()
    neu.join(0.5)
    weiter.set()
    alt.join(10), neu.join(10)
    assert {r[0] for r in zustand.db.abfrage("SELECT kategorie_auto FROM bilder")} == {"Privat"}


# ---------------------------------------------------------- Suche

def test_name_ohne_gesichter_verdeckt_die_textsuche_nicht(c, zustand, heim):
    mache_bild(heim / "backup" / "Anna am See.jpg", farbe=(20, 220, 20))
    _index(c)
    g = zustand.db.eins("SELECT id FROM gesichter")[0]
    personen.zuweisen(zustand.db, [g], name="Anna")
    personen.nicht_diese_person(zustand.db, [g])
    with zustand.db.verbindung() as v:
        v.execute("DELETE FROM gesichter WHERE person_id IS NOT NULL")
    erg = c.get("/api/bilder", params={"q": "Anna", "art": "text"}).json()
    assert [b["name"] for b in erg["bilder"]] == ["Anna am See.jpg"]


def test_name_mit_satzzeichen_und_begriff(c, zustand, heim):
    """"Anna, Hund!" fand anders als "Anna Hund" auch Bilder ohne Anna."""
    mache_bild(heim / "backup" / "Hund.jpg", farbe=(20, 220, 20))
    _index(c)
    personen.zuweisen(zustand.db, [zustand.db.eins("SELECT id FROM gesichter")[0]], name="Anna")
    ohne = c.get("/api/bilder", params={"q": "Anna Hund"}).json()
    mit = c.get("/api/bilder", params={"q": "Anna, Hund!"}).json()
    assert ohne["gesamt"] and [b["id"] for b in mit["bilder"]] == [b["id"] for b in ohne["bilder"]]


@pytest.mark.parametrize("pfad", ["/api/suche-mit-bild", "/api/personensuche"])
def test_bildsuche_haelt_andere_anfragen_nicht_auf(zustand, pfad):
    """Das Laden des Modells (bis zu Minuten) lief in der Ereignisschleife: solange stand die Oberfläche."""
    import httpx
    app = erstelle_app(zustand)
    puffer = io.BytesIO()
    Image.new("RGB", (64, 64), "blue").save(puffer, "PNG")
    drin, weiter = threading.Event(), threading.Event()

    def langsam():
        drin.set()
        weiter.wait(5)
        return None
    zustand.m.clip = zustand.m.gesichter = langsam

    async def ablauf():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://testserver",
                                     headers={"X-ImgSortSearch": "1"}) as h:
            suche = asyncio.create_task(h.post(pfad, files={"datei": ("a.png", puffer.getvalue())}))
            while not drin.is_set():
                await asyncio.sleep(0.01)
            assert (await h.get("/api/version")).status_code == 200
            dazwischen = not suche.done()
            weiter.set()
            await suche
            return dazwischen
    assert asyncio.run(ablauf())


# ---------------------------------------------------------- Einlesen

def test_ordner_in_anderer_schreibweise_behaelt_die_angaben(c, zustand, heim, monkeypatch):
    """Windows: D:\\Fotos und d:\\fotos sind derselbe Ordner. Nach dem Umbenennen (nur Groß/klein) wurden alle
    Bilder ausgetragen und ohne Kategorien und Personen neu aufgenommen."""
    _index(c)
    vorher = {r["id"] for r in zustand.db.abfrage("SELECT id FROM bilder")}
    with zustand.db.verbindung() as v:
        v.execute("UPDATE bilder SET kategorie_manuell='Arbeit'")
    monkeypatch.setattr(os.path, "normcase", lambda p: os.fspath(p).lower())
    (heim / "backup").rename(heim / "Backup")
    zustand.e.aktualisieren({"quellen": [str(heim / "Backup")]})
    s = _index(c)
    zeilen = zustand.db.abfrage("SELECT id, pfad, kategorie_manuell, schritt_clip FROM bilder")
    assert {r["id"] for r in zeilen} == vorher, s["index"]
    assert all(r["kategorie_manuell"] == "Arbeit" and r["schritt_clip"] and "Backup" in r["pfad"] for r in zeilen)


@pytest.mark.parametrize("fehler", [PermissionError("gesperrt"), MemoryError()])
def test_gesperrte_datei_gilt_nicht_als_kaputt(c, zustand, monkeypatch, fehler):
    """Datei gerade von einem anderen Programm gesperrt oder Arbeitsspeicher voll: das Bild wurde dauerhaft als
    kaputt markiert (oder nur das winzige eingebettete Vorschaubild analysiert)."""
    echt = Image.open

    def gesperrt(p, *a, **kw):
        if str(p).endswith("b.jpg"):
            raise fehler
        return echt(p, *a, **kw)
    monkeypatch.setattr(Image, "open", gesperrt)
    s = _index(c)
    r = zustand.db.eins("SELECT fehler, schritt_clip FROM bilder WHERE pfad LIKE '%b.jpg'")
    assert r["fehler"] is None and not r["schritt_clip"]
    assert any("b.jpg" in f for f in s["index"]["fehler"])
    monkeypatch.setattr(Image, "open", echt)
    _index(c)
    assert zustand.db.eins("SELECT schritt_clip FROM bilder WHERE pfad LIKE '%b.jpg'")[0]


@pytest.mark.parametrize("endung", ["png", "webp"])
def test_beschaedigte_exif_daten_machen_das_bild_nicht_kaputt(c, heim, endung):
    p = heim / f"x.{endung}"
    Image.new("RGB", (64, 48), "red").save(p, exif=b"Exif\0\0XXXXgarbage")
    assert modelle.bild_laden(p, 2000).size == (64, 48)
    assert c.post("/api/suche-mit-bild", files={"datei": (p.name, p.read_bytes())}).status_code == 200


def test_ocr_alle_nach_zwischendurch_aus(c, zustand, heim):
    """"Bilder mit Text" -> aus -> alle: Bilder, die damals ohne Text galten, wurden nie gelesen."""
    _index(c)
    assert not zustand.db.eins("SELECT ocr_text FROM bilder WHERE pfad LIKE '%c.jpg'")[0]
    for modus in ("aus", "alle"):
        c.post("/api/einstellungen", json={"ocr": {"modus": modus}})
    _index(c)
    assert "4711" in zustand.db.eins("SELECT ocr_text FROM bilder WHERE pfad LIKE '%c.jpg'")[0]
    # alles gelesen: aus und wieder alle liest nicht noch einmal alles
    with zustand.db.verbindung() as v:
        v.execute("UPDATE bilder SET ocr_text=''")
    for modus in ("aus", "alle"):
        c.post("/api/einstellungen", json={"ocr": {"modus": modus}})
    assert zustand.db.eins("SELECT COUNT(*) FROM bilder WHERE schritt_ocr=0")[0] == 0


def test_bildmodell_nicht_ladbar_behaelt_die_bildvektoren(c, zustand, monkeypatch):
    """Anderes Bildmodell eingetragen, aber nicht ladbar (offline): alle Bildvektoren waren trotzdem gelöscht."""
    _index(c)
    monkeypatch.setattr(indexer.Modelle, "clip_kennung", lambda self: "anderes")
    monkeypatch.setattr(indexer.Modelle, "clip", lambda self: None)
    _index(c)
    assert zustand.db.eins("SELECT COUNT(*) FROM bilder WHERE clip IS NULL")[0] == 0
    assert zustand.db.meta("clip_kennung") == "fake"


# ---------------------------------------------------------- Vorschaubilder

def test_vorschau_ist_nie_halb_geschrieben(zustand, monkeypatch):
    """Die Oberfläche las Vorschaubilder, während der Indexlauf sie schrieb: abgeschnittene Bilder."""
    alt = indexer.vorschau_erzeugen(1, Image.new("RGB", (400, 300), "red")).read_bytes()
    echt, gesehen = Image.Image.save, []

    def save(self, ziel, *a, **kw):
        echt(self, ziel, *a, **kw)
        gesehen.append(indexer.vorschau_pfad(1).read_bytes())
    monkeypatch.setattr(Image.Image, "save", save)
    p = indexer.vorschau_erzeugen(1, Image.new("RGB", (400, 300), "blue"))
    assert gesehen == [alt] and p.read_bytes() != alt
    assert [x.name for x in p.parent.iterdir()] == ["1.jpg"]


def test_gesicht_ohne_datei(c, zustand, heim):
    """Laufwerk abgezogen: Ausschnitt aus der Vorschau, aber nicht auf Dauer. Ohne Vorschau 404 statt Serverfehler."""
    _index(c)
    g = zustand.db.eins("SELECT g.id, b.pfad FROM gesichter g JOIN bilder b ON b.id=g.bild_id")
    os.unlink(g["pfad"])
    r = c.get(f"/api/gesicht/{g['id']}")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    assert not indexer.gesicht_cache_pfad(g["id"]).exists()
    bild = zustand.db.eins("SELECT bild_id FROM gesichter WHERE id=?", (g["id"],))["bild_id"]
    indexer.vorschau_pfad(bild).unlink()
    assert c.get(f"/api/gesicht/{g['id']}").status_code == 404
