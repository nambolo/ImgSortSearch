"""Bugsuche Oberfläche (2026-12-23, Personen und Themen, Runde 5): Klick auf eine inzwischen verschwundene Person."""
from fastapi.testclient import TestClient

from imgsortsearch import personen
from imgsortsearch.server import erstelle_app


def test_gesichter_einer_verschwundenen_person(zustand):
    """In einem anderen Fenster zusammengeführt: die Ansicht zeigte „Unbenannte Person · 0 Gesichter“ ohne Erklärung."""
    c = TestClient(erstelle_app(zustand))
    with zustand.db.verbindung() as v:
        gids = [v.execute("INSERT INTO gesichter (bild_id, vektor) VALUES (?,?)", (v.execute(
            "INSERT INTO bilder (pfad) VALUES (?)", (f"/x/{i}.jpg",)).lastrowid, bytes(64))).lastrowid for i in range(2)]
    a, b = (personen.zuweisen(zustand.db, [g], name=n) for g, n in zip(gids, ("Anna", "Bert")))
    assert c.get(f"/api/personen/{b}/gesichter").json()["gesamt"] == 1
    personen.zusammenfuehren(zustand.db, a, [b])
    assert c.get(f"/api/personen/{b}/gesichter").status_code == 409
    assert c.get(f"/api/personen/{a}/gesichter").json()["gesamt"] == 2
