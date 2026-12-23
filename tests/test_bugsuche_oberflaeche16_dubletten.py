"""Bugsuche Oberfläche 16: Dubletten, Kaputte Dateien, Sortieren, Rückgängig (Runde 4)."""
import errno
import shutil

import pytest

from imgsortsearch import sortieren
from tests.conftest import mache_bild
from tests.test_bugsuche_sortieren_dubletten4 import _a, _lauf
from tests.test_bugsuche_sortieren_dubletten6 import VERSCHIEBEN, _client, _index
from tests.test_dubletten import warte


def _vorschau(tmp_path, auftraege, **s):
    return sortieren.ausfuehren(auftraege, {"ziel": str(tmp_path / "z"), "ordner": "{kategorie}", "tags": "keine", **s},
                                tmp_path / "prot", echt=False)


def test_vorschau_meldet_zu_lange_namen(tmp_path):
    p = mache_bild(tmp_path / "x.jpg", datum="2024:05:01 10:00:00")
    s = {"modus": "kopieren", "umbenennen": True, "name": "n" * 260}
    v = _vorschau(tmp_path, [_a(p)], **s)
    assert v["zaehler"]["ok"] == 0 and v["zaehler"]["fehler"] == 1
    assert "zu lang" in v["fehler"][0]
    e = _lauf(tmp_path, [_a(p)], ziel=str(tmp_path / "z"), tags="keine", **s)  # der Lauf sagt dasselbe wie die Vorschau
    assert e["zaehler"]["fehler"] == 1 and e["fehler"] == v["fehler"]


def test_langer_erlaubter_name_laesst_sich_kopieren(tmp_path):
    """Mit der Endung der Zwischendatei war der Name zu lang, das Kopieren scheiterte."""
    p = mache_bild(tmp_path / "x.jpg").rename(tmp_path / ("n" * 245 + ".jpg"))
    ziel = tmp_path / "z" / p.name
    ziel.parent.mkdir()
    sortieren._sicher_kopieren(p, ziel)
    assert ziel.read_bytes() == p.read_bytes()
    assert [x.name for x in ziel.parent.iterdir()] == [p.name]


@pytest.mark.parametrize("nummer, text", [(errno.ENOSPC, "kein Platz"), (errno.EACCES, "Kein Zugriff")])
def test_systemfehler_auf_deutsch(tmp_path, monkeypatch, nummer, text):
    p = mache_bild(tmp_path / "x.jpg")

    def geht_nicht(q, z):
        raise OSError(nummer, "English", str(z))
    monkeypatch.setattr(sortieren, "_verschieben", geht_nicht)
    f = _lauf(tmp_path, [_a(p)], ziel=str(tmp_path / "z"), **VERSCHIEBEN)["fehler"][0]
    assert text in f and "English" not in f and str(tmp_path / "z") in f


def test_eigene_meldungen_bleiben():
    assert sortieren.fehler_text(FileExistsError("Ziel ist schon belegt: x")) == "Ziel ist schon belegt: x"
    assert sortieren.fehler_text(RuntimeError("exiftool reagiert nicht")) == "exiftool reagiert nicht"


def test_leeres_protokoll_wird_genannt(tmp_path):
    p = tmp_path / "p.jsonl"
    p.write_text("", "utf-8")
    e = sortieren.rueckgaengig(p)
    assert e["anzahl"] == 0 and "leer" in e["probleme"][0]


def test_rueckgaengig_zaehlt_alle_probleme_und_zeigt_fehler_zuerst(tmp_path, monkeypatch):
    zeilen = ['{"op": "start", "ordner_protokolliert": true}',
              '{"op": "verschoben", "quelle": "%s", "ziel": "%s"}' % (tmp_path / "alt.jpg", tmp_path / "da.jpg")]
    mache_bild(tmp_path / "da.jpg")
    zeilen += ['{"op": "verschoben", "quelle": "%s", "ziel": "%s"}' % (tmp_path / f"q{i}", tmp_path / f"z{i}")
               for i in range(130)]
    p = tmp_path / "p.jsonl"
    p.write_text("\n".join(zeilen) + "\n", "utf-8")

    def gesperrt(_q, z):
        raise PermissionError(errno.EACCES, "denied", str(z))
    monkeypatch.setattr(sortieren, "_verschieben", gesperrt)
    e = sortieren.rueckgaengig(p, echt=True)
    assert e["probleme_anzahl"] == 131 and len(e["probleme"]) == 100
    assert e["probleme"][0].startswith("Fehler ")


def test_vorschau_kennt_bilder_am_richtigen_platz(tmp_path):
    p = mache_bild(tmp_path / "z" / "Arbeit" / "x.jpg")
    q = mache_bild(tmp_path / "y.jpg", farbe=(0, 0, 200))
    v = _vorschau(tmp_path, [_a(p), _a(q)], modus="verschieben", tags="sidecar")
    assert v["zaehler"]["ok"] == 2 and v["am_platz"] == 1


def test_keine_vorschau_waehrend_des_sortierens(zustand, heim):
    c = _client(zustand)
    zustand.sortier_status["laeuft"] = True
    r = c.post("/api/sortieren/vorschau", json={"einstellungen": {"ziel": str(heim / "z")}})
    assert r.status_code == 409


def test_zurueckgelegte_kaputte_dubletten_werden_erwaehnt(zustand, heim):
    """Zwei gleiche kaputte Dateien: als kaputt aussortiert fallen sie aus der Dublettenliste. Nach dem Rückgängig
    fehlte dort der Hinweis, dass „Erneut suchen“ sie wieder einbezieht."""
    c = _client(zustand)
    q = heim / "bilder"
    a = mache_bild(q / "a.jpg", groesse=(400, 300))
    zustand.e.aktualisieren({"quellen": [str(q)]})
    shutil.copy2(a, q / "b.jpg")
    _index(c)
    c.post("/api/dubletten/suchen")
    warte(lambda: not c.get("/api/dubletten").json()["status"]["laeuft"])
    assert len(c.get("/api/dubletten?gruppen=true").json()["ergebnis"]["gruppen"]) == 1
    for p in (a, q / "b.jpg"):
        p.write_bytes(bytes(p.stat().st_size))
    c.post("/api/dateipruefung/starten", json={"modus": "gruendlich"})
    warte(lambda: not c.get("/api/dateipruefung").json()["status"]["laeuft"])
    ids = [x["id"] for x in c.get("/api/dateipruefung").json()["dateien"]]
    assert len(ids) == 2
    r = c.post("/api/dateipruefung/aussortieren", json={"ids": ids, "ziel": "quarantaene"}).json()
    assert len(r["erledigt"]) == 2 and r["fehler_anzahl"] == 0
    assert not c.get("/api/dubletten").json()["ergebnis"]["zurueckgelegt"]
    c.post(f"/api/protokolle/{r['protokoll_id']}/rueckgaengig?echt=true")
    assert c.get("/api/dubletten").json()["ergebnis"]["zurueckgelegt"]
