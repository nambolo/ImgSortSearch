"""Bugsuche 2026-12-23 (Runde 4): Suche, Personen, Kategorien, Karte."""
import threading
import time

import numpy as np
import pytest

from conftest import FakeClip, _einheit
from imgsortsearch import klassifizierung, orte, personen
from imgsortsearch.datenbank import Datenbank
from imgsortsearch.indexer import alle_neu_einordnen
from test_bugsuche_suche_personen_karte9 import bild, client, gesicht, ids  # noqa: F401
from test_bugsuche_suche_personen_karte10 import gesichter, nahe, richtung


def person(db, name=None):
    with db.verbindung() as v:
        return v.execute("INSERT INTO personen (name, fest) VALUES (?, 1)", (name,)).lastrowid


def test_falsch_gerechnetes_gesicht_stoert_seine_person_nicht(client, zustand):
    """Ein einziges Gesicht mit NaN-Vektor: Personenansicht mit Serverfehler, keine Vorschläge mehr."""
    db, a = zustand.db, richtung(1)
    gruppe, anna = person(db), person(db, "Anna")
    gesichter(db, [nahe(a, .9, i) for i in range(4)], gruppe)
    gesichter(db, [nahe(a, .9, i) for i in range(10, 15)], anna, 1)
    kaputt = gesichter(db, [np.full(512, np.nan)], gruppe, 1)[0]
    r = client.get(f"/api/personen/{gruppe}/gesichter")
    assert r.status_code == 200
    assert {g["id"]: g["aehnlichkeit"] for g in r.json()["gesichter"]}[kaputt] is None
    assert [k["id"] for g in client.get("/api/personen/vorschlaege").json()["gruppen"] for k in g["kandidaten"]] == [gruppe]
    typisch = client.get(f"/api/personen/{gruppe}/typisch").json()["gesichter"]
    assert len(typisch) == 4 and kaputt not in typisch


def test_person_nur_mit_falsch_gerechneten_gesichtern(client, zustand):
    pid = person(zustand.db, "Ben")
    gesichter(zustand.db, [np.full(512, np.nan)], pid, 1)
    assert client.get(f"/api/personen/{pid}/gesichter").status_code == 200
    assert client.get(f"/api/personen/{pid}/typisch").json() == {"gesichter": []}


def test_gleichzeitig_gleich_benannt_wird_eine_person(zustand, monkeypatch):
    db = zustand.db
    a, b = person(db), person(db)
    gesichter(db, [richtung(1)], a)
    gesichter(db, [richtung(2)], b)
    echt = personen._person_mit_namen

    def langsam(*args):
        erg = echt(*args)
        time.sleep(0.1)
        return erg
    monkeypatch.setattr(personen, "_person_mit_namen", langsam)
    faeden = [threading.Thread(target=personen.umbenennen, args=(db, p, "Anna")) for p in (a, b)]
    [f.start() for f in faeden]
    [f.join() for f in faeden]
    assert db.eins("SELECT COUNT(*) FROM personen WHERE name='Anna'")[0] == 1


@pytest.mark.parametrize("name, frage", [("Jörg Müller", "Mueller"), ("Jörg Müller", "Joerg Mueller"),
                                         ("Joerg Mueller", "Müller"), ("Jörg Müller", "Müller")])
def test_umlaute_ausgeschrieben_bei_namen(client, zustand, name, frage):
    bild(zustand.db, 1)
    bild(zustand.db, 2)
    gesicht(zustand.db, 1, name)
    gesicht(zustand.db, 2, "Michael")
    assert ids(client, q=frage) == {1}


def test_umlaut_ersatz_verwechselt_keine_namen(client, zustand):
    bild(zustand.db, 1)
    bild(zustand.db, 2)
    gesicht(zustand.db, 1, "Michael")
    gesicht(zustand.db, 2, "Michal")
    assert ids(client, q="Michael") == {1}
    assert ids(client, q="Michal") == {2}


@pytest.mark.parametrize("ordner, frage, da", [
    ("Muenchen", "München", True), ("München", "Muenchen", True), ("Muenchen", "Muenchen", True), ("München", "münchen", True),
    ("Neue Fotos", "Neue", True), ("Neu", "Neue", False), ("Frau", "Fraue", False), ("50%", "50%", True), ("50x", "50%", False)])
def test_umlaute_ausgeschrieben_im_text(client, zustand, ordner, frage, da):
    bild(zustand.db, 1, pfad=f"/bilder/{ordner}/1.jpg")
    gesicht(zustand.db, 1, "Anna")
    assert ids(client, q=frage, art="text") == ({1} if da else set())
    assert ids(client, q=f"Anna {frage}", art="text") == ({1} if da else set())


@pytest.mark.parametrize("frage, erwartet", [("Anna,Ben", {2}), ("Anna;Ben", {2}), ("Anna+Ben", {2}), ("Anna&Ben", {2}),
                                             ("Anna,strand", {1}), ("Anna,2023", {2}), ("12,50", {3})])
def test_begriffe_ohne_leerzeichen_getrennt(client, zustand, frage, erwartet):
    bild(zustand.db, 1, pfad="/b/strand/1.jpg")
    bild(zustand.db, 2, pfad="/b/2023/2.jpg")
    bild(zustand.db, 3, pfad="/b/12,50/3.jpg")
    bild(zustand.db, 4, pfad="/b/12 x 50/4.jpg")
    gesicht(zustand.db, 1, "Anna")
    gesicht(zustand.db, 2, "Anna")
    gesicht(zustand.db, 2, "Ben")
    assert ids(client, q=frage, art="text") == erwartet


def test_regel_kamera_trifft_kein_bild_ohne_kamera():
    """Fehlende Angaben wurden als Text "None" geprüft: "One" (HTC One) traf jedes Bild ohne Kamera."""
    regel = {"kamera_enthaelt": "One"}
    assert not klassifizierung.regel_trifft(regel, {"hersteller": None, "modell": None})
    assert klassifizierung.regel_trifft(regel, {"hersteller": "HTC", "modell": "One"})


@pytest.mark.parametrize("datum, trifft", [("2024-03-15 23:00:00", True), ("2024-03-16 02:00:00", True),
                                           ("2024-03-15 02:00:00", False), ("2024-03-16 23:00:00", False)])
def test_regel_nachtschicht_zaehlt_zum_vortag(datum, trifft):
    regel = {"wochentage": [5], "uhrzeit": "22:00-06:00"}  # 15.3.2024 ist ein Freitag
    assert klassifizierung.regel_trifft(regel, {"datum": datum}) is trifft


def test_regel_auf_neues_thema_greift_sofort(zustand):
    bild(zustand.db, 1, clip=_einheit("strand"))
    zustand.e.aktualisieren({"arbeitszeit": {"aktiv": False}, "inhalt": {"aktiv": False}, "regeln": [
        {"beschreibung_enthaelt": ["strand"], "kategorie": "Privat", "gewicht": 5}]})
    alle_neu_einordnen(zustand.db, zustand.e, zustand.m)
    assert zustand.db.eins("SELECT kategorie_auto FROM bilder WHERE id=1")[0] == "Privat"


def test_neues_thema_ohne_modell_behaelt_kategorien(zustand, monkeypatch):
    """Ein neues Thema, aber das Bildmodell lässt sich nicht laden: alle Bilder verloren ihre Kategorie aus dem Inhalt."""
    bild(zustand.db, 1, clip=_einheit("strand"))
    zustand.e.aktualisieren({"arbeitszeit": {"aktiv": False}})
    zustand.neu_einordnen()
    assert zustand.db.eins("SELECT kategorie_auto FROM bilder WHERE id=1")[0] == "Privat"
    monkeypatch.setattr(zustand.m, "clip", lambda: None)
    monkeypatch.setattr(zustand.m, "clip_falls_geladen", lambda: None)
    zustand.e.aktualisieren({"themen": zustand.e["themen"] + [{"name": "Berge", "prompt": "berge", "kategorie": "Privat"}]})
    zustand.db.meta_setzen("einordnen_offen", "1")
    zustand.neu_einordnen()
    assert tuple(zustand.db.eins("SELECT kategorie_auto, tags FROM bilder WHERE id=1")) == ("Privat", "Strand")
    assert zustand.db.meta("einordnen_offen") == "1"  # beim nächsten Start noch einmal, dann mit dem neuen Thema


def test_einordnen_nach_abbruch_beim_start_nachgeholt(client, zustand, monkeypatch):
    bild(zustand.db, 1, clip=_einheit("strand"))
    monkeypatch.setattr(zustand, "neu_einordnen", lambda: None)  # Programm gleich nach dem Speichern geschlossen
    themen = [dict(t, kategorie="Arbeit") for t in zustand.e["themen"]]
    assert client.post("/api/einstellungen", json={"themen": themen, "arbeitszeit": {"aktiv": False}}).status_code == 200
    monkeypatch.undo()
    assert zustand.db.meta("einordnen_offen")
    monkeypatch.setattr(type(zustand.m), "clip_kennung", lambda self: "fake")
    zustand._nachtragen()
    assert zustand.db.eins("SELECT kategorie_auto FROM bilder WHERE id=1")[0] == "Arbeit"
    assert zustand.db.meta("einordnen_offen") is None


class Schluss(BaseException):
    """Programm wird mittendrin geschlossen."""


def test_ort_nach_abbruch_trotzdem_zu_finden(zustand, monkeypatch):
    db = zustand.db
    bild(db, 1)
    with db.verbindung() as v:
        v.execute("UPDATE bilder SET gps_lat=48.137, gps_lon=11.575 WHERE id=1")

    def schluss(*a):
        raise Schluss
    monkeypatch.setattr(db, "suchtext_aktualisieren_viele", schluss)
    with pytest.raises(Schluss):
        orte.orte_zuordnen(db)
    monkeypatch.undo()
    orte.orte_zuordnen(db)
    assert "munchen" in db.eins("SELECT suchtext FROM bilder WHERE id=1")[0]
    assert orte.orte_zuordnen(db) == 0


def test_suchtext_nach_abbruch_beim_start_neu_gebildet(heim):
    db = Datenbank(heim / "x.sqlite")
    with db.verbindung() as v:
        v.executemany("INSERT INTO bilder (id, pfad) VALUES (?,?)", [(i, f"/b/{i}.jpg") for i in range(1, 1201)])
    db.suchtext_auffrischen()
    with db.verbindung() as v:
        v.execute("UPDATE bilder SET tags='Strand'")
    echt, stapel = db._suchtext_stapel, []

    def nur_einer(teil):
        if stapel:
            raise Schluss
        stapel.append(1)
        echt(teil)
    db._suchtext_stapel = nur_einer
    with pytest.raises(Schluss):
        db.suchtext_aktualisieren_viele(range(1, 1201))
    db._suchtext_stapel = echt
    assert db.suchtext_auffrischen() == 1200
    assert db.eins("SELECT COUNT(*) FROM bilder WHERE suchtext LIKE '%strand%'")[0] == 1200
    db.suchtext_aktualisieren_viele(range(1, 1201))
    assert db.suchtext_auffrischen() == 0  # ohne Abbruch nichts zu tun


def test_falsch_gerechneter_satz_stoert_die_beschreibungssuche_nicht(zustand):
    from imgsortsearch.datenbank import saetze_zu_blob
    bild(zustand.db, 1)
    bild(zustand.db, 2)
    with zustand.db.verbindung() as v:
        v.execute("UPDATE bilder SET beschreibung_lang_vek=? WHERE id=1", (saetze_zu_blob(np.ones((2, 32))),))
        v.execute("UPDATE bilder SET beschreibung_lang_vek=? WHERE id=2", (saetze_zu_blob(np.full((2, 32), np.nan)),))
    ids_, mat = zustand.db.beschreibung_matrix()
    assert ids_.tolist() == [1, 1] and np.isfinite(mat).all()


def test_pause_des_kartenservers_bleibt(tmp_path):
    """Zwei Verbindungen gleichzeitig: die eine wird abgewiesen (429), die andere klappt noch und hob die Pause auf."""
    import urllib.error
    beide = threading.Barrier(2, timeout=5)
    abgewiesen = threading.Event()
    k = orte.Kacheln(tmp_path)

    def holen(url):
        beide.wait()
        if url.endswith("/0/0.png"):
            raise urllib.error.HTTPError(url, 429, "zu viele", {}, None)
        abgewiesen.wait(5)
        return b"\x89PNG"
    k._holen = holen
    gut = threading.Thread(target=k.kachel, args=(1, 1, 1, True))
    gut.start()
    k.kachel(1, 0, 0, True)
    abgewiesen.set()
    gut.join()
    assert k.offline_bis > time.time() + 500 and "429" in k.letzter_fehler


def test_fake_clip_bleibt_bei_kommas(client, zustand, monkeypatch):
    """Das Bildmodell bekommt die Anfrage weiter so, wie sie getippt wurde (nur mit Leerzeichen nach dem Komma)."""
    gefragt = []
    monkeypatch.setattr(FakeClip, "texte", lambda self, t: gefragt.extend(t) or np.stack([_einheit("strand")] * len(t)))
    bild(zustand.db, 1, clip=_einheit("strand"))
    ids(client, q="Hund,Müller")
    assert gefragt == ["Hund, Müller"]
