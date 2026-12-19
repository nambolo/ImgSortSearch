"""Bugsuche Teil 2: Sortieren/Rückgängig, Dubletten, kaputte Dateien."""
import os
import shutil
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from imgsortsearch import dateipruefung, dubletten, sortieren
from imgsortsearch.indexer import bilder_entfernen
from imgsortsearch.server import erstelle_app

from conftest import mache_bild
from test_dubletten import dub, suchen, foto, warte, FarbClip  # noqa: F401  (Fixture)


@pytest.fixture
def client(zustand):
    return TestClient(erstelle_app(zustand), headers={"X-ImgSortSearch": "1"})


def _fertig(c, was):
    warte(lambda: not c.get("/api/status").json()[was]["laeuft"])


def _index(c):
    c.post("/api/index/start")
    _fertig(c, "index")


def _pfade(z):
    return {r["pfad"]: r["id"] for r in z.db.abfrage("SELECT id, pfad FROM bilder")}


# ---------------------------------------------------------------- Sortieren

def test_abbruch_mitten_im_lauf_protokoll_und_index_bleiben_stimmig(client, zustand, heim, monkeypatch):
    """Fenster zu mitten im Lauf: Lauf steht trotzdem unter den bisherigen Läufen, der Index kennt die
    neuen Pfade, Rückgängig holt alles zurück."""
    _index(client)
    ids_vorher = set(_pfade(zustand).values())
    echt = sortieren.ausfuehren

    def abbruch(*a, **k):
        f = k["fortschritt"]

        def fort(n, g):
            if n == 4:
                raise SystemExit  # Daemon-Thread endet hart
            f(n, g)
        k["fortschritt"] = fort
        return echt(*a, **k)
    monkeypatch.setattr(sortieren, "ausfuehren", abbruch)
    ziel = heim / "ziel"
    client.post("/api/sortieren/ausfuehren", json={"einstellungen": {
        "ziel": str(ziel), "modus": "verschieben", "tags": "keine", "ordner": "{kategorie}"}})
    _fertig(client, "sortieren")
    prot = client.get("/api/protokolle").json()["protokolle"]
    assert len(prot) == 1 and "abgebrochen" in prot[0]["beschreibung"]
    verschoben = [p for p in ziel.rglob("*.*")]
    assert len(verschoben) == 3
    pfade = _pfade(zustand)
    assert all(str(p) in pfade for p in verschoben)          # Index zeigt auf die neuen Orte
    assert set(pfade.values()) == ids_vorher                  # nichts ausgetragen
    r = client.post(f"/api/protokolle/{prot[0]['id']}/rueckgaengig?echt=true").json()
    assert r["anzahl"] == 3 and not list(ziel.rglob("*.*"))
    assert set(_pfade(zustand).values()) == ids_vorher


def test_sortieren_startet_nicht_doppelt(client, zustand, heim, monkeypatch):
    _index(client)
    orig = zustand.db.abfrage

    def langsam(*a, **k):
        time.sleep(0.2)
        return orig(*a, **k)
    monkeypatch.setattr(zustand.db, "abfrage", langsam)
    einst = {"ziel": str(heim / "ziel"), "modus": "kopieren", "tags": "keine", "ordner": "{kategorie}"}
    codes = []
    ts = [threading.Thread(target=lambda: codes.append(client.post(
        "/api/sortieren/ausfuehren", json={"einstellungen": einst}).status_code)) for _ in range(2)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    monkeypatch.setattr(zustand.db, "abfrage", orig)
    _fertig(client, "sortieren")
    assert sorted(codes) == [200, 409]


def test_sortieren_nicht_waehrend_indexlauf(client, zustand, heim):
    zustand.indexer.status["laeuft"] = True
    try:
        r = client.post("/api/sortieren/ausfuehren", json={"einstellungen": {
            "ziel": str(heim / "ziel"), "modus": "kopieren", "tags": "keine"}})
        assert r.status_code == 409
    finally:
        zustand.indexer.status["laeuft"] = False
    zustand.sortier_status["laeuft"] = True
    try:
        assert client.post("/api/index/start").status_code == 409
    finally:
        zustand.sortier_status["laeuft"] = False


def test_veralteter_indexeintrag_am_ziel_wird_ersetzt(client, zustand, heim):
    """Einsortiertes Bild im Explorer gelöscht, neues gleichnamiges kommt an dieselbe Stelle: der Index
    zeigt danach mit der richtigen Bildnummer auf die Datei, der veraltete Eintrag ist weg."""
    _index(client)
    ziel = heim / "ziel"
    einst = {"ziel": str(ziel), "modus": "verschieben", "tags": "keine", "ordner": "X"}
    client.post("/api/sortieren/ausfuehren", json={"einstellungen": einst, "nur": ["Arbeit"]})
    _fertig(client, "sortieren")
    alt_id = _pfade(zustand)[str(ziel / "X" / "a.jpg")]
    (ziel / "X" / "a.jpg").unlink()
    mache_bild(heim / "backup" / "neu" / "a.jpg", "X", "2024:05:01 10:00:00", farbe=(230, 10, 10))
    _index(client)
    neu_id = _pfade(zustand)[str(heim / "backup" / "neu" / "a.jpg")]
    client.post("/api/sortieren/ausfuehren", json={"einstellungen": einst, "nur": ["Arbeit"]})
    _fertig(client, "sortieren")
    pfade = _pfade(zustand)
    assert pfade[str(ziel / "X" / "a.jpg")] == neu_id
    assert alt_id not in pfade.values()


def test_rueckgaengig_mit_fehler_bleibt_wiederholbar(client, zustand, heim, monkeypatch):
    _index(client)
    ziel = heim / "ziel"
    client.post("/api/sortieren/ausfuehren", json={"einstellungen": {
        "ziel": str(ziel), "modus": "verschieben", "tags": "keine", "ordner": "{kategorie}"}})
    _fertig(client, "sortieren")
    pid = client.get("/api/protokolle").json()["protokolle"][0]["id"]
    echt_move = sortieren._verschieben
    zaehler = []

    def gesperrt(a, b, *x, **k):  # eine Datei ist in einem Bildbetrachter offen
        if not zaehler:
            zaehler.append(1)
            raise PermissionError(32, "Datei wird verwendet")
        return echt_move(a, b, *x, **k)
    monkeypatch.setattr(sortieren, "_verschieben", gesperrt)
    r = client.post(f"/api/protokolle/{pid}/rueckgaengig?echt=true").json()
    assert r["fehlgeschlagen"] == 1
    assert not client.get("/api/protokolle").json()["protokolle"][0]["rueckgaengig"]
    assert len(list(ziel.rglob("*.*"))) == 1
    r = client.post(f"/api/protokolle/{pid}/rueckgaengig?echt=true").json()
    assert r["fehlgeschlagen"] == 0 and not list(ziel.rglob("*.*"))
    assert client.get("/api/protokolle").json()["protokolle"][0]["rueckgaengig"]


def test_abgebrochene_kopie_hinterlaesst_keine_halbe_datei(tmp_path, monkeypatch):
    q = mache_bild(tmp_path / "q" / "a.jpg")
    echt_copy = shutil.copy2

    def platte_voll(a, b, *x, **k):
        Path(b).write_bytes(Path(a).read_bytes()[:10])
        raise OSError(28, "Kein Speicherplatz")
    monkeypatch.setattr(sortieren.shutil, "copy2", platte_voll)
    a = sortieren.Auftrag(pfad=q, kategorie="Privat", datum=None, kamera="", tags=[], personen=[])
    erg = sortieren.ausfuehren([a], {"ziel": str(tmp_path / "z"), "modus": "kopieren", "tags": "keine",
                                     "ordner": "{kategorie}"}, tmp_path / "prot", echt=True)
    assert erg["zaehler"]["fehler"] == 1
    assert not [p for p in (tmp_path / "z").rglob("*") if p.is_file()]
    monkeypatch.setattr(sortieren.shutil, "copy2", echt_copy)
    erg = sortieren.ausfuehren([a], {"ziel": str(tmp_path / "z"), "modus": "kopieren", "tags": "keine",
                                     "ordner": "{kategorie}"}, tmp_path / "prot", echt=True)
    assert (tmp_path / "z" / "Privat" / "a.jpg").read_bytes() == q.read_bytes()


def test_live_foto_und_aae_wandern_mit(tmp_path):
    q = mache_bild(tmp_path / "q" / "IMG_0001.jpg")
    (tmp_path / "q" / "IMG_0001.MOV").write_bytes(b"film")
    (tmp_path / "q" / "IMG_0001.AAE").write_bytes(b"<plist/>")
    (tmp_path / "q" / "IMG_0002.MOV").write_bytes(b"anderer film")
    from datetime import datetime
    a = sortieren.Auftrag(pfad=q, kategorie="Privat", datum=datetime(2024, 5, 1, 10), kamera="", tags=[],
                          personen=[])
    s = {"ziel": str(tmp_path / "z"), "modus": "verschieben", "tags": "keine", "ordner": "{kategorie}",
         "umbenennen": True, "name": "urlaub"}
    erg = sortieren.ausfuehren([a], s, tmp_path / "prot", echt=True)
    assert erg["zaehler"]["ok"] == 1
    namen = sorted(p.name for p in (tmp_path / "z" / "Privat").iterdir())
    assert namen == ["urlaub.AAE", "urlaub.MOV", "urlaub.jpg"]
    assert (tmp_path / "q" / "IMG_0002.MOV").exists()
    sortieren.rueckgaengig(Path(erg["protokoll"]), echt=True)
    assert sorted(p.name for p in (tmp_path / "q").iterdir()) == [
        "IMG_0001.AAE", "IMG_0001.MOV", "IMG_0001.jpg", "IMG_0002.MOV"]


# ---------------------------------------------------------------- Dubletten / kaputte Dateien

def test_beschaedigte_fassung_wird_nicht_behalten(zustand, heim):
    """Bitfäule im Original (4 KB Nullen, Größe/Zeit gleich), heile Sicherung daneben: die heile bleibt."""
    zustand.m._clip = FarbClip()
    q = heim / "fotos"
    orig = foto(q / "IMG_0001.jpg", 1, (1600, 1200), datum="2023:07:01 12:00:00", modell="X")
    sich = q / "Sicherung" / "IMG_0001.jpg"
    sich.parent.mkdir()
    shutil.copy2(orig, sich)
    st = orig.stat()
    d = bytearray(orig.read_bytes())
    pos = int(len(d) * 0.93) // 4096 * 4096
    d[pos:pos + 4096] = b"\0" * 4096
    orig.write_bytes(bytes(d))
    os.utime(orig, (st.st_atime, st.st_mtime))
    assert dateipruefung.pruefen(orig)["befund"] == "luecke"
    zustand.e.aktualisieren({"quellen": [str(q)]})
    c = TestClient(erstelle_app(zustand), headers={"X-ImgSortSearch": "1"})
    _index(c)
    g = suchen(c)["ergebnis"]["gruppen"][0]
    beh = next(b for b in g["bilder"] if b["behalten"])
    assert "Sicherung" in beh["pfad"] and "nicht beschädigt" in g["gruende"]


def test_pruefung_uebersteht_austragen_waehrend_des_laufs(dub, zustand, monkeypatch):
    ids = [r["id"] for r in zustand.db.abfrage("SELECT id FROM bilder")]
    orig = dateipruefung.pruefen

    def p(pfad, modus="gruendlich"):
        bilder_entfernen(zustand.db, [ids[0]])
        return orig(pfad, modus)
    monkeypatch.setattr(dateipruefung, "pruefen", p)
    erg = dateipruefung.Pruefung(zustand.db).ausfuehren("gruendlich")
    assert not erg["abgebrochen"]
    n = zustand.db.eins("SELECT COUNT(*) FROM dateipruefung")[0]
    assert n == len(ids) - 1


def test_dublettensuche_uebersteht_austragen_waehrend_des_laufs(dub, zustand, monkeypatch):
    ids = [r["id"] for r in zustand.db.abfrage("SELECT id FROM bilder")]
    orig = dubletten._hash

    def h(pfad):
        bilder_entfernen(zustand.db, ids[:1])
        return orig(pfad)
    monkeypatch.setattr(dubletten, "_hash", h)
    dubletten.Suche(zustand.db, lambda i: Path("/nix")).ausfuehren()


def test_quarantaene_darf_kein_bilder_ordner_sein(dub, heim):
    c, q = dub
    assert c.post("/api/einstellungen", json={"dubletten": {"quarantaene": str(q)}}).status_code == 400
    assert c.post("/api/einstellungen", json={"dubletten": {"quarantaene": str(q.parent)}}).status_code == 400
    assert c.post("/api/einstellungen", json={"dubletten": {"quarantaene": str(q / "_Aus")}}).status_code == 200
    g = suchen(c)["ergebnis"]["gruppen"][0]
    r = c.post("/api/dubletten/bereinigen", json={"quarantaene": str(q), "gruppen": [
        {"nr": g["nr"], "behalten": [g["behalten"]], "weg": [b["id"] for b in g["bilder"] if not b["behalten"]]}]})
    assert r.status_code == 400
    assert all(Path(b["pfad"]).exists() for b in g["bilder"])


def test_behalten_nummer_gehoert_anderer_datei(dub, heim, zustand):
    c, q = dub
    g = suchen(c)["ergebnis"]["gruppen"][0]
    beh = g["behalten"]
    fremd = foto(q / "fremd.jpg", 99)
    with zustand.db.verbindung() as v:
        v.execute("PRAGMA foreign_keys=OFF")
        v.execute("DELETE FROM bilder WHERE id=?", (beh,))
        v.execute("INSERT INTO bilder (id, pfad, groesse, mtime) VALUES (?,?,?,?)",
                  (beh, str(fremd), fremd.stat().st_size, fremd.stat().st_mtime))
    Path(next(b["pfad"] for b in g["bilder"] if b["id"] == beh)).unlink()
    r = c.post("/api/dubletten/bereinigen", json={"quarantaene": str(heim / "qu"), "gruppen": [
        {"nr": g["nr"], "behalten": [beh], "weg": [b["id"] for b in g["bilder"] if not b["behalten"]]}]})
    assert r.status_code == 400
    assert [b for b in g["bilder"] if Path(b["pfad"]).exists()]


def test_ist_in_ordnung_bleibt_bei_alles_neu_pruefen(dub, zustand):
    p = dateipruefung.Pruefung(zustand.db)
    p.ausfuehren("gruendlich")
    i = zustand.db.eins("SELECT bild_id FROM dateipruefung")[0]
    with zustand.db.verbindung() as v:
        v.execute("UPDATE dateipruefung SET befund='defekt' WHERE bild_id=?", (i,))
    dateipruefung.als_ok_markieren(zustand.db, [i])
    p.ausfuehren("gruendlich", alles=True)
    assert zustand.db.eins("SELECT befund FROM dateipruefung WHERE bild_id=?", (i,))[0] == "ok_manuell"
