"""Metadaten lesen: bevorzugt über exiftool, sonst über Pillow.

Liefert pro Bild ein ``BildInfo`` mit Aufnahmedatum (und woher es stammt),
Kamera, GPS-Koordinaten, vorhandenen Schlagwörtern und Software.
"""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

BILD_ENDUNGEN = {
    ".jpg", ".jpeg", ".jfif", ".jpe", ".png", ".heic", ".heif", ".tif", ".tiff", ".webp", ".gif",
    ".bmp", ".dng", ".cr2", ".cr3", ".nef", ".arw", ".orf", ".rw2", ".raf",
}
VIDEO_ENDUNGEN = {".mov", ".mp4", ".m4v", ".avi", ".3gp", ".mts"}


@dataclass
class BildInfo:
    pfad: Path
    groesse: int = 0
    datum: datetime | None = None
    datum_quelle: str = ""          # exif | dateiname | dateidatum
    hersteller: str = ""
    modell: str = ""
    gps_lat: float | None = None
    gps_lon: float | None = None
    software: str = ""
    breite: int | None = None
    hoehe: int | None = None
    schlagwoerter: list[str] = field(default_factory=list)
    haengt: bool = False            # exiftool blieb an der Datei hängen (nicht lesbar)

    @property
    def kamera(self) -> str:
        """Kurzname der Kamera, z. B. 'Apple iPhone 15' -> 'iPhone15'."""
        m = self.modell.strip()
        h = self.hersteller.strip()
        if h and m.lower().startswith(h.split()[0].lower()):
            name = m
        else:
            name = m or h
        return re.sub(r"[^A-Za-z0-9]+", "", name) or "Unbekannt"


def exiftool_verfuegbar() -> bool:
    return shutil.which("exiftool") is not None


def finde_bilder(quelle: Path, videos: bool = False) -> list[Path]:
    return [p for p, _, _ in finde_bilder_mit_stat(quelle, videos)]


QUARANTAENE_KENNUNG = ".imgsortsearch-quarantaene"
# Papierkörbe von Windows und NAS-Geräten: ist ein ganzes Laufwerk als Bilder-Ordner eingetragen, kamen gelöschte
# (und hier in den Papierkorb aussortierte) Bilder von dort als neue Bilder wieder in den Index
_SYSTEM_ORDNER = {"$recycle.bin", "recycler", "system volume information", "#recycle", "#snapshot", "lost+found"}


def _eigene_dateien(namen: set[str]) -> bool:
    """Datenordner von ImgSortSearch (auch von einer früheren Installation oder in einer Datensicherung) oder eine
    Python-Umgebung: liegt das Programm in einem Bilder-Ordner, wurde sonst jedes Vorschaubild selbst wieder ein Bild
    im Index, mit eigener Vorschau, und bei jedem Lauf kamen neue dazu."""
    return ("index.sqlite" in namen and bool(namen & {"vorschau", "einstellungen.json"})) or "pyvenv.cfg" in namen


def ist_leer(ordner: Path) -> bool:
    """Gar nichts drin außer dem, was Windows selbst anlegt? (nicht: lässt sich nicht lesen)"""
    try:
        return all(d.name.startswith(".") or d.name.lower() in _SYSTEM_ORDNER | {"desktop.ini", "thumbs.db"}
                   for d in os.scandir(ordner))
    except OSError:
        return False


def finde_bilder_mit_stat(quelle: Path, videos: bool = False, gefunden=None,
                          unlesbar: list[str] | None = None) -> list[tuple[Path, int, float]]:
    """Wie ``finde_bilder``, liefert aber gleich Größe und Änderungszeit mit: (Pfad, Größe, mtime).

    Unter Windows stehen diese Angaben schon im Ordnerverzeichnis (os.scandir), dann muss nicht jede
    Datei einzeln abgefragt werden. Bei 100.000+ Bildern auf einer externen Platte oder einem NAS
    spart das viele Minuten. ``gefunden(n)`` wird ab und zu mit der bisherigen Anzahl aufgerufen.
    In ``unlesbar`` (falls angegeben) landen Ordner und Dateien, die sich nicht lesen ließen: deren Bilder
    sind nicht unbedingt weg (keine Rechte, Netzlaufwerk hakt) und dürfen nicht ausgetragen werden."""
    endungen = BILD_ENDUNGEN | (VIDEO_ENDUNGEN if videos else set())
    treffer = []
    stapel = [str(quelle)]
    while stapel:
        ordner = stapel.pop()
        try:
            eintraege = list(os.scandir(ordner))
        except OSError:  # keine Rechte, Laufwerk weg: wie os.walk überspringen
            if unlesbar is not None:
                unlesbar.append(ordner)
            continue
        namen = {d.name for d in eintraege}
        if QUARANTAENE_KENNUNG in namen:
            continue  # von ImgSortSearch aussortiert (Quarantäne-Lauf), auch nach einem Ordnerwechsel
        if _eigene_dateien(namen):
            continue
        for d in eintraege:
            name = d.name
            try:
                if d.is_dir(follow_symlinks=False):
                    # versteckte Ordner (.thumbnails, .Trash, @eaDir ...) überspringen,
                    # Verknüpfungen/Junctions nicht verfolgen (wie os.walk)
                    if not name.startswith((".", "@")) and name.lower() not in _SYSTEM_ORDNER and not getattr(d, "is_junction", lambda: False)():
                        stapel.append(d.path)
                    continue
                if name.startswith("._") or os.path.splitext(name)[1].lower() not in endungen:
                    continue
                d.path.encode("utf-8")  # abgeschnittenes Emoji im Namen: weder exiftool noch die Datenbank können das
                st = d.stat()
            except UnicodeEncodeError:
                if unlesbar is not None:
                    unlesbar.append(d.path.encode("utf-8", "replace").decode("utf-8"))
                continue
            except OSError:
                if unlesbar is not None:
                    unlesbar.append(d.path)
                continue
            treffer.append((Path(d.path), st.st_size, st.st_mtime))
            if gefunden is not None and len(treffer) % 2000 == 0:
                gefunden(len(treffer))
    treffer.sort(key=lambda t: t[0])
    return treffer


# ---------------------------------------------------------------- Datum

# Uhrzeit fehlt bei Scans oft ("1965:07:20"): dann 00:00:00, das gilt überall als "nur der Tag ist bekannt"
# Alte Kameras und Scan-Programme halten sich nicht an "JJJJ:MM:TT hh:mm:ss": "2003/02/03", "2003: 2: 3  4: 5: 6"
_EXIF_DATUM = re.compile(r"(?<!\d)(\d{4})[:\-/.] ?(\d{1,2})[:\-/.] ?(\d{1,2})(?!\d)"
                         r"(?:(?:T| {1,2})(\d{1,2})[:.\-] ?(\d{1,2})(?:[:.\-] ?(\d{1,2}))?(?!\d))?")
# Nur Jahr oder Monat bekannt ("1965", "1965:07"): so tragen Lightroom und Photoshop es bei eingescannten Fotos ein
_EXIF_TEILDATUM = re.compile(r"\s*(\d{4})(?:[:\-/.](\d{2}))?[:\-/. ]*$")
# Kameras ohne gestellte Uhr schreiben den Nullpunkt ihrer Zeitrechnung (mit Zeitzone auch den Tag davor)
_NULLDATEN = {(1900, 1, 1), (1903, 12, 31), (1904, 1, 1), (1969, 12, 31), (1970, 1, 1), (1979, 12, 31)}
FRUEHESTES_JAHR = 1839  # erstes Foto


def spaetestes_jahr() -> int:
    """Verstellte Kamerauhr (2099): galt bisher, das Bild stand für immer ganz oben und bekam einen Ordner 2099."""
    return datetime.now().year + 1


_NAME_MUSTER = [re.compile(m, re.IGNORECASE) for m in (
    # IMG_20230514_123456, PXL_20230514_123456789, 20230514_123456
    r"(?<!\d)(?P<j>20\d{2}|19\d{2})(?P<m>\d{2})(?P<t>\d{2})[_\-T ]?"
    # aber nicht "20230514-20230515": das zweite ist wieder ein Tag, keine Uhrzeit 20:23:05
    r"(?!(?<=[_\-T ])(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])(?!\d))(?P<h>\d{2})(?P<min>\d{2})(?P<s>\d{2})",
    # WIN_20230514_12_34_56_Pro (Windows-Kamera)
    r"(?<!\d)(?P<j>20\d{2}|19\d{2})(?P<m>\d{2})(?P<t>\d{2})[_\- ](?P<h>\d{2})(?P<x>[_.\-])(?P<min>\d{2})(?P=x)(?P<s>\d{2})(?!\d)",
    # 2023-05-14 12.34.56 / 2023-05-14_12-34-56 / "Bildschirmfoto 2023-05-14 um 12.34.56" (Mac) /
    # "WhatsApp Image 2023-05-14 at 12.34.56" / "Screenshot 2023-05-14 123456" (Windows 11) / 2023_05_14_12_34_56 /
    # "2023-05-14 12 34 56"
    r"(?<!\d)(?P<j>20\d{2}|19\d{2})(?P<x>[\-_.])(?P<m>\d{2})(?P=x)(?P<t>\d{2})(?:,? |[_\-T]|\s+(?:um|at)\s+)"
    r"(?P<h>\d{2})[.\-:_ ]?(?P<min>\d{2})[.\-:_ ]?(?P<s>\d{2})(?!\d)(?:\s*(?P<ampm>[AP]\.?\s?M)\b)?",
    # einstellige Stunde, englischer Mac: "Screenshot 2023-05-14 at 9.34.56 PM"
    r"(?<!\d)(?P<j>20\d{2}|19\d{2})-(?P<m>\d{2})-(?P<t>\d{2})(?:[ _]|\s+(?:um|at)\s+)"
    r"(?P<h>\d)[.:](?P<min>\d{2})[.:](?P<s>\d{2})(?!\d)(?:\s*(?P<ampm>[AP]\.?\s?M)\b)?",
    # "Bildschirmfoto am 14.05.2023 um 12.34.56", "14.05.2023 12-34-56"
    r"(?<!\d)(?P<t>\d{2})\.(?P<m>\d{2})\.(?P<j>20\d{2}|19\d{2})(?:,? |[_\-]|\s+(?:um|at)\s+)"
    r"(?P<h>\d{2})[.\-:_ ]?(?P<min>\d{2})[.\-:_ ]?(?P<s>\d{2})(?!\d)",
    # Telegram am Rechner gespeichert: photo_1@14-05-2023_12-34-56 (sonst steht das Datum bei Telegram nirgends)
    r"@(?P<t>\d{2})-(?P<m>\d{2})-(?P<j>20\d{2})_(?P<h>\d{2})-(?P<min>\d{2})-(?P<s>\d{2})(?!\d)",
    # iPhone, geteilt oder über Dropbox: "Foto 14.05.23, 12 34 56", "Foto 14-05-2023, 12 34 56"
    r"\b(?:Foto|Photo) (?P<t>\d{2})(?P<x>[.\-])(?P<m>\d{2})(?P=x)(?P<j>20\d{2}|\d{2}),? "
    r"(?P<h>\d{2})[ .\-](?P<min>\d{2})[ .\-](?P<s>\d{2})(?!\d)",
    # Screenshot_2019_0514_123456
    r"(?<!\d)(?P<j>20\d{2})_(?P<m>\d{2})(?P<t>\d{2})_(?P<h>\d{2})(?P<min>\d{2})(?P<s>\d{2})(?!\d)",
    # nur der Tag: IMG-20230514-WA0001 (WhatsApp), 2023-05-14, 14.05.2023
    r"(?<!\d)(?P<j>20\d{2})(?P<m>\d{2})(?P<t>\d{2})(?!\d)",
    r"(?<!\d)(?P<j>20\d{2}|19\d{2})(?P<x>[\-_.])(?P<m>\d{2})(?P=x)(?P<t>\d{2})(?!\d)",
    r"(?<!\d)(?P<t>\d{2})\.(?P<m>\d{2})\.(?P<j>20\d{2}|19\d{2})(?!\d)",
)]
# Millisekunden seit 1970: FB_IMG_1684061234567 (Facebook), mmexport1684061234567 (WeChat), 1684061234567
_NAME_MILLISEKUNDEN = re.compile(r"(?<!\d)(1\d{12})(?!\d)")


def parse_exif_datum(wert) -> datetime | None:
    return _exif_datum(wert)[0]


def _exif_datum(wert) -> tuple[datetime | None, str]:
    """(Datum, "" | "monat" | "jahr"): das zweite sagt, dass nur Monat oder Jahr bekannt sind (dann der Erste)."""
    if isinstance(wert, int) and not isinstance(wert, bool):  # exiftool liefert ein bloßes Jahr als Zahl
        wert = str(wert)
    if not wert or not isinstance(wert, str):
        return None, ""
    m = _EXIF_DATUM.search(wert)
    if not m:
        m = _EXIF_TEILDATUM.match(wert)
        jahr, monat, tag, zeit = (int(m[1]), int(m[2] or 0), 0, ()) if m else (0, 0, 0, ())
    else:
        jahr, monat, tag = (int(g) for g in m.groups()[:3])
        zeit = tuple(int(g or 0) for g in m.groups()[3:])
    if not FRUEHESTES_JAHR <= jahr <= spaetestes_jahr():
        return None, ""
    if not monat or not tag:  # auch "1965:00:00 00:00:00"
        if monat > 12:
            return None, ""
        return datetime(jahr, monat or 1, 1), "monat" if monat else "jahr"
    try:
        dt = datetime(jahr, monat, tag)
    except ValueError:
        return None, ""
    try:
        dt = datetime(jahr, monat, tag, *zeit[:2], min(zeit[2], 59)) if zeit else dt
    except ValueError:
        pass  # Uhrzeit unmöglich (24:00:00): der Tag stimmt trotzdem
    # Früher galt alles vor 1980 als falsch: eingescannte alte Fotos mit eingetragenem Datum bekamen dann das
    # Dateidatum (den Tag des Scannens), auch wenn man es hier im Programm eingetragen hatte
    if (dt.year, dt.month, dt.day) in _NULLDATEN:
        return None, ""
    return dt, ""


def _bestes_datum(werte) -> datetime | None:
    """Das erste gültige Datum. Ist davon nur Jahr, Monat oder Tag bekannt, gilt ein späteres genaueres, das dazu
    passt (sonst nicht: das genaue ist bei eingescannten Fotos meist der Tag des Scannens)."""
    erstes, grob = None, ""
    for wert in werte:
        dt, teil = _exif_datum(wert)
        if not dt:
            continue
        if not teil and dt.time() == datetime.min.time():
            teil = "tag"
        if erstes is None:
            erstes, grob = dt, teil
            if not teil:
                return dt
        elif not teil and (dt.year == erstes.year if grob == "jahr" else
                           (dt.year, dt.month) == (erstes.year, erstes.month) if grob == "monat" else
                           dt.date() == erstes.date()):
            return dt
    return erstes


def datum_aus_dateiname(name: str) -> datetime | None:
    jetzt = datetime.now()
    for muster in _NAME_MUSTER:
        m = muster.search(name)
        if not m:
            continue
        g = m.groupdict()
        stunde = int(g.get("h") or 0)
        if g.get("ampm") and 1 <= stunde <= 12:
            stunde = stunde % 12 + (12 if g["ampm"][0].upper() == "P" else 0)
        try:
            jahr = int(g["j"]) + (2000 if len(g["j"]) == 2 else 0)
            dt = datetime(jahr, int(g["m"]), int(g["t"]), stunde, int(g.get("min") or 0), int(g.get("s") or 0))
        except ValueError:
            continue
        # "1965-07-20 Oma.jpg", "Scan 20.07.1965": mit Trennzeichen eindeutig ein Datum, acht bloße Ziffern nicht
        if (1990 if m.group(0)[:8].isdigit() else 1900) <= dt.year <= jetzt.year + 1:
            return dt
    m = _NAME_MILLISEKUNDEN.search(name)
    if m:
        dt = _aus_zeitstempel(int(m.group(1)) // 1000)
        if dt and dt.year >= 2005 and dt <= jetzt:
            return dt
    return None


def _aus_zeitstempel(sekunden: float) -> datetime | None:
    """Ortszeit; None statt eines Fehlers bei Zeiten, die es nicht gibt. Windows lehnt alles vor 1970 ab (Dateien von
    alten Datenträgern): daran gingen sonst auch Kamera, Ort und Größe des Bildes verloren."""
    try:
        dt = datetime.fromtimestamp(sekunden)
    except (OSError, OverflowError, ValueError):
        return None
    # 1.1.1980: Nullpunkt von USB-Sticks, Speicherkarten (FAT) und ZIP-Archiven
    return None if (dt.year, dt.month, dt.day) in _NULLDATEN | {(1980, 1, 1)} or dt.year > spaetestes_jahr() else dt


# ---------------------------------------------------------------- exiftool

_EXIF_FELDER = [
    "-DateTimeOriginal", "-CreateDate", "-MediaCreateDate", "-Make", "-Model",
    "-GPSLatitude", "-GPSLongitude", "-Software", "-ImageWidth", "-ImageHeight",
    "-Subject", "-Keywords", "-DateTimeCreated", "-DateCreated",
    "-DateTimeDigitized", "-PNG:CreationTime", "-EXIF:ModifyDate",
]


class _Zahl(float):
    """Kommazahl von exiftool, die ihre Schreibweise behält: das Schlagwort "1.10" wurde sonst zu "1.1"."""

    def __new__(cls, text):
        z = super().__new__(cls, text)
        z.text = text
        return z

    def __str__(self):
        return self.text


class ExiftoolLeser:
    """Ein dauerhaft laufendes exiftool (-stay_open) zum Lesen vieler Dateien.

    - Kein Programmstart je Stapel (unter Windows fast eine Sekunde, bei 180.000 Bildern sonst Minuten).
    - Mit ``-progress`` meldet exiftool jede Datei, bevor es sie liest. Kommt eine Zeit lang keine Meldung,
      hängt es an genau dieser Datei (z. B. eine OneDrive-Datei, die nur in der Cloud liegt, oder ein
      Netzlaufwerk, das nicht antwortet). Dann wird exiftool neu gestartet, die Datei übersprungen und der
      Rest weitergelesen. Früher blieb der ganze Indexlauf an so einer Datei für immer stehen."""

    ZEITLIMIT = 60.0     # Sekunden ohne jede Meldung von exiftool, bis eine Datei als hängend gilt
    MAX_HAENGER = 20     # je Stapel; danach den Rest ohne exiftool lesen

    def __init__(self, exe: str | None = None, creationflags: int = 0, stop=None):
        self.stop = stop  # threading.Event: Anhalten wartet nicht, bis eine hängende Datei ihr Zeitlimit erreicht
        self.exe = exe or shutil.which("exiftool") or "exiftool"
        self.proc = None
        self.creationflags = creationflags  # z. B. niedrige Priorität (Rechner schonen)

    def _starten(self) -> None:
        import queue
        import threading
        self.proc = subprocess.Popen([self.exe, "-stay_open", "True", "-@", "-"], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) | self.creationflags)
        self.zeilen = queue.Queue()
        proc, zeilen = self.proc, self.zeilen

        def lesen(strom, art):
            for zeile in iter(strom.readline, b""):
                zeilen.put((art, zeile))
            zeilen.put((art, None))  # Prozess beendet

        threading.Thread(target=lesen, args=(proc.stdout, "aus"), daemon=True).start()
        threading.Thread(target=lesen, args=(proc.stderr, "err"), daemon=True).start()

    def schliessen(self, hart: bool = False) -> None:
        proc, self.proc = self.proc, None
        if proc is None or proc.poll() is not None:
            return
        try:
            if not hart:
                proc.stdin.write(b"-stay_open\nFalse\n")
                proc.stdin.flush()
                proc.wait(timeout=10)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            pass
        if proc.poll() is None:
            if os.name == "nt":
                # exiftool.exe unter Windows startet selbst ein Perl: den ganzen Prozessbaum beenden
                try:
                    subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, timeout=15,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                except (OSError, subprocess.TimeoutExpired):
                    pass
            if proc.poll() is None:
                proc.kill()

    def _naechste_zeile(self):
        """Nächste Meldung von exiftool; queue.Empty nach dem Zeitlimit oder, angehalten, nach 3 Sekunden Stille."""
        import queue
        import time
        beginn = time.monotonic()
        while True:
            still = time.monotonic() - beginn
            rest = (3.0 if self.stop is not None and self.stop.is_set() else self.ZEITLIMIT) - still
            if rest <= 0:
                raise queue.Empty
            try:
                return self.zeilen.get(timeout=min(rest, 1.0))
            except queue.Empty:
                continue

    def _befehl(self, pfade: list[Path]) -> tuple[list | None, int]:
        """Ein Durchgang. Liefert (Einträge, -1) oder bei Hänger/Absturz (None, Index der hängenden Datei)."""
        import queue
        if self.proc is None or self.proc.poll() is not None:
            self._starten()
        self.nr = getattr(self, "nr", 0) + 1
        marke = f"{{start{self.nr}}}".encode()
        # -echo2: Marke auf stderr, damit späte Meldungen des vorigen Durchgangs nicht mitzählen
        # -fast hört in GIF-Bildern beim ersten Kommentar auf, Datum und Schlagwörter stehen oft erst dahinter
        fast = [] if all(p.suffix.lower() == ".gif" for p in pfade) else ["-fast"]
        args = ["-echo2", marke.decode(), "-json", "-n", *fast, "-progress", "-charset", "filename=utf8", *_EXIF_FELDER,
                *(str(p) for p in pfade), "-execute"]
        try:
            self.proc.stdin.write(("\n".join(args) + "\n").encode("utf-8"))
            self.proc.stdin.flush()
        except (OSError, ValueError):
            self.schliessen(hart=True)
            return None, -1
        ausgabe: list[bytes] = []
        aktuell, gestartet = -1, False
        while True:
            try:
                art, zeile = self._naechste_zeile()
            except queue.Empty:
                self.schliessen(hart=True)
                if self.stop is not None and self.stop.is_set():
                    raise InterruptedError from None
                return None, aktuell
            if zeile is None:  # exiftool ist abgestürzt
                self.schliessen(hart=True)
                return None, aktuell
            if art == "err":
                gestartet = gestartet or zeile.strip() == marke
                m = _FORTSCHRITT.search(zeile)
                if gestartet and m and int(m.group(2)) == len(pfade):
                    aktuell = int(m.group(1)) - 1
                continue
            if zeile.strip() == b"{ready}":
                break
            ausgabe.append(zeile)
        text = b"".join(ausgabe).decode("utf-8", "replace")
        try:
            return (json.loads(text, parse_float=_Zahl) if text.strip() else []), -1
        except ValueError:
            return [], -1

    def lesen(self, pfade: list[Path]) -> tuple[dict[Path, dict], list[Path]]:
        """(Ergebnisse je Pfad, Dateien, an denen exiftool hängen blieb)."""
        rest, haenger = list(pfade), []
        ergebnis: dict[Path, dict] = {}
        while rest:
            eintraege, idx = self._befehl(rest)
            if eintraege is not None:
                for e in eintraege:
                    ergebnis[Path(e.get("SourceFile", ""))] = e
                break
            if not 0 <= idx < len(rest) or len(haenger) >= self.MAX_HAENGER:
                break  # unklar, woran es lag: der Rest wird über Pillow gelesen
            haenger.append(rest.pop(idx))
        return ergebnis, haenger


_FORTSCHRITT = re.compile(rb"\[(\d+)/(\d+)\]\s*$")


def lies_mit_exiftool(pfade: list[Path], stapel: int = 500,
                      leser: ExiftoolLeser | None = None) -> tuple[dict[Path, dict], list[Path]]:
    eigener = leser is None
    leser = leser or ExiftoolLeser()
    ergebnis: dict[Path, dict] = {}
    haenger: list[Path] = []
    try:
        gif = [p for p in pfade if p.suffix.lower() == ".gif"]  # eigener Durchgang, siehe ExiftoolLeser._befehl
        pfade = [p for p in pfade if p.suffix.lower() != ".gif"]
        for teil in [liste[i:i + stapel] for liste in (pfade, gif) for i in range(0, len(liste), stapel)]:
            try:
                erg, h = leser.lesen(teil)
            except InterruptedError:  # angehalten (auch ein OSError)
                raise
            except OSError:
                continue  # exiftool lässt sich nicht starten: Rest wird über Pillow gelesen
            ergebnis.update(erg)
            haenger += h
    finally:
        if eigener:
            leser.schliessen()
    return ergebnis, haenger


def gedrehte_bilder(pfade: list[Path]) -> set[Path] | None:
    """Bilder, deren Metadaten eine Drehung angeben (Orientation ungleich 1). None: exiftool lief nicht."""
    erg: set[Path] = set()
    for i in range(0, len(pfade), 500):
        try:
            aus = subprocess.run([shutil.which("exiftool") or "exiftool", "-@", "-"], capture_output=True, timeout=600,
                                 input="\n".join(["-json", "-n", "-fast", "-charset", "filename=utf8", "-Orientation",
                                                  *(str(p) for p in pfade[i:i + 500])]).encode("utf-8"),
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
            eintraege = json.loads(aus.decode("utf-8", "replace")) if aus.strip() else []
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return None
        erg |= {Path(e.get("SourceFile", "")) for e in eintraege if e.get("Orientation", 1) not in (0, 1)}
    return erg


def _als_liste(wert) -> list[str]:
    if wert is None:
        return []
    if isinstance(wert, list):
        return [str(w) for w in wert]
    return [s.strip() for s in str(wert).split(",") if s.strip()]


def umlaute_retten(text: str) -> str:
    """Ältere Programme schreiben IPTC-Schlagwörter in UTF-8, ohne das zu vermerken. exiftool liest sie dann als
    westeuropäischen Text: aus "München" wurde "MÃ¼nchen", und die Suche fand das Bild nicht."""
    if text.isascii():
        return text
    try:
        roh = b"".join(bytes([ord(c)]) if ord(c) < 256 else c.encode("cp1252") for c in text)
        return roh.decode("utf-8")
    except UnicodeError:  # richtig gelesen
        return text


def _pixel(wert) -> int | None:
    """In beschädigten Dateien steht als Breite auch Text ("Canon", "8 8 8"): Rechnen mit Breite mal Höhe ging damit schief."""
    return wert if isinstance(wert, int) and not isinstance(wert, bool) and 0 < wert < 2 ** 31 else None


def _aus_exiftool(info: BildInfo, d: dict) -> None:
    # DateCreated: eingescannte Fotos, deren Datum in Lightroom, Photoshop oder Picasa eingetragen wurde. Vor
    # CreateDate, denn dort steht bei ihnen der Tag des Scannens
    dt = _bestes_datum(d.get(feld) for feld in ("DateTimeOriginal", "DateTimeCreated", "DateCreated",
                                                "CreateDate", "MediaCreateDate", "DateTimeDigitized", "CreationTime"))
    if dt:
        info.datum, info.datum_quelle = dt, "exif"
    info.hersteller = str(d.get("Make", "") or "")
    info.modell = str(d.get("Model", "") or "")
    info.software = str(d.get("Software", "") or "")
    lat, lon = d.get("GPSLatitude"), d.get("GPSLongitude")
    if isinstance(lat, (int, float)) and isinstance(lon, (int, float)) and _gps_gueltig(lat, lon):
        info.gps_lat, info.gps_lon = float(lat), float(lon)
    info.breite, info.hoehe = _pixel(d.get("ImageWidth")), _pixel(d.get("ImageHeight"))
    info.schlagwoerter = sorted({umlaute_retten(w.strip()) for w in _als_liste(d.get("Subject")) + _als_liste(d.get("Keywords"))
                                  if w.strip()})


# ---------------------------------------------------------------- Pillow

def _gps_gueltig(lat: float, lon: float) -> bool:
    """0/0 (kein Empfang), NaN und Werte außerhalb der Erde gelten als „kein Standort“.
    NaN würde sonst die ganze Karte lahmlegen (lässt sich nicht als JSON senden)."""
    return (math.isfinite(lat) and math.isfinite(lon) and -90 <= lat <= 90 and -180 <= lon <= 180
            and bool(lat or lon))


def _gps_zu_grad(werte, ref) -> float | None:
    try:
        g, m, s = (float(x) for x in werte)
    except (TypeError, ValueError, ZeroDivisionError):
        return None
    # manche Kameras schreiben 0/0, solange sie keinen Empfang haben (ergibt NaN)
    if math.isnan(g):
        return None
    m = 0.0 if math.isnan(m) else m
    s = 0.0 if math.isnan(s) else s
    grad = g + m / 60 + s / 3600
    if str(ref).upper() in ("S", "W"):
        grad = -grad
    return grad


def _aus_pillow(info: BildInfo) -> None:
    try:
        from PIL import Image
    except ImportError:
        return
    try:
        # Alles lesen, solange die Datei offen ist: get_ifd() liest bei manchen Formaten
        # (TIFF, einige JPEG/HEIC) erst beim Aufruf nach -> "seek of closed file".
        with Image.open(info.pfad) as img:
            info.breite, info.hoehe = img.size
            _exif_auswerten(info, img.getexif())
    except Exception:
        pass  # kaputte oder unlesbare EXIF-Daten: Datum kommt dann aus Dateiname/Dateidatum


def _exif_auswerten(info: BildInfo, exif) -> None:
    if not exif:
        return
    info.hersteller = str(exif.get(271, "") or "").strip("\x00 ")
    info.modell = str(exif.get(272, "") or "").strip("\x00 ")
    info.software = str(exif.get(305, "") or "").strip("\x00 ")
    sub = exif.get_ifd(0x8769)
    # DateTimeOriginal, DateTimeDigitized, zuletzt die letzte Änderung
    dt = _bestes_datum(sub.get(tag) for tag in (36867, 36868)) or parse_exif_datum(exif.get(306))
    if dt:
        info.datum, info.datum_quelle = dt, "exif"
    gps = exif.get_ifd(0x8825)
    if gps and 2 in gps and 4 in gps:
        lat = _gps_zu_grad(gps.get(2), gps.get(1, "N"))
        lon = _gps_zu_grad(gps.get(4), gps.get(3, "E"))
        if lat is not None and lon is not None and _gps_gueltig(lat, lon):
            info.gps_lat, info.gps_lon = lat, lon


# ---------------------------------------------------------------- gesamt

def lies_metadaten(pfade: list[Path], exiftool: bool | None = None,
                   leser: ExiftoolLeser | None = None) -> list[BildInfo]:
    if exiftool is None:
        exiftool = exiftool_verfuegbar()
    roh, haenger = lies_mit_exiftool(pfade, leser=leser) if exiftool else ({}, [])
    haenger = set(haenger)
    ergebnis = []
    for p in pfade:
        if p in haenger:
            # Nicht noch einmal mit Pillow öffnen, das bliebe genauso hängen
            info = BildInfo(pfad=p, haengt=True)
            dt = datum_aus_dateiname(p.name)
            if dt:
                info.datum, info.datum_quelle = dt, "dateiname"
            ergebnis.append(info)
            continue
        try:
            ergebnis.append(_eine_datei(p, roh))
        except Exception:  # ein einzelnes Bild darf nie den ganzen Lauf abbrechen
            info = BildInfo(pfad=p)
            dt = datum_aus_dateiname(p.name)
            if dt:
                info.datum, info.datum_quelle = dt, "dateiname"
            ergebnis.append(info)
    return ergebnis


def _eine_datei(p: Path, roh: dict) -> BildInfo:
    info = BildInfo(pfad=p)
    try:
        st = p.stat()
        info.groesse = st.st_size
    except OSError:
        st = None
    d = roh.get(p) or roh.get(Path(str(p).replace("\\", "/")))
    if d:
        _aus_exiftool(info, d)
        if info.gps_lat is None and d.get("GPSLatitude") == "" and d.get("GPSLongitude") == "":
            # exiftool gibt bei Sekunden 0/0 (manche Handys) nichts aus, Grad und Minuten stimmen aber
            ersatz = BildInfo(pfad=p)
            _aus_pillow(ersatz)
            info.gps_lat, info.gps_lon = ersatz.gps_lat, ersatz.gps_lon
    else:
        _aus_pillow(info)
    if not info.datum:
        dt = datum_aus_dateiname(p.name)
        if dt:
            info.datum, info.datum_quelle = dt, "dateiname"
    if not info.datum and d and (info.hersteller or info.modell):
        # Manche ältere Kameras und Handys tragen nur "zuletzt geändert" ein. Ohne Kamera stammt es eher aus einer
        # Bildbearbeitung und sagt nichts über die Aufnahme
        dt = parse_exif_datum(d.get("ModifyDate"))
        if dt:
            info.datum, info.datum_quelle = dt, "exif"
    if not info.datum and st:
        dt = _aus_zeitstempel(st.st_mtime)
        if dt:
            info.datum, info.datum_quelle = dt, "dateidatum"
    return info
