"""Automatische Sicherung dessen, was sich nicht neu berechnen lässt, und Wiederherstellung nach einem Schaden.

Der Index (oft über 1 GB) entsteht aus den Bildern jederzeit neu. Verloren wären bei einer beschädigten Index-Datei
nur die Eingaben von Hand: Personennamen und Korrekturen, Kategorien, "Ist in Ordnung" und die Liste der Läufe für
Rückgängig. Nur diese Zeilen stehen, mit ihren Nummern unverändert, in ``sicherung/handdaten.sqlite`` (wenige MB).

Wiederhergestellt wird beim Start in einen neuen, sonst leeren Index. Die Bilder darin sind als ``WIEDERHERGESTELLT``
markiert, der nächste Indexlauf liest sie ein; die Gesichter bekommen dabei ihre Personen über die Stelle im Bild
zurück (personen.uebernahme_finden).

Dazu kommen die Pfade einsortierter Bilder: im Zielordner nimmt der Indexlauf nichts Unbekanntes auf, ohne sie fehlten
alle verschobenen Bilder nach der Wiederherstellung für immer in der Suche.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import sqlite3
import threading
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path

from . import dateipruefung
from .datenbank import Datenbank, fehler_text, ist_beschaedigt, neue_nummern

log = logging.getLogger(__name__)

WIEDERHERGESTELLT = "Wiederhergestellt, wird beim nächsten Indexlauf eingelesen"  # steht in bilder.fehler
ABSTAND = 120.0          # Sekunden zwischen zwei Sicherungen
ALTE_BEHALTEN = 7        # frühere Stände (einer je Tag)
# Automatisch zugeordnete Gesichter je Person: so viele der besten genügen, um die übrigen wiederzuerkennen.
# Vom Nutzer bestätigte, abgelehnte und "kein Gesicht" kommen immer alle mit.
GESICHTER_JE_PERSON = 300
# So viele Nummern nach der Wiederherstellung überspringen: seit der Sicherung vergebene stehen noch in Protokollen und
# in den aufgehobenen Einträgen aussortierter Bilder (ausgetragen.py). Bekam sie eine andere Person, holte Rückgängig
# deren Gesichter unter falschem Namen zurück
NUMMERN_LUECKE = 1_000_000
TABELLEN = ("bilder", "personen", "gesichter", "bild_zusatz", "personen_verschieden", "gesicht_abgelehnt",
            "dateipruefung", "protokolle", "meta")

_GESICHTER = f"""
CREATE TABLE gesichter AS SELECT * FROM q.gesichter WHERE id IN (
    SELECT id FROM q.gesichter WHERE person_fest=1 OR ignoriert=1
    UNION SELECT gesicht_id FROM q.gesicht_abgelehnt
    UNION SELECT id FROM (
        SELECT g.id, ROW_NUMBER() OVER (PARTITION BY g.person_id ORDER BY COALESCE(g.qualitaet, 0) DESC, g.id) AS rang
        FROM q.gesichter g JOIN q.personen p ON p.id=g.person_id
        WHERE (p.name IS NOT NULL OR p.fest=1) AND g.ignoriert=0 AND g.person_fest=0)
    WHERE rang <= {GESICHTER_JE_PERSON})"""
_PERSONEN = """
CREATE TABLE personen AS SELECT * FROM q.personen WHERE name IS NOT NULL OR fest=1 OR id IN (
    SELECT person_id FROM gesichter UNION SELECT person_id FROM gesicht_abgelehnt
    UNION SELECT a FROM personen_verschieden UNION SELECT b FROM personen_verschieden)"""
# (… IS NOT NULL)=1: so nimmt SQLite den schmalen Index ix_bilder_unsicher, statt die ganze Tabelle zu lesen
_BILDER = """
CREATE TABLE bilder AS SELECT id, pfad, groesse, mtime, kategorie_manuell FROM q.bilder WHERE id IN (
    SELECT id FROM q.bilder WHERE (kategorie_manuell IS NOT NULL)=1
    UNION SELECT bild_id FROM bild_zusatz UNION SELECT bild_id FROM gesichter
    UNION SELECT bild_id FROM dateipruefung UNION SELECT id FROM einsortiert)"""


class Sicherung:
    def __init__(self, ordner: Path, einstellungen=None):
        self.ordner = Path(ordner) / "sicherung"
        self.e = einstellungen    # für die Bilder-Ordner und den Zielordner
        self.datei = self.ordner / "handdaten.sqlite"
        self.fehler = ""          # warum die letzte Sicherung nicht klappte (für die Einstellungen)
        self.zaehler = 0          # steigt mit jeder Sicherung, auch einer gescheiterten (für die Oberfläche)
        self._stand = None        # db.stand der letzten Sicherung
        self._naechste = 0.0
        self._lock = threading.Lock()

    # ------------------------------------------------------------ Sichern

    def _ordner(self) -> tuple[list[str], str]:
        """(Bilder-Ordner, Zielordner beim Sortieren)"""
        if self.e is None:
            return [], ""
        ziel = str((self.e.get("sortieren") or {}).get("ziel") or "").strip()
        return [str(Path(q)) for q in self.e.get("quellen") or []], str(Path(ziel)) if ziel else ""

    def _einsortierte(self, con: sqlite3.Connection) -> list[tuple[int]]:
        """Bilder, die kein Indexlauf von selbst wiederfände: außerhalb der Bilder-Ordner oder im Zielordner."""
        quellen, ziel = self._ordner()
        if not quellen:
            return []
        def anfang(ordner):
            return tuple(os.path.normcase(o).rstrip("\\/") + t for o in ordner for t in (os.sep, "/"))
        innen, im_ziel = anfang(quellen), anfang([ziel] if ziel else [])
        return [(i,) for i, pfad in con.execute("SELECT id, pfad FROM q.bilder")
                if not (p := os.path.normcase(pfad)).startswith(innen) or p.startswith(im_ziel)]

    def sichern(self, index: Path) -> dict:
        """Eingaben aus dem Index in eine neue Datei schreiben und erst dann die bisherige ersetzen."""
        with self._lock:
            self.ordner.mkdir(parents=True, exist_ok=True)
            tmp = self.ordner / "handdaten.tmp"
            tmp.unlink(missing_ok=True)
            with closing(sqlite3.connect(tmp, timeout=30, isolation_level=None)) as con:
                con.execute("ATTACH ? AS q", (str(index),))
                con.execute("BEGIN")  # ein Stand für alle Tabellen, auch wenn gerade ein Indexlauf schreibt
                con.execute("CREATE TABLE bild_zusatz AS SELECT * FROM q.bild_zusatz")
                con.execute("CREATE TABLE personen_verschieden AS SELECT * FROM q.personen_verschieden")
                con.execute("CREATE TABLE gesicht_abgelehnt AS SELECT * FROM q.gesicht_abgelehnt")
                con.execute("CREATE TABLE protokolle AS SELECT * FROM q.protokolle")
                con.execute("CREATE TABLE meta AS SELECT * FROM q.meta WHERE schluessel IN "
                            "('daten_ordner', 'nummer_personen', 'nummer_gesichter', 'nummer_bilder', 'einsortiert_offen')")
                if con.execute("SELECT 1 FROM q.sqlite_master WHERE name='dateipruefung'").fetchone():
                    con.execute("CREATE TABLE dateipruefung AS SELECT * FROM q.dateipruefung WHERE befund='ok_manuell'")
                else:
                    con.execute("CREATE TABLE dateipruefung (bild_id INTEGER)")
                con.execute("CREATE TEMP TABLE einsortiert (id INTEGER PRIMARY KEY)")
                con.executemany("INSERT INTO einsortiert VALUES (?)", self._einsortierte(con))
                con.execute(_GESICHTER)
                con.execute(_PERSONEN)
                con.execute(_BILDER)
                info = {"zeit": datetime.now().isoformat(timespec="seconds"),
                        "personen": con.execute("SELECT COUNT(*) FROM personen WHERE name IS NOT NULL").fetchone()[0],
                        "bilder": con.execute("SELECT COUNT(*) FROM (SELECT id FROM bilder WHERE kategorie_manuell IS "
                                              "NOT NULL UNION SELECT bild_id FROM bild_zusatz)").fetchone()[0],
                        "zeilen": sum(con.execute(f"SELECT COUNT(*) FROM main.{t}").fetchone()[0]
                                      for t in TABELLEN if t != "meta")}
                con.execute("CREATE TABLE info AS SELECT ? AS wert", (json.dumps(info),))
                con.execute("COMMIT")
            with open(tmp, "rb+") as f:
                os.fsync(f.fileno())
            self._alten_stand_behalten(info)
            _ersetzen(tmp, self.datei)
            return info

    def _alten_stand_behalten(self, neu: dict) -> None:
        """Den bisherigen Stand aufheben, wenn er von einem früheren Tag ist oder auf einmal viel weniger da ist
        (Index zurückgesetzt, Personen versehentlich zusammengeführt)."""
        alt = self._info(self.datei)
        if not alt:
            return
        def menge(i):
            return i["personen"] + i["bilder"]
        if alt["zeit"][:10] != neu["zeit"][:10] or menge(neu) * 2 < menge(alt):
            zeit = alt["zeit"].replace("-", "").replace(":", "").replace("T", "-")
            shutil.copy2(self.datei, self.ordner / f"handdaten-{zeit}.sqlite")
            for p in self._alte()[ALTE_BEHALTEN:]:
                p.unlink(missing_ok=True)

    def _alte(self) -> list[Path]:
        return sorted(self.ordner.glob("handdaten-*.sqlite"), reverse=True)  # neueste zuerst (Zeit im Namen)

    @staticmethod
    def _info(datei: Path) -> dict | None:
        """Angaben zu einer Sicherung; None, wenn sie fehlt oder selbst beschädigt ist."""
        if not datei.is_file():
            return None
        try:
            with closing(sqlite3.connect(datei, timeout=30)) as con:
                if con.execute("PRAGMA quick_check(1)").fetchone()[0] != "ok":
                    return None
                return json.loads(con.execute("SELECT wert FROM info").fetchone()[0])
        except (sqlite3.Error, ValueError, TypeError):
            return None

    def neueste(self) -> tuple[Path, dict] | None:
        for p in [self.datei, *self._alte()]:
            info = self._info(p)
            if info:
                return p, info
        return None

    def bei_bedarf(self, db: Datenbank, sofort: bool = False) -> bool:
        """Sichern, wenn seit dem letzten Mal in den Index geschrieben wurde. Aus einem beschädigten Index nie: die
        Sicherung davor ist dann die bessere."""
        stand = (db.stand, self._ordner())
        if stand == self._stand or db.beschaedigt or (not sofort and time.monotonic() < self._naechste):
            return False
        beginn = time.monotonic()
        try:
            self.sichern(db.datei)
            self._stand, self.fehler = stand, ""
            return True
        except (sqlite3.Error, OSError) as ex:
            db.schaden_merken(ex)
            if not self.fehler:  # z. B. Platte voll: nicht alle zwei Minuten ins Log
                log.warning("Sicherung der Personen und Kategorien fehlgeschlagen: %s", ex)
            self.fehler = fehler_text(ex)
            return False
        finally:
            self.zaehler += 1
            ende = time.monotonic()
            self._naechste = ende + max(ABSTAND, 50 * (ende - beginn))  # höchstens 2 % der Zeit

    def laufend(self, db: Datenbank, stop: threading.Event) -> None:
        while not stop.wait(15):
            try:
                self.bei_bedarf(db)
            except Exception:
                log.exception("Automatische Sicherung")


# ---------------------------------------------------------------- Wiederherstellen

def _ersetzen(quelle: Path, ziel: Path) -> None:
    for versuch in range(20):
        try:
            os.replace(quelle, ziel)
            return
        except PermissionError:  # Windows: Virenscanner oder Datensicherung liest die Datei gerade
            if versuch == 19:
                raise
            time.sleep(0.1)


def _heil(index: Path) -> bool | None:
    """None: ließ sich nicht prüfen (Datei gesperrt, Laufwerk meldet Fehler)."""
    try:
        with closing(sqlite3.connect(index, timeout=30)) as con:
            return con.execute("PRAGMA integrity_check(1)").fetchone()[0] == "ok"
    except sqlite3.Error as ex:
        return False if ist_beschaedigt(ex) else None


def _fehlt(index: Path) -> bool:
    """Keine Index-Datei, oder eine leere (0 Byte nach einem Stromausfall): SQLite legte still einen neuen Index an.
    Auch, wenn nach einem Absturz noch die -wal-Datei daneben liegt: ohne Index-Datei wirft SQLite sie weg."""
    return not index.exists() or not index.stat().st_size


def index_oeffnen(ordner: Path, einstellungen=None) -> tuple[Datenbank, Sicherung]:
    """Index öffnen. Ist er beschädigt oder verschwunden, einen neuen mit den gesicherten Eingaben anlegen."""
    index = Path(ordner) / "index.sqlite"
    sicherung = Sicherung(ordner, einstellungen)
    merker = Datenbank.schaden_datei(index)
    if _fehlt(index):
        stand = sicherung.neueste()
        # sonst: allererster Start. Nichts von Hand eingegeben, aber seit der Sicherung sortiert: der Lauf muss nachgetragen
        # werden, sonst ließe er sich nicht mehr zurücknehmen
        kaputt = bool(stand and (stand[1]["zeilen"] or any((Path(ordner) / "protokolle").glob("*.jsonl"))))
    else:
        kaputt = False
        if merker.exists():  # beim letzten Mal ist ein Schaden aufgefallen: jetzt ganz prüfen
            log.warning("Index-Datei wird geprüft, beim letzten Mal gab es Lesefehler")
            heil = _heil(index)
            kaputt = heil is False
            if heil:  # nicht geprüft: der Merker bleibt, sonst geriete der Schaden in Vergessenheit
                merker.unlink(missing_ok=True)
    fehler = None
    if not kaputt:
        try:
            return Datenbank(index), sicherung
        except sqlite3.DatabaseError as ex:
            if not ist_beschaedigt(ex):
                raise
            fehler = ex
    if not sicherung.neueste():
        # noch nie gesichert (Schaden älter als diese Programmversion): was sich lesen lässt, aus dem Index holen
        try:
            # ohne Einstellungen, also ohne die einsortierten Bilder: je weniger gelesen wird, desto eher klappt es. Sie
            # stehen auch in den Protokollen
            Sicherung(ordner).sichern(index)
        except (sqlite3.Error, OSError) as ex:
            log.warning("Aus der beschädigten Index-Datei ließ sich nichts retten: %s", ex)
            if fehler:
                raise fehler
            return Datenbank(index), sicherung  # so weit benutzen, wie es noch geht
    _wiederherstellen(index, sicherung)
    return Datenbank(index), sicherung


def _wiederherstellen(index: Path, sicherung: Sicherung) -> None:
    stand, info = sicherung.neueste()
    log.warning("Index-Datei beschädigt oder verschwunden, stelle Personen und Kategorien vom %s wieder her", info["zeit"])
    # Erst den neuen Index fertig machen, dann tauschen: nach einem Abbruch beginnt der nächste Start von vorn
    neu = index.with_name("neuer-index.sqlite")
    for p in index.parent.glob("neuer-index.sqlite*"):
        p.unlink()
    db = Datenbank(neu)
    try:
        dateipruefung.schema(db)
        _einspielen(db, stand, info)
        _abgebrochene_vervollstaendigen(index.parent / "protokolle")
        _laeufe_nachtragen(db, index.parent / "protokolle", info["zeit"])
        try:
            _pfade_nachfuehren(db, index.parent / "protokolle", info["zeit"])
        except Exception:  # Zugabe: daran darf die Wiederherstellung nicht scheitern
            log.exception("Pfade verschobener Bilder nicht nachgeführt")
        db.abfrage("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        db.schliessen()
    # Vorschaubilder und Dubletten gehören zu den alten Bildnummern
    for name in ("vorschau", "gesichter"):
        shutil.rmtree(index.parent / name, ignore_errors=True)
    (index.parent / "dubletten-ergebnis.json").unlink(missing_ok=True)
    alte = [p for p in index.parent.glob("index.sqlite*") if p.is_file()]
    if alte:
        ablage = index.parent / f"index-defekt-{datetime.now():%Y%m%d-%H%M%S}"
        ablage.mkdir(exist_ok=True)
        # die Index-Datei zuerst: nach einem Abbruch mittendrin fehlt sie, und der nächste Start beginnt von vorn. Blieb
        # sie als letzte liegen, war der Merker für den Schaden schon weg, und sie galt wieder als heil
        for p in sorted(alte, key=lambda p: p.name != index.name):
            _ersetzen(p, ablage / p.name)
    _ersetzen(neu, index)


def _abgebrochene_vervollstaendigen(ordner: Path) -> None:
    """Endete das Programm mitten in einem Lauf, fehlt dessen letzter Schritt im Protokoll (absturz.py). Erst nachtragen, dann
    die Protokolle auswerten: das zuletzt verschobene Bild fehlte sonst für immer in der Suche."""
    from . import absturz  # erst hier: lädt vieles nach
    for datei in absturz.abgebrochene(ordner):
        try:
            absturz.reparieren(datei)  # das Vorhaben bleibt liegen, den Rest erledigt der Server
        except Exception:
            log.exception("Abgebrochener Lauf %s nicht nachgetragen", datei.name)


def _laeufe_nachtragen(db: Datenbank, ordner: Path, seit: str) -> None:
    """Läufe nach der letzten Sicherung stehen nicht in ihr, ihre Protokolle liegen aber im Datenordner. Ohne Eintrag ließen
    sie sich nicht rückgängig machen: gerade Aussortiertes lag dann in der Quarantäne, ohne Knopf zum Zurückholen."""
    bekannt = {r["datei"].replace("\\", "/").rsplit("/", 1)[-1]
               for r in db.abfrage("SELECT datei FROM protokolle WHERE datei IS NOT NULL")}
    neu = []
    for datei in ordner.glob("*.jsonl"):
        if datei.name in bekannt or datei.name == "gerettet-umzug.jsonl":  # kein Lauf, siehe server._gerettet_umziehen
            continue
        try:
            zeilen = datei.read_text("utf-8", errors="replace").split("\n")
        except OSError:
            continue
        zeiten, letzter = [], {}
        for zeile in zeilen:
            try:
                e = json.loads(zeile)
            except ValueError:
                continue
            if isinstance(e, dict) and isinstance(e.get("zeit"), str):
                zeiten.append(e["zeit"])
                letzter = e
        if zeiten and max(zeiten) >= seit:  # ältere fehlen in der Sicherung mit Absicht (nichts geändert)
            art = ("Dubletten aussortiert" if datei.name.startswith("dubletten-")
                   else "Kaputte Dateien aussortiert" if datei.name.startswith("kaputt-")
                   else "Kaputte Bilder gerettet (Kopien)" if datei.name.startswith("gerettet-")
                   else "Sortiert")
            text = f"{art}, {len(zeiten)} {'Eintrag' if len(zeiten) == 1 else 'Einträge'}"
            if letzter.get("op") == "eingebettet" and letzter.get("pruefsumme"):  # nur der Metadaten-Editor schreibt eine
                text = f"Metadaten bearbeitet: {Path(str(letzter.get('ziel'))).name}"
            neu.append((str(datei), min(zeiten), text))
    if neu:
        neu.sort(key=lambda x: x[1])  # Rückgängig geht nach der Reihenfolge der Nummern
        with db.verbindung() as v:
            v.executemany("INSERT INTO protokolle (datei, zeit, beschreibung) VALUES (?,?,?)", neu)
        log.info("%d Läufe seit der letzten Sicherung aus den Protokollen nachgetragen", len(neu))


def _bewegungen(ordner: Path) -> list[tuple]:
    """Was das Sortieren laut Protokollen verschoben und kopiert hat, der Reihe nach: (Zeit, Datei, Zeile, Art, schon
    zurückgenommen, von, nach). Der Merker für Zurückgenommenes fehlt, wenn ein Lauf ganz zurückgenommen ist."""
    from .sortieren import _schon_zurueck, protokoll_zeilen  # erst hier: lädt vieles nach
    erg = []
    for datei in ordner.glob("*.jsonl"):
        if datei.name.startswith(("dubletten-", "kaputt-", "gerettet-")):  # Aussortiertes gehört nicht in den Index
            continue
        try:
            zeilen = protokoll_zeilen(datei.read_text("utf-8", errors="replace"))
        except OSError:
            continue
        erledigt = _schon_zurueck(datei)
        for n, zeile in enumerate(zeilen):
            if '"verschoben"' not in zeile and '"kopie"' not in zeile:
                continue
            try:
                e = json.loads(zeile)
            except ValueError:
                continue
            if e.get("op") in ("verschoben", "kopie") and e.get("quelle") and e.get("ziel"):
                erg.append((str(e.get("zeit") or ""), datei.name, n, e["op"], n in erledigt, e["quelle"], e["ziel"]))
    return sorted(erg)


def _einsortiert(bewegungen: list[tuple]) -> dict[str, str]:
    """Bild, das das Sortieren an seinen Platz verschoben hat -> wo es ursprünglich lag. Es zählt, was zuletzt an den Platz
    kam: nach Verschieben, Rückgängig und Kopieren liegt dort eine Kopie, und das Original steht schon im Index. Ob die
    Datei noch da ist, muss der Aufrufer prüfen."""
    from .metadata import BILD_ENDUNGEN
    herkunft: dict[str, str] = {}
    for *_, op, zurueck, von, nach in bewegungen:
        if op == "verschoben" and not zurueck and os.path.splitext(nach)[1].lower() in BILD_ENDUNGEN:
            herkunft[nach] = herkunft.get(von, von)
        else:
            herkunft.pop(nach, None)
    return herkunft


OFFEN = "einsortiert_offen"  # Schlüssel in meta: einsortierte Bilder, die nach "Index zurücksetzen" noch einzutragen sind


def _unter(pfad: str, ordner: list[str]) -> bool:
    return os.path.normcase(pfad).startswith(tuple(os.path.normcase(o).rstrip("\\/") + t for o in ordner for t in (os.sep, "/")))


def einsortierte_merken(db: Datenbank, ordner: Path, einstellungen) -> str:
    """Vor "Index zurücksetzen": Im Zielordner nimmt der Indexlauf nichts Unbekanntes auf. Die dorthin verschobenen Bilder
    fehlten danach für immer in der Suche. Liefert den Wert für ``OFFEN``."""
    ziel = Sicherung(ordner, einstellungen)._ordner()[1]
    offen = json.loads(db.meta(OFFEN) or "{}")  # zweimal zurückgesetzt, ohne Indexlauf dazwischen
    offen.update(_einsortiert(_bewegungen(Path(ordner) / "protokolle")))
    if ziel:  # auch, was im Zielordner von Hand umbenannt wurde
        for r in db.abfrage("SELECT pfad FROM bilder"):
            if _unter(r["pfad"], [ziel]):
                offen.setdefault(r["pfad"], "")
    return json.dumps(offen, ensure_ascii=False)


def einsortierte_eintragen(db: Datenbank, einstellungen) -> None:
    """Beim ersten Indexlauf nach "Index zurücksetzen": die gemerkten Bilder eintragen, eingelesen werden sie im selben Lauf.
    Nur, was im jetzigen Zielordner liegt oder aus einem der jetzigen Bilder-Ordner stammt: wer mit anderen Ordnern neu
    anfängt, will die alten Bilder nicht sehen. Nicht Erreichbares (Platte nicht angeschlossen) bleibt gemerkt."""
    offen = json.loads(db.meta(OFFEN) or "{}")
    if not offen:
        return
    quellen, ziel = Sicherung(Path(), einstellungen)._ordner()
    da = [pfad for pfad, von in offen.items()
          if (_unter(pfad, [ziel] if ziel else []) or _unter(von, quellen)) and os.path.isfile(pfad)]
    if not da:
        return
    bekannt = {os.path.normcase(r["pfad"]) for r in db.abfrage("SELECT pfad FROM bilder")}
    neu = list({k: p for p in da if (k := os.path.normcase(p)) not in bekannt}.values())
    for p in da:
        del offen[p]
    with db.verbindung() as v:
        nummer = neue_nummern(v, "bilder", len(neu))
        v.executemany("INSERT OR IGNORE INTO bilder (id, pfad, fehler) VALUES (?,?,?)",
                      [(i, pfad, WIEDERHERGESTELLT) for i, pfad in enumerate(neu, nummer)])
        v.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (OFFEN, json.dumps(offen, ensure_ascii=False)))
    log.info("%d einsortierte Bilder nach dem Zurücksetzen wieder eingetragen", len(neu))


def _pfade_nachfuehren(db: Datenbank, ordner: Path, seit: str) -> None:
    """Bilder, die seit der Sicherung sortiert (verschoben) oder zurückgeholt wurden, stehen in ihr noch unter dem alten
    Pfad. Der nächste Indexlauf hielt sie für gelöscht: Kategorien von Hand und Personen gingen verloren. Fehlt ein
    verschobenes Bild ganz (Sicherung von einer früheren Programmversion oder von davor), eintragen: im Zielordner nähme es
    kein Indexlauf auf."""
    bewegungen = _bewegungen(ordner)
    if not bewegungen:
        return
    verschoben = [b for b in bewegungen if b[3] == "verschoben"]
    alt = {r["id"]: r["pfad"] for r in db.abfrage("SELECT id, pfad FROM bilder")}
    wo = {pfad: i for i, pfad in alt.items()}
    # vor der Sicherung verschoben und seither zurückgenommen: wieder am alten Platz, bevor es danach weiterging
    for zeit, _, _, _, zurueck, von, nach in reversed(verschoben):
        if zurueck and zeit <= seit and nach in wo and von not in wo:
            wo[von] = wo.pop(nach)
    platz = {i: pfad for pfad, i in wo.items()}
    vorher: dict[str, int] = {}  # Platz -> welches Bild dort zuletzt lag
    for zeit, _, _, _, zurueck, von, nach in verschoben:
        if zurueck or nach in wo:
            continue
        # Vor der Sicherung verschoben: ihr Pfad ist schon der neue. Außer, sie entstand mitten im Lauf, denn der Index
        # erfährt neue Pfade nur in Blöcken: dann liegt das Bild nicht mehr am alten Platz, aber am neuen
        if zeit < seit and not (von in wo and not os.path.isfile(von) and os.path.isfile(nach)):
            continue
        # Nicht (mehr) dort, aber von dort verschoben und am neuen Platz nicht zu finden: der Lauf wurde ganz
        # zurückgenommen, dann merkt sich das niemand
        i = wo.get(von, vorher.get(von))
        if i is None or (platz[i] != von and os.path.isfile(platz[i])):
            continue
        del wo[platz[i]]
        wo[nach] = vorher[von] = i
        platz[i] = nach
    # Liegt auch am alten Platz (wieder) eine Datei, zählt das Protokoll: wurde das Bild wirklich hierher verschoben, ist
    # die andere eine Kopie
    einsortiert = _einsortiert(bewegungen)
    neu = [(pfad, i) for pfad, i in wo.items() if pfad != alt[i] and os.path.isfile(pfad)
           and (pfad in einsortiert or not os.path.isfile(alt[i]))]
    if neu:
        belegt = set(alt.values()) - {alt[i] for _, i in neu}
        neu = [(pfad, i) for pfad, i in neu if pfad not in belegt]
        with db.verbindung() as v:
            v.executemany("UPDATE bilder SET pfad=? WHERE id=?", neu)
        log.info("%d seit der Sicherung verschobene Bilder unter ihrem neuen Pfad eingetragen", len(neu))
    # nur, was noch an einem Platz liegt, an den das Programm es gelegt hat: den Rest findet der Indexlauf selbst
    fehlend = sorted(p for p in set(einsortiert) - set(wo) if os.path.isfile(p))
    if fehlend:
        with db.verbindung() as v:
            nummer = neue_nummern(v, "bilder", len(fehlend))
            v.executemany("INSERT OR IGNORE INTO bilder (id, pfad, fehler) VALUES (?,?,?)",
                          [(i, pfad, WIEDERHERGESTELLT) for i, pfad in enumerate(fehlend, nummer)])
        log.info("%d einsortierte Bilder aus den Protokollen eingetragen", len(fehlend))


def _einspielen(db: Datenbank, stand: Path, info: dict) -> None:
    con = db._con()
    con.execute("PRAGMA foreign_keys=OFF")
    con.execute("ATTACH ? AS s", (str(stand),))
    try:
        with db.verbindung() as v:
            for t in TABELLEN:
                hier = {r[1] for r in v.execute(f"PRAGMA main.table_info({t})")}
                spalten = ", ".join(r[1] for r in v.execute(f"PRAGMA s.table_info({t})") if r[1] in hier)
                if spalten:
                    v.execute(f"INSERT OR REPLACE INTO main.{t} ({spalten}) SELECT {spalten} FROM s.{t}")
            v.execute("UPDATE main.bilder SET fehler=?", (WIEDERHERGESTELLT,))
            for t in ("personen", "gesichter", "bilder"):
                neue_nummern(v, t, NUMMERN_LUECKE)
            # aus einem beschädigten Index Gerettetes kann lückenhaft sein: keine Verweise ins Leere
            v.execute("DELETE FROM main.gesichter WHERE bild_id NOT IN (SELECT id FROM main.bilder)")
            v.execute("UPDATE main.gesichter SET person_id=NULL, person_fest=0 WHERE person_id NOT IN (SELECT id FROM main.personen)")
            v.execute("DELETE FROM main.bild_zusatz WHERE bild_id NOT IN (SELECT id FROM main.bilder)")
            v.execute("DELETE FROM main.dateipruefung WHERE bild_id NOT IN (SELECT id FROM main.bilder)")
            v.execute("DELETE FROM main.gesicht_abgelehnt WHERE gesicht_id NOT IN (SELECT id FROM main.gesichter) "
                      "OR person_id NOT IN (SELECT id FROM main.personen)")
            v.execute("DELETE FROM main.personen_verschieden WHERE a NOT IN (SELECT id FROM main.personen) "
                      "OR b NOT IN (SELECT id FROM main.personen)")
            v.execute("INSERT OR REPLACE INTO main.meta VALUES ('wiederhergestellt', ?)", (json.dumps(info),))
    finally:
        con.execute("DETACH s")
        con.execute("PRAGMA foreign_keys=ON")
