"""Bildbeschreibungen in die Metadaten schreiben und alle Metadaten eines Bildes bearbeiten."""
import hashlib
import json
import shutil
import subprocess
import time
from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from imgsortsearch import metabearbeiten, sortieren
from imgsortsearch.server import erstelle_app

from conftest import mache_bild

braucht_exiftool = pytest.mark.skipif(not shutil.which("exiftool"), reason="exiftool fehlt")

LANG = "Ein brauner Hund läuft über eine grüne Wiese, im Hintergrund stehen Bäume und ein blauer Himmel."


def sha(p: Path) -> str:
    return hashlib.sha1(p.read_bytes()).hexdigest()


def lies(p: Path, *felder) -> dict:
    out = subprocess.run(["exiftool", "-json", "-G1"] + [f"-{f}" for f in felder] + [str(p)],
                         capture_output=True, check=True).stdout
    return json.loads(out)[0]


def auftrag(p: Path, beschreibung=LANG, bekannt=None) -> sortieren.Auftrag:
    return sortieren.Auftrag(pfad=p, kategorie="Privat", datum=datetime(2024, 3, 1), kamera="X", tags=["Hund"],
                             personen=[], beschreibung=beschreibung,
                             beschreibung_bekannt=bekannt if bekannt is not None else [beschreibung])


NUR_BESCHR = {"modus": "nur_taggen", "tags": "einbetten", "schlagwoerter": False, "beschreibung": "beste"}


# ------------------------------------------------------------------ Bausteine

def test_beschreibung_felder_je_format():
    assert "IPTC:Caption-Abstract" in sortieren.beschreibung_felder(Path("a.JPG"))
    assert "IPTC:Caption-Abstract" not in sortieren.beschreibung_felder(Path("a.png"))  # kein IPTC in PNG
    assert sortieren.beschreibung_felder(Path("a.jpg.xmp")) == ["XMP-dc:Description"]


def test_ersetzbar():
    a = auftrag(Path("a.jpg"), bekannt=[LANG, "Ein Hund"])
    assert sortieren.ersetzbar(None, a, False)
    assert sortieren.ersetzbar("  ", a, False)
    assert sortieren.ersetzbar("OLYMPUS DIGITAL CAMERA", a, False)  # Kamera-Platzhalter
    assert sortieren.ersetzbar("SONY DSC", a, False)
    assert sortieren.ersetzbar("Ein Hund", a, False)  # eigene kurze Beschreibung -> durch lange ersetzen
    assert sortieren.ersetzbar(LANG[:60], a, False)  # von IPTC gekürzt
    assert not sortieren.ersetzbar("Urlaub mit Oma 1998", a, False)  # von Hand geschrieben
    assert sortieren.ersetzbar("Urlaub mit Oma 1998", a, True)


def test_xmp_datei_nur_beschreibung():
    x = sortieren.xmp_sidecar(auftrag(Path("a.jpg")), schlagwoerter=False)
    assert "dc:description" in x and "dc:subject" not in x and "Hund läuft" in x


def test_nichts_zu_tun(tmp_path):
    with pytest.raises(ValueError):
        sortieren.ausfuehren([], dict(NUR_BESCHR, beschreibung="keine"), tmp_path / "p")


# ------------------------------------------------------------------ in die Dateien schreiben

@braucht_exiftool
def test_beschreibung_in_jpg_png_tif_und_rueckgaengig(tmp_path):
    from PIL import Image
    pfade = [mache_bild(tmp_path / "q" / "a.jpg", "X", "2024:03:01 10:00:00")]
    for endung in ("png", "tif", "webp"):
        p = tmp_path / "q" / f"b.{endung}"
        Image.new("RGB", (30, 20), (10, 200, 30)).save(p)
        pfade.append(p)
    vorher = {p: sha(p) for p in pfade}
    erg = sortieren.ausfuehren([auftrag(p) for p in pfade], NUR_BESCHR, tmp_path / "prot", echt=True)
    assert erg["zaehler"]["ok"] == 4, erg["fehler"]
    jpg = lies(pfade[0], "XMP-dc:Description", "IPTC:Caption-Abstract", "IFD0:ImageDescription", "IFD0:XPComment",
               "XMP-dc:Subject")
    assert jpg["XMP-dc:Description"] == jpg["IPTC:Caption-Abstract"] == jpg["IFD0:ImageDescription"] == LANG
    assert jpg["IFD0:XPComment"] == LANG
    assert "XMP-dc:Subject" not in jpg  # Schlagwörter ausgeschaltet
    png = lies(pfade[1], "XMP-dc:Description", "IFD0:ImageDescription", "IPTC:Caption-Abstract")
    assert png["XMP-dc:Description"] == png["IFD0:ImageDescription"] == LANG and "IPTC:Caption-Abstract" not in png
    for p in pfade:
        assert Path(str(p) + "_original").exists()  # Sicherung für Rückgängig
    u = sortieren.rueckgaengig(Path(erg["protokoll"]), echt=True)
    assert not u["fehlgeschlagen"]
    assert {p: sha(p) for p in pfade} == vorher  # bitgleich zurück
    assert not any(Path(str(p) + "_original").exists() for p in pfade)


@braucht_exiftool
def test_vorhandene_beschreibung_bleibt(tmp_path):
    p = mache_bild(tmp_path / "q" / "a.jpg", "X", "2024:03:01 10:00:00")
    subprocess.run(["exiftool", "-overwrite_original", "-XMP-dc:Description=Oma 1998", "-IFD0:ImageDescription=SONY DSC",
                    str(p)], check=True, capture_output=True)
    erg = sortieren.ausfuehren([auftrag(p)], NUR_BESCHR, tmp_path / "prot", echt=True)
    assert erg["zaehler"]["ok"] == 1, erg["fehler"]
    d = lies(p, "XMP-dc:Description", "IFD0:ImageDescription", "IPTC:Caption-Abstract")
    assert d["XMP-dc:Description"] == "Oma 1998"  # von Hand: bleibt
    assert d["IFD0:ImageDescription"] == LANG  # Kamera-Platzhalter: ersetzt
    assert d["IPTC:Caption-Abstract"] == LANG  # war leer
    # Zweiter Lauf mit Überschreiben ersetzt auch die eigene Beschreibung
    erg = sortieren.ausfuehren([auftrag(p)], dict(NUR_BESCHR, beschreibung_ueberschreiben=True), tmp_path / "prot",
                               echt=True)
    assert erg["zaehler"]["ok"] == 1, erg["fehler"]
    assert lies(p, "XMP-dc:Description")["XMP-dc:Description"] == LANG


@braucht_exiftool
def test_alles_schon_beschrieben_bleibt_unveraendert(tmp_path):
    p = mache_bild(tmp_path / "q" / "a.jpg", "X", "2024:03:01 10:00:00")
    subprocess.run(["exiftool", "-overwrite_original", "-XMP-dc:Description=A", "-IPTC:Caption-Abstract=B",
                    "-IFD0:ImageDescription=C", "-IFD0:XPComment=D", str(p)], check=True, capture_output=True)
    vorher = sha(p)
    erg = sortieren.ausfuehren([auftrag(p)], NUR_BESCHR, tmp_path / "prot", echt=True)
    assert erg["zaehler"]["unveraendert"] == 1 and not erg["fehler"]
    assert sha(p) == vorher and not Path(str(p) + "_original").exists()


@braucht_exiftool
def test_bild_ohne_beschreibung_wird_uebersprungen(tmp_path):
    p = mache_bild(tmp_path / "q" / "a.jpg", "X", "2024:03:01 10:00:00")
    vorher = sha(p)
    erg = sortieren.ausfuehren([auftrag(p, beschreibung="")], NUR_BESCHR, tmp_path / "prot", echt=True)
    assert erg["zaehler"]["unveraendert"] == 1 and sha(p) == vorher


def test_xmp_daneben_und_rueckgaengig(tmp_path):
    p = mache_bild(tmp_path / "q" / "a.jpg", "X", "2024:03:01 10:00:00")
    vorher = sha(p)
    erg = sortieren.ausfuehren([auftrag(p)], dict(NUR_BESCHR, tags="sidecar"), tmp_path / "prot", echt=True)
    xmp = p.with_name("a.jpg.xmp")
    assert erg["zaehler"]["ok"] == 1 and LANG in xmp.read_text("utf-8") and sha(p) == vorher
    sortieren.rueckgaengig(Path(erg["protokoll"]), echt=True)
    assert not xmp.exists()


# ------------------------------------------------------------------ über den Server

@pytest.fixture
def client(zustand):
    return TestClient(erstelle_app(zustand), headers={"X-ImgSortSearch": "1"})


def _index(c):
    c.post("/api/index/start")
    for _ in range(600):
        if not c.get("/api/status").json()["index"]["laeuft"]:
            return
        time.sleep(0.05)
    raise AssertionError("Index läuft noch")


def _sortieren_fertig(c):
    for _ in range(600):
        s = c.get("/api/status").json()["sortieren"]
        if not s["laeuft"]:
            return s["ergebnis"]
        time.sleep(0.05)
    raise AssertionError("Sortieren läuft noch")


@braucht_exiftool
def test_server_beschreibung_markierter_bilder(client, zustand):
    _index(client)
    bilder = {Path(r["pfad"]).name: r["id"] for r in zustand.db.abfrage("SELECT id, pfad FROM bilder")}
    with zustand.db.verbindung() as v:
        v.execute("UPDATE bilder SET beschreibung_lang=? WHERE id=?", (LANG, bilder["a.jpg"]))
    alt_einst = dict(zustand.e["sortieren"])
    r = client.post("/api/sortieren/ausfuehren", json={
        "einstellungen": dict(NUR_BESCHR), "ids": [bilder["a.jpg"], bilder["b.jpg"]], "merken": False})
    assert r.status_code == 200, r.text
    erg = _sortieren_fertig(client)
    assert erg["zaehler"]["ok"] == 2, erg
    assert zustand.e["sortieren"] == alt_einst  # Einstellungen der Sortieren-Ansicht unverändert
    a = zustand.db.eins("SELECT pfad, groesse FROM bilder WHERE id=?", (bilder["a.jpg"],))
    assert lies(Path(a["pfad"]), "XMP-dc:Description")["XMP-dc:Description"] == LANG  # ausführliche gewinnt
    assert a["groesse"] == Path(a["pfad"]).stat().st_size  # Index nachgeführt, keine neue Analyse
    b = zustand.db.eins("SELECT pfad, beschreibung FROM bilder WHERE id=?", (bilder["b.jpg"],))
    assert lies(Path(b["pfad"]), "XMP-dc:Description")["XMP-dc:Description"] == b["beschreibung"]  # kurze
    c_pfad = Path(zustand.db.eins("SELECT pfad FROM bilder WHERE id=?", (bilder["c.jpg"],))["pfad"])
    assert "XMP-dc:Description" not in lies(c_pfad, "XMP-dc:Description")  # nicht markiert
    prot = client.get("/api/protokolle").json()["protokolle"][0]
    assert prot["beschreibung"] == "Beschreibungen geschrieben, 2 Dateien"


@braucht_exiftool
def test_server_metadaten_lesen_bearbeiten_rueckgaengig(client, zustand):
    _index(client)
    r = zustand.db.eins("SELECT id, pfad FROM bilder WHERE pfad LIKE '%a.jpg'")
    p = Path(r["pfad"])
    vorher = sha(p)
    d = client.get(f"/api/bild/{r['id']}/metadaten").json()
    assert d["schreibbar"]
    felder = {f["schluessel"]: f for f in d["felder"]}
    assert felder["IFD0:Model"]["wert"] == "SM-A546B" and felder["IFD0:Model"]["schreibbar"]
    assert not felder["System:FileSize"]["schreibbar"]  # Dateiangaben schreibgeschützt
    assert not any(f["schreibbar"] for f in d["felder"] if f["gruppe"] in ("File", "Composite"))

    aend = [{"schluessel": "IFD0:Model", "wert": "Pixel 8"},
            {"schluessel": "XMP-dc:Title", "wert": "Mein Titel"},
            {"schluessel": "XMP-dc:Subject", "wert": "Hund, Wiese", "liste": True},
            {"schluessel": "ExifIFD:DateTimeOriginal", "wert": "2020:01:02 03:04:05"}]
    w = client.post(f"/api/bild/{r['id']}/metadaten", json={"aenderungen": aend})
    assert w.status_code == 200, w.text
    assert w.json()["gespeichert"]
    neu = {f["schluessel"]: f for f in w.json()["felder"]}
    assert neu["IFD0:Model"]["wert"] == "Pixel 8" and neu["XMP-dc:Title"]["wert"] == "Mein Titel"
    assert neu["XMP-dc:Subject"]["wert"] == "Hund, Wiese" and neu["XMP-dc:Subject"]["liste"]
    zeile = zustand.db.eins("SELECT datum, modell, groesse FROM bilder WHERE id=?", (r["id"],))
    assert zeile["modell"] == "Pixel 8" and zeile["datum"].startswith("2020-01-02")  # Index nachgeführt
    assert zeile["groesse"] == p.stat().st_size

    prot = client.get("/api/protokolle").json()["protokolle"][0]
    assert prot["beschreibung"] == "Metadaten bearbeitet: a.jpg"
    u = client.post(f"/api/protokolle/{prot['id']}/rueckgaengig?echt=true")
    assert u.status_code == 200 and not u.json()["probleme"], u.text
    assert sha(p) == vorher
    zeile = zustand.db.eins("SELECT datum, modell FROM bilder WHERE id=?", (r["id"],))
    assert zeile["modell"] == "SM-A546B" and zeile["datum"].startswith("2024-03-12")


@braucht_exiftool
def test_server_metadaten_schutz(client, zustand, heim):
    _index(client)
    r = zustand.db.eins("SELECT id, pfad FROM bilder WHERE pfad LIKE '%a.jpg'")
    p = Path(r["pfad"])
    vorher = sha(p)
    for schlecht in ({"schluessel": "System:FileName", "wert": "x.jpg"},       # Dateiangabe
                     {"schluessel": "-o", "wert": "x"},                        # keine exiftool-Optionen
                     {"schluessel": "IFD0:Model\n-delete_original!", "wert": "x"},
                     {"schluessel": "Composite:ImageSize", "wert": "1x1"}):
        w = client.post(f"/api/bild/{r['id']}/metadaten", json={"aenderungen": [schlecht]})
        assert w.status_code == 400, schlecht
    assert sha(p) == vorher
    # fremde Sicherung neben dem Bild: nicht anfassen
    fremd = Path(str(p) + "_original")
    fremd.write_bytes(b"fremd")
    w = client.post(f"/api/bild/{r['id']}/metadaten", json={"aenderungen": [{"schluessel": "IFD0:Model", "wert": "Y"}]})
    assert w.status_code == 400 and "Sicherung" in w.json()["detail"]
    assert fremd.read_bytes() == b"fremd" and sha(p) == vorher
    # Werte mit Zeilenumbruch bleiben ein einziger Wert (keine eingeschleusten Argumente)
    fremd.unlink()
    w = client.post(f"/api/bild/{r['id']}/metadaten",
                    json={"aenderungen": [{"schluessel": "XMP-dc:Title", "wert": "a\n-o\nb"}]})
    assert w.status_code == 200
    assert {f["schluessel"]: f["wert"] for f in w.json()["felder"]}["XMP-dc:Title"] == "a\n-o\nb"
    assert not (p.parent / "b").exists()


@braucht_exiftool
def test_server_metadaten_raw_schreibgeschuetzt(client, zustand):
    _index(client)
    r = zustand.db.eins("SELECT id, pfad FROM bilder WHERE pfad LIKE '%a.jpg'")
    raw = Path(r["pfad"]).with_name("roh.dng")
    shutil.copy(r["pfad"], raw)
    with zustand.db.verbindung() as v:
        v.execute("UPDATE bilder SET pfad=? WHERE id=?", (str(raw), r["id"]))
    d = client.get(f"/api/bild/{r['id']}/metadaten").json()
    assert not d["schreibbar"] and not any(f["schreibbar"] for f in d["felder"])
    w = client.post(f"/api/bild/{r['id']}/metadaten", json={"aenderungen": [{"schluessel": "IFD0:Model", "wert": "Y"}]})
    assert w.status_code == 400


@braucht_exiftool
def test_editor_ohne_aenderung(tmp_path):
    p = mache_bild(tmp_path / "a.jpg", "SM-A546B", "2024:03:01 10:00:00")
    exif = sortieren._Exiftool()
    try:
        with pytest.raises(ValueError):
            metabearbeiten.schreiben(p, [], tmp_path / "prot", 1, exif)
    finally:
        exif.schliessen()
    assert not Path(str(p) + "_original").exists()
