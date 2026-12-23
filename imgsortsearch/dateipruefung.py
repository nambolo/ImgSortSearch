"""Kaputte Bilddateien finden, aussortieren und (als Kopie) retten.

Geprüft wird jede Datei im Index:

* leer (0 Byte), nur Nullbytes, kein bekannter Dateikopf
* abgeschnitten (das Ende fehlt, z. B. abgebrochenes Kopieren)
* Bilddaten lassen sich nicht entschlüsseln
* JPEG: Lücke aus Nullbytes oder ungültige Daten mitten im Bild (Bild öffnet, zeigt aber graue Flächen
  oder Streifen). Diese Fälle heißen "beschädigt", weil sie seltener eindeutig sind.

Zwei Arten:

* ``schnell``: liest nur Anfang und Ende jeder Datei. Findet leere, genullte, abgeschnittene Dateien und
  falsche Dateiköpfe. Sieht das Ende ungewöhnlich aus, wird die Datei gründlich geprüft.
* ``gruendlich``: liest jede Datei ganz und entschlüsselt das Bild (JPEG verkleinert, das geht schnell
  und liest trotzdem alle Daten).

Ergebnisse stehen in der Tabelle ``dateipruefung``. Unveränderte Dateien (gleiche Größe und Zeit
im Index) werden beim nächsten Lauf übersprungen: so lässt sich ein angehaltener Lauf fortsetzen.

Prüfsummen neu rechnen geht nicht: JPEG hat keine Prüfsumme, und eine PNG-Prüfsumme meldet nur,
dass Daten kaputt sind, sie repariert nichts. Retten lässt sich nur, was noch lesbar ist. Das wird
immer als neue Datei neben dem Original gespeichert, das Original bleibt unverändert.
"""
from __future__ import annotations

import io
import json
import logging
import re
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import numpy as np
from PIL import Image, ImageFile, TiffImagePlugin, UnidentifiedImageError

from . import modelle  # noqa: F401  (HEIC-Unterstützung und Pixelgrenze registrieren)
from .datenbank import Datenbank
from .drossel import OHNE

log = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS dateipruefung (
    bild_id INTEGER PRIMARY KEY REFERENCES bilder(id) ON DELETE CASCADE,
    groesse INTEGER, mtime REAL,     -- Stand im Index bei der Prüfung
    modus TEXT,                      -- schnell | gruendlich
    befund TEXT,                     -- ok, ok_manuell oder ein Schlüssel aus BEFUNDE
    detail TEXT,
    rettung TEXT,                    -- JSON: was sich retten lässt
    zeit TEXT
);
"""

# Schlüssel -> (Schwere, Text für die Oberfläche)
BEFUNDE = {
    "leer": ("kaputt", "Datei ist leer (0 Byte)"),
    "nullen": ("kaputt", "Datei enthält nur Nullbytes, der Inhalt fehlt"),
    "kopf": ("kaputt", "Kein gültiger Bild-Dateikopf"),
    "abgeschnitten": ("kaputt", "Datei ist abgeschnitten, das Ende fehlt"),
    "defekt": ("kaputt", "Bilddaten lassen sich nicht entschlüsseln"),
    "unlesbar": ("kaputt", "Datei lässt sich nicht lesen (Datenträgerfehler?)"),
    "luecke": ("beschaedigt", "Lücke aus Nullbytes in den Bilddaten, Teile des Bildes sind vermutlich grau"),
    "stoerung": ("beschaedigt", "Ungültige Daten mitten im Bild, vermutlich Streifen oder Farbfehler"),
}
UEBERSPRUNGEN = {"cloud", "gesperrt"}  # nicht geprüft, kein Fehler


def erreichbar(pfad: Path, quellen=()) -> bool:
    """Ist der Ort der Datei da (Laufwerk angeschlossen)? Fehlt dann nur die Datei, ist sie wirklich weg.
    ``quellen``: die Bilder-Ordner; liegt die Datei in einem davon, zählt, ob dieser da ist."""
    pfad = Path(pfad)
    for q in quellen:
        try:
            if pfad.is_relative_to(q):
                return Path(q).is_dir()
        except OSError:
            return False
    try:
        return pfad.parent.is_dir()
    except OSError:
        return False


RAW = {".dng", ".cr2", ".cr3", ".nef", ".arw", ".orf", ".rw2", ".raf"}
ENDE = 65536             # so viel liest die Schnellprüfung vom Dateiende
NULLBLOCK = 4096         # kleinste Lücke, die als Speicherfehler zählt
SEKTOR = 512
FLACH = 2.0              # Helligkeitsstreuung, unter der ein Bild einfarbig ist

# Windows: Datei liegt nur in der Cloud (OneDrive). Lesen würde sie erst herunterladen.
CLOUD_ATTRIBUTE = 0x400000 | 0x40000 | 0x1000  # RECALL_ON_DATA_ACCESS | RECALL_ON_OPEN | OFFLINE

# Für das Retten mit Pillow (nicht JPEG): Pillow kennt dafür nur einen globalen Schalter
_rettungs_lock = threading.Lock()


def schema(db: Datenbank) -> None:
    with db.verbindung() as v:
        v.executescript(SCHEMA)


# ---------------------------------------------------------------- Dateiformat

def format_erkennen(kopf: bytes) -> str | None:
    if kopf[:3] == b"\xff\xd8\xff":
        return "jpeg"
    if kopf[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if kopf[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if kopf[:4] == b"RIFF" and kopf[8:12] == b"WEBP":
        return "webp"
    if kopf[:2] == b"BM":
        return "bmp"
    if kopf[4:8] == b"ftyp":
        return "isobmff"  # HEIC, AVIF, CR3
    if kopf[:4] in (b"II*\0", b"MM\0*", b"II+\0", b"MM\0+", b"IIRO", b"IIRS", b"MMOR", b"IIU\0") or kopf[:15] == b"FUJIFILMCCD-RAW":
        return "tiff"     # TIFF und die meisten RAW-Formate
    return None


def _ist_null(daten: bytes) -> bool:
    return not daten.strip(b"\0")


# ---------------------------------------------------------------- JPEG-Aufbau

GUELTIG_ZWISCHEN_SCANS = {0xC4, 0xCC, 0xDA, 0xDB, 0xDC, 0xDD, 0xD9, 0xFE} | set(range(0xE0, 0xF0))


def jpeg_aufbau(d: bytes) -> dict:
    """Geht die Abschnitte einer JPEG-Datei durch (ohne zu entschlüsseln).

    Liefert ``ende`` (Position hinter dem EOI-Marker oder None, wenn er fehlt), ``progressiv``,
    ``stoerung`` (Position eines ungültigen Markers in den Bilddaten) und ``luecken``
    (Nullbyte-Blöcke in den Bilddaten als (start, ende))."""
    erg = {"ende": None, "progressiv": False, "stoerung": None, "luecken": [], "sos": None,
           "kanaele": 0, "gelesen": 0}  # Farbkanäle laut Kopf und in den bisherigen Scans
    n = len(d)
    pos = 2
    while pos < n:
        if d[pos] != 0xFF:
            # Fremdbytes vor einem Marker: kommt in echten Dateien vor, nächsten Marker suchen.
            # Nach den Bilddaten passt das nicht: dort ist die Datei durcheinander
            if erg["sos"] is not None and erg["stoerung"] is None:
                erg["stoerung"] = pos
            nxt = d.find(b"\xff", pos)
            if nxt < 0:
                return erg
            pos = nxt
            continue
        while pos < n and d[pos] == 0xFF:
            pos += 1
        if pos >= n:
            return erg
        m = d[pos]
        pos += 1
        if m == 0xD9:
            erg["ende"] = pos
            return erg
        if m == 0xD8 or m == 0x01 or 0xD0 <= m <= 0xD7:
            continue
        if pos + 2 > n:
            return erg
        laenge = int.from_bytes(d[pos:pos + 2], "big")
        if laenge < 2 or pos + laenge > n:
            return erg  # Abschnitt reicht über das Dateiende
        if m == 0xC2 or m == 0xC6 or m == 0xCA or m == 0xCE:
            erg["progressiv"] = True
        if 0xC0 <= m <= 0xCF and m not in (0xC4, 0xC8, 0xCC) and laenge >= 8:
            erg["kanaele"] = d[pos + 7]
        if m == 0xDA and laenge >= 3:
            erg["gelesen"] += d[pos + 2]
        pos += laenge
        if m == 0xDA:
            if erg["sos"] is None:
                erg["sos"] = pos
            pos = _scan(d, pos, erg)
            if pos is None:
                return erg
    return erg


def _scan(d: bytes, pos: int, erg: dict) -> int | None:
    """Bilddaten eines Scans bis zum nächsten Marker. Liefert dessen Position (oder None am Dateiende)."""
    n = len(d)
    start = pos
    rst = 0
    while True:
        i = d.find(b"\xff", pos)
        if i < 0 or i + 1 >= n:
            _luecken(d, start, n, erg)
            return None
        m = d[i + 1]
        if m == 0x00 or m == 0xFF:
            pos = i + 1 if m == 0xFF else i + 2
            continue
        if 0xD0 <= m <= 0xD7:
            if m != 0xD0 + rst and erg["stoerung"] is None:
                erg["stoerung"] = i  # Restart-Marker in falscher Reihenfolge
            rst = (m - 0xD0 + 1) % 8
            pos = i + 2
            continue
        _luecken(d, start, i, erg)
        # Auch ein einfaches JPEG kann mehrere Scans haben, je Farbkanal einen (manche Scanner, jpegtran)
        if not _marker_passt(d, i, erg["progressiv"] or erg["gelesen"] < erg["kanaele"]) and erg["stoerung"] is None:
            erg["stoerung"] = i
            # weiter nach dem nächsten gültigen Marker suchen, damit EOI gefunden wird
            pos = i + 2
            start = pos
            continue
        return i


def _marker_passt(d: bytes, i: int, mehrere: bool) -> bool:
    """Darf an dieser Stelle in den Bilddaten ein Marker stehen? Ein Bild mit einem einzigen Scan endet
    mit EOI; eines mit weiteren Scans (``mehrere``, z. B. progressiv) hat zwischen den Scans Tabellen und weitere Scans, deren Länge genau bis
    zum nächsten Marker reicht."""
    m = d[i + 1]
    if m in (0xD9, 0xDC):
        return True
    if not mehrere or m not in GUELTIG_ZWISCHEN_SCANS:
        return False
    if m == 0xDA:  # nächster Scan: Kopf mit 1 bis 4 Farbkanälen, danach folgen gleich die Bilddaten
        return i + 5 < len(d) and 1 <= d[i + 4] <= 4 and int.from_bytes(d[i + 2:i + 4], "big") == 6 + 2 * d[i + 4]
    e = i + 2 + int.from_bytes(d[i + 2:i + 4], "big")
    return e < len(d) and d[e] == 0xFF


def _luecken(d: bytes, a: int, b: int, erg: dict) -> None:
    """Nullbyte-Blöcke ab ``NULLBLOCK`` Länge, die an einer Sektorgrenze beginnen oder enden.
    Speicher- und Kopierfehler betreffen ganze Sektoren; ein einfarbiges, optimiertes JPEG hat zwar
    auch lange Nullfolgen, aber nur zufällig an Sektorgrenzen."""
    nullen = b"\0" * NULLBLOCK
    pos = a
    while True:
        i = d.find(nullen, pos, b)
        if i < 0:
            return
        e = i + NULLBLOCK
        while e < b and d[e] == 0:
            e += 1
        if i % SEKTOR == 0 or e % SEKTOR == 0:
            erg["luecken"].append((i, e))
        pos = e


def _jpeg_lesbarer_teil(d: bytes, kante: int = 512):
    """Entschlüsselt, was von einem abgeschnittenen JPEG da ist (fehlendes Ende = grau)."""
    def lesen(daten: bytes):
        img = Image.open(io.BytesIO(daten + b"\xff\xd9"))
        if kante:
            w, h = img.size
            f = kante / max(w, h, 1)
            if f < 1:
                img.draft("RGB", (max(1, int(w * f)), max(1, int(h * f))))
        img.load()
        return img

    try:
        return lesen(d)
    except Exception:
        # Progressives JPEG, das mitten in einer Tabelle zwischen zwei Durchgängen endet: die Durchgänge davor sind
        # vollständig, das Bild ist nur weniger scharf. Also vor dem angefangenen Abschnitt enden
        ende = len(d)
        for _ in range(4):
            ende = d.rfind(b"\xff", 2, ende)
            while ende > 0 and (ende + 1 >= len(d) or d[ende + 1] in (0x00, 0xFF) or 0xD0 <= d[ende + 1] <= 0xD7):
                ende = d.rfind(b"\xff", 2, ende)
            if ende <= 0:
                break
            try:
                return lesen(d[:ende])
            except Exception:
                continue
        raise


def _anteil_erhalten(img: Image.Image) -> float:
    """Anteil der Zeilen von oben, die nicht einfarbig aufgefüllt sind (für abgeschnittene JPEGs)."""
    g = np.asarray(img.convert("L"), dtype=np.float32)
    zeilen = np.flatnonzero(g.std(axis=1) > 0.5)
    if not len(zeilen):
        return 0.0
    return float(min(1.0, (zeilen.max() + 1) / g.shape[0]))


def eingebettete_vorschau(d: bytes) -> bytes | None:
    """Größte in den EXIF-Daten eingebettete JPEG-Vorschau (Kameras legen eine kleine, manche eine
    bildschirmgroße ab). Liest nur die APP-Abschnitte am Dateianfang."""
    beste = None
    pos = 2
    n = len(d)
    while pos + 4 <= n and d[pos] == 0xFF:
        m = d[pos + 1]
        laenge = int.from_bytes(d[pos + 2:pos + 4], "big")
        if not 0xE0 <= m <= 0xEF:
            break
        seg = d[pos + 4:min(n, pos + 2 + laenge)]
        a = seg.find(b"\xff\xd8\xff", 1)
        while a >= 0:
            e = seg.find(b"\xff\xd9", a)
            if e < 0:
                break
            stueck = seg[a:e + 2]
            try:
                with Image.open(io.BytesIO(stueck)) as t:
                    t.load()
                    if beste is None or t.width * t.height > beste[1]:
                        beste = (stueck, t.width * t.height)
            except Exception:
                pass
            a = seg.find(b"\xff\xd8\xff", e)
        pos += 2 + laenge
    return beste[0] if beste else None


# ---------------------------------------------------------------- Einzelne Datei

def _befund(code: str, detail: str = "", rettung: dict | None = None) -> dict:
    return {"befund": code, "detail": detail[:300], "rettung": rettung}


def pruefen(pfad: Path, modus: str = "gruendlich") -> dict | None:
    """Prüft eine Datei. Liefert {befund, detail, rettung, modus} oder None, wenn sie nicht mehr da ist."""
    pfad = Path(pfad)
    try:
        st = pfad.stat()
    except FileNotFoundError:
        return None
    except OSError as ex:
        if not erreichbar(pfad):  # Laufwerk abgezogen: kein Fehler der Datei
            return None
        return dict(_befund("unlesbar", str(ex)), modus=modus)
    if getattr(st, "st_file_attributes", 0) & CLOUD_ATTRIBUTE:
        return dict(_befund("cloud", "Nur in der Cloud, nicht heruntergeladen"), modus=modus)
    if st.st_size == 0:
        return dict(_befund("leer"), modus=modus)
    raw = pfad.suffix.lower() in RAW
    try:
        with open(pfad, "rb") as f:
            if modus == "schnell" or raw:
                kopf = f.read(ENDE)
                if st.st_size > 2 * ENDE:
                    f.seek(-ENDE, os.SEEK_END)
                    ende = f.read(ENDE)
                else:
                    ende = kopf + f.read()
                    kopf = ende
                erg = _schnell(pfad, kopf, ende, st.st_size, raw)
                if erg is not None:
                    return dict(erg, modus="schnell")
                f.seek(0)
            daten = f.read()
    except MemoryError:
        return dict(_befund("ok", "Zu groß für den Arbeitsspeicher, nicht entschlüsselt"), modus=modus)
    except PermissionError as ex:
        return dict(_befund("gesperrt", f"Zugriff verweigert: {ex}"), modus=modus)
    except OSError as ex:
        if not erreichbar(pfad) or not pfad.exists():  # mitten im Lesen abgezogen oder gelöscht
            return None
        return dict(_befund("unlesbar", str(ex)), modus=modus)
    return dict(_gruendlich(daten), modus="gruendlich")


def _schnell(pfad: Path, kopf: bytes, ende: bytes, groesse: int, raw: bool) -> dict | None:
    """Prüfung nur mit Anfang und Ende. None heißt: unklar, gründlich prüfen."""
    if _ist_null(kopf[:NULLBLOCK]):
        return _befund("nullen" if _ist_null(kopf) and _ist_null(ende) else "kopf",
                       "Der Dateianfang besteht nur aus Nullbytes")
    fmt = format_erkennen(kopf)
    if fmt is None:
        return _befund("kopf", f"Unbekannter Dateianfang: {kopf[:8].hex(' ')}")
    nullende = groesse > 2 * ENDE and _ist_null(ende)
    if raw:
        if nullende:
            return _befund("luecke", "Die letzten 64 KB der RAW-Datei sind Nullbytes (vermutlich abgeschnitten)")
        return _befund("ok", "RAW-Datei: nur Dateikopf und Ende geprüft")
    if nullende:
        return None
    rest = ende.rstrip(b"\0")
    if fmt == "jpeg":
        return _befund("ok") if rest.rstrip(b"\xff").endswith(b"\xff\xd9") else None
    if fmt == "png":
        return _befund("ok") if rest.endswith(b"IEND\xaeB`\x82") else None
    if fmt == "gif":
        return _befund("ok") if rest.endswith(b";") else None
    if fmt == "webp":
        soll = int.from_bytes(kopf[4:8], "little") + 8
        return _befund("ok") if soll <= groesse else None
    if fmt == "bmp":
        soll = int.from_bytes(kopf[2:6], "little")
        return _befund("ok") if 0 < soll <= groesse else None
    if fmt == "isobmff":
        return _befund("ok") if _boxen_vollstaendig(pfad, groesse) else None
    return None  # TIFF: gründlich


def _boxen_vollstaendig(pfad: Path, groesse: int) -> bool:
    """HEIC/AVIF/CR3: die obersten Boxen müssen genau bis zum Dateiende reichen."""
    pos = 0
    with open(pfad, "rb") as f:
        for _ in range(10000):
            if pos == groesse:
                return True
            f.seek(pos)
            k = f.read(16)
            if len(k) < 8:
                return False
            laenge = int.from_bytes(k[:4], "big")
            if laenge == 1:
                if len(k) < 16:
                    return False
                laenge = int.from_bytes(k[8:16], "big")
            elif laenge == 0:
                return True  # bis zum Dateiende
            if laenge < 8 or pos + laenge > groesse:
                return False
            pos += laenge
    return False


def _gruendlich(d: bytes) -> dict:
    if _ist_null(d[:NULLBLOCK]):
        return _befund("nullen" if _ist_null(d) else "kopf", "Der Dateianfang besteht nur aus Nullbytes")
    fmt = format_erkennen(d[:32])
    if fmt is None:
        return _befund("kopf", f"Unbekannter Dateianfang: {d[:8].hex(' ')}")
    if fmt == "jpeg":
        return _jpeg_pruefen(d)
    try:
        with Image.open(io.BytesIO(d)) as img:
            img.verify()  # PNG: Prüfsummen der Abschnitte
        with Image.open(io.BytesIO(d)) as img:
            img.load()
        if fmt == "gif" and not _gif_vollstaendig(d):
            # die ersten Bilder einer abgeschnittenen Animation lassen sich noch lesen
            return _befund("abgeschnitten", "Ende der Animation fehlt", {"art": "versuch"})
    except Image.DecompressionBombError:
        return _befund("ok", "Sehr großes Bild, nicht entschlüsselt")
    except MemoryError:
        return _befund("ok", "Zu groß für den Arbeitsspeicher, nicht entschlüsselt")
    except Exception as ex:
        if fmt == "tiff" and isinstance(ex, UnidentifiedImageError) and _tiff_vollstaendig(d):
            # z. B. HDR-Bilder mit Kommazahlen: Pillow kennt die Art nicht, die Datei ist aber heil
            return _befund("ok", "Seltene TIFF-Art, nur auf Vollständigkeit geprüft")
        art = _fehlerart(ex)
        if fmt == "webp" and int.from_bytes(d[4:8], "little") + 8 > len(d):
            art = "abgeschnitten"
        return _befund(art, _text(ex), {"art": "versuch"})
    return _befund("ok")


def _tiff_vollstaendig(d: bytes) -> bool:
    """Liegen alle Bilddaten, die das erste Verzeichnis nennt, in der Datei?"""
    try:
        verz = TiffImagePlugin.ImageFileDirectory_v2(d[:8])
        f = io.BytesIO(d)
        f.seek(verz.next)
        verz.load(f)
        for anfang, laenge in ((273, 279), (324, 325)):  # Streifen, Kacheln
            if anfang in verz and laenge in verz:
                a, b = verz[anfang], verz[laenge]
                return (len(a) == len(b) > 0 and all(x > 0 and x + y <= len(d) for x, y in zip(a, b))
                        and any(not _ist_null(d[x:x + y]) for x, y in zip(a, b)))
    except Exception:
        pass
    return False


def _gif_vollstaendig(d: bytes) -> bool:
    """Geht die Blöcke durch: Kommt nach den Bildern das Ende (0x3B), oder bricht die Datei mitten in einem ab?
    Nur das fehlende Endezeichen allein zählt nicht, manche Programme lassen es weg."""
    def farben(flags):
        return 3 << ((flags & 7) + 1) if flags & 0x80 else 0

    n = len(d)
    if n < 13:
        return False
    pos = 13 + farben(d[10])
    while pos < n:
        art = d[pos]
        if art == 0x3B:
            return True
        if art == 0x21:  # Erweiterung
            pos += 2
        elif art == 0x2C:  # Bild: Kopf, eigene Farbtabelle, Codegröße
            if pos + 10 > n:
                return False
            pos += 11 + farben(d[pos + 9])
        else:
            return True  # Fremdbytes hinter den Bildern: kein Zeichen für eine abgeschnittene Datei
        while pos < n and d[pos]:
            pos += 1 + d[pos]
        if pos >= n:
            return False
        pos += 1
    return pos == n


def _fehlerart(ex: Exception) -> str:
    t = str(ex).lower()
    return "abgeschnitten" if ("truncat" in t or "end of file" in t or "outside of file" in t) else "defekt"


def _text(ex: Exception) -> str:
    return f"{type(ex).__name__}: {ex}".strip()


def _jpeg_pruefen(d: bytes) -> dict:
    aufbau = jpeg_aufbau(d)
    w = h = 0
    try:
        img = Image.open(io.BytesIO(d))
        w, h = img.size
        f = 512 / max(w, h, 1)
        if f < 1:
            img.draft("RGB", (max(1, int(w * f)), max(1, int(h * f))))
        img.load()
    except Image.DecompressionBombError:
        return _befund("ok", "Sehr großes Bild, nicht entschlüsselt")
    except MemoryError:
        return _befund("ok", "Zu groß für den Arbeitsspeicher, nicht entschlüsselt")
    except Exception as ex:
        abgeschnitten = _fehlerart(ex) == "abgeschnitten" or (aufbau["ende"] is None and aufbau["stoerung"] is None)
        art = "abgeschnitten" if abgeschnitten else "defekt"
        return _befund(art, _text(ex), _jpeg_rettung(d, aufbau, w, h))
    if aufbau["ende"] is None and aufbau["stoerung"] is None:
        # Pillow hat es gelesen, aber das Ende fehlt (kommt bei einigen Dateien vor)
        return _befund("abgeschnitten", "Ende-Markierung fehlt", _jpeg_rettung(d, aufbau, w, h))
    if aufbau["luecken"]:
        flach = float(np.asarray(img.convert("L"), dtype=np.float32).std()) < FLACH
        if not flach:
            a, e = aufbau["luecken"][0]
            groesse = sum(y - x for x, y in aufbau["luecken"])
            return _befund("luecke", f"{groesse // 1024} KB Nullbytes ab Byte {a:,}".replace(",", "."),
                           {"art": "keine"})
    if aufbau["stoerung"] is not None:
        return _befund("stoerung", f"Ungültiger Marker bei Byte {aufbau['stoerung']:,}".replace(",", "."),
                       {"art": "keine"})
    return _befund("ok")


MIN_ANTEIL = 0.02  # so viel vom Bild muss lesbar sein, damit sich Retten lohnt


def _jpeg_rettung(d: bytes, aufbau: dict, w: int, h: int) -> dict:
    """Was lässt sich von einem kaputten JPEG retten?"""
    try:
        img = _jpeg_lesbarer_teil(d)
        anteil = 1.0 if aufbau["progressiv"] else _anteil_erhalten(img)
        if anteil >= MIN_ANTEIL:
            return {"art": "teilweise", "anteil": round(anteil, 2), "progressiv": aufbau["progressiv"],
                    "breite": w, "hoehe": h}
    except Exception:
        pass
    vorschau = eingebettete_vorschau(d)
    if vorschau:
        with Image.open(io.BytesIO(vorschau)) as t:
            return {"art": "vorschau", "breite": t.width, "hoehe": t.height}
    return {"art": "keine"}


# ---------------------------------------------------------------- Retten (als Kopie)

def _freier_name(ordner: Path, stamm: str, endung: str) -> Path:
    p = ordner / f"{stamm}{endung}"
    n = 1
    while p.exists():
        n += 1
        p = ordner / f"{stamm}_{n}{endung}"
    return p


def _mit_aufnahmedaten(vorschau: bytes, original: bytes) -> bytes:
    """Drehung, Aufnahmezeit und Kamera des Originals in die eingebettete Vorschau übernehmen. Sie hat selbst meist
    keine EXIF-Daten: Hochformat-Fotos lagen als gerettete Vorschau auf der Seite, und das Datum fehlte."""
    try:
        with Image.open(io.BytesIO(vorschau)) as t:
            if t.getexif():
                return vorschau
        with Image.open(io.BytesIO(original)) as o:  # liest nur den Dateikopf
            alt = o.getexif()
        neu = Image.Exif()
        for tag in (0x010F, 0x0110, 0x0112, 0x0132):  # Hersteller, Modell, Drehung, Änderungszeit
            if tag in alt:
                neu[tag] = alt[tag]
        zeiten = {k: v for k, v in alt.get_ifd(0x8769).items() if k in (0x9003, 0x9004, 0x9010, 0x9011)}
        if zeiten:
            neu[0x8769] = zeiten
        if not len(neu):
            return vorschau
        daten = neu.tobytes()
        if not daten.startswith(b"Exif\0\0"):
            daten = b"Exif\0\0" + daten
        fertig = vorschau[:2] + b"\xff\xe1" + (len(daten) + 2).to_bytes(2, "big") + daten + vorschau[2:]
        with Image.open(io.BytesIO(fertig)) as t:
            t.load()
        return fertig
    except Exception:  # EXIF selbst kaputt: Vorschau unverändert retten
        return vorschau


def retten(pfad: Path, vorher=lambda ziel: None) -> dict:
    """Speichert den lesbaren Teil eines kaputten Bildes als neue Datei neben dem Original
    (``name_repariert.jpg`` bzw. ``name_vorschau.jpg``). Das Original wird nur gelesen.
    Liefert {"ziel", "art", "breite", "hoehe"}; wirft ValueError, wenn nichts zu retten ist.
    ``vorher(ziel)``: wird aufgerufen, bevor die neue Datei entsteht."""
    pfad = Path(pfad)
    d = pfad.read_bytes()
    fmt = format_erkennen(d[:32])
    img = None
    art = "teilweise"
    if fmt == "jpeg":
        try:
            img = _jpeg_lesbarer_teil(d, kante=0)
        except Exception:
            img = None
        # Ein Bild, das fast ganz grau ist, hilft niemandem: dann die eingebettete Vorschau, wie angekündigt
        # (siehe _jpeg_rettung)
        if img is None or not jpeg_aufbau(d)["progressiv"] and _anteil_erhalten(img) < MIN_ANTEIL:
            vorschau = eingebettete_vorschau(d)
            if vorschau:
                ziel = _freier_name(pfad.parent, f"{pfad.stem}_vorschau", ".jpg")
                vorher(ziel)
                _neu_schreiben(ziel, _mit_aufnahmedaten(vorschau, d))
                _zeit_uebernehmen(pfad, ziel)
                with Image.open(io.BytesIO(vorschau)) as t:
                    return {"ziel": str(ziel), "art": "vorschau", "breite": t.width, "hoehe": t.height}
    elif fmt is not None:
        with _rettungs_lock:
            alt = ImageFile.LOAD_TRUNCATED_IMAGES
            ImageFile.LOAD_TRUNCATED_IMAGES = True
            try:
                img = Image.open(io.BytesIO(d))
                img.load()
            except Exception:
                img = None
            finally:
                ImageFile.LOAD_TRUNCATED_IMAGES = alt
    if img is None:
        raise ValueError("Nichts Lesbares mehr in der Datei.")
    exif = img.info.get("exif")
    icc = img.info.get("icc_profile")
    if img.mode not in ("1", "L", "LA", "P", "PA", "RGB", "RGBA", "I", "I;16", "I;16B"):
        img = img.convert("RGB")  # z. B. CMYK, Lab: PNG kennt das nicht ...
        icc = None                # ... und das alte Farbprofil passt nicht mehr zu RGB
    if fmt in ("jpeg", "isobmff"):
        endung, kw = ".jpg", {"quality": 95, "subsampling": 0}
        if img.mode not in ("RGB", "L"):
            img = img.convert("RGB")
    else:
        endung, kw = ".png", {}
        if img.mode == "P":
            img = img.convert("RGBA")
    if exif:
        kw["exif"] = exif
    if icc:
        kw["icc_profile"] = icc
    ziel = _freier_name(pfad.parent, f"{pfad.stem}_repariert", endung)
    puffer = io.BytesIO()
    try:
        img.save(puffer, "JPEG" if endung == ".jpg" else "PNG", **kw)
    except Exception:  # Metadaten kaputt oder zu groß für JPEG (über 64 KB): das Bild trotzdem retten
        for k in ("exif", "icc_profile"):
            kw.pop(k, None)
        puffer = io.BytesIO()
        img.save(puffer, "JPEG" if endung == ".jpg" else "PNG", **kw)
    vorher(ziel)
    _neu_schreiben(ziel, puffer.getvalue())
    _zeit_uebernehmen(pfad, ziel)
    return {"ziel": str(ziel), "art": art, "breite": img.width, "hoehe": img.height}


def _neu_schreiben(ziel: Path, daten: bytes) -> None:
    """Neue Datei anlegen (nie eine vorhandene überschreiben). Scheitert das Schreiben (Platte voll,
    Laufwerk weg), bleibt keine halbe Datei liegen, die später wie eine gerettete aussähe."""
    with open(ziel, "xb") as f:
        try:
            f.write(daten)
        except BaseException:
            f.close()
            ziel.unlink(missing_ok=True)
            raise


def _zeit_uebernehmen(quelle: Path, ziel: Path) -> None:
    """Änderungszeit des Originals, damit die Kopie bei Sortierung nach Datum daneben steht."""
    try:
        st = quelle.stat()
        os.utime(ziel, (st.st_atime, st.st_mtime))
    except OSError:
        pass


# ---------------------------------------------------------------- Lauf

class Pruefung:
    """Prüft im Hintergrund; ``status`` zeigt den Fortschritt für die Oberfläche."""

    def __init__(self, db: Datenbank, stop: threading.Event | None = None, quellen=lambda: ()):
        self.db = db
        self.quellen = quellen  # liefert die Bilder-Ordner (für "Laufwerk nicht angeschlossen")
        self.stop = stop or threading.Event()
        self.drossel = OHNE
        self.status = {"laeuft": False, "phase": "", "fertig": 0, "gesamt": 0, "meldung": "",
                       "modus": "", "gefunden": 0}

    def offen(self, modus: str, alles: bool = False) -> list:
        """Bilder, die (in dieser Art) noch nicht oder nur in einem älteren Stand geprüft sind."""
        schema(self.db)
        zeilen = self.db.abfrage(
            "SELECT b.id, b.pfad, b.groesse, b.mtime, p.groesse AS p_groesse, p.mtime AS p_mtime, p.modus, "
            "p.befund FROM bilder b LEFT JOIN dateipruefung p ON p.bild_id=b.id")
        if alles:
            return list(zeilen)
        erg = []
        for z in zeilen:
            aktuell = (z["modus"] is not None and z["p_groesse"] == z["groesse"]
                       and abs((z["p_mtime"] or 0) - (z["mtime"] or 0)) <= 1)
            if aktuell and z["befund"] in UEBERSPRUNGEN:
                aktuell = False  # Cloud-Datei inzwischen vielleicht da, gesperrte wieder frei
            if aktuell and modus == "gruendlich" and z["modus"] == "schnell" and z["befund"] == "ok":
                aktuell = False
            if not aktuell:
                erg.append(z)
        return erg

    def ausfuehren(self, modus: str = "gruendlich", alles: bool = False) -> dict:
        if modus not in ("schnell", "gruendlich"):
            raise ValueError("Unbekannte Prüfart")
        st = self.status
        st.update(laeuft=True, phase="pruefen", fertig=0, gesamt=0, modus=modus, gefunden=0,
                  meldung="Dateien werden geprüft ...")
        zeilen = self.offen(modus, alles)
        st.update(gesamt=len(zeilen))
        threads = self.drossel.threads(min(4, os.cpu_count() or 2))
        puffer: list[tuple] = []
        weg: list[int] = []
        nicht_da = 0
        sperre = threading.Lock()

        def eins(z):
            nonlocal nicht_da
            if self.stop.is_set():
                return
            with self.drossel.arbeit(self.stop):
                try:
                    erg = pruefen(Path(z["pfad"]), modus)
                except Exception as ex:  # darf den Lauf nicht beenden
                    log.exception("Prüfung %s", z["pfad"])
                    erg = dict(_befund("defekt", _text(ex)), modus=modus)
            # Laufwerk nicht angeschlossen: bisherige Ergebnisse (auch "Ist in Ordnung") behalten
            ort_da = erg is not None or erreichbar(z["pfad"], self.quellen())
            with sperre:
                if erg is None and not ort_da:
                    nicht_da += 1
                elif erg is None:
                    weg.append(z["id"])
                else:
                    puffer.append((z["id"], z["groesse"], z["mtime"], erg["modus"], erg["befund"], erg["detail"],
                                   json.dumps(erg["rettung"]) if erg.get("rettung") else None,
                                   datetime.now().isoformat(timespec="seconds")))
                    if erg["befund"] in BEFUNDE:
                        st["gefunden"] += 1
                st["fertig"] += 1

        try:
            with ThreadPoolExecutor(threads) as pool:
                for a in range(0, len(zeilen), 200):
                    if self.stop.is_set():
                        break
                    list(pool.map(eins, zeilen[a:a + 200]))
                    self._speichern(puffer, weg, sperre)
        finally:
            self._speichern(puffer, weg, sperre)
        abgebrochen = self.stop.is_set()
        self.db.meta_setzen("dateipruefung_zeit", datetime.now().isoformat(timespec="seconds"))
        n = self.anzahl_befunde()
        st.update(laeuft=False, phase="angehalten" if abgebrochen else "fertig",
                  meldung=("Angehalten. Beim Fortsetzen geht es an derselben Stelle weiter." if abgebrochen else
                           (f"{n} auffällige Dateien." if n else "Keine kaputten Dateien gefunden."))
                  + (f" {nicht_da} Dateien waren nicht erreichbar (Laufwerk angeschlossen?)." if nicht_da else ""))
        return {"abgebrochen": abgebrochen, "gefunden": n}

    def _speichern(self, puffer: list, weg: list, sperre) -> None:
        with sperre:
            zeilen, ids = list(puffer), list(weg)
            puffer.clear()
            weg.clear()
        if not zeilen and not ids:
            return
        with self.db.verbindung() as v:
            # nur Bilder, die noch im Index stehen (während der Prüfung ausgetragene: Fremdschlüssel);
            # "Ist in Ordnung" von Hand bleibt, solange die Datei unverändert ist (auch bei "Alles neu prüfen")
            v.executemany(
                "INSERT OR REPLACE INTO dateipruefung SELECT ?,?,?,?,?,?,?,? "
                "WHERE EXISTS (SELECT 1 FROM bilder WHERE id=?) AND NOT EXISTS (SELECT 1 FROM dateipruefung "
                "WHERE bild_id=? AND befund='ok_manuell' AND groesse IS ? AND ABS(COALESCE(mtime,0)-COALESCE(?,0))<=1)",
                [z + (z[0], z[0], z[1], z[2]) for z in zeilen])
            v.executemany("DELETE FROM dateipruefung WHERE bild_id=?", [(i,) for i in ids])

    def anzahl_befunde(self) -> int:
        schema(self.db)
        platz = ",".join("?" * len(BEFUNDE))
        return self.db.eins(f"SELECT COUNT(*) FROM dateipruefung WHERE befund IN ({platz})", list(BEFUNDE))[0]


# ---------------------------------------------------------------- Ergebnis

def ueberblick(db: Datenbank) -> dict:
    """Wie viel ist geprüft, wie viel offen (für den Fortschritt über mehrere Läufe)."""
    schema(db)
    r = db.eins("SELECT COUNT(*) AS gesamt, "
                "SUM(CASE WHEN p.bild_id IS NOT NULL AND p.groesse=b.groesse AND ABS(COALESCE(p.mtime,0)-"
                "COALESCE(b.mtime,0))<=1 THEN 1 ELSE 0 END) AS geprueft, "
                "SUM(CASE WHEN p.modus='gruendlich' AND p.groesse=b.groesse AND ABS(COALESCE(p.mtime,0)-"
                "COALESCE(b.mtime,0))<=1 THEN 1 ELSE 0 END) AS gruendlich, "
                # wie in offen(): was schon schnell als kaputt auffiel, wird gründlich nicht noch einmal geprüft
                "SUM(CASE WHEN p.modus='schnell' AND p.befund='ok' THEN 1 ELSE 0 END) AS nur_schnell, "
                "SUM(CASE WHEN p.befund IN ('cloud','gesperrt') THEN 1 ELSE 0 END) AS uebersprungen "
                "FROM bilder b LEFT JOIN dateipruefung p ON p.bild_id=b.id")
    return {"gesamt": r["gesamt"] or 0, "geprueft": r["geprueft"] or 0, "gruendlich": r["gruendlich"] or 0,
            "nur_schnell": r["nur_schnell"] or 0, "uebersprungen": r["uebersprungen"] or 0, "zeit": db.meta("dateipruefung_zeit")}


def liste(db: Datenbank) -> list[dict]:
    """Alle auffälligen Dateien, mit einem Vorschlag für eine intakte Fassung, wenn es eine gibt."""
    schema(db)
    platz = ",".join("?" * len(BEFUNDE))
    zeilen = db.abfrage(
        f"SELECT p.*, b.pfad, b.groesse AS b_groesse, b.datum, b.datum_quelle, b.kamera, b.breite, b.hoehe "
        f"FROM dateipruefung p JOIN bilder b ON b.id=p.bild_id WHERE p.befund IN ({platz}) ORDER BY b.pfad",
        list(BEFUNDE))
    kaputt = {z["bild_id"] for z in zeilen}
    ersatz = ersatz_finden(db, zeilen, kaputt) if zeilen else {}
    erg = []
    for z in zeilen:
        p = Path(z["pfad"])
        schwere, text = BEFUNDE[z["befund"]]
        erg.append({"id": z["bild_id"], "pfad": z["pfad"], "name": p.name, "ordner": str(p.parent),
                    # leer: im Index steht noch die Größe von früher
                    "groesse": 0 if z["befund"] == "leer" else z["b_groesse"] or 0,
                    "befund": z["befund"], "schwere": schwere, "text": text,
                    "detail": z["detail"] or "", "modus": z["modus"], "zeit": z["zeit"],
                    "rettung": json.loads(z["rettung"]) if z["rettung"] else None,
                    "datum": z["datum"], "kamera": z["kamera"] or "",
                    "ersatz": ersatz.get(z["bild_id"])})
    return erg


def _name(pfad: str) -> str:
    return Path(pfad).name.lower()


def _stamm(pfad: str) -> str:
    """Name ohne Endung und ohne Kopie-Zusätze: 'IMG_0001 - Kopie (2).jpg' -> 'img_0001'"""
    s = Path(pfad).stem.lower()
    s = re.sub(r"(\s*-\s*(kopie|copy)|\s*\(\d+\)|_repariert(_\d+)?|_vorschau(_\d+)?)+$", "", s)
    return s.strip()


def _gerettet(pfad: str) -> bool:
    return re.search(r"_(repariert|vorschau)(_\d+)?$", Path(pfad).stem.lower()) is not None


def ersatz_finden(db: Datenbank, kaputte: list, kaputt_ids: set[int]) -> dict[int, dict]:
    """Intakte Fassung desselben Fotos im Index: gleicher Dateiname (ohne Kopie-Zusatz) und, wenn
    beide eine Aufnahmezeit der Kamera haben, dieselbe Aufnahmezeit; oder gleiche Aufnahmezeit und
    gleiche Kamera. Bilder, die selbst kaputt sind, zählen nicht."""
    schema(db)
    stamm_gesucht = {_stamm(z["pfad"]) for z in kaputte}
    zeit_gesucht = {z["datum"] for z in kaputte if z["datum"] and z["datum_quelle"] == "exif"}
    kandidaten_name: dict[str, list] = {}
    kandidaten_zeit: dict[str, list] = {}
    for b in db.abfrage("SELECT id, pfad, groesse, datum, datum_quelle, kamera, breite, hoehe FROM bilder"):
        if b["id"] in kaputt_ids or _gerettet(b["pfad"]):
            # eigene Rettungskopien (…_repariert, …_vorschau) sind nur der lesbare Teil, keine heile Fassung
            continue
        s = _stamm(b["pfad"])
        if s in stamm_gesucht:
            kandidaten_name.setdefault(s, []).append(b)
        if b["datum"] in zeit_gesucht and b["datum_quelle"] == "exif":
            kandidaten_zeit.setdefault(b["datum"], []).append(b)
    geprueft = {r["bild_id"]: r["befund"] for r in db.abfrage("SELECT bild_id, befund FROM dateipruefung")}
    da: dict[int, bool] = {}

    def ist_da(b) -> bool:
        if b["id"] not in da:
            try:
                da[b["id"]] = Path(b["pfad"]).is_file()
            except OSError:
                da[b["id"]] = False
        return da[b["id"]]

    erg = {}
    for z in kaputte:
        exif_zeit = z["datum"] if z["datum_quelle"] == "exif" else None
        beste = None
        for b in kandidaten_name.get(_stamm(z["pfad"]), []):
            b_zeit = b["datum"] if b["datum_quelle"] == "exif" else None
            if exif_zeit and b_zeit and exif_zeit != b_zeit:
                continue
            if not ist_da(b):  # im Explorer gelöscht: sonst verdeckte sie eine andere heile Fassung
                continue
            sicher = bool(exif_zeit and b_zeit)
            beste = _besser(beste, b, "gleicher Name und Aufnahmezeit" if sicher else "gleicher Dateiname", sicher)
        if exif_zeit:
            for b in kandidaten_zeit.get(exif_zeit, []):
                if z["kamera"] and b["kamera"] and z["kamera"] != b["kamera"]:
                    continue
                if not (z["kamera"] or b["kamera"]) or not ist_da(b):
                    continue
                beste = _besser(beste, b, "gleiche Kamera und Aufnahmezeit", False)
        if beste and geprueft.get(beste[0]["id"]) not in BEFUNDE:
            b = beste[0]
            erg[z["bild_id"]] = {"id": b["id"], "pfad": b["pfad"], "name": Path(b["pfad"]).name,
                                 "ordner": str(Path(b["pfad"]).parent), "groesse": b["groesse"] or 0,
                                 "breite": b["breite"], "hoehe": b["hoehe"], "grund": beste[1],
                                 "sicher": beste[2], "geprueft": geprueft.get(b["id"]) in ("ok", "ok_manuell")}
    return erg


def _besser(alt, b, grund, sicher):
    neu = (b, grund, sicher)
    if alt is None:
        return neu
    schluessel = lambda x: (x[2], (x[0]["breite"] or 0) * (x[0]["hoehe"] or 0), x[0]["groesse"] or 0)  # noqa: E731
    return neu if schluessel(neu) > schluessel(alt) else alt


def noch_kaputt(db: Datenbank, ids: list[int]) -> list[int]:
    """Vor dem Aussortieren: Ist die Datei noch die geprüfte? Wurde sie seitdem ersetzt oder repariert
    (andere Größe oder Zeit), wird sie jetzt neu geprüft. Liefert nur Bilder, die weiterhin auffällig
    sind; eine inzwischen heile Datei bleibt liegen und verschwindet aus der Liste. Eine, die sich gerade nicht lesen
    lässt (gesperrt, nur in der Cloud), fehlt hier auch, behält aber ihren Befund."""
    schema(db)
    erg = []
    for a in range(0, len(ids), 900):
        teil = [int(i) for i in ids[a:a + 900]]
        zeilen = db.abfrage(
            f"SELECT p.bild_id, p.groesse, p.mtime, p.befund, b.pfad FROM dateipruefung p JOIN bilder b "
            f"ON b.id=p.bild_id WHERE p.bild_id IN ({','.join('?' * len(teil))})", teil)
        for z in zeilen:
            try:
                st = Path(z["pfad"]).stat()
            except OSError:
                erg.append(z["bild_id"])  # fehlt: das Aussortieren meldet es
                continue
            # "unlesbar" (Lesefehler) kann am Laufwerk oder Netzwerk gelegen haben: vor dem Aussortieren noch einmal lesen
            if st.st_size == z["groesse"] and abs(st.st_mtime - (z["mtime"] or 0)) <= 1 and z["befund"] != "unlesbar":
                if z["befund"] in BEFUNDE:
                    erg.append(z["bild_id"])
                continue
            neu = pruefen(Path(z["pfad"]), "gruendlich")
            if neu is None:
                erg.append(z["bild_id"])
                continue
            if neu["befund"] in UEBERSPRUNGEN:
                continue  # weder aussortieren noch als heil austragen: ob sie noch kaputt ist, weiß gerade niemand
            with db.verbindung() as v:
                v.execute("UPDATE dateipruefung SET modus=?, befund=?, detail=?, rettung=?, zeit=? WHERE bild_id=?",
                          (neu["modus"], neu["befund"], neu["detail"],
                           json.dumps(neu["rettung"]) if neu.get("rettung") else None,
                           datetime.now().isoformat(timespec="seconds"), z["bild_id"]))
            if neu["befund"] in BEFUNDE:
                erg.append(z["bild_id"])
    return erg


def als_ok_markieren(db: Datenbank, ids: list[int]) -> int:
    """'Ist in Ordnung': bleibt so, bis sich die Datei ändert."""
    schema(db)
    with db.verbindung() as v:
        n = 0
        for i in ids:
            n += v.execute("UPDATE dateipruefung SET befund='ok_manuell' WHERE bild_id=?", (int(i),)).rowcount
    return n
