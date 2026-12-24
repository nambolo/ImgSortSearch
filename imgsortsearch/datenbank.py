"""SQLite-Suchindex: Bilder, Gesichter, Personen, Bildvektoren."""
from __future__ import annotations

import errno
import logging
import re
import sqlite3
import threading
import time
import unicodedata
from contextlib import contextmanager
from pathlib import Path

import numpy as np

log = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS bilder (
    id INTEGER PRIMARY KEY,
    pfad TEXT UNIQUE NOT NULL,
    groesse INTEGER, mtime REAL,
    datum TEXT, datum_quelle TEXT,
    hersteller TEXT, modell TEXT, kamera TEXT,
    gps_lat REAL, gps_lon REAL,
    breite INTEGER, hoehe INTEGER,
    schlagwoerter TEXT DEFAULT '',
    kategorie_auto TEXT, sicherheit REAL, gruende TEXT,
    kategorie_manuell TEXT,
    inhalt_arbeit REAL,           -- 0..1 laut Bildanalyse
    textlastig REAL,              -- 0..1: wie sehr das Bild nach Text aussieht
    tags TEXT DEFAULT '',
    ocr_text TEXT,
    beschreibung TEXT, beschreibung_en TEXT,
    anzahl_gesichter INTEGER DEFAULT 0,
    suchtext TEXT DEFAULT '',     -- normalisiert, für die Textsuche
    clip BLOB,
    schritt_clip INTEGER DEFAULT 0,
    schritt_ocr INTEGER DEFAULT 0,
    schritt_gesichter INTEGER DEFAULT 0,
    schritt_beschreibung INTEGER DEFAULT 0,
    fehler TEXT
);
CREATE INDEX IF NOT EXISTS ix_bilder_datum ON bilder(datum);
CREATE TABLE IF NOT EXISTS personen (
    id INTEGER PRIMARY KEY,
    name TEXT
);
CREATE TABLE IF NOT EXISTS gesichter (
    id INTEGER PRIMARY KEY,
    bild_id INTEGER NOT NULL REFERENCES bilder(id) ON DELETE CASCADE,
    x REAL, y REAL, w REAL, h REAL, score REAL,   -- relativ zur Bildgröße (0..1)
    vektor BLOB NOT NULL,
    person_id INTEGER REFERENCES personen(id) ON DELETE SET NULL,
    person_fest INTEGER DEFAULT 0  -- vom Nutzer bestätigt
);
CREATE INDEX IF NOT EXISTS ix_gesichter_bild ON gesichter(bild_id);
CREATE INDEX IF NOT EXISTS ix_gesichter_person ON gesichter(person_id);
CREATE TABLE IF NOT EXISTS textvektoren (
    text TEXT, kennung TEXT, vektor BLOB, PRIMARY KEY (text, kennung)
);
CREATE TABLE IF NOT EXISTS meta (
    schluessel TEXT PRIMARY KEY, wert TEXT
);
-- Zusatzkategorien (schließen sich nicht aus): von Hand gesetzt (an=1) oder entfernt (an=0)
CREATE TABLE IF NOT EXISTS bild_zusatz (
    bild_id INTEGER NOT NULL REFERENCES bilder(id) ON DELETE CASCADE,
    kategorie TEXT NOT NULL,
    an INTEGER NOT NULL,
    PRIMARY KEY (bild_id, kategorie)
);
-- "Nicht diese Person": das Gesicht wird dieser Person nie wieder automatisch zugeordnet
-- "Nein, verschiedene Personen": dieses Paar nie wieder vorschlagen oder automatisch vereinen (a < b)
CREATE TABLE IF NOT EXISTS personen_verschieden (
    a INTEGER NOT NULL REFERENCES personen(id) ON DELETE CASCADE,
    b INTEGER NOT NULL REFERENCES personen(id) ON DELETE CASCADE,
    PRIMARY KEY (a, b)
);
CREATE TABLE IF NOT EXISTS gesicht_abgelehnt (
    gesicht_id INTEGER NOT NULL REFERENCES gesichter(id) ON DELETE CASCADE,
    person_id INTEGER NOT NULL REFERENCES personen(id) ON DELETE CASCADE,
    PRIMARY KEY (gesicht_id, person_id)
);
CREATE TABLE IF NOT EXISTS protokolle (
    id INTEGER PRIMARY KEY,
    datei TEXT, zeit TEXT, beschreibung TEXT, rueckgaengig INTEGER DEFAULT 0
);
"""


# Buchstaben, die Unicode nicht in Grundbuchstabe und Akzent zerlegt: "Lodz", "Tromso" und "Alacati" fanden sonst
# Łódź, Tromsø und Alaçatı nicht (auf einer deutschen Tastatur lassen sie sich nicht tippen)
_SONDERBUCHSTABEN = str.maketrans({"ß": "ss", "ø": "o", "ł": "l", "đ": "d", "ð": "d", "ħ": "h", "ı": "i",
                                   "æ": "ae", "œ": "oe", "þ": "th",
                                   # aus Word oder vom Handy: "O’Brien", "Anna‑Lena" (geschützter Bindestrich)
                                   "’": "'", "‘": "'", "ʼ": "'", "‐": "-", "‑": "-", "–": "-", "—": "-"})


def normalisiere(text: str) -> str:
    """Kleinbuchstaben, Umlaute und Akzente vereinfacht (ä->a, ß->ss, ł->l).

    Hilft auch gegen OCR, die Umlaute oft ohne Punkte erkennt."""
    text = unicodedata.normalize("NFKD", (text or "").lower())
    return "".join(c for c in text if not unicodedata.combining(c)).translate(_SONDERBUCHSTABEN)


_UMLAUT_E = re.compile(r"(?<![aeq])ue|ae|oe")  # nicht in "neue", "Mauer", "Quelle"
_UMLAUTE = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue"})


def ohne_umlaut_e(text: str) -> str:
    """Normalisierter Text mit ae, oe, ue wie vereinfachte Umlaute: "mueller" -> "muller" (so steht Müller im Index)."""
    return _UMLAUT_E.sub(lambda m: m[0][0], text)


def mit_umlaut_e(text: str) -> str:
    """Normalisiert, aber Umlaute ausgeschrieben: "München" -> "muenchen" (so heißen viele Ordner)."""
    return normalisiere(unicodedata.normalize("NFC", text or "").lower().translate(_UMLAUTE))


_OCR_SZ = re.compile(r"(?<=[a-zäöü])B(?=[a-zäöü])")


def _ocr_varianten(text: str | None) -> str:
    """Texterkennung liest ß oft als großes B ("StraBe", "GrüBe"). Dann zusätzlich die Schreibweise
    mit ss aufnehmen, damit die Suche nach "Straße" das Bild findet."""
    if not text:
        return ""
    ersetzt = _OCR_SZ.sub("ss", text)
    return text if ersetzt == text else f"{text} {ersetzt}"


def vektor_zu_blob(v: np.ndarray) -> bytes:
    return np.asarray(v, dtype=np.float16).tobytes()


def blob_zu_vektor(b: bytes) -> np.ndarray:
    return np.frombuffer(b, dtype=np.float16).astype(np.float32)


def blobs_zu_matrix(blobs: list[bytes], dtype=np.float32) -> np.ndarray:
    """Viele gleich lange Vektoren auf einmal umwandeln (viel schneller als einzeln bei 100.000+)."""
    if not blobs:
        return np.zeros((0, 0), dtype=dtype)
    return np.frombuffer(b"".join(blobs), dtype=np.float16).reshape(len(blobs), -1).astype(dtype)


def neue_nummern(con, tabelle: str, anzahl: int = 1) -> int:
    """Erste von ``anzahl`` noch nie vergebenen Nummern für "personen", "gesichter" oder "bilder".

    SQLite vergibt die höchste Nummer nach dem Löschen neu: eine noch offene Ansicht benannte dann eine fremde
    Person oder korrigierte ein fremdes Gesicht, statt "bitte neu laden" zu melden, und eine vor dem Indexlauf
    markierte Auswahl legte fremde Bilder in eine Kategorie."""
    schluessel = f"nummer_{tabelle}"
    r = con.execute("SELECT wert FROM meta WHERE schluessel=?", (schluessel,)).fetchone()
    hoechste = con.execute(f"SELECT COALESCE(MAX(id), 0) FROM {tabelle}").fetchone()[0]
    erste = max(int(r[0]) if r else 0, hoechste) + 1
    con.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (schluessel, str(erste + anzahl - 1)))
    return erste


def ist_beschaedigt(ex: Exception) -> bool:
    """Meldet SQLite eine beschädigte Index-Datei (nicht: gesperrt, Platte voll, schreibgeschützt)?"""
    return isinstance(ex, sqlite3.DatabaseError) and ("malformed" in str(ex) or "not a database" in str(ex))


SCHADEN_TEXT = ("Die Index-Datei ist beschädigt. Deine Bilder sind davon nicht betroffen. Bitte das Programm schließen und "
                "neu starten, dann werden Personennamen und Kategorien aus der Sicherung wiederhergestellt.")

def fehler_text(ex: Exception) -> str:
    """Fehlermeldung für die Oberfläche: die von SQLite und Windows sind englisch und sagen nicht, was zu tun ist."""
    if ist_beschaedigt(ex):
        return SCHADEN_TEXT
    if getattr(ex, "errno", None) == errno.ENOSPC or isinstance(ex, sqlite3.OperationalError) and "is full" in str(ex):
        return "Auf der Festplatte ist kein Platz mehr. Bitte Platz schaffen und es dann noch einmal versuchen."
    if isinstance(ex, sqlite3.OperationalError) and "locked" in str(ex):
        return "Der Index ist gerade beschäftigt. Bitte kurz warten und es dann noch einmal versuchen."
    return str(ex)


KAT = "COALESCE(kategorie_manuell, kategorie_auto, 'Unklar')"
ZAEHL_SPALTEN = f"{KAT}, zusatz, schritt_clip, schritt_lang, fehler IS NULL, beschreibung_lang IS NOT NULL"

# Schmale Indexe für die Oberfläche. Die Zeilen in "bilder" sind breit (Bildvektor, Suchtext, Texterkennung),
# bei 260.000 Bildern rund 1 GB: ohne diese Indexe las jede Filterliste, Zählung, Textsuche, Sortierung
# nach Name und die Karte die ganze Tabelle. Werden beim Start im Hintergrund einmal angelegt.
OBERFLAECHEN_INDEXE = {
    "ix_bilder_kamera": "bilder(kamera)",                       # Filterliste Kameras, Filter Kamera
    "ix_bilder_ort": "bilder(ort_land, ort_stadt)",             # Filterliste Länder/Orte
    "ix_bilder_tags": "bilder(tags)",                           # Filterliste Themen, Filter Thema (Zählen)
    "ix_bilder_suche": "bilder(suchtext)",                      # Textsuche liest nur den Suchtext
    "ix_bilder_name": "bilder(pfad COLLATE NOCASE, id)",        # Sortierung nach Name
    "ix_bilder_kat_datum": f"bilder({KAT}, datum, id)",         # Filter Kategorie, neueste zuerst
    "ix_bilder_unsicher": "bilder(kategorie_manuell IS NOT NULL, sicherheit, datum DESC, id DESC)",
    "ix_bilder_karte": "bilder(datum, gps_lat, gps_lon, ort) WHERE gps_lat IS NOT NULL AND gps_lon IS NOT NULL",
    "ix_bilder_datei": "bilder(groesse, mtime)",                # Kaputte Dateien: Überblick
    "ix_bilder_ort_fuer": "bilder(gps_lat, gps_lon, ort_fuer)",  # Ortsnamen nachtragen (bei jedem Start)
    "ix_bilder_gesichter_offen": "bilder(id) WHERE schritt_gesichter=0 AND fehler IS NULL",
    # Personenliste: Bilder je Person zählen und Titelbild wählen, ohne die Gesichtsvektoren zu lesen
    "ix_gesichter_titel": "gesichter(person_id, ignoriert, person_fest DESC, COALESCE(qualitaet, 0) DESC, "
                          "score DESC, w DESC, bild_id)",
}


class Datenbank:
    def __init__(self, datei: Path):
        self.datei = Path(datei)
        self.stand = 0  # zählt jede Schreibtransaktion: Zwischenergebnisse wissen so, ob sie noch gelten
        self._zahlen = None  # (stand, zusatz, zeitpunkt, dauer, ergebnis)
        self._lokal = threading.local()
        self.beschaedigt = False  # beim Lesen oder Schreiben ist ein Schaden an der Datei aufgefallen
        self.schreib_lock = threading.RLock()
        self._suchtext_laeufe = 0       # große Suchtext-Durchgänge, die gerade laufen
        self._suchtext_merker = False   # für sie steht in meta, dass der Suchtext unvollständig ist
        # je nur ein Durchgang über alle Bilder bzw. Gesichter (Indexlauf und Oberfläche können beides starten)
        self.einordnen_lock = threading.RLock()
        self.gruppieren_lock = threading.Lock()
        try:
            self._schema()
        except BaseException:
            self.schliessen()  # Windows: sonst ließe sich eine beschädigte Datei nicht beiseitelegen
            raise

    def _schema(self) -> None:
        with self.verbindung() as v:
            v.executescript(SCHEMA)
            # ältere Indexe ergänzen, ohne etwas neu analysieren zu müssen
            spalten = {r[1] for r in v.execute("PRAGMA table_info(bilder)")}
            for spalte in ("zusatz_auto", "zusatz"):  # zusatz: wirksame Liste als ",Natur,Familie,"
                if spalte not in spalten:
                    v.execute(f"ALTER TABLE bilder ADD COLUMN {spalte} TEXT DEFAULT ''")
            # Ortsnamen zu den GPS-Daten (ort_fuer: für welche Koordinaten sie berechnet wurden)
            for spalte in ("ort", "ort_name", "ort_stadt", "ort_land", "ort_such", "ort_fuer"):
                if spalte not in spalten:
                    v.execute(f"ALTER TABLE bilder ADD COLUMN {spalte} TEXT")
            # ausführliche Beschreibung (eigener Schritt, lässt sich nachträglich für alle Bilder erzeugen)
            for spalte, typ in (("beschreibung_lang", "TEXT"), ("beschreibung_lang_en", "TEXT"),
                                ("beschreibung_lang_vek", "BLOB"), ("beschreibung_lang_modell", "TEXT"),
                                ("schritt_lang", "INTEGER DEFAULT 0")):
                if spalte not in spalten:
                    v.execute(f"ALTER TABLE bilder ADD COLUMN {spalte} {typ}")
            v.execute("CREATE INDEX IF NOT EXISTS ix_bilder_gps ON bilder(gps_lat, gps_lon)")
            # Zählen für die Statusanzeige nur über diesen schmalen Index statt über die ganze Tabelle
            # (bei 250.000 Bildern sonst rund 1 GB lesen, alle paar Sekunden)
            v.execute(f"CREATE INDEX IF NOT EXISTS ix_bilder_zaehlen ON bilder({ZAEHL_SPALTEN})")
            spalten = {r[1] for r in v.execute("PRAGMA table_info(gesichter)")}
            for spalte, typ in (("qualitaet", "REAL"), ("modell", "TEXT"), ("ignoriert", "INTEGER DEFAULT 0")):
                if spalte not in spalten:  # ignoriert: vom Nutzer als "kein Gesicht" markiert
                    v.execute(f"ALTER TABLE gesichter ADD COLUMN {spalte} {typ}")
            if "fest" not in {r[1] for r in v.execute("PRAGMA table_info(personen)")}:
                # fest: vom Nutzer bearbeitet (benannt, zusammengeführt, korrigiert), wird nie aufgelöst
                v.execute("ALTER TABLE personen ADD COLUMN fest INTEGER DEFAULT 0")
            for tabelle in ("personen", "gesichter", "bilder"):  # ältere Indexe: bisher höchste Nummer festhalten
                neue_nummern(v, tabelle, 0)

    def indexe_anlegen(self) -> list[str]:
        """Fehlende Oberflächen-Indexe anlegen (einmalig, bei 260.000 Bildern je einige Sekunden)."""
        vorhanden = {r[0] for r in self.abfrage("SELECT name FROM sqlite_master WHERE type='index'")}
        neu = []
        for name, definition in OBERFLAECHEN_INDEXE.items():
            if name not in vorhanden:
                with self.verbindung() as v:
                    v.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {definition}")
                neu.append(name)
        return neu

    def _con(self) -> sqlite3.Connection:
        con = getattr(self._lokal, "con", None)
        if con is None:
            con = sqlite3.connect(self.datei, timeout=30, check_same_thread=False)
            try:
                self._einrichten(con)
            except BaseException:
                # sofort schließen: blieb die Verbindung an der Fehlermeldung hängen, ließ sich eine beschädigte Datei
                # unter Windows nicht beiseitelegen, und die Wiederherstellung scheiterte bei jedem Start
                con.close()
                raise
            self._lokal.con = con
        return con

    @staticmethod
    def _einrichten(con: sqlite3.Connection) -> None:
        con.row_factory = sqlite3.Row
        # Python für Windows bringt SQLite mit höchstens 32766 Werten je Abfrage mit, Linux oft mehr: überall
        # dieselbe Grenze, damit Tests eine zu große Abfrage (z. B. 40.000 Bildnummern) auch hier finden
        try:
            grenze = con.getlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER)
            con.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, min(grenze, 32766))
        except (AttributeError, sqlite3.Error):  # getlimit gibt es erst ab Python 3.11
            pass
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA foreign_keys=ON")
        con.execute("PRAGMA synchronous=NORMAL")
        con.execute("PRAGMA journal_size_limit=67108864")  # -wal-Datei nach großen Läufen wieder verkleinern

    def schliessen(self) -> None:
        """Verbindung dieses Threads schließen."""
        con = getattr(self._lokal, "con", None)
        if con is not None:
            self._lokal.con = None
            con.close()

    @staticmethod
    def schaden_datei(datei: Path) -> Path:
        return datei.with_name(datei.name + ".beschaedigt")

    def schaden_merken(self, ex: Exception) -> None:
        """Ist die Datei beschädigt, das für den nächsten Start festhalten (siehe sicherung.index_oeffnen)."""
        if self.beschaedigt or not ist_beschaedigt(ex):
            return
        self.beschaedigt = True
        log.error("Index-Datei beschädigt: %s", ex)
        try:
            self.schaden_datei(self.datei).write_text(str(ex), encoding="utf-8")
        except OSError:
            pass

    @contextmanager
    def verbindung(self):
        try:
            con = self._con()
        except sqlite3.DatabaseError as ex:
            self.schaden_merken(ex)
            raise
        with self.schreib_lock:
            try:
                yield con
                con.commit()
            except Exception as ex:
                self.schaden_merken(ex)
                con.rollback()
                raise
            finally:
                self.stand += 1

    def abfrage(self, sql: str, params=()) -> list[sqlite3.Row]:
        try:
            return self._con().execute(sql, params).fetchall()
        except sqlite3.DatabaseError as ex:
            self.schaden_merken(ex)
            raise

    def eins(self, sql: str, params=()):
        try:
            return self._con().execute(sql, params).fetchone()
        except sqlite3.DatabaseError as ex:
            self.schaden_merken(ex)
            raise

    def zahlen(self, zusatz: list[str], drosseln: bool = False) -> dict:
        """Bilder je Kategorie und offene Schritte für die Statusanzeige, die alle paar Sekunden fragt.
        Gerechnet wird nur neu, wenn seither geschrieben wurde. Mit drosseln (während eines Indexlaufs,
        dauernd Änderungen) höchstens so oft, dass das Zählen selbst kaum Rechenzeit kostet."""
        zusatz = tuple(zusatz)
        jetzt = time.monotonic()
        alt = self._zahlen
        if alt and alt[1] == zusatz and (alt[0] == self.stand or (drosseln and jetzt - alt[2] < max(2.0, 20 * alt[3]))):
            return alt[4]
        stand = self.stand
        spalten = "".join(f", SUM(instr(zusatz, ?) > 0) AS z{i}" for i in range(len(zusatz)))
        zeilen = self.abfrage(
            f"SELECT {KAT} AS k, COUNT(*) AS n, SUM(schritt_clip=0 AND fehler IS NULL) AS offen, "
            "SUM(schritt_lang=0 AND schritt_clip=1 AND fehler IS NULL) AS offen_lang, "
            f"SUM(beschreibung_lang IS NOT NULL) AS lang{spalten} FROM bilder INDEXED BY ix_bilder_zaehlen GROUP BY k",
            tuple(f",{k}," for k in zusatz))
        kategorien = {r["k"]: r["n"] for r in zeilen}
        erg = {"kategorien": kategorien, "gesamt": sum(kategorien.values()),
               "offen": sum(r["offen"] for r in zeilen), "offen_lang": sum(r["offen_lang"] for r in zeilen),
               "lang_fertig": sum(r["lang"] for r in zeilen)}
        for i, k in enumerate(zusatz):  # Zusatzkategorien zählen extra, ein Bild kann in mehreren sein
            kategorien[k] = sum(r[f"z{i}"] for r in zeilen)
        self._zahlen = (stand, zusatz, jetzt, time.monotonic() - jetzt, erg)
        return erg

    def meta(self, schluessel: str) -> str | None:
        r = self.eins("SELECT wert FROM meta WHERE schluessel=?", (schluessel,))
        return r["wert"] if r else None

    def meta_setzen(self, schluessel: str, wert: str) -> None:
        with self.verbindung() as v:
            v.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (schluessel, wert))

    # ---------------------------------------------------------- Suchtext

    def suchtext_aktualisieren(self, bild_id: int) -> None:
        self.suchtext_aktualisieren_viele([bild_id])

    def suchtext_aktualisieren_viele(self, bild_ids) -> None:
        """Suchtext für mehrere Bilder in einem Rutsch neu bilden (schnell auch für 10.000+ Bilder).

        Am besten noch im ``with db.verbindung()`` der Änderung aufrufen: dann werden beide zusammen gespeichert. Wurde
        das Programm dazwischen geschlossen, galt der Schritt als erledigt, und erkannter Text oder Beschreibung waren
        in der Suche nie zu finden."""
        bild_ids = sorted({int(i) for i in bild_ids if i is not None})
        if len(bild_ids) <= 500:
            if bild_ids:
                self._suchtext_stapel(bild_ids)
            return
        # Bei vielen Bildern dauert es. Wird das Programm mittendrin geschlossen, blieben Orte, Namen und Themen der
        # übrigen dauerhaft unauffindbar: solange festhalten, dass der Suchtext beim nächsten Start neu zu bilden ist
        with self.schreib_lock:
            self._suchtext_laeufe += 1
            if self.meta("suchtext_stand") == self.SUCHTEXT_STAND:
                self.meta_setzen("suchtext_stand", "unvollständig")
                self._suchtext_merker = True
        try:
            for start in range(0, len(bild_ids), 500):
                self._suchtext_stapel(bild_ids[start:start + 500])
        except BaseException:
            with self.schreib_lock:
                self._suchtext_laeufe -= 1
                self._suchtext_merker = False  # Eintrag in meta bleibt stehen
            raise
        with self.schreib_lock:
            self._suchtext_laeufe -= 1
            if self._suchtext_merker and not self._suchtext_laeufe:
                self.meta_setzen("suchtext_stand", self.SUCHTEXT_STAND)
                self._suchtext_merker = False

    def _suchtext_stapel(self, teil: list[int]) -> None:
        # Lesen und Schreiben unter einer Sperre: sonst schreibt der Indexlauf einen Suchtext mit dem alten
        # Namen zurück, wenn dazwischen eine Person umbenannt wurde
        with self.schreib_lock:
            platz = ",".join("?" * len(teil))
            personen: dict[int, list[str]] = {}
            for p in self.abfrage(
                    "SELECT DISTINCT g.bild_id, p.name FROM gesichter g JOIN personen p ON p.id=g.person_id "
                    f"WHERE g.bild_id IN ({platz}) AND p.name IS NOT NULL ORDER BY p.name", teil):
                personen.setdefault(p["bild_id"], []).append(p["name"])
            updates = []
            # Nullzeichen (manche Kameras füllen damit auf) ersetzen: SQLite vergleicht bei LIKE nur bis dorthin,
            # Themen, Namen und erkannter Text dahinter wären nicht zu finden
            for r in self.abfrage("SELECT id, pfad, kamera, hersteller, modell, tags, ocr_text, schlagwoerter, beschreibung, "
                                  f"beschreibung_en, beschreibung_lang, beschreibung_lang_en, zusatz, ort_such FROM bilder WHERE id IN ({platz})", teil):
                # Hersteller und Modell wie in den Metadaten ("Samsung", "SM-A546B"): der Kurzname der Kamera
                # ("SMA546B") enthält den Hersteller oft nicht
                teile = [r["pfad"], r["kamera"], r["hersteller"], r["modell"], r["tags"], _ocr_varianten(r["ocr_text"]), r["schlagwoerter"], r["beschreibung"],
                         r["beschreibung_en"], " ".join(personen.get(r["id"], [])), (r["zusatz"] or "").replace(",", " "),
                         r["ort_such"], r["beschreibung_lang"], r["beschreibung_lang_en"]]
                updates.append((normalisiere(" ".join(t or "" for t in teile)).replace("\0", " "), r["id"]))
            with self.verbindung() as v:
                v.executemany("UPDATE bilder SET suchtext=? WHERE id=?", updates)

    def zuruecksetzen(self, merken: dict[str, str] | None = None) -> int:
        """Alle Bilder, Gesichter und Personen löschen. Protokolle (für Rückgängig) bleiben.
        ``merken``: Werte für meta, die im selben Zug gespeichert werden."""
        n = self.eins("SELECT COUNT(*) FROM bilder")[0]
        with self.verbindung() as v:
            for tabelle in ("personen_verschieden", "gesicht_abgelehnt", "bild_zusatz", "gesichter", "personen", "bilder"):
                v.execute(f"DELETE FROM {tabelle}")
            v.execute("DELETE FROM meta WHERE schluessel NOT IN ('gesicht_modell', 'clip_kennung', 'suchtext_stand', 'daten_ordner', "
                      "'nummer_personen', 'nummer_gesichter', 'nummer_bilder')")
            v.executemany("INSERT OR REPLACE INTO meta VALUES (?,?)", (merken or {}).items())
        self.clip_vergessen()
        with self.schreib_lock:
            con = self._con()
            try:
                con.execute("VACUUM")  # Platz auf der Festplatte wieder freigeben
                # die verkleinerte Fassung steht zuerst nur in der -wal-Datei: ohne dies blieben beide Dateien
                # bis zum Programmende so groß wie vorher
                con.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
            except sqlite3.Error as ex:  # z. B. Platte voll: der Index ist trotzdem schon leer
                log.warning("Speicherplatz des Index nicht freigegeben: %s", ex)
            self.stand += 1
        return n

    # erhöhen, wenn sich der Aufbau des Suchtexts ändert (2: ß-Varianten aus der Texterkennung,
    # 3: Hersteller und Modell der Kamera, 4: ł, ø, ı ... vereinfacht, 5: typografische Apostrophe und Bindestriche,
    # 6: durch ein Programmende mitten im Indexlauf veraltete einmal nachholen)
    SUCHTEXT_STAND = "6"

    def suchtext_auffrischen(self) -> int:
        """Suchtext aller Bilder einmal neu bilden, wenn er mit einer älteren Version erstellt wurde."""
        if self.meta("suchtext_stand") == self.SUCHTEXT_STAND:
            return 0
        ids = [r["id"] for r in self.abfrage("SELECT id FROM bilder")]
        self.suchtext_aktualisieren_viele(ids)
        self.meta_setzen("suchtext_stand", self.SUCHTEXT_STAND)
        return len(ids)

    # ---------------------------------------------------------- Zusatzkategorien

    def zusatz_aktualisieren(self, gueltig, bild_ids=None) -> list[int]:
        """Wirksame Zusatzkategorien neu bilden: automatische plus von Hand gesetzte, minus von Hand
        entfernte, nur solche, die es (noch) als Zusatzkategorie gibt. Ohne ``bild_ids``: alle Bilder. Liefert die geänderten."""
        with self.schreib_lock:  # sonst ginge eine Zuordnung von Hand zwischen Lesen und Schreiben verloren
            return self._zusatz_aktualisieren(list(dict.fromkeys(gueltig)), bild_ids)

    def _zusatz_aktualisieren(self, gueltig: list[str], bild_ids) -> list[int]:
        if bild_ids is None:
            zeilen = self.abfrage("SELECT id, zusatz_auto, zusatz FROM bilder")
            hand_zeilen = self.abfrage("SELECT bild_id, kategorie, an FROM bild_zusatz")
        else:
            ids = sorted({int(i) for i in bild_ids})
            zeilen, hand_zeilen = [], []
            for start in range(0, len(ids), 500):
                teil = ids[start:start + 500]
                platz = ",".join("?" * len(teil))
                zeilen += self.abfrage(f"SELECT id, zusatz_auto, zusatz FROM bilder WHERE id IN ({platz})", teil)
                hand_zeilen += self.abfrage(
                    f"SELECT bild_id, kategorie, an FROM bild_zusatz WHERE bild_id IN ({platz})", teil)
        hand: dict[int, dict[str, int]] = {}
        for h in hand_zeilen:
            hand.setdefault(h["bild_id"], {})[h["kategorie"]] = h["an"]
        updates = []
        for r in zeilen:
            auto = {k.strip() for k in (r["zusatz_auto"] or "").split(",") if k.strip()}
            eigen = hand.get(r["id"], {})
            wirksam = [k for k in gueltig if (k in auto or eigen.get(k) == 1) and eigen.get(k) != 0]
            neu = "," + ",".join(wirksam) + "," if wirksam else ""
            if neu != (r["zusatz"] or ""):
                updates.append((neu, r["id"]))
        if updates:
            with self.verbindung() as v:
                v.executemany("UPDATE bilder SET zusatz=? WHERE id=?", updates)
                self.suchtext_aktualisieren_viele(i for _, i in updates)
        return [i for _, i in updates]

    def zusatz_setzen(self, bild_ids, kategorie: str, an: bool | None, gueltig) -> None:
        """Von Hand: an=True hinzufügen, False entfernen, None wieder automatisch."""
        ids = [int(i) for i in bild_ids]
        with self.verbindung() as v:
            if an is None:
                v.executemany("DELETE FROM bild_zusatz WHERE bild_id=? AND kategorie=?", [(i, kategorie) for i in ids])
            else:
                # nur Bilder, die es noch gibt: ein inzwischen entferntes ließ sonst die ganze Änderung scheitern
                v.executemany("INSERT OR REPLACE INTO bild_zusatz (bild_id, kategorie, an) "
                              "SELECT id, ?, ? FROM bilder WHERE id=?", [(kategorie, int(an), i) for i in ids])
        self.zusatz_aktualisieren(gueltig, ids)

    # ---------------------------------------------------------- Vektoren

    def clip_vergessen(self) -> None:
        """Bildvektoren haben sich geändert: die zwischengespeicherte Matrix beim nächsten Mal neu laden."""
        self._clip_stand = getattr(self, "_clip_stand", 0) + 1

    def clip_matrix(self, halb: bool = False) -> tuple[np.ndarray, np.ndarray]:
        """(ids, Matrix N x D) aller Bilder mit Bildvektor.

        Wird im Speicher gehalten (als float16, rund 180 MB bei 180.000 Bildern), bis sich Bildvektoren
        ändern: früher wurde sie bei jeder Suche neu aus der Datenbank gelesen (über eine Sekunde).
        ``halb``: float16 zurückgeben (nicht kopieren, für eigene blockweise Rechnungen)."""
        stand = getattr(self, "_clip_stand", 0)
        cache = getattr(self, "_clip_cache", None)
        if cache is None or cache[0] != stand:
            ids, blobs = [], []
            try:
                for z in self._con().execute("SELECT id, clip FROM bilder WHERE clip IS NOT NULL"):
                    ids.append(z[0])
                    blobs.append(z[1])
            except sqlite3.DatabaseError as ex:
                self.schaden_merken(ex)  # die Bildvektoren sind der größte Teil des Index: hier fällt ein Schaden zuerst auf
                raise
            laengen = {len(b) for b in blobs}
            if len(laengen) > 1:  # gemischte Modelle (Wechsel läuft gerade): nur die häufigste Länge
                haeufig = max(laengen, key=[len(b) for b in blobs].count)
                ids, blobs = zip(*[(i, b) for i, b in zip(ids, blobs) if len(b) == haeufig]) if blobs else ([], [])
            ids = np.array(ids, dtype=np.int64)
            mat = blobs_zu_matrix(list(blobs), dtype=np.float16) if len(ids) else np.zeros((0, 1), dtype=np.float16)
            # früher auf der Grafikkarte falsch gerechnete Vektoren (NaN) auslassen: ein einziger machte den besten
            # Wert der Suche zu NaN, und die Grenze "nahe am besten Treffer" galt dann nicht mehr
            gut = np.ones(len(ids), dtype=bool)
            for a in range(0, len(ids), 20000):
                gut[a:a + 20000] = np.isfinite(mat[a:a + 20000]).all(axis=1)
            if not gut.all():
                ids, mat = ids[gut], mat[gut]
            mat.setflags(write=False)
            cache = self._clip_cache = (stand, ids, mat)
        _, ids, mat = cache
        return ids, (mat if halb else mat.astype(np.float32))

    def clip_aehnlichkeit(self, v: np.ndarray, ids_filter=None) -> tuple[np.ndarray, np.ndarray]:
        """(ids, Kosinus-artige Ähnlichkeit mat @ v) für alle Bilder mit Bildvektor, blockweise gerechnet."""
        ids, mat = self.clip_matrix(halb=True)
        if not len(ids) or mat.shape[1] != v.shape[0]:
            return np.zeros(0, dtype=np.int64), np.zeros(0, dtype=np.float32)
        if ids_filter is not None:
            maske = np.isin(ids, np.fromiter(ids_filter, dtype=np.int64))
            ids, mat = ids[maske], mat[maske]
        v = np.asarray(v, dtype=np.float32)
        sims = np.empty(len(ids), dtype=np.float32)
        for a in range(0, len(ids), 20000):
            sims[a:a + 20000] = mat[a:a + 20000].astype(np.float32) @ v
        return ids, sims

    def beschreibung_matrix(self) -> tuple[np.ndarray, np.ndarray]:
        """(bild_ids, Matrix) der Satzvektoren der ausführlichen Beschreibungen, eine Zeile je Satz.
        Bleibt im Speicher, bis in den Index geschrieben wurde (vorher bei jeder Suche neu gelesen)."""
        cache = getattr(self, "_beschreibung_cache", None)
        if cache is not None and cache[0] == self.stand:
            return cache[1]
        stand = self.stand
        erg = self._beschreibung_matrix_lesen()
        self._beschreibung_cache = (stand, erg)
        return erg

    def _beschreibung_matrix_lesen(self) -> tuple[np.ndarray, np.ndarray]:
        ids, teile = [], []
        for z in self.abfrage("SELECT id, beschreibung_lang_vek FROM bilder WHERE beschreibung_lang_vek IS NOT NULL"):
            v = blob_zu_vektor(z["beschreibung_lang_vek"])
            n = int(v[0]) if len(v) and np.isfinite(v[0]) else 0  # erster Wert: Zahl der Sätze
            if n <= 0 or (len(v) - 1) % n:
                continue
            if not np.isfinite(v).all():  # falsch gerechnet: machte den Durchschnitt aller Sätze unbrauchbar
                continue
            teile.append(v[1:].reshape(n, -1))
            ids += [z["id"]] * n
        if not teile or len({t.shape[1] for t in teile}) != 1:
            return np.zeros(0, dtype=np.int64), np.zeros((0, 1), dtype=np.float32)
        return np.array(ids, dtype=np.int64), np.concatenate(teile)

    def textvektoren(self, texte: list[str], kennung: str, clip=None) -> np.ndarray | None:
        """Textvektoren aus dem Zwischenspeicher, fehlende über ``clip`` berechnen.
        Ohne geladenes Modell und mit fehlenden Texten wird None geliefert."""
        vorhanden = {}
        for i in range(0, len(texte), 500):
            teil = texte[i:i + 500]
            zeilen = self.abfrage(
                f"SELECT text, vektor FROM textvektoren WHERE kennung=? AND text IN ({','.join('?' * len(teil))})",
                (kennung, *teil))
            for z in zeilen:
                vek = blob_zu_vektor(z["vektor"])
                if np.isfinite(vek).all():  # früher auch falsch gerechnete (NaN) gespeichert: neu berechnen
                    vorhanden[z["text"]] = vek
        fehlend = [t for t in texte if t not in vorhanden]
        if fehlend:
            if clip is None:
                return None
            neu = clip.texte(fehlend)
            with self.verbindung() as v:
                v.executemany("INSERT OR REPLACE INTO textvektoren VALUES (?,?,?)",
                              [(t, kennung, vektor_zu_blob(x)) for t, x in zip(fehlend, neu)])
            vorhanden.update(dict(zip(fehlend, neu.astype(np.float32))))
        return np.stack([vorhanden[t] for t in texte])

    def gesicht_matrix(self, modell: str | None = None) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """(gesicht_ids, bild_ids, Matrix N x D) aller echten Gesichter des angegebenen Modells."""
        bed, par = "ignoriert=0", []
        if modell is not None:
            bed += " AND modell=?"
            par.append(modell)
        zeilen = self.abfrage(f"SELECT id, bild_id, vektor FROM gesichter WHERE {bed}", par)
        if not zeilen:
            return (np.zeros(0, dtype=np.int64),) * 2 + (np.zeros((0, 0), dtype=np.float32),)
        return (np.array([z["id"] for z in zeilen], dtype=np.int64),
                np.array([z["bild_id"] for z in zeilen], dtype=np.int64),
                blobs_zu_matrix([z["vektor"] for z in zeilen]))


def saetze_zu_blob(mat: np.ndarray) -> bytes:
    """Mehrere Satzvektoren in einem Feld: zuerst die Anzahl, dann die Vektoren."""
    mat = np.asarray(mat, dtype=np.float32)
    return vektor_zu_blob(np.concatenate([[float(len(mat))], mat.reshape(-1)]))
