"""Bugsuche Oberfläche (2026-12-23, Personen und Themen): Reihenfolge der Namen, veraltete Gruppen."""
from fastapi.testclient import TestClient

from imgsortsearch import personen
from imgsortsearch.server import erstelle_app


def _person(db, name, bild):
    with db.verbindung() as v:
        pid = v.execute("INSERT INTO personen (name) VALUES (?)", (name,)).lastrowid
        v.execute("INSERT INTO gesichter (bild_id, person_id, vektor) VALUES (?,?,?)", (bild, pid, bytes(64)))
    return pid


def _bild(db):
    with db.verbindung() as v:
        return v.execute("INSERT INTO bilder (pfad) VALUES ('/x/a.jpg')").lastrowid


def test_umlaute_stehen_bei_ihrem_buchstaben(zustand):
    """„Örs“ stand hinter „Zora“ am Ende der benannten Personen."""
    b = _bild(zustand.db)
    for n in ("Zora", "Örs", "anna", "Paul", "Ärne", None):
        _person(zustand.db, n, b)
    assert [p["name"] for p in personen.personen_liste(zustand.db, 1)] == ["anna", "Ärne", "Örs", "Paul", "Zora", None]


def test_veraltete_gruppe_liefert_409(zustand):
    """Darauf verlässt sich die Oberfläche, um die neuen Gruppen gleich zu zeigen."""
    c = TestClient(erstelle_app(zustand))
    c.headers["x-imgsortsearch"] = "1"
    b = _bild(zustand.db)
    x, y = _person(zustand.db, None, b), _person(zustand.db, None, b)
    c.post("/api/personen/zusammenfuehren", json={"ziel": x, "quellen": [y]})
    assert c.post(f"/api/personen/{y}/name", json={"name": "Tom"}).status_code == 409
