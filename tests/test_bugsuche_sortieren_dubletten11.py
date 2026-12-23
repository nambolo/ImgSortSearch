"""Bugsuche Runde 8: Programm endet mitten im Sortieren, Aussortieren, Retten oder Rückgängig (Absturz, Stromausfall).
Beim nächsten Start passen Protokoll und Index wieder zu den Dateien, und Rückgängig stellt alles her."""
import json
import os
import shutil
import sys
from pathlib import Path

import pytest

from imgsortsearch import absturz, dubletten, indexer, server, sortieren
from tests.conftest import FakeBeschreiber, FakeClip, FakeGesichter, FakeOCR, mache_bild
from tests.test_bugsuche_sortieren_dubletten4 import _a, _lauf, braucht_exiftool
from tests.test_bugsuche_sortieren_dubletten6 import _client, _index
from tests.test_dubletten import warte

braucht_fork = pytest.mark.skipif(not hasattr(os, "fork"), reason="braucht os.fork")


def _absturz(f, wann) -> None:
    """``f`` in einem Kindprozess ausführen und ihn hart beenden, sobald ``wann(Funktion, Einträge bisher)`` gilt: vor dem
    Eintrag ins Protokoll, also gleich nach der Änderung an der Datei."""
    pid = os.fork()
    if not pid:
        n = [0]

        def spur(rahmen, ereignis, _arg):
            if ereignis == "call" and rahmen.f_code.co_filename == sortieren.__file__ or \
                    ereignis == "call" and rahmen.f_code.co_filename == dubletten.__file__:
                if rahmen.f_code.co_name == "schreibe":
                    if wann(rahmen.f_locals["e"], n[0]):
                        os._exit(7)
                    n[0] += 1

        try:
            sys.settrace(spur)
            f()
        finally:
            os._exit(1)
    assert os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) == 7


def _inhalt(ordner: Path) -> dict:
    return {str(p.relative_to(ordner)): p.read_bytes() if p.is_file() else None for p in ordner.rglob("*")}


def _reparieren(tmp_path) -> Path:
    (prot,) = absturz.abgebrochene(tmp_path / "protokolle")
    assert absturz.reparieren(prot)
    sortieren.vorhaben_loeschen(prot)
    return prot


# ---------------------------------------------------------------- Letzter Schritt fehlt im Protokoll

@braucht_fork
@pytest.mark.parametrize("modus,op", [("verschieben", "verschoben"), ("kopieren", "kopie"), ("verschieben", "sidecar")])
def test_letzter_schritt_nicht_im_protokoll(tmp_path, modus, op):
    q = tmp_path / "q"
    bilder = [mache_bild(q / f"{i}.jpg", farbe=(i * 60, 9, 9)) for i in range(3)]
    vorher, zahl = _inhalt(q), []

    def wann(e, _n):
        zahl.append(e["op"])
        return zahl.count(op) == 2

    _absturz(lambda: _lauf(tmp_path, [_a(p) for p in bilder], modus=modus, tags="sidecar", ziel=str(tmp_path / "z")), wann)
    erg = sortieren.rueckgaengig(_reparieren(tmp_path), echt=True)
    assert not erg["fehlgeschlagen"] and not erg["probleme"]
    assert _inhalt(q) == vorher and not (tmp_path / "z").exists()


@braucht_exiftool
@braucht_fork
def test_eingebettete_tags_nicht_im_protokoll(tmp_path):
    p = mache_bild(tmp_path / "q" / "x.jpg")
    vorher = _inhalt(tmp_path / "q")
    _absturz(lambda: _lauf(tmp_path, [_a(p)], modus="nur_taggen"), lambda e, _n: e["op"] == "eingebettet")
    assert p.read_bytes() != vorher["x.jpg"]
    erg = sortieren.rueckgaengig(_reparieren(tmp_path), echt=True)
    assert erg["anzahl"] == 1 and _inhalt(tmp_path / "q") == vorher


@braucht_fork
def test_lauf_ohne_aenderung_verschwindet(tmp_path):
    p = mache_bild(tmp_path / "q" / "x.jpg")
    _absturz(lambda: _lauf(tmp_path, [_a(p)], modus="verschieben", tags="keine", ziel=str(tmp_path / "z" / "u")),
             lambda e, n: e["op"] == "ordner" and n)
    prot = _reparieren(tmp_path)
    assert not prot.exists() and not (tmp_path / "z").exists() and p.exists()


# ---------------------------------------------------------------- Zustände von Hand

def _vorhaben(tmp_path, eintraege, **v) -> Path:
    prot = tmp_path / "protokolle" / "protokoll-20261224-000000.jsonl"
    prot.parent.mkdir(exist_ok=True)
    prot.write_text("".join(json.dumps(e) + "\n" for e in eintraege), "utf-8")
    prot.with_suffix(".vorhaben").write_text(json.dumps(v) + "\nRest von vorher", "utf-8")
    return prot


def test_anderes_laufwerk_kopiert_aber_original_noch_da(tmp_path):
    a = mache_bild(tmp_path / "a.jpg")
    b = Path(shutil.copy2(a, tmp_path / "b.jpg"))
    (tmp_path / "b.jpg.imgsortsearch-teil").write_bytes(b"halb")
    prot = _vorhaben(tmp_path, [{"op": "start"}], op="verschoben", quelle=str(a), ziel=str(b), bild_id=1)
    assert absturz.reparieren(prot)
    assert a.exists() and not b.exists() and not prot.exists() and not list(tmp_path.glob("*teil"))


def test_fremde_datei_am_ziel_bleibt(tmp_path):
    a, b = mache_bild(tmp_path / "a.jpg"), mache_bild(tmp_path / "b.jpg", farbe=(1, 2, 3))
    for op in ("verschoben", "kopie"):
        absturz.reparieren(_vorhaben(tmp_path, [{"op": "start"}], op=op, quelle=str(a), ziel=str(b)))
        assert a.exists() and b.exists()


def test_halb_gerettete_kopie_und_halbe_xmp_verschwinden(tmp_path):
    for op in ("gerettet", "sidecar"):
        z = tmp_path / "x_repariert.jpg"
        z.write_bytes(b"halb")
        absturz.reparieren(_vorhaben(tmp_path, [], op=op, ziel=str(z)))
        assert not z.exists()


def test_halb_geschriebene_letzte_zeile(tmp_path):
    a, b = tmp_path / "a.jpg", mache_bild(tmp_path / "b.jpg")
    prot = _vorhaben(tmp_path, [{"op": "start"}], op="verschoben", quelle=str(a), ziel=str(b), bild_id=5)
    with open(prot, "a", encoding="utf-8") as f:
        f.write('{"op": "verscho')
    assert absturz.reparieren(prot)
    assert absturz.pfad_aenderungen(prot, {5: str(a)}) == [(5, str(a), str(b))]
    assert sortieren.rueckgaengig(prot, echt=True)["anzahl"] == 1 and a.exists()


def test_laufwerk_abgezogen_wartet(tmp_path, monkeypatch):
    b = mache_bild(tmp_path / "b.jpg")
    prot = _vorhaben(tmp_path, [{"op": "start"}], op="verschoben", quelle=str(tmp_path / "a.jpg"), ziel=str(b))
    monkeypatch.setattr(sortieren, "_laufwerk_da", lambda p: False)
    assert not absturz.reparieren(prot) and prot.exists() and prot.with_suffix(".vorhaben").exists()


def test_papierkorb_eingetragen_aber_nicht_geschehen(tmp_path):
    a = mache_bild(tmp_path / "a.jpg")
    prot = _vorhaben(tmp_path, [{"op": "start"}, {"op": "papierkorb", "quelle": str(a), "ziel": str(a)}])
    assert absturz.reparieren(prot) and not prot.exists() and a.exists()


def test_metadaten_editor_geschrieben_aber_nicht_eingetragen(tmp_path):
    p, sich = tmp_path / "x.jpg", tmp_path / "x.jpg_original"
    p.write_bytes(b"neu")
    sich.write_bytes(b"alt")
    prot = _vorhaben(tmp_path, [], op="metadaten", ziel=str(p), sicherung=str(sich), bild_id=1)
    assert absturz.reparieren(prot)
    assert sortieren.rueckgaengig(prot, echt=True)["anzahl"] == 1
    assert p.read_bytes() == b"alt" and not sich.exists()


def test_nummer_eines_anderen_bildes_bleibt(tmp_path):
    """Der Index kennt das Bild schon am neuen Platz, am alten liegt inzwischen ein anderes."""
    a, b, c = (str(tmp_path / f"{x}.jpg") for x in "abc")
    prot = _vorhaben(tmp_path, [{"op": "verschoben", "quelle": a, "ziel": b, "bild_id": 1},
                                {"op": "verschoben", "quelle": c, "ziel": a, "bild_id": 2}])
    assert absturz.pfad_aenderungen(prot, {1: b, 2: a}) == []
    assert absturz.pfad_aenderungen(prot, {1: a, 2: c}) == [(1, a, b), (2, c, a)]


# ---------------------------------------------------------------- Ganzes Programm

def _start():
    z = server.Zustand()
    z.m._clip, z.m._gesichter, z.m._ocr, z.m._beschreiber = FakeClip(), FakeGesichter(), FakeOCR(), FakeBeschreiber()
    return z, _client(z)


def _start_mit_bildern(tmp_path, monkeypatch, n=4):
    monkeypatch.setenv("IMGSORTSEARCH_HOME", str(tmp_path / "daten"))
    monkeypatch.setattr(indexer.Modelle, "clip_kennung", lambda self: "fake")
    q = tmp_path / "q"
    for i in range(n):
        mache_bild(q / f"{i}.jpg", farbe=(i * 50, 9, 9))
    z, c = _start()
    z.e.aktualisieren({"quellen": [str(q)], "dubletten": {"quarantaene": str(tmp_path / "weg")}})
    _index(c)
    with z.db.verbindung() as v:
        v.execute("UPDATE bilder SET kategorie_manuell='K' || id")
    return z, c, q


def _namen(z):
    return {Path(r["pfad"]).name: r["kategorie_manuell"] for r in z.db.abfrage("SELECT * FROM bilder")}


@pytest.mark.parametrize("im", ["sortieren", "rueckgaengig"])
def test_kategorien_ueberstehen_absturz_und_indexlauf(tmp_path, monkeypatch, im):
    """Der Index erfährt neue Pfade in Blöcken: nach einem Absturz standen bis zu 50 Bilder noch am alten Platz darin, und
    der nächste Indexlauf warf sie mit Kategorien und Personen hinaus."""
    z, c, q = _start_mit_bildern(tmp_path, monkeypatch)
    vorher = _namen(z)
    s = {"modus": "verschieben", "ziel": str(tmp_path / "z"), "umbenennen": True, "name": "{kategorie}_{original}",
         "ordner": "{kategorie}", "tags": "keine"}
    # Absturz nachstellen: der Index erfährt nichts mehr, und das Vorhaben bleibt liegen
    alt = {r["id"]: (r["pfad"], r["mtime"]) for r in z.db.abfrage("SELECT * FROM bilder")}
    c.post("/api/sortieren/ausfuehren", json={"einstellungen": s}).raise_for_status()
    warte(lambda: not z.sortier_status["laeuft"])
    (lauf,) = z.db.abfrage("SELECT * FROM protokolle")
    if im == "rueckgaengig":
        alt = {r["id"]: (r["pfad"], r["mtime"]) for r in z.db.abfrage("SELECT * FROM bilder")}
        assert sortieren.rueckgaengig(Path(lauf["datei"]), echt=True)["anzahl"] == 4
    else:
        Path(lauf["datei"]).with_suffix(".vorhaben").touch()
    with z.db.verbindung() as v:
        for i, (pfad, mtime) in alt.items():
            v.execute("UPDATE bilder SET pfad=? WHERE id=?", (pfad, i))
    z.db.schliessen()

    z, c = _start()
    _index(c)
    assert sorted(_namen(z).values()) == sorted(vorher.values())
    e = c.post(f"/api/protokolle/{lauf['id']}/rueckgaengig?echt=true").json()
    assert not e["fehlgeschlagen"]
    assert _namen(z) == vorher and not (tmp_path / "z").exists()
    assert z.db.eins("SELECT rueckgaengig FROM protokolle")["rueckgaengig"] == 1
    assert [p.suffix for p in (tmp_path / "daten" / "protokolle").iterdir()] == [".jsonl"]


def test_leerer_abgebrochener_lauf_verschwindet_aus_der_liste(tmp_path, monkeypatch):
    z, c, _q = _start_mit_bildern(tmp_path, monkeypatch, 1)
    ordner = tmp_path / "daten" / "protokolle"
    ordner.mkdir(exist_ok=True)
    for name in ("a", "b"):  # a: Absturz vor dem ersten Bild, b: gleich nach dem Löschen des Protokolls
        with z.db.verbindung() as v:
            v.execute("INSERT INTO protokolle (datei, zeit, beschreibung) VALUES (?,?,?)",
                      (str(ordner / f"protokoll-{name}.jsonl"), "2026-12-24T00:00:00", "verschoben, abgebrochen"))
    (ordner / "protokoll-a.jsonl").write_text('{"op": "start", "ordner_protokolliert": true}\n', "utf-8")
    (ordner / "protokoll-a.vorhaben").touch()
    z.db.schliessen()
    _z, c = _start()
    assert c.get("/api/protokolle").json()["protokolle"] == [] and not list(ordner.iterdir())


def test_leerer_lauf_einer_frueheren_programmversion_laesst_sich_abschliessen(tmp_path, monkeypatch):
    z, c, _q = _start_mit_bildern(tmp_path, monkeypatch, 1)
    datei = tmp_path / "daten" / "protokolle" / "protokoll-a.jsonl"
    datei.parent.mkdir(exist_ok=True)
    datei.write_text('{"op": "start", "ordner_protokolliert": true}\n', "utf-8")
    with z.db.verbindung() as v:
        v.execute("INSERT INTO protokolle (id, datei, zeit, beschreibung) VALUES (1,?,?,?)",
                  (str(datei), "2026-12-24T00:00:00", "verschoben, abgebrochen"))
    c.post("/api/protokolle/1/rueckgaengig?echt=true").raise_for_status()
    assert z.db.eins("SELECT rueckgaengig FROM protokolle")["rueckgaengig"] == 1
