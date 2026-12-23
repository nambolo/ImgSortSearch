"""Bugsuche Oberfläche (2026-12-24, Personen und Themen, Runde 9)."""
import numpy as np

from imgsortsearch import personen
from imgsortsearch.datenbank import vektor_zu_blob
from imgsortsearch.klassifizierung import thema_prompt
from imgsortsearch.modelle import GESICHT_KENNUNG


def _gesichter(db, vektoren) -> list[int]:
    ids = []
    with db.verbindung() as v:
        for i, vek in enumerate(vektoren):
            b = v.execute("INSERT INTO bilder (pfad) VALUES (?)", (f"/x/{i}.jpg",)).lastrowid
            ids.append(v.execute("INSERT INTO gesichter (bild_id, x, y, w, h, score, qualitaet, vektor, modell) "
                                 "VALUES (?,.1,.1,.3,.3,.9,.9,?,?)", (b, vektor_zu_blob(vek), GESICHT_KENNUNG)).lastrowid)
    return ids


def _person(db, gesicht):
    return db.eins("SELECT person_id FROM gesichter WHERE id=?", (gesicht,))["person_id"]


def _gruppe_bis_auf_eins(db):
    achsen = np.eye(8, dtype=np.float32)
    ids = _gesichter(db, [achsen[0]] * 4 + [achsen[1]] * 3)
    personen.neu_gruppieren(db)
    alt = _person(db, ids[0])
    personen.nicht_diese_person(db, ids[:3])
    assert _person(db, ids[3]) == alt and all(p["id"] != alt for p in personen.personen_liste(db))
    return ids, alt


def test_letztes_gesicht_einer_unbenannten_gruppe_bleibt_nicht_haengen(zustand):
    """Alle Gesichter bis auf eines herausgenommen: die Gruppe war nirgends mehr zu sehen, das letzte Gesicht blieb aber
    für immer darin und kam nicht zu den anderen dieser Person."""
    db = zustand.db
    ids, alt = _gruppe_bis_auf_eins(db)
    personen.neu_gruppieren(db)
    assert _person(db, ids[3]) == _person(db, ids[0]) is not None
    assert db.eins("SELECT COUNT(*) n FROM personen WHERE id=?", (alt,))["n"] == 0


def test_von_hand_unterschiedene_gruppe_bleibt(zustand):
    """Mit „Keine davon“ von jemandem unterschieden: die Gruppe bleibt, sonst käme das Gesicht doch noch dorthin."""
    db = zustand.db
    ids, alt = _gruppe_bis_auf_eins(db)
    personen.verschieden_merken(db, alt, _person(db, ids[4]))
    personen.neu_gruppieren(db)
    assert _person(db, ids[3]) == alt


def test_beschreibung_nur_aus_leerzeichen():
    assert thema_prompt({"name": "Hund", "prompt": "  "}) == thema_prompt({"name": "Hund", "prompt": ""}) == "ein Foto: Hund"
    assert thema_prompt({"name": "Hund", "prompt": "ein Dackel"}) == "ein Foto: ein Dackel"
