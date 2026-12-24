"""Index-Einträge aussortierter Bilder aufheben, damit Rückgängig sie unverändert zurückbringt.

Beim Aussortieren (Dubletten, kaputte Dateien) fallen die Bilder aus dem Index. Holte Rückgängig die Dateien zurück,
nahm der nächste Indexlauf sie wie neue auf: Kategorien von Hand, Personen und Korrekturen waren weg, und alles wurde
noch einmal analysiert. Deshalb stehen ihre Zeilen in einer kleinen Datei neben dem Protokoll des Laufs, bis er
zurückgenommen ist.
"""
from __future__ import annotations

import logging
import sqlite3
from contextlib import closing
from pathlib import Path

from .datenbank import Datenbank, neue_nummern
from .indexer import _unter

log = logging.getLogger(__name__)

MODELLE = ("clip_kennung", "gesicht_modell")


def datei_zu(protokoll: Path | str) -> Path:
    return Path(protokoll).with_suffix(".index.sqlite")


def merken(db: Datenbank, ids: list[int], datei: Path, quellen: list[str]) -> None:
    """Zeilen der Bilder ``ids`` in ``datei`` ablegen (vor dem Austragen aufrufen)."""
    datei.unlink(missing_ok=True)
    with closing(sqlite3.connect(datei, timeout=30, isolation_level=None)) as con:
        con.execute("PRAGMA journal_mode=OFF")
        con.execute("ATTACH ? AS q", (str(db.datei),))
        con.execute("BEGIN")
        con.execute("CREATE TEMP TABLE auswahl (id INTEGER PRIMARY KEY)")
        con.executemany("INSERT OR IGNORE INTO auswahl VALUES (?)", [(int(i),) for i in ids])
        con.execute("CREATE TABLE main.bilder AS SELECT b.* FROM auswahl a JOIN q.bilder b ON b.id=a.id")
        for t in ("gesichter", "bild_zusatz", "dateipruefung"):
            if con.execute("SELECT 1 FROM q.sqlite_master WHERE name=?", (t,)).fetchone():
                con.execute(f"CREATE TABLE main.{t} AS SELECT t.* FROM auswahl a JOIN q.{t} t ON t.bild_id=a.id")
        con.execute("CREATE TABLE main.gesicht_abgelehnt AS SELECT * FROM q.gesicht_abgelehnt "
                    "WHERE gesicht_id IN (SELECT id FROM main.gesichter)")
        con.execute("CREATE TABLE main.personen AS SELECT * FROM q.personen WHERE id IN "
                    "(SELECT person_id FROM main.gesichter UNION SELECT person_id FROM main.gesicht_abgelehnt)")
        con.execute("CREATE TABLE main.personen_verschieden AS SELECT * FROM q.personen_verschieden WHERE "
                    "a IN (SELECT id FROM main.personen) OR b IN (SELECT id FROM main.personen)")
        con.execute("CREATE TABLE main.meta AS SELECT * FROM q.meta WHERE schluessel IN (?,?)", MODELLE)
        # Wurde die Datei seit dem letzten Indexlauf bearbeitet, passt sie nicht zum Stand im Index: beide merken
        con.execute("CREATE TABLE main.auf_platte (id INTEGER PRIMARY KEY, groesse INTEGER, mtime REAL)")
        for i, pfad in con.execute("SELECT id, pfad FROM main.bilder").fetchall():
            try:
                st = Path(pfad).stat()
            except OSError:
                continue
            con.execute("INSERT INTO main.auf_platte VALUES (?,?,?)", (i, st.st_size, st.st_mtime))
        con.execute("CREATE TABLE main.quellen (pfad TEXT)")
        con.executemany("INSERT INTO main.quellen VALUES (?)", [(str(x),) for x in quellen])
        con.execute("COMMIT")


def gemerkte(datei: Path) -> dict[str, int]:
    """Pfad -> Bildnummer der abgelegten Bilder."""
    if not datei.is_file():
        return {}
    with closing(sqlite3.connect(datei, timeout=30)) as con:
        return {pfad: i for i, pfad in con.execute("SELECT id, pfad FROM bilder")}


def _einfuegen(v, tabelle: str, zeile: dict, spalten: set[str]) -> None:
    werte = {k: w for k, w in zeile.items() if k in spalten}  # Programmversion dazwischen: nur, was es noch gibt
    v.execute(f"INSERT OR REPLACE INTO {tabelle} ({','.join(werte)}) VALUES ({','.join('?' * len(werte))})",
              list(werte.values()))


def _wieder_da(z, stand, datei_quellen: list[str], quellen: list[str]) -> bool:
    """Liegt die Datei unverändert wieder an ihrem Platz, und gehört sie noch in den Index? ``stand``: Größe und Zeit
    der Datei beim Aussortieren. Passten sie nicht zum Index (von außen bearbeitet), gilt der Eintrag trotzdem: der
    nächste Indexlauf liest das Bild neu ein und behält Kategorien und Personen von Hand."""
    if _unter(z["pfad"], datei_quellen) and not _unter(z["pfad"], quellen):
        return False  # Bilder-Ordner inzwischen entfernt
    try:
        st = Path(z["pfad"]).stat()
    except OSError:
        return False
    return any(st.st_size == s["groesse"] and abs(st.st_mtime - (s["mtime"] or 0)) <= 2 for s in (z, stand) if s)


def zuruecklegen(db: Datenbank, datei: Path, quellen: list[str]) -> list[int]:
    """Einträge der Bilder wiederherstellen, deren Datei wieder da ist und die nicht im Index stehen. Liefert die
    Bildnummern. Danach müssen Suchtext und Einordnung aufgefrischt werden (Einstellungen womöglich geändert)."""
    if not datei.is_file():
        return []
    erg: list[int] = []
    with closing(sqlite3.connect(datei, timeout=30)) as con:
        con.row_factory = sqlite3.Row
        damals = [r[0] for r in con.execute("SELECT pfad FROM quellen")]
        meta = {r["schluessel"]: r["wert"] for r in con.execute("SELECT * FROM meta")}
        clip_alt = meta.get("clip_kennung") != db.meta("clip_kennung")
        gesicht_alt = meta.get("gesicht_modell") != db.meta("gesicht_modell")
        hat_stand = con.execute("SELECT 1 FROM sqlite_master WHERE name='auf_platte'").fetchone()  # Läufe von früher: nein
        hat_pruefung = con.execute("SELECT 1 FROM sqlite_master WHERE name='dateipruefung'").fetchone()
        con.execute("CREATE INDEX IF NOT EXISTS ix_g ON gesichter(bild_id)")
        con.execute("CREATE INDEX IF NOT EXISTS ix_z ON bild_zusatz(bild_id)")
        con.execute("CREATE INDEX IF NOT EXISTS ix_a ON gesicht_abgelehnt(gesicht_id)")
        personen = {r["id"]: dict(r) for r in con.execute("SELECT * FROM personen")}
        nummer: dict[int, int] = {}  # Person damals -> heute

        ids = [r[0] for r in con.execute("SELECT id FROM bilder ORDER BY id")]
        for start in range(0, len(ids), 200):
            with db.verbindung() as v:
                spalten = {t: {r[1] for r in v.execute(f"PRAGMA table_info({t})")}
                           for t in ("bilder", "gesichter", "personen", "bild_zusatz", "dateipruefung")}

                def person(alt: int | None) -> int | None:
                    """Person von damals: dieselbe, eine gleichnamige (inzwischen neu benannt) oder wieder angelegt."""
                    if alt is None or alt not in personen:
                        return None
                    if alt not in nummer:
                        p, neu = personen[alt], alt
                        if not v.execute("SELECT 1 FROM personen WHERE id=?", (alt,)).fetchone():
                            gleich = " ".join((p["name"] or "").split()).casefold()
                            neu = next((r[0] for r in v.execute("SELECT id, name FROM personen WHERE name IS NOT NULL")
                                        if gleich and " ".join(r[1].split()).casefold() == gleich), None)
                            if neu is None:
                                _einfuegen(v, "personen", p, spalten["personen"])
                                neu = alt
                        nummer[alt] = neu
                    return nummer[alt]

                for i in ids[start:start + 200]:
                    z = dict(con.execute("SELECT * FROM bilder WHERE id=?", (i,)).fetchone())
                    if v.execute("SELECT 1 FROM bilder WHERE pfad=?", (z["pfad"],)).fetchone() \
                            or not _wieder_da(z, hat_stand and con.execute(
                                "SELECT groesse, mtime FROM auf_platte WHERE id=?", (i,)).fetchone(), damals, quellen):
                        continue
                    if v.execute("SELECT 1 FROM bilder WHERE id=?", (i,)).fetchone():
                        # Nummer an ein anderes Bild vergeben (z. B. Index inzwischen aus einer Sicherung wiederhergestellt)
                        z["id"] = neue_nummern(v, "bilder")
                    if clip_alt:
                        z.update(clip=None, schritt_clip=0, beschreibung_lang_vek=None)
                    if gesicht_alt:
                        z["schritt_gesichter"] = 0
                    _einfuegen(v, "bilder", z, spalten["bilder"])
                    for g in con.execute("SELECT * FROM gesichter WHERE bild_id=?", (i,)).fetchall():
                        g = dict(g, bild_id=z["id"], person_id=person(g["person_id"]))
                        alt_nr = g["id"]
                        if v.execute("SELECT 1 FROM gesichter WHERE id=?", (alt_nr,)).fetchone():
                            g["id"] = neue_nummern(v, "gesichter")
                        _einfuegen(v, "gesichter", g, spalten["gesichter"])
                        for a in con.execute("SELECT person_id FROM gesicht_abgelehnt WHERE gesicht_id=?", (alt_nr,)):
                            if person(a[0]) is not None:
                                v.execute("INSERT OR IGNORE INTO gesicht_abgelehnt (gesicht_id, person_id) VALUES (?,?)",
                                          (g["id"], person(a[0])))
                    for t in ("bild_zusatz",) + (("dateipruefung",) if hat_pruefung else ()):
                        for r in con.execute(f"SELECT * FROM {t} WHERE bild_id=?", (i,)).fetchall():
                            _einfuegen(v, t, dict(r, bild_id=z["id"]), spalten[t])
                    erg.append(z["id"])
        if erg:
            with db.verbindung() as v:
                for a, b in con.execute("SELECT a, b FROM personen_verschieden"):
                    a, b = sorted((nummer.get(a, a), nummer.get(b, b)))
                    if a != b and v.execute("SELECT COUNT(*) FROM personen WHERE id IN (?,?)", (a, b)).fetchone()[0] == 2:
                        v.execute("INSERT OR IGNORE INTO personen_verschieden (a, b) VALUES (?,?)", (a, b))
            db.clip_vergessen()
    return erg
