"""Bugsuche Oberfläche (2026-12-23, Personen und Themen, Runde 6): Zahlen der Themen, solange das Bildmodell fehlt."""
import numpy as np
from fastapi.testclient import TestClient

from imgsortsearch.datenbank import vektor_zu_blob
from imgsortsearch.klassifizierung import thema_prompt
from imgsortsearch.server import erstelle_app


def test_neues_thema_ohne_bildmodell_laesst_die_anderen_zahlen_stehen(zustand, monkeypatch):
    """Ein neues Thema, und das Bildmodell lädt noch oder fehlt: bei allen Themen stand „0 Bilder“."""
    monkeypatch.setattr(zustand.m, "clip_falls_geladen", lambda: None)
    monkeypatch.setattr(zustand.m, "clip", lambda: None)
    themen = [{"name": n, "prompt": n.lower(), "kategorie": ""} for n in ("Hund", "Strand", "Boot")]
    zustand.e.aktualisieren({"themen": themen})
    achsen = np.eye(8, dtype=np.float32)
    with zustand.db.verbindung() as v:
        for t, vek in zip(themen[:2], achsen):  # „Boot“ ist neu und noch nicht berechnet
            v.execute("INSERT INTO textvektoren VALUES (?,?,?)", (thema_prompt(t), zustand.m.clip_kennung(), vektor_zu_blob(vek)))
        for i, k in enumerate((0, 0, 1)):
            v.execute("INSERT INTO bilder (pfad, clip) VALUES (?,?)", (f"/x/{i}.jpg", vektor_zu_blob(achsen[k])))
    c = TestClient(erstelle_app(zustand))
    erg = {t["name"]: (t["anzahl"], t["offen"]) for t in c.get("/api/themen").json()["themen"]}
    assert erg == {"Hund": (2, False), "Strand": (1, False), "Boot": (0, True)}
