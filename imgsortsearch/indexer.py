"""Suchindex aufbauen: läuft im Hintergrund, Schritt für Schritt, jederzeit abbrechbar.

1. Dateien finden und Metadaten lesen (schnell)
2. Pro Bild: Vorschaubild, Bildvektor (CLIP), Gesichter, Texterkennung, Beschreibung
3. Alle Bilder neu einordnen und neue Gesichter Personen zuordnen

Bereits erledigte Schritte werden übersprungen, ein Abbruch verliert also nichts.
"""
from __future__ import annotations

import io
import logging
import os
import re
import threading
import time
import traceback
from pathlib import Path

import numpy as np
from PIL import Image

from . import metadata, modelle, personen
from .drossel import Drossel
from .datenbank import Datenbank, fehler_text, ist_beschaedigt, mit_umlaut_e, neue_nummern, normalisiere, ohne_umlaut_e, \
    saetze_zu_blob, vektor_zu_blob
from .einstellungen import Einstellungen, daten_ordner
from .sicherung import WIEDERHERGESTELLT, einsortierte_eintragen
from .klassifizierung import Themen, einordnen, thema_prompt, zusatz_kategorien

log = logging.getLogger(__name__)

VORSCHAU_KANTE = 360
# Bilder öffnen parallel zur Grafikkarte: so viele Threads und so viele Stapel im Voraus
LADE_THREADS = max(1, min(4, (os.cpu_count() or 2) // 2))
VORLADEN_STAPEL = 2
# Metadaten: mehrere exiftool gleichzeitig (jedes liest eine Datei nach der anderen), je Stapel so viele Dateien
METADATEN_THREADS = max(2, min(4, (os.cpu_count() or 2) // 2))
METADATEN_STAPEL = 200
HAENGT = "Datei reagiert nicht beim Lesen"  # steht in bilder.fehler
DATUM_STAND = "datum_nachgeholt3"  # Eintrag in meta; neuer Name, wenn metadata.py mehr Datumsangaben erkennt
LEER_AB = 10  # so viele Bilder auf einen Schlag weg, und der Bilder-Ordner ist ganz leer: nicht austragen
HAENGT_ZEITLIMIT = 15.0  # Sekunden beim erneuten Versuch in einem späteren Lauf


class Zeitmessung:
    """Summiert, wie lange jeder Schritt dauert, und schreibt es regelmäßig ins Log.

    So sieht man, ob die Grafikkarte auf den Prozessor wartet ("warten_auf_bilder" groß)
    oder Gesichter/Texterkennung bremsen ("warten_auf_gesichter_ocr" groß)."""

    def __init__(self, alle_sekunden: float = 30.0):
        self._lock = threading.Lock()
        self.summe: dict[str, float] = {}
        self.anzahl: dict[str, int] = {}
        self.bilder = 0
        self.start = time.time()
        self._zuletzt = self.start
        self.alle_sekunden = alle_sekunden

    def messen(self, schritt: str, n: int = 1):
        mess = self

        class _Uhr:
            def __enter__(self):
                self.t = time.perf_counter()

            def __exit__(self, *a):
                mess.hinzu(schritt, time.perf_counter() - self.t, n)
        return _Uhr()

    def hinzu(self, schritt: str, sekunden: float, n: int = 1) -> None:
        with self._lock:
            self.summe[schritt] = self.summe.get(schritt, 0.0) + sekunden
            self.anzahl[schritt] = self.anzahl.get(schritt, 0) + n

    def stapel_fertig(self, n: int) -> None:
        self.bilder += n
        if time.time() - self._zuletzt >= self.alle_sekunden:
            self.protokollieren()

    def text(self) -> str:
        with self._lock:
            dauer = max(1e-9, time.time() - self.start)
            teile = [f"{self.bilder} Bilder in {dauer:.0f} s ({self.bilder / dauer:.2f} Bilder/s)"]
            for k in sorted(self.summe):
                n = max(1, self.anzahl[k])
                teile.append(f"{k} {self.summe[k]:.1f} s gesamt, {self.summe[k] / n * 1000:.0f} ms je Bild/Stapel")
        return "; ".join(teile)

    def protokollieren(self, endgueltig: bool = False) -> None:
        self._zuletzt = time.time()
        if self.bilder or endgueltig:
            log.info("Analyse-Zeiten%s: %s", " (Ende)" if endgueltig else "", self.text())
TEXT_ENDUNGEN = {".png"}  # Screenshots sind fast immer PNG


class FehlerFolge:
    """Fehler eines Analyseschritts (Gesichter, Beschreibung) auseinanderhalten:

    - Einzelne Bilder, an denen das Modell scheitert, gelten als erledigt, sobald der Schritt bei anderen
      Bildern klappt. Sonst würden sie bei jedem Lauf (und im selben Lauf mehrfach) neu geladen.
    - Scheitert er bei ``grenze`` Bildern nacheinander, liegt es am Modell (Treiber, Speicher): der Schritt
      wird für den Rest des Laufs ausgesetzt und die Bilder bleiben offen für den nächsten Lauf."""

    def __init__(self, grenze: int):
        self.grenze = grenze
        self.folge = 0
        self.geklappt = False
        self.aus = False
        self.offen: list[int] = []
        self._lock = threading.Lock()

    def fehler(self, ids: list[int]) -> bool:
        """Liefert True, wenn der Schritt jetzt ausgesetzt wird."""
        with self._lock:
            self.offen += ids
            self.folge += 1
            if self.folge >= self.grenze and not self.aus:
                self.aus, self.offen = True, []
                return True
            return False

    def erfolg(self) -> list[int]:
        """Der Schritt klappt: bisher gescheiterte Bilder sind Einzelfälle (als erledigt markieren)."""
        with self._lock:
            self.folge, self.geklappt = 0, True
            ids, self.offen = self.offen, []
            return ids

    def abschluss(self) -> list[int]:
        """Ende des Durchgangs: Einzelfälle, falls der Schritt überhaupt bei einem Bild geklappt hat."""
        with self._lock:
            if self.aus or not self.geklappt:
                return []
            ids, self.offen = self.offen, []
            return ids


class VorschauStand:
    """Ändert sich, sobald ein schon vorhandenes Vorschaubild ersetzt oder entfernt wird (Datei geändert, Nummer neu
    vergeben). Die Oberfläche hängt ihn an die Bildadressen, sonst zeigte der Browser bis zum Neuladen das alte Bild."""

    def __init__(self):
        self._lock = threading.Lock()
        # mit der Startzeit: nach einem Neustart des Programms darf in einer offenen Seite kein alter Wert wiederkommen
        self._start, self._nr = f"{time.time_ns() // 1_000_000:x}", 0

    def weiter(self) -> None:
        with self._lock:
            self._nr += 1

    def __str__(self) -> str:
        return f"{self._start}-{self._nr}"


vorschau_stand = VorschauStand()


def vorschau_pfad(bild_id: int) -> Path:
    p = daten_ordner() / "vorschau" / f"{bild_id // 1000:03d}" / f"{bild_id}.jpg"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def gesicht_cache_pfad(gesicht_id: int) -> Path:
    return daten_ordner() / "gesichter" / f"{gesicht_id}.jpg"


def caches_entfernen(bild_ids=(), gesicht_ids=()) -> None:
    """Vorschau- und Gesichtsbilder löschen. SQLite vergibt die Nummern gelöschter
    Einträge neu, sonst zeigt ein neues Bild die Vorschau eines alten."""
    for p in [vorschau_pfad(i) for i in bild_ids] + [gesicht_cache_pfad(i) for i in gesicht_ids]:
        try:
            p.unlink(missing_ok=True)
        except OSError:
            pass
    vorschau_stand.weiter()


def _unter(pfad: str, ordner: list[str]) -> bool:
    """Liegt ``pfad`` in einem der Ordner? (D:\\Fotos2 liegt nicht in D:\\Fotos)"""
    pfad = os.path.normcase(pfad)
    for o in ordner:
        o = os.path.normcase(o).rstrip("\\/")
        if pfad.startswith(o + os.sep) or pfad.startswith(o + "/"):
            return True
    return False


def bilder_entfernen(db: Datenbank, ids: list[int]) -> int:
    """Bilder aus dem Index austragen (mit Gesichtern und Vorschaubildern). Die Dateien bleiben unberührt."""
    gesicht_ids = []
    for start in range(0, len(ids), 500):
        teil = ids[start:start + 500]
        gesicht_ids += [r["id"] for r in db.abfrage(
            f"SELECT id FROM gesichter WHERE bild_id IN ({','.join('?' * len(teil))})", teil)]
    with db.verbindung() as v:
        v.executemany("DELETE FROM bilder WHERE id=?", [(i,) for i in ids])
        # Personen ohne Gesichter bleiben sonst als leere Einträge zurück
        v.execute("DELETE FROM personen WHERE id NOT IN (SELECT DISTINCT person_id FROM gesichter "
                  "WHERE person_id IS NOT NULL)")
    db.clip_vergessen()
    caches_entfernen(ids, gesicht_ids)
    return len(ids)


def bilder_im_ordner(db: Datenbank, ordner: str, ausser: list[str] = ()) -> list[int]:
    """Bilder im Index, die in ``ordner`` liegen, aber in keinem der Ordner aus ``ausser``
    (z. B. wenn ein anderer Bilder-Ordner darüber oder darunter weiter eingetragen ist)."""
    return [r["id"] for r in db.abfrage("SELECT id, pfad FROM bilder")
            if _unter(r["pfad"], [ordner]) and not _unter(r["pfad"], list(ausser))]


def quarantaene_ordner(e: Einstellungen) -> Path:
    return Path((e.get("dubletten") or {}).get("quarantaene") or (daten_ordner() / "dubletten-quarantaene"))


def jpeg_speichern(p: Path, img, quality: int) -> None:
    """Zwischengespeichertes Bild in einem Zug ersetzen: die Oberfläche liest es womöglich gerade, und beim
    Beenden mitten im Schreiben bliebe ein abgeschnittenes Bild liegen."""
    puffer = io.BytesIO()
    img.save(puffer, "JPEG", quality=quality)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f"{p.name}.{threading.get_ident()}.tmp")
    try:
        tmp.write_bytes(puffer.getvalue())
        try:
            tmp.replace(p)
        except PermissionError:  # Windows: die alte Datei wird gerade gelesen, dann hineinschreiben
            p.write_bytes(puffer.getvalue())
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def vorschau_erzeugen(bild_id: int, img) -> Path:
    p = vorschau_pfad(bild_id)
    klein = img.copy()
    klein.thumbnail((VORSCHAU_KANTE, VORSCHAU_KANTE))
    ersetzt = p.exists()
    jpeg_speichern(p, klein, quality=82)
    if ersetzt:
        vorschau_stand.weiter()
    return p


class Modelle:
    """Lädt Modelle erst, wenn sie gebraucht werden, und hält sie dann im Speicher."""

    def __init__(self, e: Einstellungen):
        self.e = e
        self._clip = self._gesichter = self._ocr = self._beschreiber = self._ausfuehrlich = None
        self.download = modelle.ModellDownload()  # ausführliches Modell erst laden, wenn es gewählt wird
        self._lock = threading.Lock()
        self.fehler: dict[str, str] = {}
        self._geladen_mit: dict[str, tuple] = {}  # Einstellungen, mit denen ein Modell geladen wurde

    def _threads(self) -> int:
        """Thread-Zahl der Rechenbibliotheken nach der Einstellung "Rechner schonen" (setzt sie auch)."""
        modelle.rechen_threads_setzen(Drossel(self.e).rechen_threads())
        return modelle.rechen_threads()

    def _laden(self, name, schluessel: tuple, fabrik):
        """Lädt bei Bedarf. Wurden die Einstellungen des Modells (Modellname, Grafikkarte, Sprache ...)
        seit dem Laden geändert, wird es neu geladen, statt still mit dem alten weiterzuarbeiten."""
        self._threads()
        with self._lock:
            attr = f"_{name}"
            alt = self._geladen_mit.get(name)
            if alt is not None and alt != schluessel:
                setattr(self, attr, None)
                self.fehler.pop(name, None)
                self._geladen_mit.pop(name, None)
            if getattr(self, attr) is None and name not in self.fehler:
                for versuch in range(2):
                    try:
                        setattr(self, attr, fabrik())
                        self._geladen_mit[name] = schluessel
                        self.fehler.pop(name, None)
                        break
                    except Exception as ex:
                        log.exception("Modell %s nicht verfügbar", name)
                        self.fehler[name] = str(ex)
                    # nach dem except: die Fehlermeldung hält die Datei sonst offen, Windows löscht sie dann nicht
                    if versuch or name not in ("clip", "beschreiber", "ausfuehrlich") or not modelle.genullte_entfernen():
                        break
            return getattr(self, attr)

    def clip(self):
        c, beschl = self.e["clip"], self.e.get("beschleunigung", "auto")
        return self._laden("clip", (c["modell"], c["pretrained"], beschl),
                           lambda: modelle.ClipModell(c["modell"], c["pretrained"], beschl))

    def gesichter(self):
        g, beschl = self.e["gesichter"]["min_groesse"], self.e.get("beschleunigung", "auto")
        # onnxruntime legt die Thread-Zahl beim Laden fest: nach Änderung der Drosselung neu laden
        return self._laden("gesichter", (g, beschl, self._threads()), lambda: modelle.GesichtsModell(g, beschleunigung=beschl))

    def ocr(self):
        o = self.e["ocr"]
        return self._laden("ocr", (o["backend"], o["sprache"], self._threads()), lambda: modelle.OCR(o["backend"], o["sprache"]))

    def beschreiber(self):
        b, beschl = self.e["beschreibung"], self.e.get("beschleunigung", "auto")
        return self._laden("beschreiber", (b["modell"], b.get("uebersetzer", ""), beschl),
                           lambda: modelle.Beschreiber(b["modell"], b.get("uebersetzer", ""), beschl))

    def ausfuehrlich(self):
        a, b = self.e["beschreibung"]["ausfuehrlich"], self.e["beschreibung"]
        beschl = self.e.get("beschleunigung", "auto")
        schluessel = (a["modell"], a["stufe"], b.get("uebersetzer", ""), beschl, a.get("genauigkeit", "auto"),
                      int(a.get("strahlen", 3)))
        if not modelle.ausfuehrlich_vorhanden(a["modell"]):
            return None
        return self._laden("ausfuehrlich", schluessel, lambda: modelle.AusfuehrlicherBeschreiber(*schluessel))

    def clip_falls_geladen(self):
        """Das Bildmodell, falls es schon geladen ist und noch zu den Einstellungen passt."""
        c = self.e["clip"]
        if self._geladen_mit.get("clip") not in (None, (c["modell"], c["pretrained"],
                                                        self.e.get("beschleunigung", "auto"))):
            return None
        return self._clip

    def geraete(self) -> dict:
        """Welche Modelle gerade auf welchem Gerät laufen."""
        erg = {}
        for name in ("clip", "beschreiber", "ausfuehrlich", "gesichter"):
            m = getattr(self, f"_{name}")
            if m is not None and hasattr(m, "geraet_name"):
                erg[name] = m.geraet_name
        return erg

    def entladen(self, *namen: str) -> None:
        """Modelle freigeben, damit sie beim nächsten Gebrauch neu geladen werden
        (anderes Gerät oder anderes Modell). Ohne Namen: Bildmodell und Beschreiber."""
        with self._lock:
            for name in namen or ("clip", "beschreiber", "ausfuehrlich"):
                setattr(self, f"_{name}", None)
                self.fehler.pop(name, None)
                self._geladen_mit.pop(name, None)

    def rueckfall_vergessen(self) -> None:
        """Modelle, die nach einem Fehler der Grafikkarte auf den Prozessor ausgewichen sind, freigeben: der nächste
        Lauf versucht wieder die Karte. War sie nur kurz überlastet (Spiel, Treiberneustart), rechnete sonst alles
        bis zum Programmende auf dem Prozessor, um ein Vielfaches langsamer."""
        namen = [n for n, geraet in self.geraete().items() if "Grafikkarte fehlgeschlagen" in geraet]
        if namen:
            log.info("Nach einem Grafikkartenfehler neu laden: %s", ", ".join(namen))
            self.entladen(*namen)

    def fehler_vergessen(self) -> None:
        """Beim nächsten Gebrauch erneut laden (z. B. Download war beim letzten Mal offline)."""
        with self._lock:
            self.fehler.clear()

    def clip_kennung(self) -> str:
        c = self.e["clip"]
        return f"{c['modell']}/{c['pretrained']}"


def lade_themen(db: Datenbank, e: Einstellungen, modelle_: Modelle, laden: bool = False) -> Themen | None:
    """Themen mit Vektoren. Ohne geladenes Modell nur aus dem Zwischenspeicher."""
    themen = e["themen"]
    if not themen:
        return None
    clip = modelle_.clip() if laden else modelle_.clip_falls_geladen()
    vek = db.textvektoren([thema_prompt(t) for t in themen], modelle_.clip_kennung(), clip)
    return Themen(themen, vek) if vek is not None else None


def bekannte_themen(db: Datenbank, e: Einstellungen, modelle_: Modelle) -> Themen | None:
    """Nur die Themen, deren Vektoren schon im Zwischenspeicher liegen, ohne das Bildmodell zu laden."""
    bekannt = [(t, v) for t in e["themen"]
               if (v := db.textvektoren([thema_prompt(t)], modelle_.clip_kennung())) is not None]
    return Themen([t for t, _ in bekannt], np.concatenate([v for _, v in bekannt])) if bekannt else None


def alle_neu_einordnen(db: Datenbank, e: Einstellungen, modelle_: Modelle, nur: list[int] | None = None) -> int:
    """Wendet Themen, Arbeitszeit und Regeln auf alle Bilder an (ohne neue Analyse).
    ``nur``: nur diese Bilder (z. B. nachdem ihr Datum im Metadaten-Editor geändert wurde).

    Immer nur ein Durchgang zur Zeit: sonst wurde bei zwei schnell nacheinander gespeicherten Einstellungen der
    ältere womöglich zuletzt fertig, und alle Bilder standen nach den alten Einstellungen da."""
    with db.einordnen_lock:
        return _alle_neu_einordnen(db, e, modelle_, nur)


def _alle_neu_einordnen(db: Datenbank, e: Einstellungen, modelle_: Modelle, nur: list[int] | None) -> int:
    ids, mat = db.clip_matrix(halb=True)
    if nur is not None:
        nur = sorted({int(i) for i in nur})
        maske = np.isin(ids, np.array(nur, dtype=np.int64))
        ids, mat = ids[maske], mat[maske]
    themen = lade_themen(db, e, modelle_, laden=False)
    if themen is None and len(ids) and e["themen"]:
        # Themen-Vektoren fehlen im Zwischenspeicher (neue Themen, anderes Modell):
        # ohne sie würde der Bildinhalt still ignoriert, also Modell laden.
        themen = lade_themen(db, e, modelle_, laden=True)
        if themen is None:
            # Bildmodell lässt sich gerade nicht laden: mit den schon bekannten Themen einordnen. Sonst verlor wegen
            # eines einzigen neuen Themas jedes Bild die Kategorie, die es aus dem Bildinhalt hatte
            themen = bekannte_themen(db, e, modelle_)
            if themen is not None:
                log.warning("Bildmodell nicht verfügbar, neue Themen zählen beim Einordnen noch nicht")
    if themen is not None and len(ids) and mat.shape[1] != themen.vektoren.shape[1]:
        log.warning("Bildvektoren passen nicht zum Bildmodell, Inhalt wird beim Einordnen ignoriert")
        themen = None
    spalten = ("SELECT id, pfad, datum, datum_quelle, hersteller, modell, kamera, gps_lat, gps_lon, "
               "anzahl_gesichter, suchtext, tags, zusatz_auto FROM bilder")
    if nur is None:
        zeilen = db.abfrage(spalten)
    else:
        zeilen = []
        for start in range(0, len(nur), 500):
            teil = nur[start:start + 500]
            zeilen += db.abfrage(f"{spalten} WHERE id IN ({','.join('?' * len(teil))})", teil)
    zusatz = zusatz_kategorien(e.werte)
    # Themen, die auf eine Zusatzkategorie zeigen, vergeben sie automatisch (zusätzlich zur Hauptkategorie)
    thema_zusatz = {t["name"]: t["kategorie"] for t in e["themen"] if t.get("kategorie") in zusatz}
    themen_namen = {t["name"] for t in e["themen"]}
    auswertung = {}
    if themen is not None and len(ids):
        for start in range(0, len(ids), 20000):  # blockweise: alles auf einmal wären bei 260.000 Bildern über 500 MB
            teil = themen.auswerten(mat[start:start + 20000].astype(np.float32))
            auswertung.update(zip(ids[start:start + 20000].tolist(), teil))
    updates, tags_neu = [], []
    for z in zeilen:
        d = dict(z)  # einzeln: alle auf einmal wären bei 260.000 Bildern über 100 MB
        inh = auswertung.get(d["id"])
        if inh:
            tags = ", ".join(inh["tags"])
            z_auto = ",".join(dict.fromkeys(thema_zusatz[t] for t in inh["tags"] if t in thema_zusatz))
        else:
            # ohne Bildinhalt die bisherigen Themen behalten, aber keine gelöschten: die blieben sonst
            # im Themenfilter und Suchtext stehen (z. B. nachdem alle Themen gelöscht wurden)
            alt_tags = [t.strip() for t in (d.get("tags") or "").split(",") if t.strip()]
            tags = ", ".join(t for t in alt_tags if t in themen_namen)
            z_auto = (d.get("zusatz_auto") or "") if e["themen"] else ""
        if tags != (d.get("tags") or ""):
            tags_neu.append(d["id"])
        if tags != d.get("tags") or z_auto != d.get("zusatz_auto"):
            updates.append((tags, z_auto, d["id"]))
    with db.verbindung() as v:
        v.executemany("UPDATE bilder SET tags=?, zusatz_auto=? WHERE id=?", updates)
        # nur wo sich die Schlagwörter geändert haben; in derselben Verbindung, siehe Datenbank.suchtext_aktualisieren_viele
        db.suchtext_aktualisieren_viele(tags_neu)
    zusatz_neu = db.zusatz_aktualisieren(zusatz, nur)
    suchtext_neu: dict[int, str] = {}
    if (updates or zusatz_neu) and any("beschreibung_enthaelt" in r for r in e.get("regeln") or []):
        # Diese Regeln lesen den Suchtext, und der enthält Themen und Zusatzkategorien: mit dem alten Stand griff eine Regel auf ein
        # neues Thema erst beim zweiten Einordnen
        ids_neu = sorted({*(u[2] for u in updates), *zusatz_neu})
        for start in range(0, len(ids_neu), 500):
            teil = ids_neu[start:start + 500]
            suchtext_neu.update((r["id"], r["suchtext"]) for r in db.abfrage(
                f"SELECT id, suchtext FROM bilder WHERE id IN ({','.join('?' * len(teil))})", teil))
    kategorien = []
    for z in zeilen:
        d = dict(z)
        d["suchtext"] = suchtext_neu.get(d["id"], d["suchtext"])
        erg = einordnen(d, auswertung.get(d["id"]), e.werte)
        kategorien.append((erg["kategorie"], erg["sicherheit"], erg["gruende"], d["id"]))
    with db.verbindung() as v:
        v.executemany("UPDATE bilder SET kategorie_auto=?, sicherheit=?, gruende=? WHERE id=?", kategorien)
    return len(kategorien)


class Indexer:
    def __init__(self, db: Datenbank, e: Einstellungen, modelle_: Modelle):
        self.db, self.e, self.m = db, e, modelle_
        self.drossel = Drossel(e)
        self._rueckfall_geprueft = False  # je Lauf einmal: Modelle nach einem Grafikfehler wieder auf die Karte
        self.status = {"laeuft": False, "phase": "bereit", "fertig": 0, "gesamt": 0,
                       "meldung": "", "fehler": [], "start": None, "aktuell": None, "aktuell_pfad": ""}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._start_lock = threading.Lock()
        self._gedreht: set[int] = set()  # siehe gedreht()
        self._gedreht_lock = threading.Lock()
        self._zuletzt_aktiv: set[str] = set()
        self._gesicht_fehler, self._besch_fehler, self._ocr_fehler = FehlerFolge(5), FehlerFolge(3), FehlerFolge(5)
        self._fehlt: set[int] = set()
        self._gesperrt: set[int] = set()  # Teil von _fehlt: Datei ist da, ließ sich aber gerade nicht öffnen
        self._haengt_jetzt: set[str] = set()  # Dateien, an denen exiftool in diesem Lauf hängen blieb
        self._ausgesetzt: set[str] = set()  # Schritte, die in diesem Lauf wegen Fehlern ausgesetzt sind
        self.nach_lauf = []  # Callbacks, z. B. Personen zuordnen
        self.nach_umzug = []  # Callbacks mit [(Bild, alter, neuer Pfad)], wenn Dateien im Explorer verschoben wurden
        self._quellen_stand: list[str] = []  # Bilder-Ordner beim letzten Einlesen
        self._scan_stand: dict[str, tuple[int, float]] = {}  # (Größe, mtime) der neuen Dateien aus der Dateisuche
        self._rest: set[int] = set()  # nach einem Durchgang noch offen
        self._lang_spaeter: set[int] = set()  # ausführliche Beschreibung in diesem Lauf gescheitert
        self.nach_metadaten = []  # Callbacks nach dem Einlesen, z. B. Ortsnamen zu GPS-Daten
        # liefert einen Grund (Text), solange kein Lauf starten darf (z. B. Sortieren verschiebt gerade Dateien)
        self.sperre = None

    # ---------------------------------------------------------- Steuerung

    def starten(self, schritte: set[str] | None = None) -> bool:
        # Lock: zwei gleichzeitige Anfragen (Doppelklick, "Neu analysieren" während ein Download fertig wird)
        # starteten sonst zwei Läufe nebeneinander, die dieselben Bilder doppelt bearbeiten
        with self._start_lock:
            if self._thread and self._thread.is_alive():
                return False
            if self.sperre and self.sperre():
                return False
            self._stop.clear()
            self.status["laeuft"] = True  # sofort, nicht erst wenn der Thread anläuft (Zurücksetzen prüft das)
            self._thread = threading.Thread(target=self._lauf, args=(schritte,), daemon=True)
            self._thread.start()
            return True

    def stoppen(self) -> None:
        self._stop.set()

    def gedreht(self, bild_id: int) -> None:
        """Ausrichtung im Metadaten-Editor geändert, während ein Lauf arbeitet: hatte er das Bild schon geladen, schrieb
        er danach Gesichter, Vorschau und Text der alten Ausrichtung und hakte es ab. Nach dem Durchgang noch einmal."""
        if self.status["laeuft"]:
            with self._gedreht_lock:
                self._gedreht.add(bild_id)

    def _gedrehte_zuruecksetzen(self) -> None:
        with self._gedreht_lock:
            ids, self._gedreht = self._gedreht, set()
        if ids:
            with self.db.verbindung() as v:
                v.executemany("UPDATE bilder SET schritt_clip=0, schritt_gesichter=0, schritt_ocr=0, "
                              "schritt_beschreibung=0, schritt_lang=0 WHERE id=?", [(i,) for i in ids])

    def _setze(self, **kw):
        self.status.update(kw)

    def _lauf(self, schritte):
        with self.drossel.hintergrund():  # Rechner schonen: niedrige Priorität, weniger Threads
            self._lauf_innen(schritte)

    def _lauf_innen(self, schritte):
        self._setze(laeuft=True, fehler=[], start=time.time(), meldung="", zeiten="")
        self.m.fehler_vergessen()  # Modelle, die beim letzten Mal fehlten, erneut versuchen
        self._fehlt = set()  # Bilder, deren Datei in diesem Lauf nicht da war (Laufwerk getrennt)
        self._gesperrt = set()
        self._haengt_jetzt = set()
        self._ausgesetzt = set()
        self._rueckfall_geprueft = False
        self._lang_spaeter, self._rest = set(), set()
        nachholen = self.db.meta("nachholen")
        try:
            self._bildmodell_pruefen()
            for nachlauf in range(3):
                self._durchgaenge(schritte, einlesen=nachlauf == 0)
                self._setze(phase="einordnen", meldung="Bilder werden eingeordnet ...")
                alle_neu_einordnen(self.db, self.e, self.m)
                for cb in self.nach_lauf:
                    cb()
                # auch während des Einordnens und Gruppierens (bei großem Index Minuten) lässt sich kein Lauf starten
                if self._stop.is_set() or not self._neues_da():
                    break
            if weg := len(self._fehlt - self._gesperrt):
                self._fehler(f"{_zahl(weg)} Bilder nicht gefunden (Laufwerk getrennt?). "
                             f"Sie werden beim nächsten Lauf analysiert, wenn sie wieder da sind.")
            if not self._stop.is_set() and self.db.meta("wiederhergestellt"):  # alles wieder da: Hinweis weg
                with self.db.verbindung() as v:
                    v.execute("DELETE FROM meta WHERE schluessel='wiederhergestellt'")
            if not self._stop.is_set() and nachholen:  # während des Laufs neu Eingeschaltetes (anderer Wert) bleibt
                with self.db.verbindung() as v:
                    v.execute("DELETE FROM meta WHERE schluessel='nachholen' AND wert=?", (nachholen,))
            self._setze(phase="fertig" if not self._stop.is_set() else "angehalten",
                        meldung="Index ist aktuell." if not self._stop.is_set() else "Angehalten.")
        except Exception as ex:
            log.exception("Indexlauf fehlgeschlagen")
            self._setze(phase="fehler", meldung=f"Fehler: {fehler_text(ex)}")
            self.status["fehler"].append(traceback.format_exc(limit=3))
        finally:
            self._setze(laeuft=False)
            try:
                self._gedrehte_zuruecksetzen()  # abgebrochen: beim nächsten Lauf
            except Exception:
                log.exception("Gedrehte Bilder nicht vorgemerkt")

    def _durchgaenge(self, schritte, einlesen: bool) -> None:
        for runde in range(5):
            # Was während des Laufs dazukommt (neuer Bilder-Ordner, "Neu analysieren", "Neu beschreiben"), gleich
            # mitnehmen: ein Start ist solange nicht möglich, es blieb sonst still bis zum nächsten Lauf liegen.
            # Die ausführlichen Beschreibungen am Ende eines Durchgangs können Stunden dauern
            if (einlesen and runde == 0) or set(self.e["quellen"]) - set(self._quellen_stand):
                self._einlesen_mit_orten()
            elif not self._neues_da():
                break
            self._durchgang(schritte)
            if self._stop.is_set():
                break

    def _neues_da(self) -> bool:
        return bool(set(self.e["quellen"]) - set(self._quellen_stand) or self._offen_ids() - self._rest
                    or self._lang_noch_offen())

    def _einlesen_mit_orten(self):
        self.dateien_einlesen()
        if not self._stop.is_set():
            self._setze(phase="orte", fertig=0, gesamt=0, meldung="Ortsnamen zu den GPS-Daten ...")
            for cb in self.nach_metadaten:
                cb()

    def _durchgang(self, schritte):
        if not self._stop.is_set():
            self.analysieren(schritte)
            self._gedrehte_zuruecksetzen()
        # währenddessen zum Neu-Analysieren vorgemerkte Bilder noch vor den langsamen Beschreibungen
        for _ in range(3):
            if self._stop.is_set() or not self._offen_ohne_fehlende(self._zuletzt_aktiv or None):
                break
            self.analysieren(schritte)
            self._gedrehte_zuruecksetzen()
        self._rest = self._offen_ids()  # daran scheitert ein Modell: nicht in jedem Durchgang wieder versuchen
        if not self._stop.is_set():
            self.satzvektoren_nachtragen()
        if not self._stop.is_set() and self.e["beschreibung"]["ausfuehrlich"]["aktiv"]:
            self.ausfuehrlich_beschreiben()
            self._gedrehte_zuruecksetzen()

    def _offen_ids(self) -> set[int]:
        return {z["id"] for z in self._offen_ohne_fehlende(self._zuletzt_aktiv or None)}

    def _lang_offen(self) -> list:
        return [z for z in self.db.abfrage("SELECT id, pfad FROM bilder WHERE schritt_lang=0 AND schritt_clip=1 "
                                           "AND fehler IS NULL ORDER BY datum DESC")
                if z["id"] not in self._lang_spaeter]

    def _lang_noch_offen(self) -> bool:
        a = self.e["beschreibung"]["ausfuehrlich"]
        return bool(a["aktiv"] and "lang" not in self._ausgesetzt and modelle.ausfuehrlich_vorhanden(a["modell"])
                    and any(z["id"] not in self._fehlt for z in self._lang_offen()))

    def _bildmodell_pruefen(self):
        """Wurde in den Einstellungen ein anderes Bildmodell gewählt, passen die gespeicherten
        Bildvektoren nicht mehr zur Suche. Dann werden sie neu berechnet."""
        kennung = self.m.clip_kennung()
        alt = self.db.meta("clip_kennung")
        if alt is None:
            self.db.meta_setzen("clip_kennung", kennung)
        elif alt != kennung:
            if self.m.clip() is None:
                # nicht ladbar (offline, Tippfehler im Namen): die alten Bildvektoren behalten, sonst müsste nach
                # dem Zurückstellen alles neu berechnet werden
                self._fehler(f"Neues Bildmodell nicht verfügbar, die bisherigen Bildvektoren bleiben: "
                             f"{self.m.fehler.get('clip')}")
                return
            log.info("Bildmodell gewechselt (%s -> %s), Bildvektoren werden neu berechnet", alt, kennung)
            with self.db.verbindung() as v:
                # auch die Satzvektoren der ausführlichen Beschreibungen stammen vom Bildmodell (Textteil)
                v.execute("UPDATE bilder SET clip=NULL, schritt_clip=0, beschreibung_lang_vek=NULL")
            self.db.clip_vergessen()
            self.db.meta_setzen("clip_kennung", kennung)

    # ---------------------------------------------------------- Schritt 1

    def dateien_einlesen(self):
        self._setze(phase="suchen", meldung="Suche Dateien ...", fertig=0, gesamt=0)
        gefunden: list[tuple[Path, int, float]] = []  # (Pfad, Größe, mtime)
        unlesbar: list[str] = []  # Ordner/Dateien, die sich gerade nicht lesen ließen
        # Bilder-Ordner, die wirklich durchsucht wurden. Nur dort darf ausgetragen werden: wurde die Platte erst
        # nach der Suche angesteckt, galt sie beim zweiten Nachsehen als da, und alle ihre Bilder flogen raus
        erreichbar: list[str] = []
        self._quellen_stand = list(self.e["quellen"])
        self._vorschau_nochmal()
        for q in self._quellen_stand:
            if self._stop.is_set():
                return
            qp = Path(q)
            if os.path.isdir(qp):  # anders als Path.is_dir() nie ein Fehler (Netzlaufwerk antwortet nicht)
                erreichbar.append(str(qp))
                schon = len(gefunden)
                gefunden += metadata.finde_bilder_mit_stat(
                    qp, videos=False, unlesbar=unlesbar,
                    gefunden=lambda n: self._setze(meldung=f"Suche Dateien ... {schon + n:,} gefunden".replace(",", ".")))
        if self._stop.is_set():
            return
        # Bilder-Ordner ineinander (D:\Fotos und D:\Fotos\2023): jede Datei nur einmal, sonst wurden ihre
        # Metadaten doppelt gelesen und die Anzahl doppelt gemeldet
        gefunden = list({os.path.normcase(str(t[0])): t for t in gefunden}.values())
        einsortierte_eintragen(self.db, self.e)
        bekannt = {z["pfad"]: (z["id"], z["groesse"], z["mtime"])
                   for z in self.db.abfrage("SELECT id, pfad, groesse, mtime FROM bilder")}
        zielordner = self._zielordner_durchsuchen(bekannt, erreichbar, gefunden, unlesbar)
        if self._stop.is_set():
            return

        # Nach einem Schaden aus der Sicherung (nur Pfad, Kategorie, Personen): Metadaten in jedem Fall lesen
        einlesen = {z["id"] for z in self.db.abfrage("SELECT id FROM bilder WHERE fehler=?", (WIEDERHERGESTELLT,))}
        # Früher übernommene Daten in ferner Zukunft (verstellte Kamerauhr): noch einmal lesen, danach gibt es sie nicht mehr
        einlesen |= {z["id"] for z in self.db.abfrage("SELECT id FROM bilder WHERE datum>=?",
                                                      (str(metadata.spaetestes_jahr() + 1),))}

        bekannt = self._schreibweise_angleichen(bekannt, gefunden)

        # verschwundene Dateien austragen (nur unterhalb erreichbarer Quellen)
        vorhanden = {str(p) for p, _, _ in gefunden}
        # Was in einem Ordner liegt, der sich gerade nicht lesen ließ (keine Rechte, Netzlaufwerk hakt,
        # Platte während der Suche abgezogen), ist nicht unbedingt weg: nicht austragen, sonst gingen Namen,
        # Personen und von Hand gesetzte Kategorien verloren
        unlesbar_set = set(unlesbar)
        weg = [i for pfad, (i, _, _) in bekannt.items() if pfad not in vorhanden and _unter(pfad, erreichbar + zielordner)
               and pfad not in unlesbar_set and not (unlesbar and _unter(pfad, unlesbar))]
        if unlesbar:
            self._fehler(f"{_zahl(len(unlesbar))} Ordner/Dateien ließen sich nicht lesen und wurden übersprungen, "
                         f"z. B. {unlesbar[0]}")

        # Kopien, die das Programm selbst in einen Zielordner innerhalb der Quellen gelegt hat,
        # nicht als neue Bilder aufnehmen (sonst ist danach alles doppelt im Index)
        alle = gefunden
        if zielordner:  # dort liegt nur Einsortiertes: nichts Neues aufnehmen
            gefunden = [t for t in gefunden if str(t[0]) in bekannt or _unter(str(t[0]), erreichbar)]
        ziel = (self.e.get("sortieren") or {}).get("ziel")
        if ziel and _unter(str(Path(ziel)), erreichbar) and not any(
                _unter(q, [str(Path(ziel))]) for q in erreichbar):  # Ziel liegt echt innerhalb einer Quelle
            gefunden = [t for t in gefunden if str(t[0]) in bekannt or not _unter(str(t[0]), [str(Path(ziel))])]

        # aussortierte Dubletten im Quarantäne-Ordner nicht wieder aufnehmen
        quarantaene = str(quarantaene_ordner(self.e))
        gefunden = [t for t in gefunden if not _unter(str(t[0]), [quarantaene])]

        if weg:
            umgezogen = self._verschobene_finden(bekannt, set(weg), gefunden)
            weg = sorted(set(weg) - umgezogen)
        if weg and len(alle) > len(gefunden):
            # Von Hand in den Zielordner gezogen (oder darin verschoben): dort Unbekanntes wird nicht aufgenommen,
            # das Bild flog deshalb samt Personen und Kategorien aus dem Index
            dabei = {str(t[0]) for t in gefunden}
            im_ziel = [t for t in alle if str(t[0]) not in dabei and not _unter(str(t[0]), [quarantaene])]
            umgezogen = self._verschobene_finden(bekannt, set(weg), im_ziel)
            weg = sorted(set(weg) - umgezogen)
            gefunden += [t for t in im_ziel if str(t[0]) in bekannt]
        if weg:
            weg = self._leere_ordner_behalten(bekannt, weg, erreichbar)
        if weg:
            bilder_entfernen(self.db, weg)

        # Größe und Änderungszeit stammen schon aus der Dateisuche (kein zweiter Zugriff je Datei)
        neu_oder_geaendert, zeitumstellung = [], []
        for p, groesse, mtime in gefunden:
            alt = bekannt.get(str(p))
            if not alt or alt[0] in einlesen or alt[1] != groesse or abs((alt[2] or 0) - mtime) > 1:
                if alt and alt[0] not in einlesen and alt[1] == groesse and abs(abs((alt[2] or 0) - mtime) - 3600) <= 2:
                    # FAT32 (USB-Platten, SD-Karten) speichert Ortszeit: nach jeder Sommer-/Winterzeitumstellung
                    # meldet Windows alle Dateien um genau eine Stunde verschoben. Nicht alles neu analysieren.
                    zeitumstellung.append((mtime, alt[0]))
                else:
                    neu_oder_geaendert.append(p)
        if einlesen:  # auch außerhalb der Bilder-Ordner, z. B. in den Zielordner sortierte
            neu_oder_geaendert += [Path(p) for p, (i, _, _) in bekannt.items()
                                   if i in einlesen and not _unter(p, self._quellen_stand + zielordner) and _datei_da(p)]
        if zeitumstellung:
            with self.db.verbindung() as v:
                v.executemany("UPDATE bilder SET mtime=? WHERE id=?", zeitumstellung)
        neu_pfade = {str(p) for p in neu_oder_geaendert}
        self._scan_stand = {str(p): (g, m) for p, g, m in gefunden if str(p) in neu_pfade}
        datum_offen = self._datum_offen(bekannt, vorhanden - neu_pfade, len(erreichbar) == len(self._quellen_stand))
        del bekannt, vorhanden, neu_pfade
        gesamt = len(neu_oder_geaendert)
        self._setze(phase="metadaten", gesamt=gesamt, fertig=0,
                    meldung=f"{_zahl(len(gefunden))} Dateien, {_zahl(gesamt)} neu oder geändert. Lese Metadaten ...")
        if gesamt:
            self._metadaten_lesen(neu_oder_geaendert)
        self._scan_stand = {}
        if not self._stop.is_set():
            self._haengende_nochmal({str(p) for p, _, _ in gefunden})
        if datum_offen is not None and not self._stop.is_set():
            self._datum_nachholen(datum_offen)
        if not self._stop.is_set():
            self._raw_drehung_nachholen()
            self._schlagwoerter_nachholen()
        # ältere Indexe: Bilder, die nie analysiert werden konnten, hatten keinen Suchtext
        if not self._stop.is_set():
            self.db.suchtext_aktualisieren_viele(
                r["id"] for r in self.db.abfrage("SELECT id FROM bilder WHERE suchtext IS NULL OR suchtext=''"))

    def _leere_ordner_behalten(self, bekannt: dict, weg: list[int], erreichbar: list[str]) -> list[int]:
        """Ein Bilder-Ordner ist noch da, aber völlig leer (Platte im NAS oder am Router abgezogen, Laufwerk nicht
        eingehängt, Synchronisierung hakt): seine Bilder behalten. Sonst waren sie samt Namen, Personen und
        Kategorien von Hand aus dem Index verschwunden. Liefert, was wirklich ausgetragen werden darf."""
        leer = [q for q in erreichbar if metadata.ist_leer(Path(q))]
        if not leer:
            return weg
        voll = [q for q in erreichbar if q not in leer]  # Ordner ineinander: der obere ist da, dann fehlt wirklich etwas
        weg_set, behalten = set(weg), set()
        for q in leer:
            ids = {i for pfad, (i, _, _) in bekannt.items() if i in weg_set and _unter(pfad, [q]) and not _unter(pfad, voll)}
            if len(ids) >= LEER_AB:
                behalten |= ids
                self._fehler(f"Der Bilder-Ordner {q} ist leer, {_zahl(len(ids))} Bilder daraus bleiben im Index "
                             f"(Laufwerk nicht angeschlossen?). Wurden sie wirklich gelöscht, den Ordner in den "
                             f"Einstellungen entfernen.")
        return [i for i in weg if i not in behalten]

    def _zielordner_durchsuchen(self, bekannt: dict, erreichbar: list[str], gefunden: list, unlesbar: list) -> list[str]:
        """In einen Zielordner außerhalb der Bilder-Ordner einsortierte Bilder stehen weiter im Index. Diesen Ordner sah
        sich kein Lauf an: dort im Explorer gelöschte Bilder blieben für immer in der Suche, verschobene waren nicht mehr
        zu öffnen, geänderte wurden nie neu eingelesen. Dasselbe gilt für Zielordner von früher, nachdem ein anderer
        gewählt wurde. Liefert die durchsuchten Zielordner."""
        ziele = [(self.e.get("sortieren") or {}).get("ziel")] + list(self.e.get("fruehere_ziele") or [])
        ziele = list(dict.fromkeys(str(Path(z)) for z in (str(z or "").strip() for z in ziele) if z))
        draussen = [p for p in bekannt if not _unter(p, self._quellen_stand)] if ziele else []
        schon = {os.path.normcase(str(t[0])) for t in gefunden}
        durchsucht: list[str] = []
        for ziel in ziele:
            if not os.path.isdir(ziel):  # nicht angeschlossen: nichts austragen
                continue
            if ziel in erreichbar or _unter(ziel, erreichbar) or not any(_unter(p, [ziel]) for p in draussen):
                continue
            for t in metadata.finde_bilder_mit_stat(Path(ziel), unlesbar=unlesbar):
                p = os.path.normcase(str(t[0]))
                if p not in schon and not _unter(str(t[0]), self._quellen_stand):
                    schon.add(p)  # Zielordner können ineinander liegen
                    gefunden.append(t)
            durchsucht.append(ziel)
        return durchsucht

    def _verschobene_finden(self, bekannt: dict, weg: set[int], gefunden: list) -> set[int]:
        """Im Explorer verschobene Dateien oder umbenannte Ordner: am alten Platz weg, am neuen eine Datei mit
        demselben Namen, derselben Größe und Änderungszeit. Den Pfad im Index anpassen, statt das Bild auszutragen
        (Personen und von Hand gesetzte Kategorien gingen verloren, und alles würde neu analysiert).
        Nur eindeutige Paare: zuerst mit gleichem Namen des Ordners, dann allein nach der Datei, zuletzt mit bis zu
        2 Sekunden Abstand (USB-Platten und Speicherkarten mit FAT32 runden die Änderungszeit beim Verschieben dorthin).
        ``bekannt`` wird angepasst; liefert die Bildnummern."""
        def schluessel(pfad: str, groesse, mtime, mit_ordner: bool, genau: bool):
            p = Path(pfad)
            return (p.name.lower(), p.parent.name.lower() if mit_ordner else "", groesse, int(mtime) if genau else 0)

        alt = {pfad: (g, m) for pfad, (i, g, m) in bekannt.items() if i in weg and g and m}
        neu = {str(p): (g, m) for p, g, m in gefunden if str(p) not in bekannt} if alt else {}
        paare: list[tuple[str, str]] = []
        for mit_ordner, genau in ((True, True), (False, True), (True, False), (False, False)):
            gruppen: dict[tuple, tuple[list, list]] = {}
            for seite, dateien in enumerate((alt, neu)):
                for pfad, (g, m) in dateien.items():
                    gruppen.setdefault(schluessel(pfad, g, m, mit_ordner, genau), ([], []))[seite].append(pfad)
            for a, n in gruppen.values():
                if len(a) == 1 and len(n) == 1 and (genau or abs(alt[a[0]][1] - neu[n[0]][1]) <= 2.01):
                    paare.append((a[0], n[0]))
                    del alt[a[0]], neu[n[0]]
        if not paare:
            return set()
        umzug = [(bekannt[a][0], a, n) for a, n in paare]
        with self.db.verbindung() as v:
            v.executemany("UPDATE bilder SET pfad=? WHERE id=?", [(n, i) for i, _, n in umzug])
            self.db.suchtext_aktualisieren_viele(i for i, _, _ in umzug)  # enthält den Ordner
        for a, n in paare:
            bekannt[n] = bekannt.pop(a)
        log.info("%d verschobene Dateien wiedererkannt, z. B. %s -> %s", len(umzug), umzug[0][1], umzug[0][2])
        for cb in self.nach_umzug:
            cb(umzug)
        return {i for i, _, _ in umzug}

    def _vorschau_nochmal(self) -> None:
        """RAW-Bilder, die nur an fehlendem exiftool scheiterten, neu einlesen, sobald es da ist (exiftool-nachladen.bat):
        die Dateien ändern sich dabei nicht, sie blieben sonst für immer als Fehler stehen. Einmalig auch solche
        "ohne Vorschau": bis Runde 6 scheiterten so auch gesperrte Dateien und Pfade mit besonderen Zeichen."""
        if self.db.meta("png_text_nochmal") != "1":
            # Heile PNG-Bilder mit viel Text oder großem Farbprofil (siehe modelle.py) und umbenannte "RAW"-Dateien galten
            # als kaputt, auch in der Dateiprüfung: einmalig noch einmal versuchen
            with self.db.verbindung() as v:
                v.execute("UPDATE bilder SET fehler=NULL WHERE fehler LIKE ?", (f"{modelle.KEINE_VORSCHAU}%",))
                v.execute("UPDATE bilder SET mtime=0, fehler=NULL WHERE fehler LIKE ?",
                          (f"{modelle.NICHT_UNTERSTUETZT}%.png",))
                if v.execute("SELECT 1 FROM sqlite_master WHERE name='dateipruefung'").fetchone():
                    v.execute("DELETE FROM dateipruefung WHERE detail LIKE '%Decompressed data too large%'")
                v.execute("INSERT OR REPLACE INTO meta VALUES ('png_text_nochmal', '1')")
        if not metadata.exiftool_verfuegbar():
            return
        einmalig = self.db.meta("raw_vorschau_nochmal") != "1"
        with self.db.verbindung() as v:
            v.execute("UPDATE bilder SET mtime=0, fehler=NULL WHERE fehler LIKE ?", (f"{modelle.NICHT_UNTERSTUETZT}%",))
            if einmalig:
                v.execute("UPDATE bilder SET fehler=NULL WHERE fehler LIKE ?", (f"{modelle.KEINE_VORSCHAU}%",))
                # lange Bildschirmfotos wurden stark verkleinert gelesen (siehe modelle.OCR.lesen_lang)
                v.execute("UPDATE bilder SET schritt_ocr=0 WHERE schritt_ocr=1 AND hoehe>2000 AND hoehe>?*breite",
                          (modelle.LANG_AB,))
        if einmalig:
            self.db.meta_setzen("raw_vorschau_nochmal", "1")

    def _schreibweise_angleichen(self, bekannt: dict, gefunden: list) -> dict:
        """Windows unterscheidet Groß- und Kleinschreibung nicht: wurde ein Ordner nur in der Schreibweise geändert
        (Fotos -> fotos) oder so neu eingetragen, sind es dieselben Dateien. Pfade im Index anpassen, statt die
        Bilder auszutragen und ohne Kategorien und Personen neu aufzunehmen. (Linux: normcase ändert nichts.)"""
        neu = [str(p) for p, _, _ in gefunden if str(p) not in bekannt]
        if not neu:
            return bekannt
        vorhanden = {str(p) for p, _, _ in gefunden}
        alt = {os.path.normcase(p): p for p in bekannt if p not in vorhanden}
        paare = [(p, alt[k]) for p in neu if (k := os.path.normcase(p)) in alt]
        if not paare:
            return bekannt
        with self.db.verbindung() as v:
            v.executemany("UPDATE bilder SET pfad=? WHERE id=?", [(p, bekannt[a][0]) for p, a in paare])
        bekannt = dict(bekannt)
        for p, a in paare:
            bekannt[p] = bekannt.pop(a)
        return bekannt

    def _haengende_nochmal(self, vorhanden: set[str]) -> None:
        """Dateien, die beim Einlesen hängen blieben (nur in der Cloud, Netzlaufwerk antwortete nicht), noch einmal
        versuchen. Beim Herunterladen ändern sich Größe und Datum nicht, sie galten deshalb für immer als erledigt.
        Mit kurzem Zeitlimit, und nach drei Hängern nacheinander ist für diesen Lauf Schluss."""
        pfade = [Path(r["pfad"]) for r in self.db.abfrage("SELECT pfad FROM bilder WHERE fehler=?", (HAENGT,))
                 if r["pfad"] in vorhanden]
        # in diesem Lauf gerade erst hängen geblieben: nicht gleich noch einmal
        pfade = [p for p in pfade if str(p) not in self._haengt_jetzt]
        if not pfade or not metadata.exiftool_verfuegbar():
            return
        self._setze(meldung=f"{_zahl(len(pfade))} Dateien, die nicht reagiert haben, werden noch einmal gelesen ...")
        leser = metadata.ExiftoolLeser(creationflags=self.drossel.creationflags(), stop=self._stop)
        leser.ZEITLIMIT = min(leser.ZEITLIMIT, HAENGT_ZEITLIMIT)
        folge = 0
        try:
            for p in pfade:
                with self.drossel.arbeit(self._stop):
                    info = metadata.lies_metadaten([p], exiftool=True, leser=leser)[0]
                if info.haengt:
                    folge += 1
                    if folge >= 3:
                        break
                    continue
                folge = 0
                self._metadaten_speichern([info])
        except InterruptedError:  # angehalten
            pass
        finally:
            leser.schliessen()

    def _datum_offen(self, bekannt: dict, unveraendert: set[str], alle_da: bool) -> list[tuple[int, str]] | None:
        """Einmalig: Bilder, die bisher nur das Datum der Datei oder des Dateinamens haben. Seit Runde 5 und 7 werden
        mehr Angaben erkannt (Fotos vor 1980, Datum ohne Uhrzeit, nur Jahr oder Monat, Facebook ...), unveränderte Dateien
        liest der Index sonst aber nie wieder. None: nichts (mehr) zu tun."""
        if self.db.meta(DATUM_STAND) == "fertig" or not metadata.exiftool_verfuegbar():
            return None
        if not bekannt:  # neuer Index: wird gleich alles mit den jetzigen Regeln gelesen
            self.db.meta_setzen(DATUM_STAND, "fertig")
            return None
        if not alle_da:  # Laufwerk gerade nicht angeschlossen: beim nächsten Lauf
            return None
        ab = int(self.db.meta(DATUM_STAND) or 0)  # nach einem Anhalten dort weitermachen
        return [(r["id"], r["pfad"]) for r in self.db.abfrage(
            "SELECT id, pfad FROM bilder WHERE datum_quelle IN ('dateidatum', 'dateiname') AND id>? "
            "AND COALESCE(fehler, '') NOT IN (?, ?) ORDER BY id", (ab, HAENGT, WIEDERHERGESTELLT))
            if r["pfad"] in unveraendert]

    def _datum_nachholen(self, offen: list[tuple[int, str]]) -> None:
        def speichern(infos):
            with self.db.verbindung() as v:
                v.executemany("UPDATE bilder SET datum=?, datum_quelle=? WHERE pfad=?",
                              [(i.datum.isoformat(sep=" "), i.datum_quelle, str(i.pfad)) for i in infos
                               if i.datum and i.datum_quelle != "dateidatum" and not i.haengt])
        block = 10 * METADATEN_STAPEL
        for start in range(0, len(offen), block):
            teil = offen[start:start + block]
            # Dateien, die nur in der Cloud liegen, nicht dafür herunterladen
            self._metadaten_lesen([Path(p) for _, p in teil if not _nur_in_der_cloud(p)], speichern,
                                  f"Aufnahmedaten werden einmalig nachgelesen ({_zahl(start)} von {_zahl(len(offen))})")
            if self._stop.is_set():
                return
            self.db.meta_setzen(DATUM_STAND, str(teil[-1][0]))
        self.db.meta_setzen(DATUM_STAND, "fertig")

    def _schlagwoerter_nachholen(self) -> None:
        """Einmalig: falsch gelesene Umlaute in schon eingelesenen Schlagwörtern (siehe metadata.umlaute_retten)."""
        if self.db.meta("schlagwort_umlaute") == "1":
            return
        with self.db.schreib_lock:
            neu = []
            for r in self.db.abfrage("SELECT id, schlagwoerter FROM bilder WHERE schlagwoerter != ''"):
                alt = r["schlagwoerter"].split(", ")
                gut = [metadata.umlaute_retten(w) for w in alt]
                if gut != alt:
                    neu.append((", ".join(sorted(set(gut))), r["id"]))
            with self.db.verbindung() as v:
                v.executemany("UPDATE bilder SET schlagwoerter=? WHERE id=?", neu)
                self.db.suchtext_aktualisieren_viele(i for _, i in neu)
        self.db.meta_setzen("schlagwort_umlaute", "1")

    def _raw_drehung_nachholen(self) -> None:
        """Einmalig: hochkant aufgenommene RAW-Bilder lagen bisher quer (siehe modelle.bild_laden), samt Vorschau,
        Gesichtern und Bildvektor. Nur diese neu analysieren."""
        if self.db.meta("raw_drehung") == "1" or not metadata.exiftool_verfuegbar():
            return
        raw = [r for r in self.db.abfrage("SELECT id, pfad FROM bilder WHERE schritt_clip=1")
               if Path(r["pfad"]).suffix.lower() in modelle.RAW_ENDUNGEN]
        if any(not _datei_da(r["pfad"]) for r in raw):
            return  # Laufwerk gerade nicht angeschlossen: beim nächsten Lauf
        gedreht = metadata.gedrehte_bilder([Path(r["pfad"]) for r in raw]) if raw else set()
        if gedreht is None or self._stop.is_set():
            return
        ids = [r["id"] for r in raw if Path(r["pfad"]) in gedreht]
        with self.db.verbindung() as v:
            v.executemany("UPDATE bilder SET schritt_clip=0, schritt_gesichter=0, schritt_ocr=0, "
                          "schritt_beschreibung=0, schritt_lang=0 WHERE id=?", [(i,) for i in ids])
        caches_entfernen(ids)
        self.db.meta_setzen("raw_drehung", "1")

    def _metadaten_lesen(self, pfade: list[Path], speichern=None, meldung: str = "") -> None:
        """Metadaten in Stapeln lesen, mehrere exiftool parallel. Jeder Stapel wird sofort gespeichert:
        ein Abbruch verliert höchstens die gerade laufenden Stapel, der nächste Lauf macht dort weiter."""
        from concurrent.futures import FIRST_COMPLETED, CancelledError, ThreadPoolExecutor, wait
        exiftool = metadata.exiftool_verfuegbar()
        drossel, stop = self.drossel, self._stop
        threads = drossel.threads(METADATEN_THREADS)
        leser_alle: list[metadata.ExiftoolLeser] = []
        lokal = threading.local()
        zeiten = threading.Lock()

        def lesen(teil):
            leser = None
            if exiftool:
                leser = getattr(lokal, "leser", None)
                if leser is None:
                    leser = lokal.leser = metadata.ExiftoolLeser(creationflags=drossel.creationflags(), stop=stop)
                    with zeiten:
                        leser_alle.append(leser)
            with drossel.arbeit(stop):
                return metadata.lies_metadaten(teil, exiftool=exiftool, leser=leser)

        stapel = [pfade[i:i + METADATEN_STAPEL] for i in range(0, len(pfade), METADATEN_STAPEL)]
        fertig, t0 = 0, time.time()
        pool = ThreadPoolExecutor(max_workers=threads, thread_name_prefix="metadaten")
        laufend = set()
        naechster = 0
        try:
            while naechster < len(stapel) or laufend:
                # nur wenige Stapel im Voraus, damit ein Anhalten schnell greift und der Speicher klein bleibt
                while naechster < len(stapel) and len(laufend) < 2 * threads and not self._stop.is_set():
                    laufend.add(pool.submit(lesen, stapel[naechster]))
                    naechster += 1
                if not laufend:
                    break
                erledigt, laufend = wait(laufend, timeout=1.0, return_when=FIRST_COMPLETED)
                for f in erledigt:
                    try:
                        infos = f.result()
                    except (CancelledError, InterruptedError):  # angehalten: der nächste Lauf liest diese Dateien
                        continue
                    (speichern or self._metadaten_speichern)(infos)
                    fertig += len(infos)
                    rest = (len(pfade) - fertig) * (time.time() - t0) / max(1, fertig)
                    self._setze(fertig=fertig, gesamt=len(pfade), meldung=meldung or
                                f"Lese Metadaten ... {_zahl(fertig)} von {_zahl(len(pfade))}, noch etwa {_dauer_text(rest)}")
                if self._stop.is_set() and naechster < len(stapel):
                    naechster = len(stapel)  # nichts Neues mehr anfangen, laufende Stapel noch speichern
                if self._stop.is_set():
                    for f in laufend:
                        f.cancel()  # wartende Stapel gar nicht erst beginnen
        finally:
            pool.shutdown(wait=True, cancel_futures=True)
            for leser in leser_alle:
                leser.schliessen()

    def _metadaten_speichern(self, infos: list) -> None:
        with self.db.verbindung() as v:
            # schon bekannte Dateien behalten ihre Nummer (ON CONFLICT), die dafür vorgesehene bleibt ungenutzt
            erste = neue_nummern(v, "bilder", len(infos))
            for nummer, info in enumerate(infos, erste):
                try:
                    st = info.pfad.stat()
                except OSError:  # inzwischen gelöscht oder Laufwerk weg
                    continue
                # Stand der Dateisuche, also von vor dem Lesen: wurde die Datei währenddessen noch geschrieben (Kopieren
                # läuft, Bildbearbeitung), galten sonst halb gelesene Metadaten für immer als aktuell
                groesse, mtime = self._scan_stand.get(str(info.pfad), (st.st_size, st.st_mtime))
                if info.haengt:
                    self._haengt_jetzt.add(str(info.pfad))
                    self._fehler(f"Metadaten {info.pfad.name}: Datei reagiert nicht (z. B. nur in der Cloud "
                                 f"gespeichert oder Laufwerk antwortet nicht), wird übersprungen")
                try:
                    v.execute("""
                        INSERT INTO bilder (id, pfad, groesse, mtime, datum, datum_quelle, hersteller, modell, kamera,
                                            gps_lat, gps_lon, breite, hoehe, schlagwoerter, fehler)
                        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                        ON CONFLICT(pfad) DO UPDATE SET groesse=excluded.groesse, mtime=excluded.mtime,
                          datum=excluded.datum, datum_quelle=excluded.datum_quelle, hersteller=excluded.hersteller,
                          modell=excluded.modell, kamera=excluded.kamera, gps_lat=excluded.gps_lat,
                          gps_lon=excluded.gps_lon, breite=excluded.breite, hoehe=excluded.hoehe,
                          schlagwoerter=excluded.schlagwoerter, clip=NULL, schritt_clip=0, schritt_ocr=0,
                          schritt_gesichter=0, schritt_beschreibung=0, schritt_lang=0, fehler=excluded.fehler""",
                              (nummer, str(info.pfad), groesse, mtime,
                               info.datum.isoformat(sep=" ") if info.datum else None, info.datum_quelle,
                               info.hersteller, info.modell, info.kamera, info.gps_lat, info.gps_lon,
                               info.breite, info.hoehe, ", ".join(info.schlagwoerter),
                               # hängende Datei nicht analysieren (das Öffnen bliebe genauso hängen);
                               # ändert sie sich (z. B. heruntergeladen), wird sie neu eingelesen
                               HAENGT if info.haengt else None))
                except Exception as ex:  # ein Bild mit seltsamen Metadaten bricht nicht den Lauf ab
                    if ist_beschaedigt(ex):  # liegt nicht am Bild: merken, der nächste Start behebt es
                        raise
                    self._fehler(f"Metadaten {info.pfad.name}: {ex}")
            # Suchtext (Dateiname, Ordner, Kamera) gleich anlegen: so findet die Suche neue Bilder schon
            # während der Analyse läuft, und auch Dateien, die sich nicht analysieren lassen
            pfade = [str(i.pfad) for i in infos]
            self.db.suchtext_aktualisieren_viele(r["id"] for r in self.db.abfrage(
                f"SELECT id FROM bilder WHERE pfad IN ({','.join('?' * len(pfade))})", pfade))
        self.db.clip_vergessen()  # geänderte Dateien verlieren ihren Bildvektor

    # ---------------------------------------------------------- Schritt 2

    def _aktive_schritte(self) -> set[str]:
        e = self.e
        aktiv = {"clip"}
        if e["gesichter"]["aktiv"]:
            aktiv.add("gesichter")
        if e["ocr"]["modus"] != "aus":
            aktiv.add("ocr")
        if e["beschreibung"]["aktiv"]:
            aktiv.add("beschreibung")
        return aktiv

    def _offen(self, aktiv: set[str] | None = None) -> list:
        aktiv = self._aktive_schritte() if aktiv is None else aktiv
        bedingungen = [f"schritt_{s}=0" for s in ("clip", "gesichter", "ocr", "beschreibung") if s in aktiv]
        return self.db.abfrage(f"SELECT id, pfad, schritt_clip, schritt_ocr, schritt_gesichter, "
                               f"schritt_beschreibung FROM bilder WHERE ({' OR '.join(bedingungen)}) "
                               f"AND fehler IS NULL ORDER BY datum DESC")

    def nachzuholen(self) -> int:
        """Bilder, bei denen nach den jetzigen Einstellungen noch ein Schritt fehlt (z. B. Gesichter erst später
        eingeschaltet). Die Statusanzeige zählt nur Bilder ganz ohne Analyse."""
        return len(self._offen())

    def _offen_ohne_fehlende(self, aktiv: set[str] | None = None) -> list:
        fehlt = self._fehlt
        return [z for z in self._offen(aktiv) if z["id"] not in fehlt] if fehlt else self._offen(aktiv)

    def analysieren(self, schritte=None):
        # ein ausgesetzter Schritt bleibt es für den ganzen Lauf, auch im Nachlauf für vorgemerkte Bilder
        # (sonst begann dort die Gesichtserkennung mit derselben kaputten Grafikkarte wieder von vorn)
        aktiv = self._aktive_schritte() - self._ausgesetzt
        self._zuletzt_aktiv = aktiv  # Schritte, die dieser Durchgang wirklich bearbeitet (ohne fehlende Modelle)
        offen = self._offen_ohne_fehlende(aktiv)
        self._setze(phase="analyse", gesamt=len(offen), fertig=0,
                    meldung=f"Analysiere {len(offen)} Bilder (beim ersten Mal werden Modelle geladen) ...")
        if not offen:
            return
        e = self.e
        if not self._rueckfall_geprueft:
            self._rueckfall_geprueft = True
            self.m.rueckfall_vergessen()
        clip = self.m.clip()
        if clip is None:
            raise RuntimeError(f"Bildmodell (CLIP) nicht verfügbar: {self.m.fehler.get('clip')}")
        text_vek = self.db.textvektoren(modelle.PROMPTS_TEXT + modelle.PROMPTS_KEIN_TEXT,
                                        self.m.clip_kennung(), clip)
        n_text = len(modelle.PROMPTS_TEXT)
        gesichter = self.m.gesichter() if "gesichter" in aktiv else None
        ocr = self.m.ocr() if "ocr" in aktiv else None
        beschreiber = self.m.beschreiber() if "beschreibung" in aktiv else None
        # Fehlt ein Zusatzmodell, diesen Schritt auslassen. Sonst würde jedes Bild bei jedem Lauf
        # erneut geladen, weil der Schritt nie als erledigt gilt.
        fehlend = {name for name, m in (("gesichter", gesichter), ("ocr", ocr), ("beschreibung", beschreiber))
                   if name in aktiv and m is None}
        if fehlend:
            for name in sorted(fehlend):
                schluessel = "beschreiber" if name == "beschreibung" else name
                self._fehler(f"{name} übersprungen, Modell nicht verfügbar: {self.m.fehler.get(schluessel)}")
            aktiv -= fehlend
            offen = self._offen_ohne_fehlende(aktiv)
            self._setze(gesamt=len(offen))
            if not offen:
                return
        stapel = max(1, int(e["clip"].get("stapel", 16)))  # 0 in der Einstellungsdatei: jeder Lauf brach ab
        self._gesicht_fehler = FehlerFolge(grenze=5)  # je Bild
        self._besch_fehler = FehlerFolge(grenze=3)    # je Stapel bzw. Einzelversuch
        self._ocr_fehler = FehlerFolge(grenze=5)      # je Bild
        t0 = time.time()
        zeiten = Zeitmessung()
        stapel_liste = [offen[i:i + stapel] for i in range(0, len(offen), stapel)]

        # Fließband, damit die Grafikkarte nicht auf den Prozessor wartet:
        # - mehrere Threads öffnen und verkleinern schon die nächsten Bilder (JPEG-Dekodieren ist der größte Brocken),
        # - Gesichter und Texterkennung des letzten Stapels laufen in einem eigenen Thread,
        #   während die Grafikkarte schon die Bildvektoren des nächsten Stapels rechnet.
        # Die Bibliotheken (Pillow, OpenCV, onnxruntime, PyTorch) geben dabei den Python-Lock frei.
        from concurrent.futures import ThreadPoolExecutor
        drossel = self.drossel
        lader = ThreadPoolExecutor(max_workers=drossel.threads(LADE_THREADS), thread_name_prefix="bild-laden")
        nach = ThreadPoolExecutor(max_workers=2, thread_name_prefix="gesichter-ocr")  # Gesichter | Text
        tensoren: dict = {}      # schon in den Lade-Threads vorbereitete Eingaben fürs Bildmodell
        vorrat: list = []        # Futures der vorgeladenen Stapel (je Stapel eine Liste)
        laufend = None           # (Stapel, [Futures]) Gesichter/OCR des vorigen Stapels
        fertig = {"n": 0, "lock": threading.Lock()}

        def vorladen():
            while len(vorrat) < VORLADEN_STAPEL and naechster[0] < len(stapel_liste):
                vorrat.append([lader.submit(self._bild_vorbereiten, z, zeiten, clip, tensoren) for z in stapel_liste[naechster[0]]])
                naechster[0] += 1

        def nach_abwarten():
            if laufend is not None:
                stapel_fertig, futures = laufend
                for f in futures:
                    f.result()  # Fehler darin sind schon je Bild abgefangen
                self.db.suchtext_aktualisieren_viele([z["id"] for z, _ in stapel_fertig])
                with fertig["lock"]:
                    fertig["n"] += len(stapel_fertig)
                dauer = time.time() - t0
                rest = (len(offen) - fertig["n"]) * dauer / max(1, fertig["n"])
                self._setze(fertig=fertig["n"], meldung=f"Analysiere Bilder ... noch etwa {_dauer_text(rest)}")

        naechster = [0]
        try:
            vorladen()
            for _ in range(len(stapel_liste)):
                if self._stop.is_set():
                    return
                if aus := aktiv - self._aktive_schritte():
                    # Während des Laufs in den Einstellungen ausgeschaltet: nicht für alle übrigen Bilder zu Ende führen.
                    # Hier aufhören, _durchgang macht mit den Bildern weiter, denen sonst noch etwas fehlt
                    aktiv -= aus
                    break
                with zeiten.messen("warten_auf_bilder"):
                    ergebnisse = [f.result() for f in vorrat.pop(0)]
                vorladen()
                geladen = [x for x in ergebnisse if x is not None]
                with fertig["lock"]:
                    fertig["n"] += len(ergebnisse) - len(geladen)  # unlesbare Bilder zählen als erledigt
                if not geladen:
                    continue
                z_letzt = geladen[-1][0]
                self._setze(aktuell=z_letzt["id"], aktuell_pfad=z_letzt["pfad"])

                # Bildvektoren im Stapel (Grafikkarte)
                brauchen_clip = [(z, img) for z, img in geladen if not z["schritt_clip"]]
                vek_map = {}
                if brauchen_clip:
                    with drossel.arbeit(self._stop), zeiten.messen("clip", len(brauchen_clip)):
                        brauchen_clip, vek = self._clip_stapel(clip, brauchen_clip, tensoren)
                    if len(brauchen_clip) < len(geladen):
                        geladen = [(z, img) for z, img in geladen if z["id"] not in self._gesperrt]
                if brauchen_clip:
                    pt = modelle.softmax(vek @ text_vek.T)[:, :n_text].sum(axis=1)
                    with self.db.verbindung() as v:
                        for (z, _), x, t in zip(brauchen_clip, vek, pt):
                            v.execute("UPDATE bilder SET clip=?, textlastig=?, schritt_clip=1 WHERE id=?",
                                      (vektor_zu_blob(x), float(t), z["id"]))
                            vek_map[z["id"]] = float(t)
                    self.db.clip_vergessen()

                # Beschreibungen im Stapel (Grafikkarte)
                if beschreiber and not self._besch_fehler.aus:
                    brauchen = [(z, img) for z, img in geladen if not z["schritt_beschreibung"]]
                    if brauchen:
                        with drossel.arbeit(self._stop), zeiten.messen("beschreibung", len(brauchen)):
                            self._beschreiben_stapel(beschreiber, brauchen)

                # Gesichter und Text des vorigen Stapels müssen fertig sein, bevor dieser startet
                with zeiten.messen("warten_auf_gesichter_ocr"):
                    nach_abwarten()
                for z, _ in geladen:
                    tensoren.pop(z["id"], None)
                laufend = (geladen, [nach.submit(self._gesichter_stapel, geladen, gesichter, zeiten),
                                     nach.submit(self._text_stapel, geladen, vek_map, ocr, zeiten)])
                zeiten.stapel_fertig(len(geladen))
                self._setze(zeiten=zeiten.text())  # auch in der Oberfläche (Einstellungen > Status)
            nach_abwarten()
            laufend = None
            self._setze(fertig=len(offen))
        finally:
            if laufend is not None:  # angehalten: angefangenen Stapel noch sauber abschließen
                try:
                    nach_abwarten()
                except Exception:
                    log.exception("Abschluss des letzten Stapels")
            for liste in vorrat:
                for f in liste:
                    f.cancel()
            lader.shutdown(wait=True, cancel_futures=True)
            nach.shutdown(wait=True)
            # einzelne Bilder, an denen ein Modell scheiterte, das sonst lief: erledigt
            self._als_erledigt("schritt_gesichter", self._gesicht_fehler.abschluss())
            self._als_erledigt("schritt_beschreibung", self._besch_fehler.abschluss())
            self._als_erledigt("schritt_ocr", self._ocr_fehler.abschluss())
            zeiten.protokollieren(endgueltig=True)

    def _clip_stapel(self, clip, brauchen: list, tensoren: dict) -> tuple[list, np.ndarray]:
        """Bildvektoren für einen Stapel: (Bilder, Vektoren). Scheitert er, einzeln versuchen: ein einziges Bild, an
        dem das Modell scheitert, brach sonst jeden Lauf an derselben Stelle ab, und der Rest kam nie dran.
        Scheitert auch ein Probebild, liegt es am Modell: dann bricht der Lauf mit der Meldung ab."""
        eingaben = [tensoren.pop(z["id"], img) for z, img in brauchen]
        try:
            return brauchen, clip.bilder(eingaben)
        except Exception:
            gut, vek, letzter = [], [], None
            for (z, img), x in zip(brauchen, eingaben):
                try:
                    vek.append(clip.bilder([x])[0])
                    gut.append((z, img))
                except Exception as ex:
                    letzter = ex
                    self._fehler(f"Bildanalyse {Path(z['pfad']).name}: {ex}")
                    self._gesperrt.add(z["id"])  # in diesem Lauf nicht noch einmal, beim nächsten wieder
                    self._fehlt.add(z["id"])
            if not gut:
                # Zwei unbrauchbare Bilder allein im Stapel: das hielt jeder Lauf für ein kaputtes Modell und brach vor dem
                # Einordnen ab. Ein Probebild zeigt, woran es liegt
                try:
                    clip.bilder([Image.new("RGB", (224, 224), "gray")])
                except Exception:
                    raise letzter from None
            return gut, (np.stack(vek) if vek else np.zeros((0, 0), dtype=np.float32))

    def _bild_vorbereiten(self, z, zeiten: "Zeitmessung", clip=None, tensoren: dict | None = None):
        """Bild öffnen, verkleinern, Vorschau speichern und fürs Bildmodell vorbereiten (läuft in einem
        Lade-Thread, damit die Grafikkarte nicht auf den Prozessor warten muss)."""
        if self._stop.is_set():
            return None
        if not _datei_da(z["pfad"]):
            # Laufwerk getrennt: gar nicht erst öffnen (bei fehlender Datei versucht bild_laden noch
            # dreimal exiftool, bei 100.000 Bildern einer abgezogenen Platte wären das Stunden)
            self._fehlt.add(z["id"])
            return None
        try:
            with self.drossel.arbeit(self._stop):
                with zeiten.messen("laden"):
                    img = modelle.bild_laden(Path(z["pfad"]), max_kante=2000)
                    try:
                        vorschau_erzeugen(z["id"], img)
                    except OSError as ex:
                        # Vorschau ließ sich nicht speichern (z. B. Festplatte des Programmordners voll):
                        # das Bild ist nicht kaputt, die Oberfläche erzeugt die Vorschau später selbst
                        self._fehler(f"Vorschaubild {Path(z['pfad']).name} nicht gespeichert: {ex}")
                        caches_entfernen(bild_ids=[z["id"]])
                if tensoren is not None and not z["schritt_clip"] and hasattr(clip, "vorbereiten"):
                    try:
                        with zeiten.messen("clip_vorbereiten"):
                            tensoren[z["id"]] = clip.vorbereiten(img)
                    except Exception as ex:
                        # z. B. Arbeitsspeicher knapp (meldet PyTorch als RuntimeError): das Bild ist nicht kaputt,
                        # clip.bilder bereitet es gleich selbst vor
                        log.info("Bild %s nicht vorab vorbereitet: %s", z["pfad"], ex)
            return z, img
        except Exception as ex:
            if not modelle.voruebergehend(ex) or not _datei_da(z["pfad"]):
                return self._nicht_ladbar(z, ex)
            # von einem anderen Programm gesperrt oder Arbeitsspeicher voll: nicht kaputt, nächster Lauf
            self._fehler(f"{Path(z['pfad']).name} ließ sich gerade nicht öffnen, kommt beim nächsten Lauf dran: "
                         f"{ex or type(ex).__name__}")
            self._gesperrt.add(z["id"])
            self._fehlt.add(z["id"])
            return None

    def _nicht_ladbar(self, z, ex: Exception) -> None:
        if not _datei_da(z["pfad"]):
            # Datei (oder das ganze Laufwerk) beim Lesen verschwunden: nicht dauerhaft als kaputt
            # markieren, sonst wird das Bild nach dem Wiederanstecken nie analysiert. Der nächste Lauf
            # trägt verschwundene Dateien aus oder analysiert sie, wenn sie wieder da sind.
            self._fehlt.add(z["id"])
            return
        with self.db.verbindung() as v:
            v.execute("UPDATE bilder SET fehler=? WHERE id=?", (str(ex)[:300], z["id"]))

    def _gesichter_stapel(self, geladen, gesichter, zeiten: "Zeitmessung"):
        """Gesichter für einen Stapel (eigener Thread, parallel zur Texterkennung)."""
        if not gesichter:
            return
        folge = self._gesicht_fehler
        for z, img in geladen:
            if z["schritt_gesichter"] or folge.aus:
                continue
            try:
                with self.drossel.arbeit(self._stop), zeiten.messen("gesichter"):
                    gef = gesichter.finde(img)
            except Exception as ex:
                self._fehler(f"Gesichter {Path(z['pfad']).name}: {ex}")
                if folge.fehler([z["id"]]):
                    self._schritt_aussetzen("gesichter", "Gesichtserkennung")
                continue
            try:
                bw, bh = img.size  # Boxen relativ (0..1) speichern
                with self.db.schreib_lock:  # Korrekturen des Nutzers zwischen Lesen und Schreiben gingen sonst verloren
                    self._gesichter_speichern(z["id"], gef, bw, bh, getattr(gesichter, "kennung", modelle.GESICHT_KENNUNG))
            except Exception as ex:
                self._fehler(f"Gesichter {Path(z['pfad']).name}: {ex}")
            self._als_erledigt("schritt_gesichter", folge.erfolg())

    def _beschreiben_stapel(self, beschreiber, brauchen) -> None:
        """Kurze Beschreibungen für einen Stapel. Scheitert der Stapel, einzeln versuchen: so hält ein
        einzelnes Bild, an dem das Modell scheitert, nicht die anderen auf (und nicht jeden Lauf)."""
        folge = self._besch_fehler
        try:
            ergebnisse = list(zip(brauchen, beschreiber.beschreiben([img for _, img in brauchen])))
        except Exception as ex:
            self._fehler(f"Beschreibung: {ex}")
            if len(brauchen) == 1:
                if folge.fehler([brauchen[0][0]["id"]]):
                    self._schritt_aussetzen("beschreibung", "Bildbeschreibung")
                return
            ergebnisse = []
            for z, img in brauchen:
                if folge.aus or self._stop.is_set():
                    break
                try:
                    ergebnisse.append(((z, img), beschreiber.beschreiben([img])[0]))
                except Exception as ex1:
                    self._fehler(f"Beschreibung {Path(z['pfad']).name}: {ex1}")
                    if folge.fehler([z["id"]]):
                        self._schritt_aussetzen("beschreibung", "Bildbeschreibung")
        if ergebnisse:
            with self.db.verbindung() as v:
                for (z, _), (de, en) in ergebnisse:
                    v.execute("UPDATE bilder SET beschreibung=?, beschreibung_en=?, "
                              "schritt_beschreibung=1 WHERE id=?", (de, en, z["id"]))
                self.db.suchtext_aktualisieren_viele(z["id"] for (z, _), _ in ergebnisse)
            self._als_erledigt("schritt_beschreibung", folge.erfolg())

    def _schritt_aussetzen(self, schritt: str, name: str) -> None:
        self._fehler(f"{name} für den Rest dieses Laufs ausgesetzt (scheitert bei mehreren Bildern nacheinander). "
                     f"Die Bilder bleiben offen und kommen beim nächsten Lauf dran.")
        self._zuletzt_aktiv.discard(schritt)  # nicht im selben Lauf gleich noch einmal versuchen
        self._ausgesetzt.add(schritt)

    def _als_erledigt(self, spalte: str, ids: list[int]) -> None:
        if ids:
            with self.db.verbindung() as v:
                v.executemany(f"UPDATE bilder SET {spalte}=1 WHERE id=?", [(i,) for i in ids])

    def _text_stapel(self, geladen, vek_map, ocr, zeiten: "Zeitmessung"):
        """Texterkennung für einen Stapel (eigener Thread, parallel zu den Gesichtern)."""
        if not ocr:
            return
        e = self.e
        folge = self._ocr_fehler
        for z, img in geladen:
            if z["schritt_ocr"] or folge.aus:
                continue
            text = ""
            textlastig = vek_map.get(z["id"])
            if textlastig is None:
                r = self.db.eins("SELECT textlastig FROM bilder WHERE id=?", (z["id"],))
                if r is None:
                    # inzwischen aus dem Index entfernt (z. B. Dubletten aussortiert, während der Index läuft):
                    # überspringen statt den ganzen Lauf mit einem Fehler abzubrechen
                    continue
                textlastig = r["textlastig"] or 0
            pfad = Path(z["pfad"])
            modus = e["ocr"]["modus"]
            if modus == "aus":  # gerade ausgeschaltet: offen lassen, sonst galt das Bild auch nach dem Einschalten als gelesen
                continue
            lohnt = (modus == "alle" or textlastig >= 0.5
                     or pfad.suffix.lower() in TEXT_ENDUNGEN or any(w in pfad.name.lower() for w in ("screenshot", "bildschirmfoto")))
            if lohnt:
                try:
                    with self.drossel.arbeit(self._stop), zeiten.messen("ocr"):
                        text = self._text_lesen(ocr, pfad, img)
                except Exception as ex:
                    # Wie bei Gesichtern: früher galt das Bild trotzdem als gelesen (ohne Text). Lief die
                    # Texterkennung gar nicht (Sprachpaket, Treiber), blieb so der ganze Index ohne Text.
                    self._fehler(f"Texterkennung {pfad.name}: {ex}")
                    if folge.fehler([z["id"]]):
                        self._schritt_aussetzen("ocr", "Texterkennung")
                    continue
                self._als_erledigt("schritt_ocr", folge.erfolg())
            with self.db.verbindung() as v:
                # Inzwischen auf "alle" umgestellt: das Bild wurde nur übersprungen und soll noch gelesen werden
                if lohnt or e["ocr"]["modus"] == modus:
                    v.execute("UPDATE bilder SET ocr_text=?, schritt_ocr=1 WHERE id=?", (text, z["id"]))
                    self.db.suchtext_aktualisieren(z["id"])

    def _text_lesen(self, ocr, pfad: Path, img) -> str:
        if img.height > modelle.LANG_AB * img.width and hasattr(ocr, "lesen_lang"):
            try:
                voll = modelle.bild_laden(pfad)
            except (OSError, ValueError, MemoryError) as ex:
                log.info("%s nicht in voller Größe gelesen: %s", pfad.name, ex)
            else:
                if modelle.ist_lang(*voll.size):
                    return ocr.lesen_lang(voll)
        return ocr.lesen(img)

    # ---------------------------------------------------------- Schritt 3 (optional)

    def offen_lang(self) -> int:
        return self.db.eins("SELECT COUNT(*) AS n FROM bilder WHERE schritt_lang=0 AND schritt_clip=1 "
                            "AND fehler IS NULL")["n"]

    def satzvektoren_nachtragen(self) -> int:
        """Nach einem Wechsel des Bildmodells: Satzvektoren vorhandener ausführlicher Beschreibungen neu
        berechnen (geht schnell, das Beschreibungsmodell wird dafür nicht gebraucht). Sonst fand die
        Bedeutungssuche in den Beschreibungen nichts mehr oder verglich Vektoren zweier Modelle."""
        offen = self.db.abfrage("SELECT id, beschreibung_lang FROM bilder WHERE beschreibung_lang_vek IS NULL "
                                "AND beschreibung_lang IS NOT NULL AND beschreibung_lang != ''")
        if not offen:
            return 0
        clip = self.m.clip()
        if clip is None:
            return 0
        n = 0
        for i in range(0, len(offen), 64):
            if self._stop.is_set():
                break
            updates = []
            for z in offen[i:i + 64]:
                saetze = modelle.saetze_trennen(z["beschreibung_lang"])[:12]
                if saetze:
                    try:
                        with self.drossel.arbeit(self._stop):
                            updates.append((saetze_zu_blob(clip.texte(saetze)), z["id"]))
                    except Exception as ex:  # ein Fehler hier soll den Indexlauf nicht abbrechen
                        self._fehler(f"Satzvektoren: {ex}")
                        return n
            with self.db.verbindung() as v:
                v.executemany("UPDATE bilder SET beschreibung_lang_vek=? WHERE id=?", updates)
            n += len(updates)
        return n

    def ausfuehrlich_beschreiben(self):
        """Ausführliche Beschreibungen, als eigener Durchgang nach der normalen Analyse: so ist die Suche
        schnell fertig, und auf der Grafikkarte liegt nur dieses Modell neben dem Bildmodell."""
        a = self.e["beschreibung"]["ausfuehrlich"]
        offen = self._lang_offen()
        if not offen or "lang" in self._ausgesetzt:
            return
        if not modelle.ausfuehrlich_vorhanden(a["modell"]):
            gestartet = self.m.download.starten(a["modell"])
            self._fehler("Ausführliche Beschreibungen: das Modell wird noch heruntergeladen"
                         + (" (gerade gestartet)" if gestartet else "") + ". Danach geht es von selbst weiter.")
            return
        self.m.entladen("beschreiber")  # kurzes Beschreibungsmodell freigeben: Platz auf der Grafikkarte
        self._setze(phase="beschreibung_lang", gesamt=len(offen), fertig=0,
                    meldung=f"Ausführliche Beschreibungen für {len(offen)} Bilder: Modell wird geladen ...")
        besch = self.m.ausfuehrlich()
        if besch is None:
            self._ausgesetzt.add("lang")
            self._fehler(f"Ausführliche Beschreibungen übersprungen: {self.m.fehler.get('ausfuehrlich')}")
            return
        clip = self.m.clip()
        kennung = f"{a['modell']}/{a['stufe']}"
        stapel = max(1, int(a.get("stapel", 2)))
        t0, erledigt = time.time(), 0
        folge = FehlerFolge(grenze=3)
        try:
            for i in range(0, len(offen), stapel):
                if self._stop.is_set():
                    return
                jetzt = self.e["beschreibung"]["ausfuehrlich"]
                if not jetzt["aktiv"] or (jetzt["modell"], jetzt["stufe"]) != (a["modell"], a["stufe"]):
                    # ausgeschaltet oder anders gewählt: das galt bisher erst beim nächsten Lauf, dieser schrieb unter
                    # Umständen noch Stunden weiter. Mit neuer Auswahl macht der nächste Durchgang damit weiter
                    return
                teil, geladen = offen[i:i + stapel], []
                for z in teil:
                    if not _datei_da(z["pfad"]):
                        self._fehlt.add(z["id"])  # Laufwerk getrennt: beim nächsten Lauf nachholen
                        continue
                    try:
                        geladen.append((z, modelle.bild_laden(Path(z["pfad"]), max_kante=1024)))
                        self._setze(aktuell=z["id"], aktuell_pfad=z["pfad"])
                    except Exception as ex:  # Datei kaputt: nicht bei jedem Lauf neu versuchen
                        self._fehler(f"Ausführliche Beschreibung {Path(z['pfad']).name}: {ex}")
                        if modelle.voruebergehend(ex) or not _datei_da(z["pfad"]):
                            self._lang_spaeter.add(z["id"])
                            continue  # gesperrt oder Laufwerk getrennt: beim nächsten Lauf nachholen
                        with self.db.verbindung() as v:
                            v.execute("UPDATE bilder SET schritt_lang=1 WHERE id=?", (z["id"],))
                if not geladen:
                    continue
                texte = self._ausfuehrlich_stapel(besch, geladen, folge)
                if texte:
                    self._als_erledigt("schritt_lang", folge.erfolg())
                for z, (de, en, saetze) in texte:
                    vek = None
                    if clip is not None and saetze:
                        try:
                            vek = saetze_zu_blob(clip.texte(saetze[:12]))
                        except Exception as ex:
                            self._fehler(f"Satzvektoren: {ex}")
                    with self.db.verbindung() as v:
                        v.execute("UPDATE bilder SET beschreibung_lang=?, beschreibung_lang_en=?, "
                                  "beschreibung_lang_vek=?, beschreibung_lang_modell=?, schritt_lang=1 WHERE id=?",
                                  (de, en, vek, kennung, z["id"]))
                        self.db.suchtext_aktualisieren(z["id"])
                    erledigt += 1
                if folge.aus:  # Modell läuft gar nicht: nicht 10.000 Bilder lang probieren
                    self._ausgesetzt.add("lang")
                    self._fehler("Ausführliche Beschreibungen angehalten (3 Fehler nacheinander).")
                    return
                dauer = time.time() - t0
                je_bild = dauer / max(1, erledigt)
                if erledigt >= 3:
                    self.db.meta_setzen("lang_sek_pro_bild", f"{je_bild:.2f}")
                self._setze(fertig=min(len(offen), i + len(teil)),
                            meldung=f"Ausführliche Beschreibungen ({je_bild:.1f} s je Bild auf "
                                    f"{besch.geraet_name}) ... noch etwa {_dauer_text((len(offen) - erledigt) * je_bild)}")
        finally:
            self._als_erledigt("schritt_lang", folge.abschluss())
            self.m.entladen("ausfuehrlich")  # Grafikspeicher wieder freigeben

    def _ausfuehrlich_stapel(self, besch, geladen: list, folge: FehlerFolge) -> list:
        """[(Bildzeile, (deutsch, englisch, Sätze))]. Scheitert der Stapel, einzeln versuchen: sonst blieb auch das
        gute Bild neben einem unlesbaren ohne Beschreibung, und jeder Lauf lud dafür das große Modell neu."""
        try:
            with self.drossel.arbeit(self._stop):
                return list(zip([z for z, _ in geladen], besch.beschreiben([img for _, img in geladen])))
        except Exception as ex:
            if len(geladen) == 1:
                self._fehler(f"Ausführliche Beschreibung {Path(geladen[0][0]['pfad']).name}: {ex}")
                self._lang_spaeter.add(geladen[0][0]["id"])
                folge.fehler([geladen[0][0]["id"]])
                return []
        erg = []
        for paar in geladen:
            if folge.aus or self._stop.is_set():
                break
            teil = self._ausfuehrlich_stapel(besch, [paar], folge)
            if teil:
                self._als_erledigt("schritt_lang", folge.erfolg())
            erg += teil
        return erg

    def _gesichter_speichern(self, bild_id: int, gef: list[dict], bw: int, bh: int, kennung: str) -> None:
        """Ersetzt die Gesichter eines Bildes. Was der Nutzer an derselben Stelle festgelegt hat
        (Person, "Nicht diese Person", "kein Gesicht"), wird auf das neue Gesicht übertragen."""
        if not self.db.eins("SELECT 1 FROM bilder WHERE id=?", (bild_id,)):
            return  # Bild wurde während der Analyse aus dem Index entfernt
        alte = [dict(r) for r in self.db.abfrage(
            "SELECT g.id, g.x, g.y, g.w, g.h, g.person_id, g.person_fest, g.ignoriert, g.modell, g.vektor, "
            "       (p.name IS NOT NULL OR p.fest=1) AS person_bleibt "
            "FROM gesichter g LEFT JOIN personen p ON p.id=g.person_id WHERE g.bild_id=?", (bild_id,))]
        abgelehnt: dict[int, list[int]] = {}
        if alte:
            for r in self.db.abfrage(f"SELECT gesicht_id, person_id FROM gesicht_abgelehnt WHERE gesicht_id IN "
                                     f"({','.join('?' * len(alte))})", [a["id"] for a in alte]):
                abgelehnt.setdefault(r["gesicht_id"], []).append(r["person_id"])
        boxen = [(g["x"] / bw, g["y"] / bh, g["w"] / bw, g["h"] / bh) for g in gef]
        vorgaenger = personen.uebernahme_finden(alte, boxen, [g["vektor"] for g in gef], kennung)
        neue = []
        with self.db.verbindung() as v:
            nummer = neue_nummern(v, "gesichter", len(gef))  # vor dem Löschen: nie eine alte Nummer wiederverwenden
            v.execute("DELETE FROM gesichter WHERE bild_id=?", (bild_id,))
            for gid, (g, box, alt) in enumerate(zip(gef, boxen, vorgaenger), nummer):
                person_id, fest, ignoriert = None, 0, 0
                if alt:
                    ignoriert = alt["ignoriert"] or 0
                    # nur Zuordnungen übernehmen, die der Nutzer gesehen hat; der Rest wird neu gruppiert
                    if alt["person_id"] and (alt["person_fest"] or alt["person_bleibt"]):
                        person_id, fest = alt["person_id"], alt["person_fest"] or 0
                v.execute("INSERT INTO gesichter (id, bild_id, x, y, w, h, score, qualitaet, modell, vektor, "
                          "person_id, person_fest, ignoriert) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                          (gid, bild_id, *box, g["score"], g.get("qualitaet", g["score"]), kennung,
                           vektor_zu_blob(g["vektor"]), person_id, fest, ignoriert))
                neue.append(gid)
                if alt:
                    v.executemany("INSERT OR IGNORE INTO gesicht_abgelehnt VALUES (?,?)",
                                  [(gid, pid) for pid in abgelehnt.get(alt["id"], [])])
            v.execute("UPDATE bilder SET schritt_gesichter=1, anzahl_gesichter=? WHERE id=?",
                      (sum(1 for g, a in zip(gef, vorgaenger) if not (a and a["ignoriert"])), bild_id))
            if alte:  # Personennamen stehen im Suchtext
                self.db.suchtext_aktualisieren(bild_id)
        # auch unter den neuen Nummern: SQLite vergibt sie neu, und ein liegen gebliebener Ausschnitt (Datei war
        # beim Löschen gerade offen) zeigte sonst dauerhaft ein fremdes Gesicht
        caches_entfernen(gesicht_ids=[a["id"] for a in alte] + neue)

    def _fehler(self, text):
        log.warning(text)
        if len(self.status["fehler"]) < 50:
            self.status["fehler"].append(text)


def _datei_da(pfad: str) -> bool:
    try:
        return Path(pfad).is_file()
    except OSError:
        return False


def _nur_in_der_cloud(pfad: str) -> bool:
    """OneDrive und Ähnliches unter Windows: beim Öffnen würde die Datei erst heruntergeladen."""
    try:
        return bool(getattr(os.stat(pfad), "st_file_attributes", 0) & 0x401000)  # RECALL_ON_DATA_ACCESS | OFFLINE
    except OSError:
        return True


def _zahl(n: int) -> str:
    return f"{n:,}".replace(",", ".")


def _dauer_text(sek: float) -> str:
    if sek < 90:
        return f"{int(sek)} s"
    if sek < 5400:
        return f"{int(sek / 60)} min"
    return f"{sek / 3600:.1f} h"


SATZZEICHEN = "\"'„“”‚‘’«»,;:!?()[]{}"


_SATZENDE = re.compile(r"(?<=[^\W\d_]{5})(?:\.+|…)(?=[\"'”“’‘«»)\]!?]*$)")


def text_suche_bedingung(begriffe: str) -> tuple[str, list]:
    """SQL-Bedingung: alle Wörter müssen im Suchtext vorkommen."""
    # Anführungszeichen und Satzzeichen am Wortrand ("„Rechnung“", "Müller,") gehören nicht zum Begriff;
    # Punkte bleiben (Dateinamen wie "IMG_0001.jpg", "St. Gallen"), außer am Ende eines längeren Worts ("am Strand.")
    paare = []  # (Wort wie im Suchtext, andere Schreibweise oder dasselbe)
    for roh in (begriffe or "").split():
        roh = _SATZENDE.sub("", roh)
        # "München" findet auch den Ordner "Muenchen", "Muenchen" auch München
        anders = mit_umlaut_e(roh).strip(SATZZEICHEN)
        for w in (w.strip(SATZZEICHEN) for w in normalisiere(roh).split()):
            if anders == w and len(w) >= 5:
                anders = ohne_umlaut_e(w)
            paare.append((w, anders if " " not in anders else w))
    andere = dict(paare)
    woerter = [w for w, _ in paare if w]
    # einzelne Zeichen zwischen Wörtern ("Rechnung & Angebot", "Rom - Neapel") sind kein Suchbegriff
    woerter = [w for w in woerter if any(c.isalnum() for c in w)] or woerter
    # "Strand auf Kreta" fand kein Foto von dort, in dessen Texten nicht zufällig auch "auf" vorkam
    woerter = [w for w in woerter if w not in personen.FUELLWOERTER] or woerter
    # sehr langer eingefügter Text: SQLite nimmt höchstens 1000 verknüpfte Bedingungen
    woerter = list(dict.fromkeys(woerter))[:200]
    if not woerter:
        return ("0=1" if (begriffe or "").strip() else "1=1"), []  # nur Satzzeichen: nichts finden
    # _ und % sind in LIKE Platzhalter, in Dateinamen (IMG_2023) aber normale Zeichen. * ist wie im Explorer einer
    # ("IMG_01*", "*.png"): als Zeichen gesucht fand es nie etwas
    bed, par = [], []
    for w in woerter:
        formen = list(dict.fromkeys((w, andere[w] or w)))
        bed.append("(" + " OR ".join("suchtext LIKE ? ESCAPE '\\'" for _ in formen) + ")")
        par += ["%" + f.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_").replace("*", "%") + "%" for f in formen]
    return " AND ".join(bed), par


__all__ = ["Indexer", "Modelle", "alle_neu_einordnen", "lade_themen", "vorschau_pfad", "np"]
