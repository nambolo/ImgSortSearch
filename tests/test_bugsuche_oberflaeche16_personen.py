"""Bugsuche Oberfläche (2026-12-23, Personen und Themen, Runde 4): Hinweis auf offene Gesichter."""
from fastapi.testclient import TestClient

from imgsortsearch import personen
from imgsortsearch.modelle import GESICHT_KENNUNG
from imgsortsearch.server import erstelle_app


def test_hinweis_modellwechsel_nur_bei_alten_gesichtern(zustand):
    """Beim ersten Indexlauf hieß es „werden mit dem verbesserten Modell neu erkannt“, obwohl alles nur neu war."""
    c = TestClient(erstelle_app(zustand))
    with zustand.db.verbindung() as v:
        neu = v.execute("INSERT INTO bilder (pfad, schritt_gesichter) VALUES ('/x/neu.jpg', 0)").lastrowid
        fertig = v.execute("INSERT INTO bilder (pfad, schritt_gesichter) VALUES ('/x/fertig.jpg', 1)").lastrowid
        v.execute("INSERT INTO gesichter (bild_id, vektor, modell) VALUES (?,?,?)", (fertig, bytes(64), GESICHT_KENNUNG))
    r = c.get("/api/personen").json()
    assert (r["gesichter_offen"], r["modellwechsel"]) == (1, False)
    with zustand.db.verbindung() as v:
        v.execute("INSERT INTO gesichter (bild_id, vektor, modell) VALUES (?,?,'alt')", (neu, bytes(64)))
    assert c.get("/api/personen").json()["modellwechsel"] is True


def test_person_mit_einem_bild_bleibt_ohne_namen_sichtbar(zustand):
    """Name einer Person mit nur einem (von Hand zugewiesenen) Gesicht entfernt: sie verschwand aus der Ansicht, und
    ihr Gesicht war nirgends mehr zu erreichen."""
    with zustand.db.verbindung() as v:
        gids = [v.execute("INSERT INTO gesichter (bild_id, vektor) VALUES (?,?)", (v.execute(
            "INSERT INTO bilder (pfad) VALUES (?)", (f"/x/{i}.jpg",)).lastrowid, bytes(64))).lastrowid for i in range(2)]
        fremd = v.execute("INSERT INTO personen (name) VALUES (NULL)").lastrowid
        v.execute("UPDATE gesichter SET person_id=? WHERE id=?", (fremd, gids[1]))
    pid = personen.zuweisen(zustand.db, gids[:1], name="Eva")
    personen.umbenennen(zustand.db, pid, "")
    assert [p["id"] for p in personen.personen_liste(zustand.db)] == [pid]  # Fremde auf einem Bild weiter nicht
