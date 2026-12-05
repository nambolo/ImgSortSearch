"""Bugsuche Dubletten, kaputte Dateien, Sortieren: Originale dürfen nie verloren gehen."""
import os
import shutil
from pathlib import Path

import pytest

from imgsortsearch import dubletten

from test_dubletten import dub, suchen, foto, warte, FarbClip  # noqa: F401  (Fixture)
from test_dateipruefung import kaputt, pruefen, sha  # noqa: F401  (Fixture)


def _index(c):
    c.post("/api/index/start")
    warte(lambda: not c.get("/api/status").json()["index"]["laeuft"])


def test_dubletten_geaenderte_datei_wird_nicht_aussortiert(dub, heim):
    """Seit der Suche bearbeitet (andere Größe): kein Duplikat mehr, bleibt liegen."""
    c, q = dub
    g = suchen(c)["ergebnis"]["gruppen"][0]
    kopie = next(b for b in g["bilder"] if b["name"] == "IMG_0001 - Kopie.jpg")
    foto(Path(kopie["pfad"]), 77)  # mit anderem Inhalt überschrieben (z. B. bearbeitet)
    vorher = sha(Path(kopie["pfad"]))
    r = c.post("/api/dubletten/bereinigen", json={"quarantaene": str(heim / "qu"), "gruppen": [
        {"nr": g["nr"], "behalten": [g["behalten"]], "weg": [kopie["id"]]}]})
    assert r.status_code in (200, 400), r.text
    assert sha(Path(kopie["pfad"])) == vorher
    if r.status_code == 200:
        assert kopie["id"] not in r.json()["erledigt"] and r.json()["fehler"]


def test_dubletten_wiederverwendete_bildnummer(dub, heim, zustand):
    """Datei gelöscht, Indexlauf vergibt ihre Nummer an ein neues Bild: das neue Bild bleibt unangetastet."""
    c, q = dub
    g = suchen(c)["ergebnis"]["gruppen"][0]
    hoechste = zustand.db.eins("SELECT MAX(id) AS i FROM bilder")["i"]
    opfer = next((b for b in g["bilder"] if b["id"] == hoechste and not b["behalten"]), None)
    if opfer is None:
        # höchste Nummer gehört keinem Gruppenmitglied: Nummer für den Test umlegen
        opfer = next(b for b in g["bilder"] if not b["behalten"])
        with zustand.db.verbindung() as v:
            v.execute("PRAGMA foreign_keys=OFF")
            v.execute("UPDATE bilder SET id=? WHERE id=?", (hoechste + 1, opfer["id"]))
        zustand.dubletten_ergebnis["gruppen"][0]["bilder"] = [
            dict(b, id=hoechste + 1) if b["id"] == opfer["id"] else b for b in g["bilder"]]
        opfer = dict(opfer, id=hoechste + 1)
    Path(opfer["pfad"]).unlink()
    neu = foto(q / "neu" / "fremd.jpg", 42)
    _index(c)
    r = zustand.db.eins("SELECT id FROM bilder WHERE pfad=?", (str(neu),))
    assert r is not None
    if r["id"] != opfer["id"]:
        pytest.skip("SQLite hat die Nummer nicht wiederverwendet")
    vorher = sha(neu)
    r = c.post("/api/dubletten/bereinigen", json={"quarantaene": str(heim / "qu"), "gruppen": [
        {"nr": g["nr"], "behalten": [g["behalten"]], "weg": [opfer["id"]]}]})
    assert neu.is_file() and sha(neu) == vorher, r.text


def test_dubletten_gleiche_datei_ueber_zwei_wege(zustand, heim):
    """Derselbe Ordner zweimal im Index (Verknüpfung/Junction): eine Datei, zwei Pfade.
    Aussortieren der einen würde das einzige Exemplar wegnehmen."""
    from fastapi.testclient import TestClient
    from imgsortsearch.server import erstelle_app
    echt = heim / "echt"
    foto(echt / "a.jpg", 9)
    link = heim / "verknuepfung"
    os.symlink(echt, link, target_is_directory=True)
    zustand.e.aktualisieren({"quellen": [str(echt), str(link)]})
    c = TestClient(erstelle_app(zustand), headers={"X-ImgSortSearch": "1"})
    _index(c)
    pfade = [r["pfad"] for r in zustand.db.abfrage("SELECT pfad FROM bilder")]
    if len(pfade) < 2:
        pytest.skip("Index nimmt die Verknüpfung nicht doppelt auf")
    d = suchen(c)["ergebnis"]["gruppen"]
    assert len(d) == 1
    g = d[0]
    weg = [b["id"] for b in g["bilder"] if not b["behalten"]]
    r = c.post("/api/dubletten/bereinigen", json={"quarantaene": str(heim / "qu"), "gruppen": [
        {"nr": g["nr"], "behalten": [g["behalten"]], "weg": weg}]})
    assert (echt / "a.jpg").is_file(), r.text
    assert r.status_code == 400 or not r.json()["erledigt"]


def test_kaputt_inzwischen_ersetzte_datei_bleibt(kaputt, heim, zustand):
    """Nach der Prüfung durch eine heile Fassung ersetzt: Aussortieren darf sie nicht wegnehmen."""
    c, q = kaputt
    d = pruefen(c)
    a = next(f for f in d["dateien"] if f["name"] == "IMG_0001.jpg")
    shutil.copy2(q / "sicherung" / "IMG_0001.jpg", q / "urlaub" / "IMG_0001.jpg")  # repariert
    vorher = sha(q / "urlaub" / "IMG_0001.jpg")
    r = c.post("/api/dateipruefung/aussortieren", json={"ids": [a["id"]], "ziel": "quarantaene"})
    assert (q / "urlaub" / "IMG_0001.jpg").is_file() and sha(q / "urlaub" / "IMG_0001.jpg") == vorher, r.text
    # die Liste zeigt sie danach nicht mehr als kaputt
    assert "IMG_0001.jpg" not in {f["name"] for f in c.get("/api/dateipruefung").json()["dateien"]}


def test_aussortieren_waehrend_sortieren_abgelehnt(dub, zustand):
    c, q = dub
    g = suchen(c)["ergebnis"]["gruppen"][0]
    zustand.sortier_status["laeuft"] = True
    try:
        r = c.post("/api/dubletten/bereinigen", json={"gruppen": [
            {"nr": g["nr"], "behalten": [g["behalten"]], "weg": [b["id"] for b in g["bilder"] if not b["behalten"]]}]})
        assert r.status_code == 409
        assert c.post("/api/dateipruefung/aussortieren", json={"ids": [1]}).status_code == 409
        assert c.post("/api/protokolle/1/rueckgaengig?echt=true").status_code == 409
    finally:
        zustand.sortier_status["laeuft"] = False
    assert all(Path(b["pfad"]).exists() for b in g["bilder"])


# ---------------------------------------------------------------- Rückgängig löscht nichts Verändertes

def _auftrag(p, kat="Privat"):
    from imgsortsearch import sortieren
    return sortieren.Auftrag(pfad=p, kategorie=kat, datum=None, kamera="", tags=["Strand"], personen=[])


def test_rueckgaengig_kopieren_behaelt_bearbeitete_kopie(tmp_path):
    from imgsortsearch import sortieren
    q = tmp_path / "q"
    a, b = foto(q / "a.jpg", 1), foto(q / "b.jpg", 2)
    ziel = tmp_path / "ziel"
    erg = sortieren.ausfuehren([_auftrag(a), _auftrag(b)], {"modus": "kopieren", "ziel": str(ziel),
                                                            "tags": "sidecar"}, tmp_path / "prot", echt=True)
    assert erg["zaehler"]["ok"] == 2
    ka, kb = ziel / "Privat" / "a.jpg", ziel / "Privat" / "b.jpg"
    xmp_a = ziel / "Privat" / "a.jpg.xmp"
    assert ka.is_file() and xmp_a.is_file()
    foto(kb, 99, groesse=(640, 480))  # Kopie b nach dem Sortieren bearbeitet
    xmp_a.write_text(xmp_a.read_text("utf-8") + "<!-- Lightroom -->", "utf-8")  # XMP von a bearbeitet
    vorher_b = sha(kb)
    u = sortieren.rueckgaengig(Path(erg["protokoll"]), echt=True)
    assert not ka.exists()                     # unveränderte Kopie: weg
    assert kb.is_file() and sha(kb) == vorher_b  # bearbeitete Kopie: bleibt
    assert xmp_a.is_file()                     # bearbeitete XMP: bleibt
    assert not (ziel / "Privat" / "b.jpg.xmp").exists()
    assert len(u["probleme"]) == 2
    assert a.is_file() and b.is_file()


def test_rueckgaengig_retten_behaelt_bearbeitete_kopie(kaputt, heim):
    c, q = kaputt
    d = pruefen(c)
    a = next(f for f in d["dateien"] if f["name"] == "IMG_0001.jpg")
    r = c.post("/api/dateipruefung/retten", json={"ids": [a["id"]]}).json()
    kopie = Path(r["gerettet"][0]["ziel"])
    foto(kopie, 5)  # gerettetes Bild nachbearbeitet
    vorher = sha(kopie)
    prot = c.get("/api/protokolle").json()["protokolle"]
    eintrag = next(p for p in prot if p["beschreibung"].startswith("Kaputte Bilder gerettet"))
    u = c.post(f"/api/protokolle/{eintrag['id']}/rueckgaengig?echt=true").json()
    assert kopie.is_file() and sha(kopie) == vorher and u["probleme"]


def test_papierkorb_xmp_scheitert_bild_zaehlt_trotzdem(dub, heim, monkeypatch, zustand):
    """Bild liegt schon im Papierkorb, nur die XMP-Datei klappt nicht: das Bild gilt als aussortiert
    (sonst bleibt es im Index und in der Liste, obwohl die Datei weg ist)."""
    from imgsortsearch import papierkorb
    c, q = dub
    g = suchen(c)["ergebnis"]["gruppen"][0]
    kopie = next(b for b in g["bilder"] if not b["behalten"])
    Path(kopie["pfad"] + ".xmp").write_text("<x/>", "utf-8")
    korb = heim / "korb"
    korb.mkdir()

    def hinein(p):
        if str(p).endswith(".xmp"):
            raise OSError("gesperrt")
        shutil.move(str(p), str(korb / Path(p).name))

    monkeypatch.setattr(papierkorb, "verfuegbar", lambda: True)
    monkeypatch.setattr(papierkorb, "hineinlegen", hinein)
    r = c.post("/api/dubletten/bereinigen", json={"ziel": "papierkorb", "gruppen": [
        {"nr": g["nr"], "behalten": [g["behalten"]], "weg": [kopie["id"]]}]}).json()
    c.post("/api/einstellungen", json={"dubletten": {"ziel": "quarantaene"}})
    assert r["erledigt"] == [kopie["id"]] and r["fehler"]
    assert not zustand.db.eins("SELECT 1 FROM bilder WHERE id=?", (kopie["id"],))
    assert Path(kopie["pfad"] + ".xmp").is_file()


@pytest.mark.skipif(not shutil.which("exiftool"), reason="exiftool fehlt")
def test_rueckgaengig_einbetten_ueberschreibt_keine_bearbeitung(tmp_path):
    """Tags eingebettet, danach das Bild bearbeitet: Rückgängig darf die Bearbeitung nicht mit dem
    alten Stand überschreiben."""
    from imgsortsearch import sortieren
    a = foto(tmp_path / "q" / "a.jpg", 1)
    b = foto(tmp_path / "q" / "b.jpg", 2)
    vorher_b = sha(b)
    erg = sortieren.ausfuehren([_auftrag(a), _auftrag(b)], {"modus": "nur_taggen", "tags": "einbetten"},
                               tmp_path / "prot", echt=True)
    assert erg["zaehler"]["ok"] == 2, erg["fehler"]
    foto(a, 50)  # a nach dem Taggen bearbeitet
    bearbeitet = sha(a)
    u = sortieren.rueckgaengig(Path(erg["protokoll"]), echt=True)
    assert sha(a) == bearbeitet and u["probleme"]
    assert sha(b) == vorher_b  # unverändertes Bild: wie vorher
