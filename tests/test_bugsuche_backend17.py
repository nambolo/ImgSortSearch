"""Bugsuche Installation, Update, Start, Datenbank und Sicherung, Runde 9: Programm endet mitten in einem Lauf, und dazu geht
der Index verloren oder der Programmordner zieht um."""
import json
import os
from pathlib import Path

from fastapi.testclient import TestClient

from imgsortsearch import sicherung
from imgsortsearch.server import Zustand, erstelle_app
from tests.test_bugsuche_backend15 import KOPF, _nach_verlust, _pfade, _sortieren


def _letzter_lauf(heim) -> Path:
    return max((heim / "daten" / "protokolle").glob("protokoll-*.jsonl"))


def _letzten_schritt_vergessen(prot: Path) -> dict:
    """Protokoll wie nach einem Absturz gleich nach dem letzten Verschieben: der Schritt steht nur im Vorhaben."""
    zeilen = [json.loads(z) for z in prot.read_text("utf-8").splitlines()]
    n = max(i for i, e in enumerate(zeilen) if e["op"] == "verschoben")
    prot.write_text("".join(json.dumps(e) + "\n" for e in zeilen[:n]), "utf-8")
    letzter = {k: v for k, v in zeilen[n].items() if k != "zeit"}
    prot.with_suffix(".vorhaben").write_text(json.dumps(letzter) + "\n", "utf-8")
    return letzter


def test_absturz_beim_verschieben_und_index_verloren(zustand, heim, monkeypatch):
    """Der letzte Schritt fehlte im Protokoll, als die Wiederherstellung daraus las: das Bild war nicht mehr zu finden."""
    zustand.indexer._lauf(None)
    zustand.sicherung.sichern(zustand.db.datei)
    monkeypatch.setattr(zustand.sicherung, "bei_bedarf", lambda *a, **k: False)
    _sortieren(zustand, heim / "sortiert")
    vorher = _pfade(zustand)
    _letzten_schritt_vergessen(_letzter_lauf(heim))
    neu = _nach_verlust(zustand, heim)
    c = TestClient(erstelle_app(neu), headers=KOPF)
    assert _pfade(neu) == vorher and len(vorher) == 5
    (lauf,) = c.get("/api/protokolle").json()["protokolle"]
    assert c.post(f"/api/protokolle/{lauf['id']}/rueckgaengig?echt=true").json()["anzahl"] == 5
    assert len([p for p in (heim / "backup").rglob("*") if p.is_file()]) == 5


def test_absturz_beim_aussortieren_und_programmordner_verschoben(zustand, heim, monkeypatch):
    """Das Vorhaben nannte noch den alten Datenordner: das zuletzt aussortierte Bild blieb für immer in der Quarantäne."""
    zustand.indexer._lauf(None)
    quelle = heim / "backup" / "a.jpg"
    inhalt = quelle.read_bytes()
    daten = heim / "daten"
    ziel = daten / "dubletten-quarantaene" / "lauf" / "a.jpg"
    ziel.parent.mkdir(parents=True)
    quelle.rename(ziel)
    prot = daten / "protokolle" / "dubletten-20261224-010000.jsonl"
    prot.parent.mkdir(exist_ok=True)
    prot.write_text(json.dumps({"op": "start"}) + "\n", "utf-8")
    # hinter der ersten Zeile steht der Rest eines längeren früheren Schritts
    prot.with_suffix(".vorhaben").write_text(
        json.dumps({"op": "verschoben", "quelle": str(quelle), "ziel": str(ziel)}) + '\nst.jpg"}\n', "utf-8")
    with zustand.db.verbindung() as v:
        v.execute("INSERT INTO protokolle (datei, zeit, beschreibung) VALUES (?,?,?)",
                  (str(prot), "2026-12-24T01:00:00", "Dubletten aussortiert, abgebrochen"))
    zustand.db.schliessen()
    daten.rename(heim / "woanders")
    monkeypatch.setenv("IMGSORTSEARCH_HOME", str(heim / "woanders"))
    c = TestClient(erstelle_app(Zustand()), headers=KOPF)
    (lauf,) = c.get("/api/protokolle").json()["protokolle"]
    assert c.post(f"/api/protokolle/{lauf['id']}/rueckgaengig?echt=true").json()["anzahl"] == 1
    assert quelle.read_bytes() == inhalt


def test_sicherung_mitten_im_sortieren(zustand, heim):
    """Der Index erfährt neue Pfade in Blöcken. Eine Sicherung dazwischen nannte noch den alten Platz: die Kategorie von Hand
    hing an einem Bild, das der nächste Indexlauf für gelöscht hielt."""
    zustand.indexer._lauf(None)
    with zustand.db.verbindung() as v:
        v.execute("UPDATE bilder SET kategorie_manuell='Privat' WHERE pfad LIKE '%a.jpg'")
    alt = {r["id"]: r["pfad"] for r in zustand.db.abfrage("SELECT id, pfad FROM bilder")}
    _sortieren(zustand, heim / "sortiert")
    vorher = _pfade(zustand)
    with zustand.db.verbindung() as v:  # Stand vor dem Lauf, aber erst nach den ersten Einträgen gesichert
        v.executemany("UPDATE bilder SET pfad=? WHERE id=?", [(p, i) for i, p in alt.items()])
    prot = _letzter_lauf(heim)
    prot.write_text("".join(json.dumps(dict(e, zeit="2020-01-01T00:00:00") if "zeit" in e else e) + "\n" for e in
                            map(json.loads, prot.read_text("utf-8").splitlines())), "utf-8")
    zustand.sicherung.sichern(zustand.db.datei)
    neu = _nach_verlust(zustand, heim)
    assert _pfade(neu) == vorher
    (r,) = neu.db.abfrage("SELECT pfad FROM bilder WHERE kategorie_manuell='Privat'")
    assert os.path.isfile(r["pfad"]) and "sortiert" in r["pfad"]


def test_neuer_zielordner_steht_vor_dem_lauf_in_der_sicherung(zustand, heim, monkeypatch):
    """Lag schon etwas im neuen Zielordner und ging der Index während des Laufs verloren, fehlten diese Bilder danach."""
    zustand.indexer._lauf(None)
    zustand.sicherung.sichern(zustand.db.datei)
    vorher = _pfade(zustand)
    echt = sicherung.Sicherung.bei_bedarf
    staende = []

    def nur_die_erste(self, *a, **k):
        if not staende:
            staende.append((echt(self, *a, **k), list((heim / "daten" / "protokolle").glob("*"))))

    monkeypatch.setattr(sicherung.Sicherung, "bei_bedarf", nur_die_erste)
    _sortieren(zustand, heim / "backup", "nur_taggen", "sidecar")
    assert staende == [(True, [])]  # noch vor der ersten Änderung
    assert _pfade(_nach_verlust(zustand, heim)) == vorher
