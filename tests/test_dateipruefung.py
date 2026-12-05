"""Kaputte Dateien: erkennen, fortsetzen, aussortieren (mit Rückgängig), retten als Kopie, heile Fassung."""
import hashlib
import io
import shutil
import threading
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from imgsortsearch import dateipruefung as dp
from imgsortsearch.server import erstelle_app

from test_dubletten import foto, warte


def sha(p: Path) -> str:
    return hashlib.sha1(Path(p).read_bytes()).hexdigest()


def jpeg_bytes(seed=1, groesse=(1600, 1200), **kw) -> bytes:
    rng = np.random.default_rng(seed)
    klein = rng.integers(0, 256, (12, 16, 3), dtype=np.uint8)
    img = Image.fromarray(klein).resize(groesse, Image.Resampling.BICUBIC)
    b = io.BytesIO()
    img.save(b, "JPEG", quality=90, **kw)
    return b.getvalue()


# ---------------------------------------------------------------- einzelne Dateien

@pytest.mark.parametrize("modus", ["schnell", "gruendlich"])
def test_erkennt_typische_fehler(tmp_path, modus):
    d = jpeg_bytes()
    faelle = {
        "ok.jpg": (d, "ok"),
        "leer.jpg": (b"", "leer"),
        "nullen.jpg": (b"\0" * 300_000, "nullen"),
        "kopf.jpg": (b"<html>Fehlerseite</html>" * 100, "kopf"),
        "halb.jpg": (d[:len(d) // 2], "abgeschnitten"),
        "ende_genullt.jpg": (d[:len(d) // 2] + b"\0" * (len(d) - len(d) // 2), "abgeschnitten"),
        "nur_eoi_fehlt.jpg": (d[:-2], "abgeschnitten"),
    }
    for name, (daten, _) in faelle.items():
        (tmp_path / name).write_bytes(daten)
    for name, (_, erwartet) in faelle.items():
        assert dp.pruefen(tmp_path / name, modus)["befund"] == erwartet, name
    assert dp.pruefen(tmp_path / "fehlt.jpg", modus) is None


def test_gruendlich_findet_fehler_mitten_im_bild(tmp_path):
    d = jpeg_bytes()
    a = (len(d) // 3) // 4096 * 4096
    (tmp_path / "luecke.jpg").write_bytes(d[:a] + b"\0" * 16384 + d[a + 16384:])
    rng = np.random.default_rng(3)
    (tmp_path / "muell.jpg").write_bytes(d[:a] + rng.integers(0, 256, 16384, dtype=np.uint8).tobytes() + d[a + 16384:])
    assert dp.pruefen(tmp_path / "luecke.jpg", "gruendlich")["befund"] == "luecke"
    # je nachdem, ob sich das Bild noch entschlüsseln lässt: beschädigt oder kaputt
    assert dp.pruefen(tmp_path / "muell.jpg", "gruendlich")["befund"] in ("stoerung", "defekt")
    # die Schnellprüfung liest nur Anfang und Ende
    assert dp.pruefen(tmp_path / "luecke.jpg", "schnell")["befund"] == "ok"


@pytest.mark.parametrize("kw", [{}, {"optimize": True}, {"progressive": True}, {"subsampling": 0}])
def test_keine_fehlalarme(tmp_path, kw):
    d = jpeg_bytes(seed=7, **kw)
    p = tmp_path / "a.jpg"
    p.write_bytes(d)
    assert dp.pruefen(p, "gruendlich")["befund"] == "ok"
    # Bewegtes Foto (Samsung/Google): Video hinter dem Bild
    p.write_bytes(d + b"\0\0\0\x18ftypmp42" + np.random.default_rng(1).integers(0, 256, 300_000, np.uint8).tobytes())
    assert dp.pruefen(p, "gruendlich")["befund"] == "ok"
    assert dp.pruefen(p, "schnell")["befund"] == "ok"
    # einfarbige, optimierte Bilder haben lange Nullfolgen: keine Lücke
    b = io.BytesIO()
    Image.new("RGB", (4000, 3000), (0, 0, 0)).save(b, "JPEG", quality=92, optimize=True)
    p.write_bytes(b.getvalue())
    assert dp.pruefen(p, "gruendlich")["befund"] == "ok"


@pytest.mark.parametrize("fmt,endung", [("PNG", ".png"), ("GIF", ".gif"), ("WEBP", ".webp"), ("BMP", ".bmp"),
                                        ("TIFF", ".tif"), ("HEIF", ".heic")])
def test_andere_formate(tmp_path, fmt, endung):
    img = Image.fromarray(np.random.default_rng(2).integers(0, 256, (60, 80, 3), np.uint8)).resize((800, 600))
    b = io.BytesIO()
    img.save(b, fmt)
    d = b.getvalue()
    p = tmp_path / f"a{endung}"
    p.write_bytes(d)
    for modus in ("schnell", "gruendlich"):
        assert dp.pruefen(p, modus)["befund"] == "ok", modus
    p.write_bytes(d[:len(d) * 2 // 3])
    for modus in ("schnell", "gruendlich"):
        assert dp.pruefen(p, modus)["befund"] in ("abgeschnitten", "defekt"), modus


def test_png_pruefsumme(tmp_path):
    b = io.BytesIO()
    Image.fromarray(np.random.default_rng(2).integers(0, 256, (60, 80, 3), np.uint8)).save(b, "PNG")
    d = bytearray(b.getvalue())
    d[len(d) // 2] ^= 0xFF
    (tmp_path / "a.png").write_bytes(bytes(d))
    assert dp.pruefen(tmp_path / "a.png", "gruendlich")["befund"] == "defekt"


def test_raw_nur_kopf_und_ende(tmp_path):
    p = tmp_path / "a.cr2"
    p.write_bytes(b"II*\0\x10\0\0\0CR" + b"\x01" * 300_000)
    assert dp.pruefen(p, "gruendlich")["befund"] == "ok"
    p.write_bytes(b"II*\0\x10\0\0\0CR" + b"\x01" * 300_000 + b"\0" * 200_000)
    assert dp.pruefen(p, "gruendlich")["befund"] == "luecke"


# ---------------------------------------------------------------- retten

def test_abgeschnittenes_jpeg_retten_als_kopie(tmp_path):
    exif = Image.Exif()
    exif[272] = "SM-A546B"
    img = Image.fromarray(np.random.default_rng(4).integers(0, 256, (12, 16, 3), np.uint8)).resize((1600, 1200))
    b = io.BytesIO()
    img.save(b, "JPEG", quality=90, exif=exif)
    d = b.getvalue()
    p = tmp_path / "IMG_1.jpg"
    p.write_bytes(d[:int(len(d) * 0.6)])
    vorher = sha(p)
    befund = dp.pruefen(p, "gruendlich")
    assert befund["befund"] == "abgeschnitten"
    assert befund["rettung"]["art"] == "teilweise"
    assert 0.4 < befund["rettung"]["anteil"] < 0.8
    r = dp.retten(p)
    assert sha(p) == vorher  # Original unverändert
    ziel = Path(r["ziel"])
    assert ziel.name == "IMG_1_repariert.jpg"
    with Image.open(ziel) as k:
        assert k.size == (1600, 1200)
        assert k.getexif()[272] == "SM-A546B"
    assert dp.pruefen(ziel, "gruendlich")["befund"] == "ok"
    # zweites Mal: nie überschreiben
    assert Path(dp.retten(p)["ziel"]).name == "IMG_1_repariert_2.jpg"


def test_eingebettete_vorschau_retten(tmp_path):
    vorschau = jpeg_bytes(seed=5, groesse=(320, 240))
    haupt = jpeg_bytes(seed=5)
    # APP1 mit eingebetteter Vorschau, danach kaputte Bilddaten (Tabellen fehlen)
    app1 = b"Exif\0\0" + b"\0" * 32 + vorschau
    d = b"\xff\xd8" + b"\xff\xe1" + (len(app1) + 2).to_bytes(2, "big") + app1 + b"\xff\xda\x00\x08" + haupt[-200_000:]
    p = tmp_path / "kaputt.jpg"
    p.write_bytes(d)
    befund = dp.pruefen(p, "gruendlich")
    assert befund["befund"] in ("defekt", "abgeschnitten")
    assert befund["rettung"]["art"] == "vorschau"
    r = dp.retten(p)
    assert r["art"] == "vorschau" and (r["breite"], r["hoehe"]) == (320, 240)


def test_png_retten(tmp_path):
    b = io.BytesIO()
    Image.fromarray(np.random.default_rng(2).integers(0, 256, (600, 800, 3), np.uint8)).save(b, "PNG")
    d = b.getvalue()
    p = tmp_path / "a.png"
    p.write_bytes(d[:len(d) // 2])
    r = dp.retten(p)
    assert Path(r["ziel"]).name == "a_repariert.png"
    assert dp.pruefen(Path(r["ziel"]), "gruendlich")["befund"] == "ok"


# ---------------------------------------------------------------- Ablauf über die Oberfläche

@pytest.fixture
def kaputt(zustand, heim):
    q = heim / "fotos"
    foto(q / "urlaub" / "IMG_0001.jpg", 1, datum="2023:07:01 12:00:00", modell="SM-A546B")
    foto(q / "urlaub" / "IMG_0002.jpg", 2, datum="2023:07:01 12:05:00", modell="SM-A546B")
    shutil.copy2(q / "urlaub" / "IMG_0001.jpg", q / "sicherung_IMG_0001.jpg")  # bleibt heil
    (q / "sicherung").mkdir()
    shutil.copy2(q / "urlaub" / "IMG_0001.jpg", q / "sicherung" / "IMG_0001.jpg")
    foto(q / "gut.jpg", 3)
    zustand.e.aktualisieren({"quellen": [str(q)]})
    c = TestClient(erstelle_app(zustand), headers={"X-ImgSortSearch": "1"})
    c.post("/api/index/start")
    warte(lambda: not c.get("/api/status").json()["index"]["laeuft"])
    # nach dem Indexlauf gehen Dateien kaputt (z. B. Festplattenfehler)
    d = (q / "urlaub" / "IMG_0001.jpg").read_bytes()
    (q / "urlaub" / "IMG_0001.jpg").write_bytes(d[:len(d) // 2])
    (q / "urlaub" / "IMG_0002.jpg").write_bytes(b"")
    # Index kennt den neuen Stand (Größe/Zeit), so wie nach dem nächsten Indexlauf
    for name in ("urlaub/IMG_0001.jpg", "urlaub/IMG_0002.jpg"):
        p = q / name
        with zustand.db.verbindung() as v:
            v.execute("UPDATE bilder SET groesse=?, mtime=? WHERE pfad=?", (p.stat().st_size, p.stat().st_mtime, str(p)))
    return c, q


def pruefen(c, modus="gruendlich", alles=False):
    assert c.post("/api/dateipruefung/starten", json={"modus": modus, "alles": alles}).json()["gestartet"]
    warte(lambda: not c.get("/api/dateipruefung").json()["status"]["laeuft"])
    return c.get("/api/dateipruefung").json()


def test_ablauf_finden_retten_aussortieren_rueckgaengig(kaputt, heim, zustand):
    c, q = kaputt
    d = pruefen(c)
    assert d["status"]["phase"] == "fertig"
    assert d["ueberblick"]["geprueft"] == d["ueberblick"]["gesamt"] == 5
    dateien = {f["name"]: f for f in d["dateien"]}
    assert set(dateien) == {"IMG_0001.jpg", "IMG_0002.jpg"}
    assert dateien["IMG_0002.jpg"]["befund"] == "leer"
    a = dateien["IMG_0001.jpg"]
    assert a["befund"] == "abgeschnitten" and a["rettung"]["art"] == "teilweise"
    # heile Fassung: gleicher Name und gleiche Aufnahmezeit
    assert a["ersatz"]["sicher"] and a["ersatz"]["name"] == "IMG_0001.jpg"
    assert "sicherung" in a["ersatz"]["ordner"]

    # retten: Kopie neben dem Original, Original unverändert
    vorher = sha(q / "urlaub" / "IMG_0001.jpg")
    r = c.post("/api/dateipruefung/retten", json={"ids": [a["id"]]}).json()
    assert len(r["gerettet"]) == 1 and not r["fehler"]
    assert (q / "urlaub" / "IMG_0001_repariert.jpg").is_file()
    assert sha(q / "urlaub" / "IMG_0001.jpg") == vorher
    # nach dem nächsten Indexlauf gilt die Rettungskopie (nur der lesbare Teil) nicht als heile Fassung
    c.post("/api/index/start")
    warte(lambda: not c.get("/api/status").json()["index"]["laeuft"])
    a2 = next(f for f in c.get("/api/dateipruefung").json()["dateien"] if f["name"] == "IMG_0001.jpg")
    assert a2["ersatz"]["name"] == "IMG_0001.jpg" and "sicherung" in a2["ersatz"]["ordner"]
    # nur auffällige Dateien lassen sich retten oder aussortieren
    gut_id = zustand.db.eins("SELECT id FROM bilder WHERE pfad=?", (str(q / "gut.jpg"),))["id"]
    assert c.post("/api/dateipruefung/aussortieren", json={"ids": [gut_id]}).status_code == 400
    assert (q / "gut.jpg").is_file()

    # aussortieren in die Quarantäne
    ids = [f["id"] for f in d["dateien"]]
    r = c.post("/api/dateipruefung/aussortieren", json={"ids": ids, "ziel": "quarantaene"}).json()
    assert sorted(r["erledigt"]) == sorted(ids)
    assert not (q / "urlaub" / "IMG_0001.jpg").exists()
    quarantaene = heim / "daten" / "dubletten-quarantaene"
    laeufe = [p.name for p in quarantaene.iterdir()]
    assert len(laeufe) == 1 and laeufe[0].startswith("kaputt-")
    assert c.get("/api/dateipruefung").json()["dateien"] == []

    # rückgängig: Dateien wieder an ihrem Platz, bitgleich
    prot = c.get("/api/protokolle").json()["protokolle"]
    eintrag = next(p for p in prot if p["beschreibung"].startswith("Kaputte Dateien aussortiert"))
    c.post(f"/api/protokolle/{eintrag['id']}/rueckgaengig?echt=true")
    assert sha(q / "urlaub" / "IMG_0001.jpg") == vorher
    assert (q / "urlaub" / "IMG_0002.jpg").stat().st_size == 0
    # Rettung rückgängig: die Kopie verschwindet wieder
    eintrag = next(p for p in prot if p["beschreibung"].startswith("Kaputte Bilder gerettet"))
    c.post(f"/api/protokolle/{eintrag['id']}/rueckgaengig?echt=true")
    assert not (q / "urlaub" / "IMG_0001_repariert.jpg").exists()
    # die (inzwischen eingelesene) Kopie steht danach auch nicht mehr im Index
    assert not zustand.db.eins("SELECT id FROM bilder WHERE pfad=?", (str(q / "urlaub" / "IMG_0001_repariert.jpg"),))


def test_fortsetzen_und_in_ordnung(kaputt, zustand):
    c, q = kaputt
    # Lauf sofort anhalten: nichts oder wenig geprüft
    zustand.pruef_stop.set()
    zustand.pruefung.ausfuehren("gruendlich")
    assert zustand.pruefung.status["phase"] == "angehalten"
    zustand.pruef_stop.clear()
    d = pruefen(c, "schnell")
    assert d["ueberblick"]["geprueft"] == 5
    # zweiter Lauf: nichts mehr offen
    assert len(zustand.pruefung.offen("schnell")) == 0
    # gründlich prüft die schnell geprüften "ok"-Dateien noch einmal, die Befunde nicht
    assert len(zustand.pruefung.offen("gruendlich")) == 3
    d = pruefen(c, "gruendlich")
    assert d["ueberblick"]["gruendlich"] == 4  # die abgeschnittene war schon gründlich nachgeprüft
    leer = next(f for f in d["dateien"] if f["befund"] == "leer")
    assert c.post("/api/dateipruefung/in-ordnung", json={"ids": [leer["id"]]}).json()["geaendert"] == 1
    d = c.get("/api/dateipruefung").json()
    assert [f["befund"] for f in d["dateien"]] == ["abgeschnitten"]
    # ändert sich die Datei, wird sie wieder geprüft
    with zustand.db.verbindung() as v:
        v.execute("UPDATE bilder SET mtime=mtime+100 WHERE id=?", (leer["id"],))
    assert leer["id"] in {z["id"] for z in zustand.pruefung.offen("schnell")}


def test_index_zuruecksetzen_waehrend_pruefung_abgelehnt(kaputt, zustand):
    c, _ = kaputt
    zustand.pruefung.status["laeuft"] = True
    try:
        assert c.post("/api/index/zuruecksetzen", json={"bestaetigt": True}).status_code == 409
    finally:
        zustand.pruefung.status["laeuft"] = False
