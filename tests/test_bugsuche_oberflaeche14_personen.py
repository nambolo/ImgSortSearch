"""Bugsuche Oberfläche (2026-12-23, Personen und Themen, Runde 3): Leerzeichen in Personennamen."""
from imgsortsearch import personen


def _gruppe(db):
    with db.verbindung() as v:
        bild = v.execute("INSERT INTO bilder (pfad) VALUES ('/x/a.jpg')").lastrowid
        pid = v.execute("INSERT INTO personen (name) VALUES (NULL)").lastrowid
        gid = v.execute("INSERT INTO gesichter (bild_id, person_id, vektor) VALUES (?,?,?)",
                        (bild, pid, bytes(64))).lastrowid
    return pid, gid


def _name(db, pid):
    return db.eins("SELECT name FROM personen WHERE id=?", (pid,))["name"]


def test_name_ohne_ueberzaehlige_leerzeichen(zustand):
    """Die Oberfläche zeigt den Namen bereinigt, gespeichert blieb er mit doppelten Leerzeichen."""
    pid, gid = _gruppe(zustand.db)
    personen.umbenennen(zustand.db, pid, "  Karl   Otto ")
    assert _name(zustand.db, pid) == "Karl Otto"
    personen.umbenennen(zustand.db, pid, "   ")
    assert _name(zustand.db, pid) is None
    neu = personen.zuweisen(zustand.db, [gid], name=" Eva  Maria ")
    assert _name(zustand.db, neu) == "Eva Maria"
