"""Bugsuche Oberfläche 6 (2026-12-09): Sortieren/Tags/Rückgängig, Dubletten, Einstellungen, Karte."""
import hashlib
import json
import shutil
import subprocess
import time
from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import mache_bild
from imgsortsearch import sortieren
from imgsortsearch.server import erstelle_app

exiftool = pytest.mark.skipif(not shutil.which("exiftool"), reason="exiftool fehlt")


def _a(pfad, kategorie="Arbeit", tags=(), i=1):
    return sortieren.Auftrag(pfad=pfad, kategorie=kategorie, datum=datetime(2024, 3, 12), kamera="",
                             tags=list(tags), personen=[], bild_id=i)


def _lesen(datei, feld):
    out = subprocess.run(["exiftool", "-j", f"-{feld}", str(datei)], capture_output=True, text=True).stdout
    w = json.loads(out)[0].get(feld.split(":")[-1], [])
    return w if isinstance(w, list) else [w]


def _sha(p):
    return hashlib.sha1(Path(p).read_bytes()).hexdigest()


@exiftool
def test_vorhandene_xmp_wird_aktualisiert_und_rueckgaengig(tmp_path):
    bild = mache_bild(tmp_path / "q" / "a.jpg", "iPhone 13", "2024:03:12 10:15:00")
    s = {"modus": "nur_taggen", "tags": "sidecar"}
    sortieren.ausfuehren([_a(bild, "Arbeit", ["Whiteboard"])], s, tmp_path / "prot", echt=True)
    xmp = bild.with_name("a.jpg.xmp")
    stand1 = xmp.read_bytes()
    erg = sortieren.ausfuehren([_a(bild, "Privat", ["Strand"])], s, tmp_path / "prot", echt=True)
    assert erg["zaehler"]["ok"] == 1 and not erg["fehler"]
    assert sorted(_lesen(xmp, "XMP-dc:Subject")) == ["Privat", "Strand"]  # alte Kategorie weg
    assert "ImgSortSearch|Kategorie|Arbeit" not in _lesen(xmp, "XMP-lr:HierarchicalSubject")
    sortieren.rueckgaengig(Path(erg["protokoll"]), echt=True)
    assert xmp.read_bytes() == stand1


@exiftool
def test_fremde_xmp_bekommt_tags(tmp_path):
    bild = mache_bild(tmp_path / "q" / "IMG_1.jpg", "iPhone 13", "2024:03:12 10:15:00")
    xmp = bild.with_name("IMG_1.jpg.xmp")
    subprocess.run(["exiftool", "-q", "-o", str(xmp), "-XMP-dc:Title=Lightroom", str(bild)], check=True)
    vorher = xmp.read_bytes()
    erg = sortieren.ausfuehren([_a(bild)], {"modus": "nur_taggen", "tags": "sidecar"}, tmp_path / "prot", echt=True)
    assert "Arbeit" in _lesen(xmp, "XMP-dc:Subject") and _lesen(xmp, "XMP-dc:Title") == ["Lightroom"]
    sortieren.rueckgaengig(Path(erg["protokoll"]), echt=True)
    assert xmp.read_bytes() == vorher


@exiftool
def test_eingebettet_alte_kategorie_weg_themen_in_hierarchie(tmp_path):
    bild = mache_bild(tmp_path / "q" / "a.jpg", "iPhone 13", "2024:03:12 10:15:00")
    s = {"modus": "nur_taggen", "tags": "einbetten"}
    sortieren.ausfuehren([_a(bild, "Privat")], s, tmp_path / "prot", echt=True)
    sortieren.ausfuehren([_a(bild, "Arbeit", ["Whiteboard"])], s, tmp_path / "prot", echt=True)
    assert sorted(_lesen(bild, "XMP-dc:Subject")) == ["Arbeit", "Whiteboard"]
    assert sorted(_lesen(bild, "IPTC:Keywords")) == ["Arbeit", "Whiteboard"]
    hier = _lesen(bild, "XMP-lr:HierarchicalSubject")
    assert "ImgSortSearch|Thema|Whiteboard" in hier and "ImgSortSearch|Kategorie|Privat" not in hier


@exiftool
def test_zweites_kopieren_mit_eingebetteten_tags_nicht_doppelt(tmp_path):
    bilder = [mache_bild(tmp_path / "q" / f"b{i}.jpg", "iPhone 13", "2024:03:12 10:15:00", farbe=(i * 40, 9, 9))
              for i in range(3)]
    s = {"modus": "kopieren", "tags": "einbetten", "ziel": str(tmp_path / "z"), "ordner": "{kategorie}"}
    auf = [_a(b, i=i) for i, b in enumerate(bilder)]
    erg = sortieren.ausfuehren(auf, s, tmp_path / "prot", echt=True)
    assert erg["zaehler"]["ok"] == 3
    v = sortieren.ausfuehren(auf, s, tmp_path / "prot", echt=False)
    assert v["zaehler"]["ok"] == 0 and v["zaehler"]["duplikat"] == 3
    erg = sortieren.ausfuehren(auf, s, tmp_path / "prot", echt=True)
    assert len(list((tmp_path / "z").rglob("*.jpg"))) == 3


@exiftool
def test_abbruch_beim_einbetten_rueckgaengig_stellt_her(tmp_path):
    """Lauf bricht nach dem Schreiben, vor dem Eintrag "eingebettet" ab (Fenster zu)."""
    bild = mache_bild(tmp_path / "q" / "a.jpg", "iPhone 13", "2024:03:12 10:15:00")
    vorher = _sha(bild)
    erg = sortieren.ausfuehren([_a(bild)], {"modus": "nur_taggen", "tags": "einbetten"}, tmp_path / "prot", echt=True)
    prot = Path(erg["protokoll"])
    zeilen = [z for z in prot.read_text("utf-8").splitlines() if '"eingebettet"' not in z]
    prot.write_text("\n".join(zeilen) + '\n{"op": "kopie", "quel', "utf-8")  # plus halbe letzte Zeile
    r = sortieren.rueckgaengig(prot, echt=True)
    assert _sha(bild) == vorher and not Path(str(bild) + "_original").exists()
    assert any("Unlesbare Zeile" in p for p in r["probleme"])


def test_umbenennen_an_ort_und_stelle_bei_gleichem_bild_taggt_trotzdem(tmp_path):
    bild = mache_bild(tmp_path / "q" / "a.jpg", "iPhone 13", "2024:03:12 10:15:00")
    shutil.copy2(bild, tmp_path / "q" / "2024-03-12.jpg")
    s = {"modus": "nur_taggen", "tags": "sidecar", "umbenennen": True, "name": "{datum:%Y-%m-%d}"}
    erg = sortieren.ausfuehren([_a(bild)], s, tmp_path / "prot", echt=True)
    assert erg["zaehler"]["ok"] == 1 and bild.with_name("a.jpg.xmp").exists()


def test_vorlage_mit_attribut_gibt_verstaendlichen_fehler(tmp_path):
    bild = mache_bild(tmp_path / "q" / "a.jpg", "iPhone 13", "2024:03:12 10:15:00")
    with pytest.raises(ValueError, match="Ungültige Vorlage"):
        sortieren.ziel_relativ(_a(bild), {"ordner": "{datum.year}"})


def test_sortieren_anhalten(tmp_path):
    bilder = [mache_bild(tmp_path / "q" / f"b{i}.jpg", farbe=(i * 20, 9, 9)) for i in range(5)]
    n = []
    s = {"modus": "kopieren", "tags": "keine", "ziel": str(tmp_path / "z"), "ordner": "{kategorie}"}
    erg = sortieren.ausfuehren([_a(b, i=i) for i, b in enumerate(bilder)], s, tmp_path / "prot", echt=True,
                               fortschritt=lambda a, g: n.append(a), abbrechen=lambda: len(n) >= 2)
    assert erg["angehalten"] and erg["zaehler"]["ok"] == 2


# ------------------------------------------------------------------ über den Server

def warte(c, max_s=30):
    for _ in range(max_s * 20):
        s = c.get("/api/status").json()
        if not s["index"]["laeuft"] and not s["sortieren"]["laeuft"]:
            return s
        time.sleep(0.05)
    raise AssertionError("läuft noch")


@pytest.fixture
def client(zustand):
    c = TestClient(erstelle_app(zustand))
    c.headers["x-imgsortsearch"] = "1"
    return c


def test_relativer_zielordner_und_quarantaene_abgelehnt(client, zustand):
    r = client.post("/api/sortieren/vorschau", json={"einstellungen": {"ziel": "sortiert", "modus": "kopieren"}})
    assert r.status_code == 400 and "vollständigen Pfad" in r.json()["detail"]
    r = client.post("/api/einstellungen", json={"dubletten": {"quarantaene": "Aussortiert"}})
    assert r.status_code == 400 and "vollständigen Pfad" in r.json()["detail"]


def test_bilder_ordner_in_quarantaene_abgelehnt(client, zustand, heim):
    q = heim / "quarantaene"
    assert client.post("/api/einstellungen", json={"dubletten": {"quarantaene": str(q)}}).status_code == 200
    r = client.post("/api/einstellungen", json={"quellen": zustand.e["quellen"] + [str(q / "neu")]})
    assert r.status_code == 400 and "Quarantäne" in r.json()["detail"]


def test_rueckgaengig_nach_index_zuruecksetzen_meldet_fehlende(client, zustand, heim):
    client.post("/api/index/start"); warte(client)
    ziel = heim / "ziel"
    client.post("/api/sortieren/ausfuehren", json={"einstellungen": {
        "ziel": str(ziel), "modus": "verschieben", "tags": "keine", "ordner": "{kategorie}"}})
    warte(client)
    pid = client.get("/api/protokolle").json()["protokolle"][0]["id"]
    assert client.post("/api/index/zuruecksetzen", json={"bestaetigt": True}).status_code == 200
    r = client.post(f"/api/protokolle/{pid}/rueckgaengig?echt=true").json()
    assert r["nicht_im_index"] == 5


def test_rueckgaengig_ohne_protokolldatei_404(client, zustand, heim):
    client.post("/api/index/start"); warte(client)
    client.post("/api/sortieren/ausfuehren", json={"einstellungen": {
        "ziel": str(heim / "z"), "modus": "kopieren", "tags": "keine", "ordner": "{kategorie}"}})
    warte(client)
    p = client.get("/api/protokolle").json()["protokolle"][0]
    assert p["beschreibung"].startswith("kopiert")
    Path(p["datei"]).unlink()
    r = client.post(f"/api/protokolle/{p['id']}/rueckgaengig")
    assert r.status_code == 404 and "Protokolldatei" in r.json()["detail"]
