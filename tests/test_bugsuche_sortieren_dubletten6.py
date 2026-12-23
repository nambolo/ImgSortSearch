"""Bugsuche Runde 3: Rückgängig über mehrere Läufe in beliebiger Reihenfolge, aussortierte Bilder samt Kategorien und
Personen zurück, Retten, XMP-Dateien, besondere Pfade."""
import io
import json
import os
import random
import xml.dom.minidom
from datetime import datetime
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from imgsortsearch import ausgetragen, dateipruefung, dubletten, sortieren
from imgsortsearch.server import erstelle_app
from tests.conftest import mache_bild
from tests.test_bugsuche_sortieren_dubletten4 import _a, _exif, _lauf, braucht_exiftool
from tests.test_dubletten import warte

VERSCHIEBEN = {"modus": "verschieben", "tags": "keine"}


def _client(zustand):
    c = TestClient(erstelle_app(zustand))
    c.headers["x-imgsortsearch"] = "1"
    return c


def _index(c):
    c.post("/api/index/start")
    warte(lambda: not c.get("/api/status").json()["index"]["laeuft"])


@pytest.fixture
def ohne_exiftool(monkeypatch):
    which = sortieren.shutil.which
    monkeypatch.setattr(sortieren.shutil, "which", lambda n, *a, **k: None if n == "exiftool" else which(n, *a, **k))


class Laeufe:
    """Läufe in Reihenfolge, Rückgängig mit denselben Angaben wie der Server."""

    def __init__(self):
        self.alle, self.offen = [], []

    def dazu(self, erg):
        self.alle.append(Path(erg["protokoll"]))
        self.offen.append(self.alle[-1])
        return self.alle[-1]

    def zurueck(self, p):
        n = self.alle.index(p)
        spaetere = [x for x in self.alle[n + 1:] if x in self.offen]
        e = sortieren.rueckgaengig(p, echt=True, spaetere=spaetere, fruehere=self.alle[:n])
        offen = e["fehlgeschlagen"] + sum(e["spaeter"].values()) \
            + sum(sortieren.haengt_an(x, e["uebersprungen"]) for x in spaetere)
        if not offen and e["anzahl"]:
            self.offen.remove(p)
        return e


# ---------------------------------------------------------------- Rückgängig über mehrere Läufe

def test_zweimal_weiterverschobenes_bild_haelt_den_ersten_lauf_offen(tmp_path):
    a = mache_bild(tmp_path / "a" / "x.jpg")
    b = mache_bild(tmp_path / "a" / "y.jpg", farbe=(0, 0, 200))
    lauf, wo = Laeufe(), {"x": a, "y": b}
    for ziel, namen in (("z1", "xy"), ("z2", "x"), ("z3", "x")):
        e = _lauf(tmp_path, [_a(wo[n]) for n in namen], ziel=str(tmp_path / ziel), **VERSCHIEBEN)
        wo.update({n: tmp_path / ziel / "Arbeit" / f"{n}.jpg" for n in namen})
        lauf.dazu(e)
    e = lauf.zurueck(lauf.alle[0])
    assert e["anzahl"] == 1 and b.exists() and not a.exists()
    assert e["spaeter"] == {lauf.alle[2]: 1}  # früher: leer, der Lauf galt als zurückgenommen
    for p in reversed(lauf.alle):
        lauf.zurueck(p)
    assert a.exists() and not lauf.offen


def test_platz_vom_spaeteren_lauf_belegt(tmp_path):
    """Lauf 1 benennt um, Lauf 2 kopiert ein anderes Bild an den frei gewordenen Platz."""
    a = mache_bild(tmp_path / "q" / "Arbeit" / "x.jpg")
    b = mache_bild(tmp_path / "b" / "x.jpg", farbe=(0, 0, 200))
    alt, lauf = a.read_bytes(), Laeufe()
    eins = lauf.dazu(_lauf(tmp_path, [_a(a)], tags="keine", umbenennen=True, name="neu_{original}"))
    zwei = lauf.dazu(_lauf(tmp_path, [_a(b)], modus="kopieren", tags="keine", ziel=str(tmp_path / "q")))
    assert a.read_bytes() == b.read_bytes()
    assert lauf.zurueck(eins)["spaeter"] == {zwei: 1}
    lauf.zurueck(zwei)
    lauf.zurueck(eins)
    assert a.read_bytes() == alt and not lauf.offen


def test_kopie_geht_zurueck_wenn_das_original_schon_zurueck_ist(tmp_path):
    a, lauf = mache_bild(tmp_path / "a" / "x.jpg"), Laeufe()
    s = dict(VERSCHIEBEN, tags="sidecar")
    eins = lauf.dazu(_lauf(tmp_path, [_a(a)], ziel=str(tmp_path / "z"), **s))
    zwei = lauf.dazu(_lauf(tmp_path, [_a(tmp_path / "z" / "Arbeit" / "x.jpg")], modus="kopieren", tags="keine",
                           ziel=str(tmp_path / "k")))
    lauf.zurueck(eins)
    assert a.exists() and (tmp_path / "k" / "Arbeit" / "x.jpg").exists()
    lauf.zurueck(zwei)
    assert not (tmp_path / "k").exists() and a.exists() and not lauf.offen


def test_kopie_bleibt_wenn_am_alten_platz_ein_anderes_bild_liegt(tmp_path):
    a, lauf = mache_bild(tmp_path / "a" / "x.jpg"), Laeufe()
    lauf.dazu(_lauf(tmp_path, [_a(a)], ziel=str(tmp_path / "z"), **VERSCHIEBEN))
    neu = tmp_path / "z" / "Arbeit" / "x.jpg"
    zwei = lauf.dazu(_lauf(tmp_path, [_a(neu)], modus="kopieren", tags="keine", ziel=str(tmp_path / "k")))
    neu.unlink()
    mache_bild(a, farbe=(0, 0, 200))
    lauf.zurueck(zwei)
    assert (tmp_path / "k" / "Arbeit" / "x.jpg").exists()  # die einzige Fassung


@braucht_exiftool
def test_tags_des_spaeteren_laufs_auch_nach_dem_verschieben_zurueck(tmp_path):
    a, lauf = mache_bild(tmp_path / "a" / "x.jpg"), Laeufe()
    alt = a.read_bytes()
    eins = lauf.dazu(_lauf(tmp_path, [_a(a)], ziel=str(tmp_path / "z"), **VERSCHIEBEN))
    zwei = lauf.dazu(_lauf(tmp_path, [_a(tmp_path / "z" / "Arbeit" / "x.jpg")]))
    lauf.zurueck(eins)  # Bild darf mit seinen Tags zurück
    assert a.read_bytes() != alt
    assert lauf.zurueck(zwei)["anzahl"] == 1
    assert a.read_bytes() == alt
    assert not list(tmp_path.rglob("*_original"))


def test_gleiche_xmp_noch_einmal_geschrieben_gilt_nicht_als_bearbeitet(tmp_path, ohne_exiftool):
    a = mache_bild(tmp_path / "x.jpg")
    eins = _lauf(tmp_path, [_a(a)], tags="sidecar")
    xmp = tmp_path / "x.jpg.xmp"
    os.utime(xmp, ns=(1, 1_600_000_000_123_456_789))
    stand = sortieren._stand(xmp)
    assert _lauf(tmp_path, [_a(a)], tags="sidecar")["zaehler"]["unveraendert"] == 1
    assert sortieren._stand(xmp) == stand and eins["protokoll"]


@pytest.mark.parametrize("seed", range(40))
def test_zufaellige_laeufe_in_beliebiger_reihenfolge_zurueck(tmp_path, ohne_exiftool, seed):
    """Verschieben, Umbenennen, XMP und Quarantäne gemischt, dann in zufälliger Reihenfolge zurück: bitgleich.
    Ohne Kopien von Kopien: davon darf eine überzählige liegen bleiben."""
    r, w, index = random.Random(seed), tmp_path / "w", {}
    for ordner in ("a", "b", "a/u"):
        for name in ("IMG_1", "x"):
            for endung in r.sample([".jpg", ".JPG", ".dng", ".bmp"], 2):
                n = len(index) + 1
                p = index[n] = w / ordner / (name + endung)
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(b"%d" % n)
                if r.random() < .4:
                    Path(f"{p}.xmp").write_text(sortieren.xmp_sidecar(_a(p, "Alt")), "utf-8")
            if r.random() < .4:
                (w / ordner / (name + ".mov")).write_bytes(b"m%d" % n)

    def dateien():
        return {str(p): p.read_bytes() for p in w.rglob("*") if p.is_file()}

    class DB:
        def abfrage(self, _sql, ids):
            return [{"id": i, "pfad": str(index[i])} for i in ids if i in index]

    vorher, lauf = dateien(), Laeufe()
    for _ in range(4):
        if r.random() < .2:
            e = dubletten.bereinigen(DB(), r.sample(sorted(index), 3), set(), "quarantaene", tmp_path / "q",
                                     tmp_path / "protokolle")
            for i in e["erledigt"]:
                index.pop(i)
        else:
            e = _lauf(tmp_path, [sortieren.Auftrag(p, r.choice("KLu"), r.choice([None, datetime(2020, 1, 1)]), "C",
                                                   [f"t{r.randint(0, 2)}"], [], bild_id=i)
                                 for i, p in index.items() if r.random() < .8],
                      modus=r.choice(["verschieben", "verschieben", "nur_taggen"]), ziel=str(w / r.choice(["z", "a"])),
                      umbenennen=r.random() < .5, name=r.choice(["{datum:%Y}", "{kategorie}_{original}"]),
                      tags="sidecar")
            index.update({i: Path(neu) for i, _alt, neu in e["pfad_aenderungen"]})
        if e["protokoll"]:
            lauf.dazu(e)
    for _ in range(60):
        if lauf.offen:
            lauf.zurueck(r.choice(lauf.offen))
    assert not lauf.offen
    assert dateien() == vorher


# ---------------------------------------------------------------- Aussortiert und zurück: Index-Einträge

def _aussortieren(c, bild_id, behalten):
    return c.post("/api/dubletten/bereinigen",
                  json={"ziel": "quarantaene", "gruppen": [{"behalten": [behalten], "weg": [bild_id]}]}).json()


def test_aussortiert_und_zurueck_behaelt_kategorie_und_person(zustand, heim):
    c, db = _client(zustand), zustand.db
    _index(c)
    ids = {Path(r["pfad"]).name: r["id"] for r in db.abfrage("SELECT id, pfad FROM bilder")}
    d = ids["d.jpg"]
    c.post("/api/bilder/kategorie", json={"ids": [d], "kategorie": "Unklar"})
    g = db.eins("SELECT * FROM gesichter WHERE bild_id=?", (d,))
    c.post("/api/gesichter/zuweisen", json={"gesichter": [g["id"]], "name": "Marlena"})
    vorher = dict(db.eins("SELECT * FROM bilder WHERE id=?", (d,)))
    gesicht = dict(db.eins("SELECT * FROM gesichter WHERE bild_id=?", (d,)))
    assert gesicht["person_fest"] == 1

    erg = _aussortieren(c, d, ids["c.jpg"])
    assert erg["erledigt"] == [d] and not db.eins("SELECT 1 FROM bilder WHERE id=?", (d,))
    prot = Path(erg["protokoll"])
    assert ausgetragen.datei_zu(prot).exists()
    r = c.post(f"/api/protokolle/{erg['protokoll_id']}/rueckgaengig?echt=true").json()
    assert r["anzahl"] == 1 and r["nicht_im_index"] == 0
    assert dict(db.eins("SELECT * FROM bilder WHERE id=?", (d,))) == vorher
    assert dict(db.eins("SELECT * FROM gesichter WHERE bild_id=?", (d,))) == gesicht
    assert [x["id"] for x in c.get("/api/bilder?q=Marlena").json()["bilder"]] == [d]
    assert not ausgetragen.datei_zu(prot).exists()  # nicht mehr nötig
    _index(c)  # nichts wird neu analysiert
    assert dict(db.eins("SELECT * FROM bilder WHERE id=?", (d,))) == vorher


def test_zurueck_mit_belegter_nummer_und_anderem_modell(zustand, heim):
    c, db = _client(zustand), zustand.db
    _index(c)
    ids = {Path(r["pfad"]).name: r["id"] for r in db.abfrage("SELECT id, pfad FROM bilder")}
    hoechste = max(ids.values())
    behalten = min(ids.values())
    c.post("/api/bilder/kategorie", json={"ids": [hoechste], "kategorie": "Privat"})
    pfad = db.eins("SELECT pfad FROM bilder WHERE id=?", (hoechste,))["pfad"]
    erg = _aussortieren(c, hoechste, behalten)
    mache_bild(heim / "backup" / "neu.jpg", farbe=(1, 250, 1))
    _index(c)
    with db.verbindung() as v:
        v.execute("UPDATE bilder SET id=? WHERE pfad LIKE '%neu.jpg'", (hoechste,))
    db.meta_setzen("clip_kennung", "anderes")
    c.post(f"/api/protokolle/{erg['protokoll_id']}/rueckgaengig?echt=true")
    r = db.eins("SELECT * FROM bilder WHERE pfad=?", (pfad,))
    assert r["kategorie_manuell"] == "Privat" and r["id"] != hoechste
    assert r["clip"] is None and r["schritt_clip"] == 0  # alter Bildvektor passt nicht zum neuen Modell


def test_zurueck_in_entfernten_bilderordner_kommt_nicht_in_den_index(zustand, heim):
    c, db = _client(zustand), zustand.db
    _index(c)
    ids = [r["id"] for r in db.abfrage("SELECT id FROM bilder ORDER BY id")]
    erg = _aussortieren(c, ids[0], ids[1])
    zustand.e.aktualisieren({"quellen": [str(heim / "anderer")]})
    c.post(f"/api/protokolle/{erg['protokoll_id']}/rueckgaengig?echt=true")
    assert not db.eins("SELECT 1 FROM bilder WHERE id=?", (ids[0],))


# ---------------------------------------------------------------- Kaputte Dateien

def _abgeschnitten(pfad: Path, rest: int) -> Path:
    """JPEG mit eingebetteter Vorschau, hinter dem Beginn der Bilddaten abgeschnitten."""
    klein = np.random.default_rng(1).integers(0, 255, (30, 40, 3), dtype=np.uint8)
    img = Image.fromarray(klein).resize((1600, 1200), Image.Resampling.BICUBIC)
    puffer, vorschau = io.BytesIO(), io.BytesIO()
    img.save(puffer, "JPEG", quality=90)
    img.resize((160, 120)).save(vorschau, "JPEG")
    seg, d = b"Exif\0\0" + vorschau.getvalue(), puffer.getvalue()
    d = d[:d.rfind(b"\xff\xda") + rest]
    pfad.parent.mkdir(parents=True, exist_ok=True)
    pfad.write_bytes(d[:2] + b"\xff\xe1" + (len(seg) + 2).to_bytes(2, "big") + seg + d[2:])
    return pfad


def test_retten_nimmt_die_vorschau_statt_eines_grauen_bildes(tmp_path):
    p = _abgeschnitten(tmp_path / "x.jpg", 30)
    assert dateipruefung.pruefen(p)["rettung"]["art"] == "vorschau"
    r = dateipruefung.retten(p)
    assert r["art"] == "vorschau"
    with Image.open(r["ziel"]) as img:
        assert np.asarray(img.convert("L")).std() > 20
    assert dateipruefung.retten(_abgeschnitten(tmp_path / "y.jpg", 60000))["art"] == "teilweise"


def _kaputt_im_index(zustand, heim):
    c = _client(zustand)
    p = _abgeschnitten(heim / "backup" / "kaputt.jpg", 60000)
    _index(c)
    c.post("/api/dateipruefung/starten", json={"modus": "gruendlich"})
    warte(lambda: not c.get("/api/dateipruefung").json()["status"]["laeuft"])
    return c, p, zustand.db.eins("SELECT id FROM bilder WHERE pfad=?", (str(p),))["id"]


def test_retten_nicht_waehrend_dateien_verschoben_werden(zustand, heim):
    c, p, i = _kaputt_im_index(zustand, heim)
    with zustand.aussortieren_lock:
        assert c.post("/api/dateipruefung/retten", json={"ids": [i]}).status_code == 409
    zustand.sortier_status["laeuft"] = True
    assert c.post("/api/dateipruefung/retten", json={"ids": [i]}).status_code == 409
    zustand.sortier_status["laeuft"] = False
    assert not list(p.parent.glob("*_repariert*"))
    assert len(c.post("/api/dateipruefung/retten", json={"ids": [i]}).json()["gerettet"]) == 1
    lauf = c.get("/api/protokolle").json()["protokolle"][0]
    assert lauf["beschreibung"] == "Kaputte Bilder gerettet (Kopien), 1 Datei"


def test_halbe_protokollzeile_verdeckt_andere_gerettete_nicht(zustand, heim):
    c, p, i = _kaputt_im_index(zustand, heim)
    c.post("/api/dateipruefung/retten", json={"ids": [i]})
    prot = next((heim / "daten" / "protokolle").glob("gerettet-*.jsonl"))
    prot.write_text(prot.read_text("utf-8") + '{"op": "kop', "utf-8")
    assert c.get("/api/dateipruefung").json()["dateien"][0].get("gerettet")


@braucht_exiftool
def test_ist_in_ordnung_bleibt_nach_dem_taggen(zustand, heim):
    c, db = _client(zustand), zustand.db
    _index(c)
    c.post("/api/dateipruefung/starten", json={"modus": "gruendlich"})
    warte(lambda: not c.get("/api/dateipruefung").json()["status"]["laeuft"])
    i = db.eins("SELECT id FROM bilder WHERE pfad LIKE '%a.jpg'")["id"]
    with db.verbindung() as v:
        v.execute("UPDATE dateipruefung SET befund='ok_manuell' WHERE bild_id=?", (i,))
    c.post("/api/sortieren/ausfuehren", json={"einstellungen": {"modus": "nur_taggen", "tags": "einbetten",
                                                                "umbenennen": False}})
    warte(lambda: not zustand.sortier_status["laeuft"])
    assert zustand.sortier_status["ergebnis"]["zaehler"]["ok"]
    assert zustand.pruefung.offen("gruendlich") == []


# ---------------------------------------------------------------- Namen, XMP, Pfade

@pytest.mark.parametrize("name, soll", [("Aux", "Aux_"), ("con.txt", "con_.txt"), ("COM1", "COM1_"),
                                        ("Konsole", "Konsole"), ("Auxiliar", "Auxiliar")])
def test_windows_geraetenamen(name, soll):
    assert sortieren._sauber(name) == soll


def test_xmp_mit_steuerzeichen_bleibt_lesbar(tmp_path):
    a = _a(tmp_path / "x.jpg", beschreibung="Zeile\x0c\x0bzwei \ud83d & mehr \U0001f600")
    text = sortieren.xmp_sidecar(a)
    xml.dom.minidom.parseString(text.encode("utf-8"))
    assert "\U0001f600" in text and "&amp;" in text


@braucht_exiftool
def test_taggen_in_ordner_mit_sonderzeichen(tmp_path):
    p = mache_bild(tmp_path / "Titel\u2028Seite" / "x\x85y.jpg")
    erg = _lauf(tmp_path, [_a(p)])
    assert not erg["fehler"] and erg["zaehler"]["ok"] == 1
    assert "Arbeit" in _exif("-XMP-dc:Subject", p)


def test_zu_langer_zielpfad_wird_erklaert(tmp_path, monkeypatch):
    monkeypatch.setattr(sortieren, "MAX_PFAD", 40)

    def geht_nicht(*_a, **_k):
        raise FileNotFoundError("Das System kann den angegebenen Pfad nicht finden")
    monkeypatch.setattr(sortieren, "_verschieben", geht_nicht)
    erg = _lauf(tmp_path, [_a(mache_bild(tmp_path / "x.jpg"))], ziel=str(tmp_path / "z"), **VERSCHIEBEN)
    assert "kürzeren Zielordner" in erg["fehler"][0]
