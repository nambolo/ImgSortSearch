"""Bugsuche Teil 3 (2026-12-09): Sortieren/Rückgängig, Aussortieren, Quarantäne, Sperren."""
import json
import shutil
from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from imgsortsearch import dateipruefung, dubletten, sortieren
from imgsortsearch.server import erstelle_app

from conftest import mache_bild
from test_dubletten import dub, suchen, warte, FarbClip  # noqa: F401  (Fixture)
from test_dateipruefung import sha


@pytest.fixture
def client(zustand):
    return TestClient(erstelle_app(zustand), headers={"X-ImgSortSearch": "1"})


def _fertig(c, was):
    warte(lambda: not c.get("/api/status").json()[was]["laeuft"])


def _index(c):
    c.post("/api/index/start")
    _fertig(c, "index")


def _auftrag(p, kat="Privat"):
    return sortieren.Auftrag(pfad=p, kategorie=kat, datum=datetime(2024, 5, 1, 10), kamera="", tags=[],
                             personen=[])


# ---------------------------------------------------------------- Rückgängig: Ordner

def test_rueckgaengig_laesst_vorher_leere_ordner_stehen(tmp_path):
    """Zielordner und ein schon vorher leerer Unterordner gehören dem Benutzer: nicht wegräumen."""
    q = mache_bild(tmp_path / "q" / "a.jpg")
    ziel = tmp_path / "Sortiert"
    (ziel / "Privat").mkdir(parents=True)  # vom Benutzer angelegt, leer
    s = {"ziel": str(ziel), "modus": "verschieben", "tags": "keine", "ordner": "{kategorie}/{datum:%Y}"}
    erg = sortieren.ausfuehren([_auftrag(q)], s, tmp_path / "prot", echt=True)
    assert (ziel / "Privat" / "2024" / "a.jpg").exists()
    sortieren.rueckgaengig(Path(erg["protokoll"]), echt=True)
    assert q.exists()
    assert (ziel / "Privat").is_dir()          # war vorher da
    assert not (ziel / "Privat" / "2024").exists()  # hat der Lauf angelegt


def test_rueckgaengig_ordner_nicht_loeschbar_ergebnis_bleibt(tmp_path, monkeypatch):
    """Ordner im Explorer offen: die Dateien sind trotzdem zurück, das Ergebnis darf nicht verloren gehen
    (sonst erfährt der Index nichts von den zurückgelegten Dateien)."""
    q = mache_bild(tmp_path / "q" / "a.jpg")
    s = {"ziel": str(tmp_path / "z"), "modus": "verschieben", "tags": "keine", "ordner": "{kategorie}"}
    erg = sortieren.ausfuehren([_auftrag(q)], s, tmp_path / "prot", echt=True)

    def gesperrt(self):
        raise PermissionError(32, "Ordner wird verwendet")
    monkeypatch.setattr(Path, "rmdir", gesperrt)
    r = sortieren.rueckgaengig(Path(erg["protokoll"]), echt=True)
    assert q.exists() and r["pfad_aenderungen"] and not r["fehlgeschlagen"]


def test_altes_protokoll_ohne_ordnerliste_wie_frueher(tmp_path):
    q = mache_bild(tmp_path / "q" / "a.jpg")
    ziel = tmp_path / "z" / "Privat"
    ziel.mkdir(parents=True)
    shutil.move(str(q), str(ziel / "a.jpg"))
    prot = tmp_path / "alt.jsonl"
    prot.write_text(json.dumps({"op": "verschoben", "quelle": str(q), "ziel": str(ziel / "a.jpg")}) + "\n",
                    encoding="utf-8")
    sortieren.rueckgaengig(prot, echt=True)
    assert q.exists() and not ziel.exists()


# ---------------------------------------------------------------- Quarantäne

def test_alte_quarantaene_in_bilder_ordner_wird_nicht_wieder_eingelesen(dub, heim, zustand):
    """Quarantäne als Unterordner eines Bilder-Ordners, danach auf einen anderen Ordner umgestellt:
    die aussortierten Dateien dürfen nicht wieder als Bilder (und Dubletten) im Index landen."""
    c, q = dub
    g = suchen(c)["ergebnis"]["gruppen"][0]
    weg = [b for b in g["bilder"] if not b["behalten"]]
    r = c.post("/api/dubletten/bereinigen", json={"quarantaene": str(q / "_Aussortiert"), "gruppen": [
        {"nr": g["nr"], "behalten": [g["behalten"]], "weg": [b["id"] for b in weg]}]})
    assert r.status_code == 200 and r.json()["erledigt"], r.text
    zustand.e.aktualisieren({"dubletten": {"quarantaene": str(heim / "woanders")}})
    _index(c)
    pfade = [r["pfad"] for r in zustand.db.abfrage("SELECT pfad FROM bilder")]
    assert not [p for p in pfade if "_Aussortiert" in p]
    # Rückgängig räumt den Lauf-Ordner samt Kennung weg
    pid = r.json()["protokoll_id"]
    assert c.post(f"/api/protokolle/{pid}/rueckgaengig?echt=true").status_code == 200
    assert all(Path(b["pfad"]).exists() for b in weg)
    assert not [x for x in (q / "_Aussortiert").rglob("*")] if (q / "_Aussortiert").exists() else True


def test_aussortieren_steht_sofort_unter_den_laeufen(dub, heim, zustand, monkeypatch):
    """Fenster zu mitten im Aussortieren: die schon verschobenen Dateien lassen sich zurückholen."""
    c, q = dub
    g = suchen(c)["ergebnis"]["gruppen"][0]
    weg = [b for b in g["bilder"] if not b["behalten"]]
    echt = dubletten._verschieben
    n = []

    def abbruch(a, b):
        if n:
            raise SystemExit  # Programm wird beendet
        n.append(1)
        return echt(a, b)
    monkeypatch.setattr(dubletten, "_verschieben", abbruch)
    with pytest.raises(BaseException):
        c.post("/api/dubletten/bereinigen", json={"quarantaene": str(heim / "qu"), "gruppen": [
            {"nr": g["nr"], "behalten": [g["behalten"]], "weg": [b["id"] for b in weg]}]})
    monkeypatch.setattr(dubletten, "_verschieben", echt)
    if len(weg) < 2:
        pytest.skip("Gruppe zu klein")
    prot = c.get("/api/protokolle").json()["protokolle"]
    assert prot and prot[0]["beschreibung"].endswith("abgebrochen")
    vorher_fehlt = [b["pfad"] for b in weg if not Path(b["pfad"]).exists()]
    assert len(vorher_fehlt) == 1
    c = TestClient(erstelle_app(zustand), headers={"X-ImgSortSearch": "1"})  # "neu gestartet"
    r = c.post(f"/api/protokolle/{prot[0]['id']}/rueckgaengig?echt=true")
    assert r.status_code == 200, r.text
    assert all(Path(b["pfad"]).exists() for b in weg)


def test_nichts_aussortiert_kein_leerer_lauf(dub, heim, zustand):
    c, q = dub
    g = suchen(c)["ergebnis"]["gruppen"][0]
    weg = [b for b in g["bilder"] if not b["behalten"]]
    for b in weg:
        Path(b["pfad"]).unlink()
    c.post("/api/dubletten/bereinigen", json={"quarantaene": str(heim / "qu"), "gruppen": [
        {"nr": g["nr"], "behalten": [g["behalten"]], "weg": [b["id"] for b in weg]}]})
    assert not c.get("/api/protokolle").json()["protokolle"]


# ---------------------------------------------------------------- Sperren

def test_kein_indexlauf_waehrend_des_sortierens(client, zustand):
    """'Neu beschreiben' oder ein fertiger Modell-Download starteten den Indexlauf auch beim Sortieren."""
    _index(client)
    zustand.sortier_status["laeuft"] = True
    try:
        assert zustand.indexer.starten() is False
        r = client.post("/api/index/start")
        assert r.status_code == 409
    finally:
        zustand.sortier_status["laeuft"] = False
    assert zustand.indexer.starten() is True
    _fertig(client, "index")


def test_rueckgaengig_nicht_waehrend_indexlauf_oder_aussortieren(client, zustand, heim):
    _index(client)
    client.post("/api/sortieren/ausfuehren", json={"einstellungen": {
        "ziel": str(heim / "ziel"), "modus": "verschieben", "tags": "keine", "ordner": "{kategorie}"}})
    _fertig(client, "sortieren")
    pid = client.get("/api/protokolle").json()["protokolle"][0]["id"]
    zustand.indexer.status["laeuft"] = True
    try:
        assert client.post(f"/api/protokolle/{pid}/rueckgaengig?echt=true").status_code == 409
        assert client.post(f"/api/protokolle/{pid}/rueckgaengig").status_code == 200  # Vorschau geht
    finally:
        zustand.indexer.status["laeuft"] = False
    with zustand.aussortieren_lock:
        assert client.post(f"/api/protokolle/{pid}/rueckgaengig?echt=true").status_code == 409
        assert client.post("/api/sortieren/ausfuehren", json={}).status_code == 409
    assert client.post(f"/api/protokolle/{pid}/rueckgaengig?echt=true").status_code == 200


# ---------------------------------------------------------------- Retten

def test_retten_platte_voll_keine_halbe_datei(tmp_path, monkeypatch):
    p = mache_bild(tmp_path / "a.jpg", groesse=(400, 300))
    d = p.read_bytes()
    p.write_bytes(d[:len(d) * 2 // 3])  # abgeschnitten
    vorher = sha(p)
    echt_open = open

    class Voll:
        def __init__(self, f):
            self.f = f

        def write(self, b):
            self.f.write(b[:100])
            raise OSError(28, "Kein Speicherplatz")

        def close(self):
            self.f.close()

        def __enter__(self):
            return self

        def __exit__(self, *a):
            self.f.close()

    def oeffnen(datei, modus="r", *a, **k):
        f = echt_open(datei, modus, *a, **k)
        return Voll(f) if modus == "xb" else f
    monkeypatch.setattr("builtins.open", oeffnen)
    with pytest.raises(OSError):
        dateipruefung.retten(p)
    monkeypatch.setattr("builtins.open", echt_open)
    assert sorted(x.name for x in tmp_path.iterdir()) == ["a.jpg"]
    assert sha(p) == vorher
