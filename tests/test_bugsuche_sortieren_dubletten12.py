"""Bugsuche Runde 9: geleerter Papierkorb, frühere Zielordner, Absturz beim Aussortieren, gesperrter Index beim Retten."""
import contextlib
import os
import sqlite3
import struct
import time
from pathlib import Path

import pytest

from imgsortsearch import dubletten, papierkorb, sortieren
from tests.conftest import mache_bild
from tests.test_bugsuche_index_analyse8 import _einsortiert, _lauf as _indexlauf, _zeile
from tests.test_bugsuche_oberflaeche11 import kaputt, pruefen  # noqa: F401
from tests.test_bugsuche_sortieren_dubletten6 import _index
from tests.test_bugsuche_sortieren_dubletten11 import _start, _start_mit_bildern
from tests.test_dubletten import warte


# ---------------------------------------------------------------- Papierkorb geleert

@pytest.fixture
def korb(tmp_path, monkeypatch):
    """Papierkorb wie unter Windows ($I…/$R…), aber in einem Testordner."""
    ordner = tmp_path / "korb"
    ordner.mkdir()

    def hineinlegen(p):
        n = len(list(ordner.iterdir()))
        pfad = str(p) + "\0"
        zeit = int((time.time() + papierkorb._FILETIME_1970) * 1e7)
        (ordner / f"$I{n}.jpg").write_bytes(struct.pack("<qqqi", 2, 1, zeit, len(pfad)) + pfad.encode("utf-16-le"))
        os.rename(p, ordner / f"$R{n}.jpg")

    monkeypatch.setattr(papierkorb, "verfuegbar", lambda: True)
    monkeypatch.setattr(papierkorb, "hineinlegen", hineinlegen)
    monkeypatch.setattr(papierkorb, "_ordner", lambda _lw: [ordner])
    return ordner


def _sortieren_dann_papierkorb(tmp_path, monkeypatch):
    z, c, q = _start_mit_bildern(tmp_path, monkeypatch, 3)
    (q / "0 Kopie.jpg").write_bytes((q / "0.jpg").read_bytes())
    _index(c)
    s = {"modus": "verschieben", "ziel": str(tmp_path / "z"), "umbenennen": False, "ordner": "x", "tags": "keine"}
    c.post("/api/sortieren/ausfuehren", json={"einstellungen": s}).raise_for_status()
    warte(lambda: not z.sortier_status["laeuft"])
    c.post("/api/dubletten/suchen").raise_for_status()
    warte(lambda: not z.dubletten.status["laeuft"])
    (g,) = [g for g in c.get("/api/dubletten?gruppen=true").json()["ergebnis"]["gruppen"] if g["art"] == "exakt"]
    e = c.post("/api/dubletten/bereinigen", json={"ziel": "papierkorb", "gruppen": [
        {"nr": g["nr"], "behalten": [g["behalten"]], "weg": [b["id"] for b in g["bilder"] if not b["behalten"]]}]})
    assert len(e.json()["erledigt"]) == 1
    erster, zweiter = [r["id"] for r in z.db.abfrage("SELECT id FROM protokolle ORDER BY id")]
    return z, c, q, erster, zweiter


def _offen(z):
    return [r["id"] for r in z.db.abfrage("SELECT id FROM protokolle WHERE COALESCE(rueckgaengig,0)=0 ORDER BY id")]


def test_geleerter_papierkorb_haelt_frueheren_lauf_nicht_auf(tmp_path, monkeypatch, korb):
    """„Bitte zuerst den späteren Lauf rückgängig machen“: der ließ sich aber nicht mehr zurücknehmen, und der frühere
    Lauf blieb für immer offen."""
    z, c, q, erster, zweiter = _sortieren_dann_papierkorb(tmp_path, monkeypatch)
    for p in korb.iterdir():
        p.unlink()
    assert c.post(f"/api/protokolle/{zweiter}/rueckgaengig?echt=true").json()["verloren"] == 1
    e = c.post(f"/api/protokolle/{erster}/rueckgaengig?echt=true").json()
    assert not e["fehlgeschlagen"], e["probleme"]
    assert len(list(q.iterdir())) == 3 and _offen(z) == [zweiter]


def test_voller_papierkorb_haelt_frueheren_lauf_weiter_auf(tmp_path, monkeypatch, korb):
    z, c, q, erster, zweiter = _sortieren_dann_papierkorb(tmp_path, monkeypatch)
    e = c.post(f"/api/protokolle/{erster}/rueckgaengig?echt=true").json()
    assert e["fehlgeschlagen"] and "späteren Lauf" in e["probleme"][0] and _offen(z) == [erster, zweiter]
    for i in (zweiter, erster):
        assert not c.post(f"/api/protokolle/{i}/rueckgaengig?echt=true").json()["fehlgeschlagen"]
    assert len(list(q.iterdir())) == 4 and not _offen(z)


def test_xmp_steht_vor_dem_papierkorb_im_protokoll(tmp_path, monkeypatch, korb):
    """Endete das Programm gleich nach dem Hineinlegen, kam die XMP-Datei beim Rückgängig nicht mit zurück."""
    z, c, q = _start_mit_bildern(tmp_path, monkeypatch, 1)
    xmp = q / "0.jpg.xmp"
    xmp.write_text("<x/>", "utf-8")
    echt, gesehen = papierkorb.hineinlegen, []

    def hineinlegen(p):
        (prot,) = (tmp_path / "protokolle").glob("*.jsonl")
        gesehen.append(Path(p).name in prot.read_text("utf-8") and str(p) in prot.read_text("utf-8").split("\n")[-2])
        echt(p)
    monkeypatch.setattr(papierkorb, "hineinlegen", hineinlegen)
    i = z.db.eins("SELECT id FROM bilder")["id"]
    erg = dubletten.bereinigen(z.db, [i], set(), "papierkorb", tmp_path / "weg", tmp_path / "protokolle")
    assert gesehen == [True, True]
    assert sortieren.rueckgaengig(Path(erg["protokoll"]), echt=True)["anzahl"] == 2 and xmp.exists()


# ---------------------------------------------------------------- Zielordner gewechselt

def test_frueherer_zielordner_wird_weiter_durchsucht(zustand, heim):
    """Nach dem Wechsel des Zielordners blieben im alten gelöschte Bilder für immer in der Suche, bearbeitete wurden nie
    neu eingelesen und verschobene ließen sich nicht mehr öffnen."""
    _indexlauf(zustand)
    _, a = _einsortiert(zustand, heim)
    j, b = _einsortiert(zustand, heim, "b.jpg")
    k, c = _einsortiert(zustand, heim, "c.jpg")
    zustand.e.aktualisieren({"sortieren": {"ziel": str(heim / "Neu")}})
    a.unlink()
    mache_bild(b, "Neue Kamera", farbe=(20, 20, 220), groesse=(900, 500))
    neu = heim / "Sortiert" / "Projekt" / "c.jpg"
    neu.parent.mkdir()
    os.rename(c, neu)
    mache_bild(heim / "Sortiert" / "fremd.jpg")
    _indexlauf(zustand)
    assert _zeile(zustand, a) is None and _zeile(zustand, heim / "Sortiert" / "fremd.jpg") is None
    assert _zeile(zustand, b)["breite"] == 900 and _zeile(zustand, b)["id"] == j
    assert (_zeile(zustand, neu)["id"], _zeile(zustand, neu)["kategorie_manuell"]) == (k, "Arbeit")


def test_abgezogener_frueherer_zielordner_traegt_nichts_aus(zustand, heim):
    _indexlauf(zustand)
    _, a = _einsortiert(zustand, heim)
    zustand.e.aktualisieren({"sortieren": {"ziel": str(heim / "Neu")}})
    os.rename(heim / "Sortiert", heim / "weg")
    _indexlauf(zustand)
    assert _zeile(zustand, a) is not None


def test_liste_frueherer_zielordner(zustand):
    e = zustand.e
    for ziel in ("/a", "/b", "/a", "", "/c"):
        e.aktualisieren({"sortieren": {"ziel": ziel}})
    assert e["fruehere_ziele"] == ["/b", "/a"]
    e.aktualisieren({"fruehere_ziele": [], "schwelle": 2.0})  # zweites Fenster mit altem Stand
    assert e["fruehere_ziele"] == ["/b", "/a"]


# ---------------------------------------------------------------- Absturz, gesperrter Index

def test_absturz_beim_aussortieren_bilder_gleich_aus_der_suche(tmp_path, monkeypatch):
    """Die schon aussortierten Bilder standen bis zum nächsten Indexlauf weiter in der Suche."""
    z, c, q = _start_mit_bildern(tmp_path, monkeypatch, 3)
    (q / "0 Kopie.jpg").write_bytes((q / "0.jpg").read_bytes())
    _index(c)
    with z.db.verbindung() as v:
        v.execute("UPDATE bilder SET kategorie_manuell='K' || id")
    vorher = {r["pfad"]: r["kategorie_manuell"] for r in z.db.abfrage("SELECT * FROM bilder")}
    c.post("/api/dubletten/suchen").raise_for_status()
    warte(lambda: not z.dubletten.status["laeuft"])
    (g,) = [g for g in c.get("/api/dubletten?gruppen=true").json()["ergebnis"]["gruppen"] if g["art"] == "exakt"]

    class Ende(RuntimeError):
        pass

    def ende(*_a):
        raise Ende
    # Absturz nachstellen: nach dem Verschieben erfährt der Index nichts mehr, und das Vorhaben bleibt liegen
    with monkeypatch.context() as m:
        m.setattr(sortieren.Vorhaben, "fertig", ende)
        with contextlib.suppress(Ende):  # je nach Starlette-Fassung als Antwort 500
            c.post("/api/dubletten/bereinigen", json={"ziel": "quarantaene", "gruppen": [
                {"nr": g["nr"], "behalten": [g["behalten"]], "weg": [b["id"] for b in g["bilder"] if not b["behalten"]]}]})
    assert len(z.db.abfrage("SELECT id FROM bilder")) == 4
    z.db.schliessen()
    z, c = _start()
    pfade = [r["pfad"] for r in z.db.abfrage("SELECT pfad FROM bilder")]
    assert len(pfade) == 3 and all(Path(p).exists() for p in pfade)
    assert not [g for g in c.get("/api/dubletten?gruppen=true").json()["ergebnis"]["gruppen"] if g["art"] == "exakt"]
    (pid,) = _offen(z)
    assert not c.post(f"/api/protokolle/{pid}/rueckgaengig?echt=true").json()["fehlgeschlagen"]
    assert {r["pfad"]: r["kategorie_manuell"] for r in z.db.abfrage("SELECT * FROM bilder")} == vorher


def test_index_gesperrt_beim_retten_kopie_bleibt_bekannt(kaputt, zustand, heim, monkeypatch):  # noqa: F811
    """Ließ sich der Lauf nicht eintragen, wurde sein Protokoll gelöscht: die Kopie blieb liegen, ohne Rückgängig, und
    „Retten“ legte eine zweite an."""
    c, q = kaputt
    a = next(f for f in pruefen(c)["dateien"] if f["name"] == "IMG_0001.jpg")
    vorher = set(q.rglob("*"))
    echt = zustand.db.verbindung

    def gesperrt(*x, **k):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(zustand.db, "verbindung", gesperrt)
    try:
        c.post("/api/dateipruefung/retten", json={"ids": [a["id"]]})
    except sqlite3.OperationalError:
        pass
    monkeypatch.setattr(zustand.db, "verbindung", echt)
    (kopie,) = set(q.rglob("*")) - vorher
    assert "schon gerettet" in c.post("/api/dateipruefung/retten", json={"ids": [a["id"]]}).json()["fehler"][0]
    from fastapi.testclient import TestClient
    from imgsortsearch.server import erstelle_app
    c = TestClient(erstelle_app(zustand), headers=dict(c.headers))
    (lauf,) = c.get("/api/protokolle").json()["protokolle"]
    c.post(f"/api/protokolle/{lauf['id']}/rueckgaengig?echt=true").raise_for_status()
    assert not kopie.exists() and set(q.rglob("*")) == vorher
