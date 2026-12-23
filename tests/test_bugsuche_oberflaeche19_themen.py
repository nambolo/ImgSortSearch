"""Bugsuche Oberfläche (2026-12-24, Personen und Themen, Runde 7): die Zahl am Thema passt zu den Treffern."""
import numpy as np
from fastapi.testclient import TestClient

from imgsortsearch.datenbank import vektor_zu_blob
from imgsortsearch.klassifizierung import thema_prompt
from imgsortsearch.server import erstelle_app


def test_zahl_am_thema_ist_die_trefferzahl(zustand):
    """Ein Bild kann bis zu drei Themen haben. Gezählt wurde nur das wahrscheinlichste, der Klick auf die Zahl zeigte
    dann mehr Bilder als angegeben."""
    themen = [{"name": n, "prompt": n.lower(), "kategorie": ""} for n in ("Hund", "Strand", "Boot", "Auto")]
    zustand.e.aktualisieren({"themen": themen})
    achsen = np.eye(8, dtype=np.float32)
    with zustand.db.verbindung() as v:
        for t, vek in zip(themen, achsen):
            v.execute("INSERT INTO textvektoren VALUES (?,?,?)",
                      (thema_prompt(t), zustand.m.clip_kennung(), vektor_zu_blob(vek)))
        # Hund und Strand gleich stark, nur Boot, drei gleich stark
        for i, achse in enumerate(((0, 1), (2,), (1, 2, 3))):
            vek = achsen[list(achse)].sum(axis=0)
            v.execute("INSERT INTO bilder (pfad, clip) VALUES (?,?)",
                      (f"/x/{i}.jpg", vektor_zu_blob(vek / np.linalg.norm(vek))))
    zustand.neu_einordnen()
    c = TestClient(erstelle_app(zustand))
    erg = c.get("/api/themen").json()["themen"]
    assert {t["name"]: t["anzahl"] for t in erg} == {"Hund": 1, "Strand": 2, "Boot": 2, "Auto": 1}
    for t in erg:
        treffer = c.get("/api/bilder", params={"thema": t["name"]}).json()
        assert treffer["gesamt"] == t["anzahl"]
        assert set(t["beispiele"]) == {b["id"] for b in treffer["bilder"]}
