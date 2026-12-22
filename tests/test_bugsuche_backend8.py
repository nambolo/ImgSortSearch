"""Bugsuche Backend 8 (2026-12-22): Sortieren, Rückgängig, Dubletten, kaputte Dateien, Start, Installation."""
import json
import os
import struct
import threading
import time
from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from imgsortsearch import app, dateipruefung, dubletten, papierkorb, sortieren
from imgsortsearch.server import erstelle_app

from conftest import mache_bild

WURZEL = Path(__file__).parent.parent


def _auftrag(p, kat="Privat"):
    return sortieren.Auftrag(pfad=p, kategorie=kat, datum=datetime(2024, 5, 1, 10), kamera="", tags=["Strand"],
                             personen=[])


def _client(z):
    return TestClient(erstelle_app(z), headers={"x-imgsortsearch": "1"})


def _warte(bedingung, sekunden=15):
    ende = time.monotonic() + sekunden
    while not bedingung():
        assert time.monotonic() < ende, "Zeit abgelaufen"
        time.sleep(0.02)


def _index(z):
    z.indexer.starten()
    _warte(lambda: not z.indexer.status["laeuft"])


def _sortiere(c, z, **s):
    r = c.post("/api/sortieren/ausfuehren", json={"einstellungen": s})
    assert r.status_code == 200, r.text
    _warte(lambda: not z.sortier_status["laeuft"])
    return z.sortier_status["ergebnis"]


# ---------------------------------------------------------------- Schreibgeschützte Dateien (Backup von CD/DVD)

@pytest.fixture
def wie_windows(monkeypatch):
    """Windows verweigert das Löschen schreibgeschützter Dateien."""
    echt = os.unlink

    def unlink(p, *a, **kw):
        if Path(p).exists() and not Path(p).stat().st_mode & 0o200:
            raise PermissionError(13, "Zugriff verweigert", str(p))
        return echt(p, *a, **kw)

    def path_unlink(self, missing_ok=False):
        if self.exists() or not missing_ok:
            unlink(self)
    monkeypatch.setattr(os, "unlink", unlink)
    monkeypatch.setattr(Path, "unlink", path_unlink)


def test_schreibgeschuetztes_bild_auf_anderes_laufwerk(tmp_path, monkeypatch, wie_windows):
    q = mache_bild(tmp_path / "cd" / "a.jpg")
    inhalt = q.read_bytes()
    q.chmod(0o444)

    def rename(a, b):
        raise OSError(18, "anderes Laufwerk")
    monkeypatch.setattr(os, "rename", rename)
    erg = sortieren.ausfuehren([_auftrag(q)], {"ziel": str(tmp_path / "Z"), "modus": "verschieben", "tags": "keine",
                                               "ordner": "{kategorie}"}, tmp_path / "prot", echt=True)
    neu = tmp_path / "Z" / "Privat" / "a.jpg"
    assert erg["fehler"] == [] and erg["zaehler"]["ok"] == 1
    assert neu.read_bytes() == inhalt and not q.exists()


def test_schreibgeschuetzte_kopie_rueckgaengig(tmp_path, wie_windows):
    q = mache_bild(tmp_path / "cd" / "a.jpg")
    q.chmod(0o444)
    erg = sortieren.ausfuehren([_auftrag(q)], {"ziel": str(tmp_path / "Z"), "modus": "kopieren", "tags": "keine"},
                               tmp_path / "prot", echt=True)
    zurueck = sortieren.rueckgaengig(Path(erg["protokoll"]), echt=True)
    assert zurueck["fehlgeschlagen"] == 0 and not (tmp_path / "Z").exists() and q.exists()


# ---------------------------------------------------------------- Sortieren

def test_begleiter_liest_jeden_ordner_nur_einmal(tmp_path, monkeypatch):
    """10.000 Bilder in einem Ordner: jedes Bild las den ganzen Ordner (Minuten bis Stunden Leerlauf)."""
    bilder = [mache_bild(tmp_path / "q" / f"IMG_{i}.jpg", farbe=(i, 9, 9)) for i in range(20)]
    (tmp_path / "q" / "img_3.MOV").write_bytes(b"film")
    gelesen = []
    echt = os.scandir
    monkeypatch.setattr(sortieren.os, "scandir", lambda p: (gelesen.append(str(p)), echt(p))[1])
    erg = sortieren.ausfuehren([_auftrag(b) for b in bilder], {"ziel": str(tmp_path / "Z"), "modus": "verschieben",
                                                               "tags": "keine", "ordner": "{kategorie}"},
                               tmp_path / "prot", echt=True)
    assert erg["zaehler"]["ok"] == 20
    assert gelesen.count(str(tmp_path / "q")) == 1
    assert (tmp_path / "Z" / "Privat" / "IMG_3.MOV").exists()


def test_film_im_ziel_belegt_wird_gemeldet(tmp_path):
    a, b = mache_bild(tmp_path / "1" / "IMG_1.jpg"), mache_bild(tmp_path / "2" / "IMG_1.png", farbe=(1, 2, 3))
    (tmp_path / "1" / "IMG_1.mov").write_bytes(b"film eins")
    (tmp_path / "2" / "IMG_1.mov").write_bytes(b"film zwei")
    erg = sortieren.ausfuehren([_auftrag(a), _auftrag(b)], {"ziel": str(tmp_path / "Z"), "modus": "verschieben",
                                                            "tags": "keine", "ordner": "{kategorie}"},
                               tmp_path / "prot", echt=True)
    assert erg["zaehler"]["ok"] == 2
    assert (tmp_path / "2" / "IMG_1.mov").read_bytes() == b"film zwei"
    assert len(erg["fehler"]) == 1 and "IMG_1.mov" in erg["fehler"][0]


def test_vorschau_auch_bei_vorhandenen_bildern_begrenzt(tmp_path):
    """Die Liste steckt in jeder Statusabfrage: bei 264.000 schon kopierten Bildern waren das viele MB je Sekunde."""
    ziel = tmp_path / "Z"
    bilder = [mache_bild(ziel / "Privat" / "x.jpg")] * 700
    erg = sortieren.ausfuehren([_auftrag(b) for b in bilder], {"ziel": str(ziel), "modus": "kopieren", "tags": "keine"},
                               tmp_path / "prot")
    assert erg["zaehler"]["duplikat"] == 700 and len(erg["vorschau"]) == 500


def test_exiftool_warnung_mit_error_im_ordnernamen(tmp_path):
    e = sortieren._Exiftool.__new__(sortieren._Exiftool)
    e.befehl = lambda args: "Warning: [minor] Fixed ... - D:/Error/a.jpg\n1 image files updated"
    e.schreiben([])
    e.befehl = lambda args: "Error: File not found - D:/a.jpg\n0 image files updated"
    with pytest.raises(RuntimeError):
        e.schreiben([])


def test_kopierte_eigene_xmp_ohne_exiftool_rueckgaengig(tmp_path, monkeypatch):
    q = mache_bild(tmp_path / "q" / "a.jpg")
    alt = sortieren.xmp_sidecar(_auftrag(q, "Arbeit"))
    xmp = tmp_path / "q" / "a.jpg.xmp"
    xmp.write_text(alt, "utf-8")
    os.utime(xmp, (1e9, 1e9))
    monkeypatch.setattr(sortieren.shutil, "which", lambda n: None)
    erg = sortieren.ausfuehren([_auftrag(q)], {"ziel": str(tmp_path / "Z"), "modus": "kopieren", "tags": "sidecar"},
                               tmp_path / "prot", echt=True)
    assert "Privat" in next((tmp_path / "Z").rglob("*.xmp")).read_text("utf-8")
    zurueck = sortieren.rueckgaengig(Path(erg["protokoll"]), echt=True)
    assert zurueck["probleme"] == [] and not (tmp_path / "Z").exists()
    assert xmp.read_text("utf-8") == alt


def test_ziel_mit_anfuehrungszeichen_und_leerzeichen(zustand, heim):
    c = _client(zustand)
    _index(zustand)
    r = c.post("/api/sortieren/vorschau", json={"einstellungen": {"ziel": f' "{heim / "Z"}" ', "modus": "kopieren"}})
    assert r.status_code == 200, r.text
    assert all(v["nach"].startswith(str(heim / "Z")) for v in r.json()["vorschau"])


def test_ziel_in_der_quarantaene_abgelehnt(zustand, heim):
    c = _client(zustand)
    zustand.e.aktualisieren({"dubletten": {"quarantaene": str(heim / "Q")}})
    for ziel in (heim / "Q", heim / "Q" / "x"):
        assert c.post("/api/sortieren/vorschau", json={"einstellungen": {"ziel": str(ziel)}}).status_code == 400
    assert c.post("/api/sortieren/vorschau", json={"einstellungen": {"ziel": str(heim / "Q2")}}).status_code == 200


# ---------------------------------------------------------------- Rückgängig in falscher Reihenfolge

def test_frueherer_lauf_bleibt_offen_solange_ein_spaeterer_darauf_aufbaut(zustand, heim):
    """Zweimal verschoben, dann zuerst der ältere Lauf zurück: es kam nichts zurück, aber der Lauf galt als
    rückgängig gemacht, und die Bilder ließen sich nie mehr an den ersten Platz zurückholen."""
    c = _client(zustand)
    _index(zustand)
    vorher = sorted(str(p) for p in (heim / "backup").rglob("*.*"))
    _sortiere(c, zustand, ziel=str(heim / "Z1"), modus="verschieben", tags="keine", ordner="{kategorie}")
    _sortiere(c, zustand, ziel=str(heim / "Z2"), modus="verschieben", tags="keine", ordner="{kategorie}")
    zwei, eins = [p["id"] for p in c.get("/api/protokolle").json()["protokolle"]]
    probe = c.post(f"/api/protokolle/{eins}/rueckgaengig").json()
    assert probe["anzahl"] == 0 and "zuerst den späteren Lauf" in probe["probleme"][0]
    erg = c.post(f"/api/protokolle/{eins}/rueckgaengig?echt=true").json()
    assert erg["fehlgeschlagen"] == 5 and erg["probleme"][0].startswith("Fehler ")
    assert not next(p for p in c.get("/api/protokolle").json()["protokolle"] if p["id"] == eins)["rueckgaengig"]
    for pid in (zwei, eins):
        erg = c.post(f"/api/protokolle/{pid}/rueckgaengig?echt=true").json()
        assert erg["fehlgeschlagen"] == 0 and erg["anzahl"] == 5
    assert sorted(str(p) for p in (heim / "backup").rglob("*.*")) == vorher
    assert all(p["rueckgaengig"] for p in c.get("/api/protokolle").json()["protokolle"])


def test_von_hand_geloeschte_datei_haelt_den_lauf_nicht_offen(zustand, heim):
    c = _client(zustand)
    _index(zustand)
    _sortiere(c, zustand, ziel=str(heim / "Z1"), modus="verschieben", tags="keine", ordner="{kategorie}")
    next((heim / "Z1").rglob("*.jpg")).unlink()
    pid = c.get("/api/protokolle").json()["protokolle"][0]["id"]
    erg = c.post(f"/api/protokolle/{pid}/rueckgaengig?echt=true").json()
    assert erg["fehlgeschlagen"] == 0 and erg["anzahl"] == 4
    assert c.get("/api/protokolle").json()["protokolle"][0]["rueckgaengig"]


# ---------------------------------------------------------------- Dubletten

@pytest.fixture
def mit_dubletten(zustand, heim):
    q = heim / "backup"
    for name in ("a", "b"):
        for n in (1, 2):
            (q / f"{name} ({n}).jpg").write_bytes((q / f"{name}.jpg").read_bytes())
    _index(zustand)
    zustand.dubletten_ergebnis = zustand.dubletten.ausfuehren()
    zustand.dubletten_geladen = True
    return zustand


def _gruppe(g, **mehr):
    return dict({"nr": g["nr"], "behalten": [b["id"] for b in g["bilder"] if b["behalten"]],
                 "weg": [b["id"] for b in g["bilder"] if not b["behalten"]]}, **mehr)


@pytest.mark.parametrize("wo", ["vergleich", "gruppen"])
def test_angehaltene_suche_ersetzt_ergebnis_nicht(mit_dubletten, monkeypatch, wo):
    z = mit_dubletten
    vorher = z.dubletten_ergebnis
    assert len(vorher["gruppen"]) == 2
    name = {"vergleich": "_aehnliche_paare", "gruppen": "_gruppieren"}[wo]
    echt = getattr(z.dubletten, name)
    monkeypatch.setattr(z.dubletten, name, lambda *a: (z.dubletten_stop.set(), echt(*a))[1])
    c = _client(z)
    assert c.post("/api/dubletten/suchen").json()["gestartet"]
    _warte(lambda: not z.dubletten.status["laeuft"])
    assert z.dubletten.status["phase"] == "angehalten"
    assert z.dubletten_ergebnis is vorher


def test_angehaltene_suche_nach_neustart_behaelt_gespeichertes_ergebnis(mit_dubletten, monkeypatch):
    z = mit_dubletten
    dubletten.ergebnis_speichern(z.dubletten_datei, z.dubletten_ergebnis)
    z.dubletten_ergebnis, z.dubletten_geladen = None, False  # Programm neu gestartet
    monkeypatch.setattr(z.dubletten, "_aehnliche_paare", lambda *a: None)
    c = _client(z)
    c.post("/api/dubletten/suchen")
    _warte(lambda: not z.dubletten.status["laeuft"] and z.dubletten_geladen)
    _warte(lambda: z.dubletten_ergebnis is not None)
    assert len(z.dubletten_ergebnis["gruppen"]) == 2
    assert len(json.loads(z.dubletten_datei.read_text("utf-8"))["gruppen"]) == 2


def test_veraendertes_behalten_bild_schuetzt_seine_gruppe(mit_dubletten, heim):
    """Das Bild, das bleiben soll, ist seit der Suche abgeschnitten: die heilen Kopien dürfen nicht weg.
    Die andere Gruppe wird trotzdem bereinigt."""
    z = mit_dubletten
    kaputt, heil = z.dubletten_ergebnis["gruppen"]
    p = Path(next(b["pfad"] for b in kaputt["bilder"] if b["behalten"]))
    p.write_bytes(p.read_bytes()[:300])
    c = _client(z)
    r = c.post("/api/dubletten/bereinigen", json={"quarantaene": str(heim / "Q"),
                                                  "gruppen": [_gruppe(kaputt), _gruppe(heil)]})
    assert r.status_code == 200, r.text
    assert sorted(r.json()["erledigt"]) == sorted(_gruppe(heil)["weg"])
    assert "seit der Suche verändert" in r.json()["fehler"][0]
    assert all(Path(b["pfad"]).exists() for b in kaputt["bilder"])
    assert [g["nr"] for g in z.dubletten_ergebnis["gruppen"]] == [kaputt["nr"]]
    r = c.post("/api/dubletten/bereinigen", json={"gruppen": [_gruppe(kaputt)]})
    assert r.status_code == 400


def test_ordner_aus_dem_index_nimmt_gruppen_mit(mit_dubletten, heim):
    z = mit_dubletten
    c = _client(z)
    r = c.post("/api/quellen/entfernen", json={"pfad": str(heim / "backup"), "aus_index": True})
    assert r.status_code == 200, r.text
    assert z.dubletten_ergebnis["gruppen"] == []


def test_langer_pfad_in_der_quarantaene(tmp_path, monkeypatch):
    from imgsortsearch.datenbank import Datenbank
    monkeypatch.setattr(dubletten, "MAX_PFAD", len(str(tmp_path)) + 90)
    db = Datenbank(tmp_path / "i.sqlite")
    ordner = tmp_path / ("Urlaub mit langem Namen " * 3).strip() / ("noch ein Ordner " * 3).strip()
    bilder = [mache_bild(ordner / f"{'Bild mit sehr langem Namen ' * 3}{i}.jpg", farbe=(i * 60, 9, 9)) for i in range(3)]
    with db.verbindung() as v:
        v.executemany("INSERT INTO bilder (id, pfad) VALUES (?,?)", [(i + 1, str(b)) for i, b in enumerate(bilder)])
    inhalt = [b.read_bytes() for b in bilder]
    erg = dubletten.bereinigen(db, [1, 2, 3], set(), "quarantaene", tmp_path / "Q", tmp_path / "prot")
    assert erg["erledigt"] == [1, 2, 3] and erg["fehler"] == []
    dateien = list((tmp_path / "Q").rglob("*.jpg"))
    assert len(dateien) == 3 and all(len(str(d)) <= dubletten.MAX_PFAD + 2 for d in dateien)
    sortieren.rueckgaengig(Path(erg["protokoll"]), echt=True)
    assert [b.read_bytes() for b in bilder] == inhalt and not (tmp_path / "Q").exists()


def test_papierkorb_hinter_verknuepfung(tmp_path):
    """Windows merkt sich den aufgelösten Pfad; das Bild steht mit dem Pfad über die Verknüpfung im Index."""
    echt = tmp_path / "platte"
    echt.mkdir()
    (tmp_path / "Bilder").symlink_to(echt, target_is_directory=True)
    korb = tmp_path / "korb"
    korb.mkdir()
    orig = str(echt / "a.jpg") + "\0"
    (korb / "$IABC.jpg").write_bytes(struct.pack("<qqqi", 2, 4, 1, len(orig)) + orig.encode("utf-16-le"))
    (korb / "$RABC.jpg").write_bytes(b"bild")
    assert papierkorb.herausholen(tmp_path / "Bilder" / "a.jpg", [korb])
    assert (echt / "a.jpg").read_bytes() == b"bild"


# ---------------------------------------------------------------- Kaputte Dateien, Laufwerk abgezogen

def test_abgezogene_platte_loescht_weder_befunde_noch_index(zustand, heim):
    z, q = zustand, heim / "backup"
    (q / "a.jpg").write_bytes(b"")
    _index(z)
    ids = {Path(r["pfad"]).name: r["id"] for r in z.db.abfrage("SELECT id, pfad FROM bilder")}
    z.pruefung.ausfuehren("gruendlich")
    with z.db.verbindung() as v:
        v.execute("UPDATE dateipruefung SET befund='ok_manuell' WHERE bild_id=?", (ids["b.jpg"],))
    q.rename(heim / "abgezogen")
    z.pruefung.ausfuehren("gruendlich", alles=True)
    assert "5 Dateien waren nicht erreichbar" in z.pruefung.status["meldung"]
    befunde = {r["bild_id"]: r["befund"] for r in z.db.abfrage("SELECT * FROM dateipruefung")}
    assert befunde[ids["a.jpg"]] == "leer" and befunde[ids["b.jpg"]] == "ok_manuell"
    r = _client(z).post("/api/dateipruefung/aussortieren", json={"ids": [ids["a.jpg"]]})
    assert r.status_code == 200 and r.json()["fehlen"] == 0
    assert z.db.eins("SELECT COUNT(*) FROM bilder")[0] == 5


def test_lesefehler_bei_abgezogener_platte_ist_kein_befund(tmp_path, monkeypatch):
    p = mache_bild(tmp_path / "usb" / "a.jpg")
    monkeypatch.setattr(dateipruefung, "open", lambda *a, **k: (_ for _ in ()).throw(OSError(5, "E/A")), raising=False)
    assert dateipruefung.pruefen(p)["befund"] == "unlesbar"  # Laufwerk da: echter Lesefehler
    monkeypatch.setattr(dateipruefung, "erreichbar", lambda *a: False)
    assert dateipruefung.pruefen(p) is None


def test_retten_cmyk_tiff(tmp_path):
    p = tmp_path / "druck.tif"
    Image.new("CMYK", (40, 30), (0, 200, 200, 0)).save(p)
    r = dateipruefung.retten(p)
    with Image.open(r["ziel"]) as img:
        assert img.size == (40, 30) and img.mode == "RGB"


def test_bigtiff_ist_kein_kaputter_dateikopf():
    assert dateipruefung.format_erkennen(b"II+\0\x08\0\0\0" + bytes(8)) == "tiff"
    assert dateipruefung.format_erkennen(b"MM\0+\0\x08\0\0" + bytes(8)) == "tiff"


# ---------------------------------------------------------------- Sperren und Programmende

def test_nichts_gleichzeitig_mit_aussortieren(zustand):
    c = _client(zustand)
    _index(zustand)
    bild = zustand.db.eins("SELECT id FROM bilder")["id"]
    with zustand.aussortieren_lock:
        assert c.post("/api/index/zuruecksetzen", json={"bestaetigt": True}).status_code == 409
        assert c.post(f"/api/bild/{bild}/metadaten", json={"aenderungen": []}).status_code == 409
    assert not zustand.aussortieren_lock.locked()
    assert zustand.db.eins("SELECT COUNT(*) FROM bilder")[0] == 5


def test_aussortieren_und_rueckgaengig_hoeren_beim_beenden_auf(tmp_path):
    from imgsortsearch.datenbank import Datenbank
    db = Datenbank(tmp_path / "i.sqlite")
    bilder = [mache_bild(tmp_path / "q" / f"{i}.jpg", farbe=(i * 60, 9, 9)) for i in range(4)]
    with db.verbindung() as v:
        v.executemany("INSERT INTO bilder (id, pfad) VALUES (?,?)", [(i + 1, str(b)) for i, b in enumerate(bilder)])
    antworten = iter([False, False, True])
    erg = dubletten.bereinigen(db, [1, 2, 3, 4], set(), "quarantaene", tmp_path / "Q", tmp_path / "prot",
                               abbrechen=lambda: next(antworten))
    assert erg["erledigt"] == [1, 2] and bilder[2].exists() and "Angehalten" in erg["fehler"][0]
    prot = Path(erg["protokoll"])
    antworten = iter([False, True])
    zurueck = sortieren.rueckgaengig(prot, echt=True, abbrechen=lambda: next(antworten))
    assert zurueck["fehlgeschlagen"] == 1  # Lauf bleibt offen
    assert sortieren.rueckgaengig(prot, echt=True)["fehlgeschlagen"] == 0
    assert all(b.exists() for b in bilder) and not (tmp_path / "Q").exists()


def test_neustart_waehrend_das_alte_programm_endet(monkeypatch, tmp_path):
    """Fenster geschlossen und sofort neu gestartet: warten und selbst starten."""
    monkeypatch.setenv("IMGSORTSEARCH_HOME", str(tmp_path))
    alte = app._instanz_sperren()
    monkeypatch.setattr(app, "_vorhandenes_zeigen", lambda warten: False)
    threading.Timer(0.6, alte.close).start()
    sperre = app._zeigen_oder_uebernehmen(10)
    assert sperre is not None
    gemeldet = []
    monkeypatch.setattr(app, "fehler_melden", gemeldet.append)
    assert app._zeigen_oder_uebernehmen(0.1) is None and "antwortet aber nicht" in gemeldet[0]
    sperre.close()


def test_vorholen_beim_beenden_abgelehnt(zustand):
    c = _client(zustand)
    assert c.post("/api/fenster/vorholen").json() == {"fenster": False}
    zustand.beenden.set()
    assert c.post("/api/fenster/vorholen").status_code == 503


def test_absturz_beim_start_wird_gezeigt(monkeypatch, tmp_path):
    monkeypatch.setenv("IMGSORTSEARCH_HOME", str(tmp_path))
    gemeldet = []
    monkeypatch.setattr(app, "fehler_melden", gemeldet.append)

    def main():
        raise RuntimeError("Datenbank beschädigt")
    monkeypatch.setattr(app, "main", main)
    assert app.starten() == 1
    assert "Datenbank beschädigt" in gemeldet[0] and "imgsortsearch.log" in gemeldet[0]


# ---------------------------------------------------------------- Installation und Update (Textprüfung)

def test_install_repariert_verschobenen_ordner():
    text = (WURZEL / "install.ps1").read_text("utf-8-sig")
    assert text.index("UmgebungReparieren\nif (-not (Test-Path $Py))") > text.index("uv python install")
    assert "WriteAllLines($cfg" in text  # Set-Content -Encoding UTF8 schriebe unter PowerShell 5.1 ein BOM


def test_update_raeumt_reste_eines_abbruchs_weg():
    text = (WURZEL / "update.ps1").read_text("utf-8")
    assert text.index('"index.lock"') < text.index("& $git config core.autocrlf")
    assert text.isascii()  # ohne BOM liest PowerShell 5.1 Umlaute falsch
