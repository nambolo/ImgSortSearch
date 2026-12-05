"""Oberfläche bei großen Indexen: schmale Indexe statt Tabellenscans, Zwischenergebnisse nur bis zur nächsten Änderung."""
import numpy as np
from fastapi.testclient import TestClient

from imgsortsearch import personen
from imgsortsearch.datenbank import KAT, OBERFLAECHEN_INDEXE, Datenbank, vektor_zu_blob
from imgsortsearch.indexer import text_suche_bedingung
from imgsortsearch.server import erstelle_app


def _plan(db, sql, par=()):
    return " ".join(r[3] for r in db.abfrage("EXPLAIN QUERY PLAN " + sql, par))


def test_indexe_werden_angelegt_und_genutzt(tmp_path):
    db = Datenbank(tmp_path / "i.sqlite")
    with db.verbindung() as v:
        v.executemany("INSERT INTO bilder (pfad, kamera, datum, gps_lat, gps_lon, ort, suchtext) VALUES (?,?,?,?,?,?,?)",
                      [(f"p{i}", f"K{i % 3}", f"2024-01-{i % 28 + 1:02d}", 50.0 if i % 2 else None, 8.0, "Ort", "rechnung")
                       for i in range(50)])
    assert set(db.indexe_anlegen()) == set(OBERFLAECHEN_INDEXE)
    assert db.indexe_anlegen() == []  # beim nächsten Start nichts mehr zu tun
    assert "ix_bilder_kamera" in _plan(db, "SELECT kamera, COUNT(*) n FROM bilder GROUP BY kamera")
    tb, tp = text_suche_bedingung("rechnung")
    assert "COVERING INDEX ix_bilder_suche" in _plan(db, f"SELECT id FROM bilder WHERE {tb}", tp)
    assert "COVERING INDEX ix_bilder_karte" in _plan(
        db, "SELECT id, gps_lat, gps_lon, ort FROM bilder WHERE 1=1 AND gps_lat IS NOT NULL AND gps_lon IS NOT NULL "
            "ORDER BY datum DESC")
    plan = _plan(db, f"SELECT * FROM bilder WHERE {KAT}=? ORDER BY datum DESC, id DESC LIMIT 10", ("Arbeit",))
    assert "ix_bilder_kat_datum" in plan and "TEMP B-TREE" not in plan
    assert "TEMP B-TREE" not in _plan(db, "SELECT * FROM bilder ORDER BY pfad COLLATE NOCASE ASC, id ASC LIMIT 10")


def test_indexe_beim_start_im_hintergrund(zustand):
    zustand._nachtragen()
    namen = {r["name"] for r in zustand.db.abfrage("SELECT name FROM sqlite_master WHERE type='index'")}
    assert set(OBERFLAECHEN_INDEXE) <= namen


def test_filter_nach_aenderung_neu(zustand):
    zustand.indexer.dateien_einlesen()
    c = TestClient(erstelle_app(zustand))
    vorher = c.get("/api/filter").json()
    assert "Nikon Z6" not in vorher["kameras"]
    assert c.get("/api/filter").json() == vorher  # unverändert: Zwischenergebnis
    with zustand.db.verbindung() as v:
        v.execute("UPDATE bilder SET kamera='Nikon Z6', tags='Hund, Strand' WHERE id=(SELECT MIN(id) FROM bilder)")
    nachher = c.get("/api/filter").json()
    assert "Nikon Z6" in nachher["kameras"]
    assert {t["name"]: t["anzahl"] for t in nachher["themen"]}.get("Hund", 0) >= 1


def test_typische_gesichter_grosser_person(tmp_path):
    db = Datenbank(tmp_path / "i.sqlite")
    rng = np.random.default_rng(0)
    basis = rng.normal(size=64)
    with db.verbindung() as v:
        v.execute("INSERT INTO bilder (id, pfad) VALUES (1, 'a')")
        v.execute("INSERT INTO personen (id, name) VALUES (1, 'Ich')")
        v.executemany("INSERT INTO gesichter (bild_id, vektor, person_id, person_fest, modell, score) VALUES (1,?,1,?,?,0.9)",
                      [(vektor_zu_blob(basis + rng.normal(size=64) * 0.3), int(i < 5), personen.GESICHT_KENNUNG)
                       for i in range(3500)])
    typisch = personen._vertreter(db, 1, 8)
    assert len(typisch) == 8 and len(set(typisch)) == 8
    assert personen._vertreter(db, 1, 8) == typisch  # Stichprobe fest: gleiche Antwort beim Vergleichen
