"""Bugsuche Oberfläche 12 (2026-12-23): gleiche Bilder beim Einbetten (Vorschau und Lauf), veraltete Dublettenliste,
verständliche exiftool-Fehler."""
import shutil
from datetime import datetime
from pathlib import Path

import pytest

from conftest import mache_bild
from imgsortsearch import sortieren as S
from test_bugsuche_oberflaeche8 import client, gruppe_mit_a  # noqa: F401  (Fixture)

exiftool = pytest.mark.skipif(not shutil.which("exiftool"), reason="exiftool fehlt")


def auftrag(i, pfad):
    return S.Auftrag(bild_id=i, pfad=pfad, datum=datetime(2024, 5, 1), kamera="K", kategorie="Privat", tags=["Hund"], personen=[])


def einst(ziel, modus):
    return {"modus": modus, "ziel": str(ziel), "ordner": "{kategorie}", "umbenennen": modus == "nur_taggen",
            "name": "{kategorie}", "tags": "einbetten"}


@exiftool
@pytest.mark.parametrize("modus", ["kopieren", "verschieben", "nur_taggen"])
def test_gleiche_bilder_beim_einbetten_wie_in_der_vorschau(tmp_path, modus):
    """Die Vorschau meldete die zweite Fassung als „schon vorhanden“, der Lauf legte sie als Bild_2.jpg ab: die
    erste hatte da schon Tags und war nicht mehr bytegleich."""
    a, b = tmp_path / "q" / "a" / "IMG.jpg", tmp_path / "q" / "b" / "IMG.jpg"
    if modus == "nur_taggen":
        b = a.with_name("IMG_kopie.jpg")
    mache_bild(a, "K", "2024:05:01 10:00:00", (48.0, 11.0), (200, 30, 30), (64, 48))
    b.parent.mkdir(exist_ok=True)
    shutil.copy2(a, b)
    roh = a.read_bytes()
    s, prot = einst(tmp_path / "ziel", modus), tmp_path / "prot"
    vor = S.ausfuehren([auftrag(1, a), auftrag(2, b)], s, prot)
    erg = S.ausfuehren([auftrag(1, a), auftrag(2, b)], s, prot, echt=True)
    assert erg["zaehler"] == vor["zaehler"] and not erg["fehler"]
    assert [v["nach"] for v in erg["vorschau"]] == [v["nach"] for v in vor["vorschau"]]
    if modus != "nur_taggen":
        assert erg["zaehler"]["duplikat"] == 1 and b.read_bytes() == roh
        assert [p.name for p in (tmp_path / "ziel").rglob("*.jpg")] == ["IMG.jpg"]
    else:
        assert b.exists()  # behält ihren Namen, bekommt aber Tags
    if modus == "kopieren":  # noch einmal: beide sind schon da, auch die ausgelassene Fassung
        nochmal = S.ausfuehren([auftrag(1, a), auftrag(2, b)], s, prot)
        assert nochmal["zaehler"]["ok"] == 0 and nochmal["zaehler"]["duplikat"] == 2
    r = S.rueckgaengig(next(prot.glob("protokoll-*.jsonl")), echt=True)
    assert not r["fehlgeschlagen"] and a.read_bytes() == roh and b.read_bytes() == roh


@exiftool
def test_verschiedene_bilder_beim_einbetten_bleiben_beide(tmp_path):
    a, b = tmp_path / "q" / "a" / "IMG.jpg", tmp_path / "q" / "b" / "IMG.jpg"
    mache_bild(a, "K", "2024:05:01 10:00:00", (48.0, 11.0), (200, 30, 30), (64, 48))
    mache_bild(b, "K", "2024:05:01 10:00:00", (48.0, 11.0), (30, 200, 30), (64, 48))
    erg = S.ausfuehren([auftrag(1, a), auftrag(2, b)], einst(tmp_path / "ziel", "verschieben"), tmp_path / "prot", echt=True)
    assert erg["zaehler"]["ok"] == 2
    assert sorted(p.name for p in (tmp_path / "ziel").rglob("*.jpg")) == ["IMG.jpg", "IMG_2.jpg"]


@exiftool
def test_exiftool_fehler_verstaendlich(tmp_path):
    a = tmp_path / "q" / "IMG.jpg"
    a.parent.mkdir()
    a.write_bytes(b"hallo welt" * 50)
    erg = S.ausfuehren([auftrag(1, a)], einst(tmp_path / "ziel", "kopieren"), tmp_path / "prot", echt=True)
    assert "kopiert, aber Tags nicht geschrieben (die Datei ist beschädigt" in erg["fehler"][0]


def test_exiftool_grund_kuerzt_unbekannte_meldung():
    assert S._exiftool_grund("Error: Seltsam - x.jpg 0 image files updated 1 files weren't updated due to errors") \
        == "Error: Seltsam - x.jpg"


def test_veraltete_dublettenliste_wird_abgelehnt(client):  # noqa: F811
    """Neue Suche, während die Rückfrage offen stand: die alten Gruppennummern gehören zu anderen Gruppen."""
    g = gruppe_mit_a(client)
    weg = [b["id"] for b in g["bilder"] if not b["behalten"]]
    auftrag_ = {"ziel": "quarantaene",
                "gruppen": [{"nr": g["nr"], "behalten": [b["id"] for b in g["bilder"] if b["behalten"]], "weg": weg}]}
    r = client.post("/api/dubletten/bereinigen", json={**auftrag_, "stand": "2020-01-01T00:00:00"})
    assert r.status_code == 409 and "neu nach Dubletten gesucht" in r.json()["detail"]
    assert all(Path(b["pfad"]).exists() for b in g["bilder"])
    stand = client.get("/api/dubletten?gruppen=true").json()["ergebnis"]["zeit"]
    r = client.post("/api/dubletten/bereinigen", json={**auftrag_, "stand": stand})
    assert r.status_code == 200 and sorted(r.json()["erledigt"]) == sorted(weg)
