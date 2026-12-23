"""Bugsuche 2026-12-19: Beschreibungen schreiben, Metadaten-Editor, Einordnen nach geänderten Metadaten."""
import errno
import os
import hashlib
import shutil
import time
from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from imgsortsearch import sortieren
from imgsortsearch.indexer import alle_neu_einordnen
from imgsortsearch.server import erstelle_app

braucht_exiftool = pytest.mark.skipif(not shutil.which("exiftool"), reason="exiftool fehlt")


def sha(p: Path) -> str:
    return hashlib.sha1(p.read_bytes()).hexdigest()


@pytest.fixture
def c(zustand):
    return TestClient(erstelle_app(zustand), headers={"X-ImgSortSearch": "1"}, raise_server_exceptions=False)


def _index(c):
    c.post("/api/index/start")
    for _ in range(600):
        if not c.get("/api/status").json()["index"]["laeuft"]:
            return
        time.sleep(0.05)
    raise AssertionError("Index läuft noch")


def _bild(zustand, name):
    r = zustand.db.eins("SELECT id, pfad FROM bilder WHERE pfad LIKE ?", (f"%{name}",))
    return r["id"], Path(r["pfad"])


def _bearbeiten(c, bild_id, **felder):
    w = c.post(f"/api/bild/{bild_id}/metadaten",
               json={"aenderungen": [{"schluessel": k.replace("__", ":").replace("_", "-"), "wert": v}
                                     for k, v in felder.items()]})
    assert w.status_code == 200 and w.json()["gespeichert"], w.text
    return c.get("/api/protokolle").json()["protokolle"][0]["id"]


def test_eigene_beschreibung_mit_kamera_wort_bleibt():
    """Der Platzhalter-Test ("OLYMPUS DIGITAL CAMERA") galt unabhängig von Groß-/Kleinschreibung für jeden Text
    aus Buchstaben, der "digital", "camera", "dsc" oder "image" enthielt: von Hand geschriebene Beschreibungen
    wie "Meine neue Digitalkamera am Strand" wurden beim Beschreiben überschrieben."""
    a = sortieren.Auftrag(pfad=Path("a.jpg"), kategorie="Privat", datum=datetime(2024, 3, 1), kamera="X", tags=[],
                          personen=[], beschreibung="Ein Hund am Strand", beschreibung_bekannt=[])
    for eigen in ("Meine neue Digitalkamera am Strand", "Opa mit seiner alten Camera", "Imagefilm Dreh 2019",
                  "Disco Abend", "Kein Bild vom Image der Firma"):
        assert not sortieren.ersetzbar(eigen, a, False), eigen
    for platzhalter in ("OLYMPUS DIGITAL CAMERA", "SONY DSC", "Sony DSC", "DIGITAL IMAGE", "Digital Camera",
                        "KODAK EASYSHARE CAMERA", "untitled", "Bild", "  "):
        assert sortieren.ersetzbar(platzhalter, a, False), platzhalter


@braucht_exiftool
def test_zweite_metadaten_aenderung_einzeln_rueckgaengig(c, zustand):
    """Zweimal bearbeitet: das Rückgängig der zweiten Änderung nahm auch die erste zurück (beide nutzten die
    eine Sicherung neben dem Bild), das Rückgängig der ersten tat danach still nichts mehr."""
    _index(c)
    bild_id, p = _bild(zustand, "a.jpg")
    s0 = sha(p)
    erst = _bearbeiten(c, bild_id, XMP_dc__Title="Eins")
    s1 = sha(p)
    zweit = _bearbeiten(c, bild_id, XMP_dc__Title="Zwei")
    assert sha(p) not in (s0, s1)
    assert not list(p.parent.glob("*_original?*"))  # keine weiteren Sicherungen im Bilder-Ordner

    # falsche Reihenfolge: die erste zuerst zurücknehmen würde die zweite verlieren, also übersprungen
    u = c.post(f"/api/protokolle/{erst}/rueckgaengig?echt=true").json()
    assert u["anzahl"] == 0 and u["probleme"], u
    u = c.post(f"/api/protokolle/{zweit}/rueckgaengig?echt=true").json()
    assert u["anzahl"] == 1 and not u["probleme"], u
    assert sha(p) == s1  # nur die zweite Änderung ist zurück
    assert zustand.db.eins("SELECT groesse FROM bilder WHERE id=?", (bild_id,))[0] == p.stat().st_size
    u = c.post(f"/api/protokolle/{erst}/rueckgaengig?echt=true").json()
    assert u["anzahl"] == 1 and not u["probleme"], u
    assert sha(p) == s0
    assert not Path(str(p) + "_original").exists()
    assert not list((Path(zustand.db.datei).parent / "protokolle").glob("*.sicherungen"))  # aufgeräumt


@braucht_exiftool
def test_metadaten_aenderung_nach_sortieren_bleibt_einzeln_rueckgaengig(c, zustand):
    """Nach "Beschreibung -> Datei" (Sicherung neben dem Bild) eine Bearbeitung im Editor: deren Rückgängig
    stellt den Stand nach dem Beschreiben her, nicht das Original."""
    _index(c)
    bild_id, p = _bild(zustand, "a.jpg")
    s0 = sha(p)
    r = c.post("/api/sortieren/ausfuehren", json={"einstellungen": {"modus": "nur_taggen", "tags": "einbetten",
               "schlagwoerter": False, "beschreibung": "beste"}, "ids": [bild_id], "merken": False})
    assert r.status_code == 200, r.text
    for _ in range(600):
        if not c.get("/api/status").json()["sortieren"]["laeuft"]:
            break
        time.sleep(0.05)
    s1 = sha(p)
    assert s1 != s0 and Path(str(p) + "_original").exists()
    edit = _bearbeiten(c, bild_id, XMP_dc__Title="Titel")
    assert c.post(f"/api/protokolle/{edit}/rueckgaengig?echt=true").json()["anzahl"] == 1
    assert sha(p) == s1


@braucht_exiftool
def test_unveraenderte_zweite_aenderung_hinterlaesst_nichts(c, zustand):
    _index(c)
    bild_id, p = _bild(zustand, "a.jpg")
    _bearbeiten(c, bild_id, XMP_dc__Title="Eins")
    n = len(c.get("/api/protokolle").json()["protokolle"])
    w = c.post(f"/api/bild/{bild_id}/metadaten", json={"aenderungen": [{"schluessel": "XMP-dc:Title", "wert": "Eins"}]})
    assert w.status_code == 200 and not w.json()["gespeichert"], w.text
    assert len(c.get("/api/protokolle").json()["protokolle"]) == n
    prot = Path(zustand.db.datei).parent / "protokolle"
    assert not list(prot.glob("*.sicherungen")) and len(list(prot.glob("protokoll-*.jsonl"))) == n


def test_sicherung_auf_anderem_laufwerk(tmp_path, monkeypatch):
    """Die Sicherung einer Bearbeitung liegt im Programmordner (C:), das Bild z. B. auf D:. Umbenennen geht
    über Laufwerke nicht: dann über eine Zwischendatei kopieren."""
    ziel, sich = tmp_path / "bilder" / "a.jpg", tmp_path / "prog" / "1.jpg"
    ziel.parent.mkdir()
    sich.parent.mkdir()
    ziel.write_bytes(b"neu")
    sich.write_bytes(b"alt")
    echt, gescheitert = os.replace, []

    def replace(von, anderes):
        if von == sich:
            gescheitert.append(1)
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        return echt(von, anderes)
    monkeypatch.setattr(os, "replace", replace)
    sortieren._zurueckholen(sich, ziel)
    assert gescheitert
    assert ziel.read_bytes() == b"alt" and not sich.exists()
    assert [x.name for x in ziel.parent.iterdir()] == ["a.jpg"]  # keine Zwischendatei übrig


@braucht_exiftool
def test_datum_und_gps_im_editor_ordnen_sofort_neu_ein(c, zustand):
    """Datum im Editor geändert: die Kategorie (Arbeitszeit) und der Ortsname zu neuen GPS-Daten blieben bis
    zum nächsten Indexlauf beim alten Stand, ebenso nach dem Rückgängig."""
    _index(c)
    bild_id, p = _bild(zustand, "a.jpg")
    vorher = zustand.db.eins("SELECT kategorie_auto, gruende FROM bilder WHERE id=?", (bild_id,))
    assert "Arbeitszeit" in vorher["gruende"]
    pid = _bearbeiten(c, bild_id, ExifIFD__DateTimeOriginal="2024:03:17 22:00:00", GPS__GPSLatitude="48.137",
                      GPS__GPSLatitudeRef="N", GPS__GPSLongitude="11.575", GPS__GPSLongitudeRef="E")
    r = zustand.db.eins("SELECT kategorie_auto, gruende, ort, suchtext FROM bilder WHERE id=?", (bild_id,))
    assert "Arbeitszeit" not in r["gruende"] and "Freizeit 17.03. 22:00" in r["gruende"]
    assert r["kategorie_auto"] != vorher["kategorie_auto"]
    assert "München" in r["ort"] and "munchen" in r["suchtext"]
    assert c.get("/api/bilder", params={"q": "münchen", "art": "text"}).json()["gesamt"] == 1
    c.post(f"/api/protokolle/{pid}/rueckgaengig?echt=true")
    r = zustand.db.eins("SELECT kategorie_auto, gruende, ort FROM bilder WHERE id=?", (bild_id,))
    assert r["kategorie_auto"] == vorher["kategorie_auto"] and "Arbeitszeit" in r["gruende"] and not r["ort"]


def test_einordnen_nur_einzelner_bilder(c, zustand):
    _index(c)
    a, _ = _bild(zustand, "a.jpg")
    b, _ = _bild(zustand, "b.jpg")
    with zustand.db.verbindung() as v:
        v.execute("UPDATE bilder SET gruende='alt', tags='' WHERE id IN (?, ?)", (a, b))
    assert alle_neu_einordnen(zustand.db, zustand.e, zustand.m, nur=[a]) == 1
    ga = zustand.db.eins("SELECT gruende, tags FROM bilder WHERE id=?", (a,))
    gb = zustand.db.eins("SELECT gruende, tags FROM bilder WHERE id=?", (b,))
    assert ga["gruende"] != "alt" and ga["tags"] == "Whiteboard"  # Bildinhalt wird mit ausgewertet
    assert gb["gruende"] == "alt" and gb["tags"] == ""
