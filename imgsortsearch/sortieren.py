"""Sortieren: kopieren / verschieben / nur taggen, optional umbenennen, Tags schreiben, rückgängig.

Jede echte Änderung landet in einem Protokoll (JSON Lines). Damit lässt sich
ein Lauf vollständig zurücknehmen. Originale werden nie gelöscht.
"""
from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from xml.sax.saxutils import escape as _escape

from .metadata import QUARANTAENE_KENNUNG

JPEG_ENDUNGEN = (".jpg", ".jpeg", ".jfif", ".jpe")
RAW_ENDUNGEN = {".dng", ".cr2", ".cr3", ".nef", ".arw", ".orf", ".rw2", ".raf"}
_KEIN_FENSTER = getattr(subprocess, "CREATE_NO_WINDOW", 0)


@dataclass
class Auftrag:
    pfad: Path
    kategorie: str
    datum: datetime | None
    kamera: str
    tags: list[str]
    personen: list[str]
    beschreibung: str = ""
    bild_id: int | None = None
    zusatz: list[str] = field(default_factory=list)  # Zusatzkategorien (z. B. Natur, Familie)
    # Beschreibungen, die von diesem Programm stammen (kurz und ausführlich): Steht eine davon schon im Bild,
    # darf sie ersetzt werden, auch wenn vorhandene Beschreibungen sonst stehen bleiben
    beschreibung_bekannt: list[str] = field(default_factory=list)


class _Datum:
    def __init__(self, dt):
        self.dt = dt

    def __format__(self, spec):
        if self.dt is None:
            return "ohne-Datum"
        return self.dt.strftime(spec) if spec else self.dt.isoformat()


def _sauber(text: str) -> str:
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "", str(text)).strip().rstrip(".")
    text = re.sub(r"\s+", "-", text) or "_"
    # unter Windows für Geräte reserviert, auch mit Endung (NUL.jpg): Anlegen scheiterte oder die Datei verschwand
    return re.sub(r"(?i)^(con|prn|aux|nul|com[1-9]|lpt[1-9])(?=\.|$)", r"\1_", text)


def _fuellen(vorlage: str, werte: dict) -> str:
    try:
        return vorlage.format(**werte)
    except (KeyError, IndexError, ValueError, AttributeError, TypeError) as ex:
        erlaubt = ", ".join("{" + k + "}" for k in werte)
        # nicht die englische Meldung von Python zeigen („expected '}' before end of string“)
        grund = (f"{{{ex.args[0]}}} gibt es nicht" if isinstance(ex, KeyError) and ex.args
                 else "bitte Klammern und Datumsangabe prüfen")
        raise ValueError(f"Ungültige Vorlage '{vorlage}': {grund}. Erlaubt: {erlaubt}") from None


def _schon_benannt(stamm: str, vorlage: str, werte: dict) -> bool:
    """Trägt die Datei schon einen Namen nach dieser Vorlage (früherer Lauf)? Ohne das bekam sie bei jedem
    Lauf das Datum noch einmal davor: 2024-03-01_2024-03-01_IMG.jpg."""
    platz = "\ue000"  # kommt in Dateinamen nicht vor
    teile = _sauber(_fuellen(vorlage, dict(werte, original=platz))).split(platz)
    return (len(teile) == 2 and len(stamm) > len(teile[0]) + len(teile[1])
            and stamm.startswith(teile[0]) and stamm.endswith(teile[1]))


def ziel_relativ(a: Auftrag, s: dict) -> Path:
    """Relativer Zielpfad nach Namens- und Ordnerschema."""
    werte = {"datum": _Datum(a.datum), "kategorie": _sauber(a.kategorie), "kamera": _sauber(a.kamera or "Unbekannt"),
             "original": _sauber(a.pfad.stem)}
    vorlage = s.get("name", "{original}") if a.datum else "{original}"  # ohne Datum: alten Namen behalten
    stamm = _sauber(_fuellen(vorlage, werte)) if s.get("umbenennen") else a.pfad.stem
    if s.get("umbenennen") and s.get("modus") != "kopieren" and _schon_benannt(a.pfad.stem, vorlage, werte):
        stamm = _sauber(a.pfad.stem)
    name = (stamm + a.pfad.suffix.lower()) if s.get("umbenennen") else a.pfad.name
    if s.get("modus") == "nur_taggen":
        return Path(name)
    ordner = _fuellen(s.get("ordner", "{kategorie}"), werte)
    return Path(*[_sauber(t) for t in ordner.replace("\\", "/").split("/") if t.strip()]) / name


def _liegt_in(pfad: Path, ordner: Path | None) -> bool:
    """Liegt ``pfad`` in ``ordner`` (oder einem Unterordner)? Unter Windows ohne Rücksicht auf Groß-/Kleinschreibung."""
    if ordner is None:
        return False
    def norm(p):
        return os.path.normcase(os.path.abspath(str(p))).rstrip("\\/")
    o = norm(ordner)
    return norm(pfad).startswith(o + os.sep)


def _hash(p: Path) -> str:
    h = hashlib.sha1()
    with open(p, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _gleich(a: Path, b: Path) -> bool:
    return a.stat().st_size == b.stat().st_size and _hash(a) == _hash(b)


class _Belegung:
    """Schon belegte Namen zu einem Wunschnamen (x.jpg, x_2.jpg, …), damit nicht jedes Bild alle noch einmal
    ansehen muss: bei einem Namensschema wie {datum:%Y} teilen sich tausende Bilder denselben Wunschnamen."""

    def __init__(self):
        self.anzahl = 0
        self.nummer: dict[Path, int] = {}
        self.nach_groesse: dict[int, list[list]] = {}  # Größe -> [Nummer, Ziel, vorhandene Datei, Prüfsumme]
        self.frueher: dict[str, list[tuple]] = {}      # Quelle -> [(Nummer, Ziel, Stand der Quelle)]


class _Belegungen(dict):
    """Wunschname -> _Belegung für einen Lauf."""

    def __init__(self):
        super().__init__()
        self.besitzer: dict[Path, list[_Belegung]] = {}  # belegter Name -> wo er vermerkt ist

    def frei_geworden(self, pfad: Path) -> None:
        """Die Datei wurde weggeschoben: betroffene Wunschnamen beim nächsten Bild neu ansehen."""
        for b in self.besitzer.pop(pfad, []):
            b.__init__()


def _freier_pfad(ziel: Path, quelle: Path, belegt: dict, frueher: dict | None = None,
                 merker: _Belegungen | None = None) -> tuple[Path, bool]:
    """Freier Zielpfad und ob dort schon dasselbe Bild liegt. ``belegt``: in diesem Lauf vergebene Ziele
    -> Datei mit dem Inhalt vor dem Taggen (Quelle oder Sicherung). So erkennt auch die Vorschau (die nichts
    kopiert) gleiche Bilder innerhalb des Laufs, und der echte Lauf die, die schon Tags bekommen haben.
    ``merker``: Zwischenspeicher für einen Lauf."""
    merker = _Belegungen() if merker is None else merker
    b = merker.setdefault(ziel, _Belegung())
    while True:
        n = b.anzahl + 1
        frei = ziel if n == 1 else ziel.with_name(f"{ziel.stem}_{n}{ziel.suffix}")
        da = frei.exists()
        if not da and frei not in belegt:
            break
        vorhanden = belegt.get(frei, frei)
        if da and not vorhanden.exists():
            vorhanden = frei
        b.anzahl = n
        b.nummer[frei] = n
        merker.besitzer.setdefault(frei, []).append(b)
        try:
            b.nach_groesse.setdefault(vorhanden.stat().st_size, []).append([n, frei, vorhanden, None])
        except FileNotFoundError:
            pass
        if frueher and frei not in belegt:
            # Kopie eines früheren Laufs (inzwischen mit Tags, also nicht mehr bytegleich)
            k = frueher.get(str(frei))
            if k:
                b.frueher.setdefault(k[0], []).append((n, frei, k[1]))
                # und andere Bilder, die der Quelle von damals gleichen: sie sind im Ziel auch schon vorhanden
                q = Path(k[0])
                stand = _stand(q)
                if stand and stand == k[1]:
                    b.nach_groesse.setdefault(stand[0], []).append([n, frei, q, None])
    if not b.anzahl:
        return frei, False
    treffer = [(b.nummer[quelle], quelle, False)] if quelle in b.nummer else []
    treffer += [(n, k, True) for n, k, stand in b.frueher.get(str(quelle), [])
                if stand is None or stand == _stand(quelle)]
    grenze = min((x[0] for x in treffer), default=b.anzahl + 1)
    summe = None
    for e in b.nach_groesse.get(quelle.stat().st_size, []):
        if e[0] >= grenze:
            break
        if e[1] == quelle or e[2] == quelle or not e[2].exists():
            continue
        summe = summe or _hash(quelle)
        e[3] = e[3] or _hash(e[2])
        if e[3] == summe:
            return e[1], True
    if treffer:
        _n, pfad, duplikat = min(treffer, key=lambda x: x[0])
        return pfad, duplikat
    return frei, False


def alle_tags(a: Auftrag) -> list[str]:
    return list(dict.fromkeys([a.kategorie] + a.zusatz + a.tags + a.personen))


def _hierarchie(a: Auftrag) -> list[str]:
    return ([f"ImgSortSearch|Kategorie|{k}" for k in [a.kategorie] + a.zusatz]
            + [f"ImgSortSearch|Thema|{t}" for t in a.tags]
            + [f"Personen|{p}" for p in a.personen])


def _eigene_alte_tags(hierarchie) -> tuple[list[str], list[str]]:
    """Aus vorhandenen HierarchicalSubject-Einträgen die, die ein früherer Lauf geschrieben hat
    (ImgSortSearch|…|…, Personen|…), und die dazugehörigen einfachen Stichwörter. Ohne das sammeln sich nach
    einer geänderten Kategorie die alten Kategorien in der Datei an."""
    if isinstance(hierarchie, str):
        hierarchie = [hierarchie]
    hier, namen = [], []
    for h in hierarchie or []:
        teile = str(h).split("|")
        if (teile[0] == "ImgSortSearch" and len(teile) == 3) or (teile[0] == "Personen" and len(teile) == 2):
            hier.append(str(h))
            namen.append(teile[-1])
    return hier, namen


def escape(text: str) -> str:
    """Wie xml.sax.saxutils.escape, ohne Zeichen, die in XML verboten sind (Steuerzeichen, halbe Emojis): mit einem
    davon war die ganze XMP-Datei für Lightroom und digiKam unlesbar."""
    return _escape(re.sub("[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]", " ", text))


def xmp_sidecar(a: Auftrag, schlagwoerter: bool = True) -> str:
    bag = "".join(f"<rdf:li>{escape(t)}</rdf:li>" for t in alle_tags(a)) if schlagwoerter else ""
    hier = _hierarchie(a) if schlagwoerter else []
    hier_xml = "".join(f"<rdf:li>{escape(x)}</rdf:li>" for x in hier)
    beschr = (f'<dc:description><rdf:Alt><rdf:li xml:lang="x-default">{escape(a.beschreibung)}'
              f"</rdf:li></rdf:Alt></dc:description>") if a.beschreibung else ""
    return ('<?xpacket begin="﻿" id="W5M0MpCehiHzreSzNTczkc9d"?>\n'
            '<x:xmpmeta xmlns:x="adobe:ns:meta/">\n'
            ' <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">\n'
            '  <rdf:Description rdf:about=""\n'
            '    xmlns:dc="http://purl.org/dc/elements/1.1/"\n'
            '    xmlns:lr="http://ns.adobe.com/lightroom/1.0/">\n'
            + (f"   <dc:subject><rdf:Bag>{bag}</rdf:Bag></dc:subject>\n" if bag else "")
            + (f"   <lr:hierarchicalSubject><rdf:Bag>{hier_xml}</rdf:Bag></lr:hierarchicalSubject>\n" if hier_xml else "")
            + f"   {beschr}\n"
            "  </rdf:Description>\n"
            " </rdf:RDF>\n"
            "</x:xmpmeta>\n"
            '<?xpacket end="w"?>\n')


# Felder für die Bildbeschreibung. Gelesen werden sie von Lightroom, digiKam, Google Fotos (XMP/IPTC) und
# dem Windows-Explorer (EXIF: „Titel“/„Betreff“ bzw. „Kommentare“).
BESCHREIBUNG_FELDER = ("XMP-dc:Description", "IPTC:Caption-Abstract", "IFD0:ImageDescription", "IFD0:XPComment")

# Was Kameras von sich aus als Beschreibung eintragen: zählt als leer und wird ersetzt. Kameras schreiben
# GROSSBUCHSTABEN ("OLYMPUS DIGITAL CAMERA", "SONY DSC"); deshalb ist dieser Teil nicht unabhängig von der
# Schreibweise: sonst galt auch "Meine neue Digitalkamera am Strand" als Platzhalter und wurde überschrieben.
_PLATZHALTER_KAMERA = re.compile(r"^\s*[A-Z0-9 _<>./-]*(CAMERA|DSC|DIGITAL|IMAGE)[A-Z0-9 _<>./-]*\s*$")
_PLATZHALTER_WORT = re.compile(r"^\s*(|default|untitled|image|bild|picture|camera|digital camera|digital image|"
                               r"[a-z]+ digital camera|[a-z]+ dsc)\s*$", re.IGNORECASE)


def ist_platzhalter(text: str) -> bool:
    return bool(_PLATZHALTER_KAMERA.match(text) or _PLATZHALTER_WORT.match(text))


def beschreibung_felder(datei: Path) -> list[str]:
    """In welche Felder die Beschreibung bei diesem Dateityp gehört."""
    endung = datei.suffix.lower()
    if endung == ".xmp":
        return ["XMP-dc:Description"]
    if endung in (*JPEG_ENDUNGEN, ".tif", ".tiff"):
        return list(BESCHREIBUNG_FELDER)
    if endung == ".gif":
        return ["XMP-dc:Description"]
    # PNG/HEIC/WebP: kein (standardgemäßes) IPTC, XPComment liest dort niemand
    return ["XMP-dc:Description", "IFD0:ImageDescription"]


def _normal(text) -> str:
    return " ".join(str(text or "").split())


def ersetzbar(vorhanden, a: Auftrag, ueberschreiben: bool) -> bool:
    """Darf eine vorhandene Beschreibung durch a.beschreibung ersetzt werden?"""
    if isinstance(vorhanden, list):  # z. B. mehrere Sprachen: nur, wenn alle ersetzbar sind
        return all(ersetzbar(v, a, ueberschreiben) for v in vorhanden)
    alt = _normal(vorhanden)
    if ueberschreiben or not alt or ist_platzhalter(alt):
        return True
    for eigen in [a.beschreibung] + a.beschreibung_bekannt:
        eigen = _normal(eigen)
        # IPTC kürzt lange Texte auf 2000 Byte: ein Anfang unseres Textes zählt auch
        if eigen and (alt == eigen or (len(alt) >= 40 and eigen.startswith(alt))):
            return True
    return False


def _einbetten_argumente(datei: Path, a: Auftrag, sicherung: bool, schlagwoerter: bool = True,
                         beschreibung_in: list[str] | None = None, alte_hierarchie=(),
                         andere_sprachen: bool = False) -> list[str]:
    """``beschreibung_in``: Felder, in die die Beschreibung geschrieben wird (None: alle passenden).
    ``alte_hierarchie``: vorhandene XMP-lr:HierarchicalSubject-Einträge der Datei; was ein früherer Lauf
    geschrieben hat und nicht mehr gilt (z. B. alte Kategorie), wird entfernt.
    ``andere_sprachen``: die XMP-Beschreibung gibt es auch mit Sprachangabe (z. B. Deutsch). Dann nur den
    Standardtext setzen: ohne die Angabe löscht exiftool alle anderen Sprachen."""
    args = ["-P", "-charset", "filename=utf8", "-charset", "iptc=utf8", "-codedcharacterset=utf8"]
    if not sicherung:
        args.append("-overwrite_original")
    if schlagwoerter:
        neu_tags, neu_hier = alle_tags(a), _hierarchie(a)
        alt_hier, alt_namen = _eigene_alte_tags(alte_hierarchie)
        for t in dict.fromkeys(alt_namen):
            if t not in neu_tags:
                args += [f"-XMP-dc:Subject-={t}", f"-IPTC:Keywords-={t}"]
        for h in alt_hier:
            if h not in neu_hier:
                args.append(f"-XMP-lr:HierarchicalSubject-={h}")
        # erst entfernen, dann hinzufügen: so entstehen bei einem zweiten Lauf keine doppelten Einträge
        for t in neu_tags:
            args += [f"-XMP-dc:Subject-={t}", f"-XMP-dc:Subject+={t}", f"-IPTC:Keywords-={t}", f"-IPTC:Keywords+={t}"]
        for h in neu_hier:
            args += [f"-XMP-lr:HierarchicalSubject-={h}", f"-XMP-lr:HierarchicalSubject+={h}"]
    if a.beschreibung:
        for f in beschreibung_felder(datei) if beschreibung_in is None else beschreibung_in:
            sprache = "-x-default" if andere_sprachen and f == "XMP-dc:Description" else ""
            args.append(f"-{f}{sprache}={a.beschreibung}")
    # eine Zeile pro Argument. Nicht den Pfad: splitlines() trennt auch an Zeichen, die in Ordnernamen vorkommen
    # (U+2028 aus kopierten Webseiten-Titeln), exiftool fand die Datei dann nicht
    return [" ".join(x.splitlines()) for x in args] + [str(datei)]


def _hat_aenderung(args: list[str]) -> bool:
    return any(x.startswith("-") and "=" in x and not x.startswith("-codedcharacterset") for x in args)


# Formate, in die exiftool Metadaten schreiben kann (BMP z. B. nicht: dafür XMP-Datei daneben)
EINBETTEN_ENDUNGEN = {*JPEG_ENDUNGEN, ".tif", ".tiff", ".png", ".heic", ".heif", ".webp", ".gif"}


def _exiftool_grund(meldung: str) -> str:
    """Häufige exiftool-Fehler auf Deutsch, der Rest gekürzt auf die eigentliche Meldung."""
    if re.search(r"Not a valid|Format error|file is empty|Corrupted|Truncated|Error reading|looks more like", meldung, re.I):
        return "die Datei ist beschädigt oder hat eine falsche Endung"
    return re.sub(r"\s*\d+ image files updated.*$", "", meldung)


class _Exiftool:
    """Ein dauerhaft laufendes exiftool (-stay_open) für alle Dateien eines Laufs.

    Ein eigener Aufruf pro Bild kostet unter Windows fast eine Sekunde (Start des Programms);
    bei 10.000 Bildern wären das Stunden. Die Argumente gehen als UTF-8 über stdin
    (wie eine Argumentdatei), damit Umlaute in Namen und Pfaden heil ankommen."""

    ZEITLIMIT = 120

    def __init__(self):
        self.exe = shutil.which("exiftool")
        if not self.exe:
            raise RuntimeError("exiftool nicht gefunden")
        self.proc = None

    def _starten(self):
        import queue
        import threading
        self.proc = subprocess.Popen([self.exe, "-stay_open", "True", "-@", "-"], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT, creationflags=_KEIN_FENSTER)
        self.zeilen = queue.Queue()
        proc = self.proc
        import atexit
        atexit.register(lambda: proc.poll() is None and proc.kill())  # Programmende: kein verwaistes exiftool

        def lesen():
            for zeile in iter(proc.stdout.readline, b""):
                self.zeilen.put(zeile)
            self.zeilen.put(None)  # Prozess beendet

        threading.Thread(target=lesen, daemon=True).start()

    def befehl(self, args: list[str]) -> str:
        """Führt einen exiftool-Befehl aus und liefert die Ausgabe (ohne zu prüfen)."""
        import queue
        if self.proc is None or self.proc.poll() is not None:
            self._starten()
        self.proc.stdin.write(("\n".join(args) + "\n-execute\n").encode("utf-8"))
        self.proc.stdin.flush()
        ausgabe = []
        while True:
            try:
                zeile = self.zeilen.get(timeout=self.ZEITLIMIT)
            except queue.Empty:
                self.schliessen(hart=True)  # hängt an dieser Datei: beim nächsten Bild neu starten
                raise RuntimeError("exiftool reagiert nicht") from None
            if zeile is None:
                self.proc = None
                raise RuntimeError("exiftool wurde unerwartet beendet: " + " ".join(ausgabe))
            text = zeile.decode("utf-8", "replace").strip()
            if text == "{ready}":
                break
            if text:
                ausgabe.append(text)
        return "\n".join(ausgabe)

    def schreiben(self, args: list[str]) -> None:
        ausgabe = self.befehl(args)
        meldung = " ".join(ausgabe.splitlines())
        # "Error" nur am Zeilenanfang: eine bloße Warnung nennt den Pfad, und der Ordner kann "Error" heißen
        if any(z.startswith("Error") for z in ausgabe.splitlines()) or "weren't updated" in meldung or "updated" not in meldung and "unchanged" not in meldung:
            raise RuntimeError(meldung or "exiftool: keine Rückmeldung")

    def lesen_json(self, args: list[str], zahlen_als_text: bool = False) -> dict:
        """exiftool -json für eine Datei: das Ergebnis als dict (leer, wenn nichts lesbar war).
        ``zahlen_als_text``: Werte wie 1.10 unverändert als Text liefern (als Zahl würde daraus 1.1)."""
        text = self.befehl(["-json", "-charset", "filename=utf8"] + args)
        anfang, ende = text.find("["), text.rfind("]")
        if anfang < 0 or ende < anfang:
            return {}
        try:
            daten = json.loads(text[anfang:ende + 1],
                               **({"parse_float": str, "parse_int": str} if zahlen_als_text else {}))
        except ValueError:
            return {}
        return daten[0] if daten and isinstance(daten[0], dict) else {}

    def schliessen(self, hart: bool = False):
        proc, self.proc = self.proc, None
        if proc is None or proc.poll() is not None:
            return
        try:
            if not hart:
                proc.stdin.write(b"-stay_open\nFalse\n")
                proc.stdin.flush()
                proc.wait(timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            pass
        if proc.poll() is None:
            proc.kill()


def _rest_entfernen(datei: Path) -> None:
    """Halbe Zwischendatei von exiftool (Bild_exiftool_tmp) wegräumen: sie bleibt liegen, wenn das Programm mitten im
    Schreiben beendet wurde, und danach lehnt exiftool jedes weitere Schreiben in dieses Bild ab."""
    rest = Path(str(datei) + "_exiftool_tmp")
    try:
        if rest.exists() and datei.stat().st_size:
            _loeschen(rest)
    except OSError:
        pass  # dann meldet exiftool den Fehler


def _iptc_umstellen(datei: Path, sicherung: bool, exiftool: _Exiftool) -> bool:
    """Alte IPTC-Texte ohne Angabe des Zeichensatzes (meist Latin-1, z. B. aus älteren Bildprogrammen) auf UTF-8
    umschreiben. Wir schreiben IPTC als UTF-8 und geben das in der Datei an; die schon vorhandenen Texte wandelt
    exiftool dabei nicht um, aus "München" würde "M?nchen". Liefert True, wenn die Datei geändert wurde."""
    if datei.suffix.lower() not in (*JPEG_ENDUNGEN, ".tif", ".tiff"):
        return False
    lesen = ["-charset", "filename=utf8", "-charset", "iptc=utf8", "-s", "-G", "-IPTC:all", str(datei)]
    text = exiftool.befehl(lesen)
    if "\ufffd" not in text or re.search(r"^\[IPTC\]\s+CodedCharacterSet\s*:", text, re.MULTILINE):
        return False  # keine Texte, reines ASCII, schon UTF-8 (auch ohne Angabe) oder Zeichensatz bekannt
    exiftool.schreiben(["-P", "-charset", "filename=utf8", "-charset", "iptc=Latin", "-codedcharacterset=utf8"]
                       + ([] if sicherung else ["-overwrite_original"])
                       + ["-tagsfromfile", "@", "-iptc:all", str(datei)])
    return True


def _einbetten(datei: Path, a: Auftrag, sicherung: bool, exiftool: _Exiftool | None = None,
               schlagwoerter: bool = True, ueberschreiben: bool = False) -> bool:
    """Schreibt Tags/Beschreibung in die Datei. Vorhandene fremde Beschreibungen bleiben stehen, außer mit
    ``ueberschreiben``. Liefert False, wenn es nichts zu schreiben gab (Datei unverändert)."""
    eigenes = exiftool is None
    exiftool = exiftool or _Exiftool()
    try:
        felder = None
        lesen = ["-XMP-lr:HierarchicalSubject"] if schlagwoerter else []
        if a.beschreibung:
            felder = beschreibung_felder(datei)
            if not ueberschreiben:
                lesen += [f"-{f}" for f in felder] + ["-XMP-dc:all"]  # all: auch Beschreibungen mit Sprachangabe
        alt = exiftool.lesen_json(["-G1"] + lesen + [str(datei)]) if lesen else {}
        if a.beschreibung and not ueberschreiben:
            felder = [f for f in felder if ersetzbar(alt.get(f), a, False)]
        args = _einbetten_argumente(datei, a, sicherung, schlagwoerter, felder,
                                    alt.get("XMP-lr:HierarchicalSubject") or [],
                                    not ueberschreiben and any(k.startswith("XMP-dc:Description-") for k in alt))
        if not _hat_aenderung(args):
            return False
        _rest_entfernen(datei)
        _iptc_umstellen(datei, sicherung, exiftool)
        exiftool.schreiben(args)
        return True
    finally:
        if eigenes:
            exiftool.schliessen()


def _sidecars(pfad: Path) -> list[Path]:
    """Vorhandene XMP-Dateien zu einem Bild (Lightroom: IMG.xmp, andere: IMG.jpg.xmp)."""
    kandidaten = [pfad.with_name(pfad.name + ".xmp")]
    if pfad.suffix.lower() in RAW_ENDUNGEN:  # bei JPEG könnte IMG.xmp zur RAW-Datei daneben gehören
        kandidaten += [pfad.with_suffix(".xmp"), pfad.with_suffix(".XMP")]
    erg = []
    for k in kandidaten:
        if k.exists() and not any(k.samefile(e) for e in erg):
            erg.append(k)
    return erg


BEGLEIT_ENDUNGEN = (".aae", ".mov", ".mp4")


def _begleiter(pfad: Path, ordner: dict | None = None) -> list[Path]:
    """Begleitdateien mit gleichem Namen: iPhone-Bearbeitungen (.AAE) und der Film eines Live-Fotos
    (.MOV/.MP4). Sie gehören zum Bild und wandern mit, sonst geht die Zuordnung verloren.
    ``ordner``: Zwischenspeicher für einen Lauf, damit jeder Ordner nur einmal gelesen wird (bei 10.000 Bildern
    in einem Ordner las sonst jedes Bild alle 10.000 Einträge)."""
    erg: list[Path] = []
    ordner = {} if ordner is None else ordner
    namen = ordner.get(pfad.parent)
    if namen is None:
        try:
            with os.scandir(pfad.parent) as eintraege:
                namen = {e.name.lower(): pfad.parent / e.name for e in eintraege
                         if os.path.splitext(e.name)[1].lower() in BEGLEIT_ENDUNGEN}
        except OSError:
            return erg
        ordner[pfad.parent] = namen
    for e in BEGLEIT_ENDUNGEN:
        x = namen.get(pfad.stem.lower() + e)
        if x is not None and x.is_file() and x != pfad:
            erg.append(x)
    return erg


TEIL_ENDUNG = ".imgsortsearch-teil"
ZURUECK_ENDUNG = ".imgsortsearch-zurueck"
VORHABEN_ENDUNG = ".vorhaben"
MAX_PFAD = 259 if sys.platform == "win32" else 0


def _zu_lang(ziel: Path, ex: Exception) -> str:
    """Zusatz zur Fehlermeldung: Windows sagt bei zu langen Pfaden nur „Das System kann den Pfad nicht finden“."""
    if not MAX_PFAD or not isinstance(ex, OSError) or len(str(ziel)) + len(TEIL_ENDUNG) <= MAX_PFAD:
        return ""
    return (f" (Der Zielpfad hat {len(str(ziel))} Zeichen, Windows erlaubt meist nur {MAX_PFAD}. Bitte einen kürzeren "
            "Zielordner oder ein kürzeres Schema wählen.)")


# Pfadteile (Ordner- oder Dateiname) dürfen unter Windows 255 Zeichen haben, unter Linux 255 Byte
MAX_NAME = 255


def _namenslaenge(name: str) -> int:
    return len(name.encode("utf-16-le", "surrogatepass")) // 2 if sys.platform == "win32" else len(os.fsencode(name))


def _name_zu_lang(pfad: Path) -> str:
    """Meldung, wenn sich ein Name des Zielpfads nicht anlegen lässt, sonst leer. Gilt schon für die Vorschau:
    sonst hieß es dort „geplant“, und erst der Lauf scheiterte an jedem Bild."""
    for teil in pfad.parts:
        if (n := _namenslaenge(teil)) > MAX_NAME:
            return (f"Der neue Name „{teil[:40]}…“ ist zu lang ({n} Zeichen, erlaubt sind {MAX_NAME}). Bitte ein "
                    "kürzeres Namens- oder Ordnerschema wählen.")
    return ""


_FEHLER_TEXTE = {
    errno.EACCES: "Kein Zugriff (keine Rechte, oder in einem anderen Programm geöffnet)",
    errno.EPERM: "Kein Zugriff (keine Rechte, oder in einem anderen Programm geöffnet)",
    errno.ENOENT: "Datei oder Ordner nicht gefunden oder nicht anlegbar",
    errno.ENOTDIR: "Ein Teil des Pfads ist eine Datei, kein Ordner",
    errno.ENOSPC: "Auf dem Laufwerk ist kein Platz mehr",
    errno.EROFS: "Das Laufwerk ist schreibgeschützt",
    errno.ENAMETOOLONG: "Der Name oder Pfad ist zu lang",
    errno.EIO: "Lese- oder Schreibfehler auf dem Laufwerk",
}


def fehler_text(ex: BaseException, bekannt: Path | None = None) -> str:
    """Systemfehler auf Deutsch statt „[Errno 28] No space left on device“. ``bekannt``: Pfad, der in der Meldung
    schon davor steht; ein anderer betroffener Pfad (z. B. der Zielordner) wird genannt."""
    text = _FEHLER_TEXTE.get(ex.errno) if isinstance(ex, OSError) else None
    if text is None:
        return str(ex)
    # bei Umbenennen und Kopieren nennt das System beide Pfade
    pfade = [str(p) for p in (ex.filename, ex.filename2) if p and str(p) != str(bekannt)]
    return text + (f": {pfade[-1]}" if pfade else "")


def _loeschen(p: Path) -> None:
    """Datei löschen, auch wenn sie schreibgeschützt ist (Backups von CD/DVD): Windows verweigert das Löschen
    sonst. Dann blieb beim Verschieben auf ein anderes Laufwerk das Bild doppelt liegen, und Rückgängig konnte
    schreibgeschützte Kopien nicht entfernen."""
    p = Path(p)
    try:
        os.unlink(p)
    except PermissionError:
        modus = p.stat().st_mode
        if modus & stat.S_IWRITE:
            raise  # nicht schreibgeschützt, sondern z. B. in einem anderen Programm geöffnet
        os.chmod(p, modus | stat.S_IWRITE)
        try:
            os.unlink(p)
        except OSError:
            os.chmod(p, modus)
            raise


def _ersetzen(neu: Path, ziel: Path) -> None:
    """os.replace, auch wenn ``ziel`` schreibgeschützt ist (Bilder von CD/DVD): Windows ersetzt eine solche Datei
    sonst nicht, und Rückgängig konnte Metadaten nicht wiederherstellen."""
    try:
        os.replace(neu, ziel)
    except PermissionError:
        modus = ziel.stat().st_mode
        if modus & stat.S_IWRITE:
            raise  # nicht schreibgeschützt, sondern z. B. in einem anderen Programm geöffnet
        os.chmod(ziel, modus | stat.S_IWRITE)
        try:
            os.replace(neu, ziel)
        except OSError:
            os.chmod(ziel, modus)
            raise


def _schreibschutz_weg(p: Path) -> None:
    """Eigene Kopie beschreibbar machen (copy2 übernimmt den Schreibschutz des Originals)."""
    modus = p.stat().st_mode
    if not modus & stat.S_IWRITE:
        os.chmod(p, modus | stat.S_IWRITE)


def _teil_datei(ziel: Path) -> Path:
    """Zwischendatei beim Kopieren nach ``ziel``."""
    teil = ziel.with_name(ziel.name + TEIL_ENDUNG)
    if _namenslaenge(teil.name) > MAX_NAME:  # langer, aber erlaubter Name: an der Zwischendatei darf es nicht scheitern
        teil = ziel.with_name(hashlib.sha1(os.fsencode(ziel.name)).hexdigest()[:16] + TEIL_ENDUNG)
    return teil


def _sicher_kopieren(quelle, ziel, **_) -> str:
    """Wie shutil.copy2, aber erst in eine Zwischendatei: bricht das Kopieren ab (Platte voll, Laufwerk
    abgezogen, Programm beendet), bleibt keine halbe Datei unter dem richtigen Namen liegen."""
    ziel = Path(ziel)
    teil = _teil_datei(ziel)
    try:
        shutil.copy2(quelle, teil)
        if ziel.exists():  # in der Zwischenzeit belegt: nie überschreiben
            raise FileExistsError(f"Ziel inzwischen belegt: {ziel}")
        os.replace(teil, ziel)
    except BaseException:
        try:
            _loeschen(teil)
        except OSError:
            pass
        raise
    return str(ziel)


def ordner_anlegen(ordner: Path, schreibe) -> None:
    """Ordner samt fehlender Elternordner anlegen und jeden neu angelegten protokollieren ("op": "ordner").
    Rückgängig entfernt dann nur diese Ordner (wenn sie leer sind), nie einen, der vorher schon da war."""
    neu = []
    o = Path(ordner)
    while not o.exists() and o.parent != o:
        neu.append(o)
        o = o.parent
    # erst eintragen, dann anlegen: endet das Programm dazwischen, bliebe der Ordner sonst für immer stehen
    for x in reversed(neu):
        schreibe({"op": "ordner", "ziel": str(x)})
    Path(ordner).mkdir(parents=True, exist_ok=True)


MARKER = QUARANTAENE_KENNUNG  # liegt in jedem Quarantäne-Lauf: der Indexlauf lässt den Ordner aus


def _leer(o: Path) -> bool:
    """Leer bis auf die Quarantäne-Kennung."""
    return all(x.name == MARKER for x in o.iterdir())


def _leeren_ordner_entfernen(o: Path) -> None:
    try:
        if o.is_dir() and _leer(o):
            (o / MARKER).unlink(missing_ok=True)
            o.rmdir()
    except OSError:
        pass


def _verschieben(quelle: Path, ziel: Path) -> None:
    """Datei verschieben, über Laufwerke hinweg mit sicherem Kopieren (keine Teildatei unter dem Zielnamen).
    Lässt sich das Original nach dem Kopieren nicht löschen (z. B. in einem Bildbetrachter geöffnet), wird die
    Kopie wieder entfernt: sonst läge das Bild doppelt da, und weil der Schritt nicht im Protokoll steht,
    räumte auch Rückgängig die Kopie nie weg (shutil.move ließ sie liegen)."""
    quelle, ziel = Path(quelle), Path(ziel)
    if ziel.exists() and not _selbe_datei(quelle, ziel):
        raise FileExistsError(f"Ziel ist schon belegt: {ziel}")  # nie überschreiben (rename tut es unter Linux)
    try:
        os.rename(quelle, ziel)
        return
    except OSError as ex:
        if not quelle.exists() or isinstance(ex, PermissionError) and _selbes_laufwerk(quelle, ziel.parent):
            raise  # gesperrt oder keine Rechte: Kopieren hülfe nicht, das Original ließe sich auch nicht löschen
    # anderes Laufwerk (oder Umbenennen gescheitert): kopieren, dann Original löschen
    _sicher_kopieren(quelle, ziel)
    try:
        _loeschen(quelle)
    except OSError:
        try:
            _loeschen(ziel)
        except OSError:
            pass
        raise


def _selbe_datei(a: Path, b: Path) -> bool:
    """Zwei Schreibweisen derselben Datei (unter Windows z. B. nur Groß-/Kleinschreibung anders)."""
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def _selbes_laufwerk(a: Path, b: Path) -> bool:
    try:
        return os.stat(a).st_dev == os.stat(b).st_dev
    except OSError:
        return False


def _zurueckholen(sicherung: Path, ziel: Path) -> None:
    """Sicherung an die Stelle der Datei setzen. Liegt sie auf einem anderen Laufwerk (Zwischensicherung des
    Metadaten-Editors beim Protokoll), erst daneben kopieren und dann in einem Schritt ersetzen."""
    try:
        _ersetzen(sicherung, ziel)
        return
    except OSError as ex:
        if ex.errno != errno.EXDEV:
            raise
    tmp = ziel.with_name(ziel.name + ZURUECK_ENDUNG)
    try:
        shutil.copy2(sicherung, tmp)
        _ersetzen(tmp, ziel)
    finally:
        if tmp.exists():
            _loeschen(tmp)
    try:
        _loeschen(sicherung)
    except OSError:  # die Datei ist zurück; als Fehler hielte der nächste Versuch sie für seitdem bearbeitet
        pass


def _text_ersetzen(datei: Path, text: str) -> None:
    """Vorhandene Datei neu schreiben, in einem Schritt: bei voller Platte bleibt die alte Fassung ganz."""
    tmp = datei.with_name(datei.name + TEIL_ENDUNG)
    try:
        tmp.write_text(text, encoding="utf-8")
        shutil.copymode(datei, tmp)  # ein Schreibschutz bleibt
        _ersetzen(tmp, datei)
    except BaseException:
        try:
            _loeschen(tmp)
        except OSError:
            pass
        raise


def vorhanden(p: Path) -> bool:
    """Wie Path.exists(). Lässt sich das nicht feststellen (Lesefehler der Platte, keine Rechte, Netzwerk gestört),
    wirft exists() einen Fehler: eine einzige solche Datei ließ dann den ganzen Vorgang scheitern. Sie zählt als da."""
    try:
        return Path(p).exists()
    except OSError:
        return True


def _laufwerk_da(p: Path) -> bool:
    """Ist das Laufwerk (oder die Netzwerkfreigabe) da, auf dem die Datei liegt?"""
    wurzel = Path(p).anchor
    try:
        return not wurzel or os.path.exists(wurzel)
    except OSError:
        return False


class ProtokollFehler(OSError):
    """Das Protokoll lässt sich nicht schreiben (z. B. Platte voll): ohne Protokoll keine Änderung."""


class Vorhaben:
    """Der Schritt, den ein Lauf gerade tut, steht in ``<Protokoll>.vorhaben``, bevor er geschieht. So lässt er sich nach
    einem Absturz zwischen der Änderung und ihrem Eintrag im Protokoll nachtragen (siehe absturz.py). Die Datei wird
    immer wieder überschrieben; es zählt nur ihre erste Zeile."""

    def __init__(self, protokoll: Path):
        self.datei = Path(protokoll).with_suffix(VORHABEN_ENDUNG)
        self.f = open(self.datei, "w", encoding="utf-8")

    def setzen(self, **schritt) -> None:
        try:
            self.f.seek(0)
            self.f.write(json.dumps(schritt, ensure_ascii=False) + "\n")
            self.f.flush()
        except OSError as ex:
            raise ProtokollFehler(f"Protokoll nicht schreibbar, angehalten ({fehler_text(ex)})") from ex

    def schliessen(self) -> None:
        try:
            self.f.close()
        except OSError:
            pass

    def fertig(self) -> None:
        """Der Lauf ist zu Ende (auch mit Fehlern): nichts nachzutragen."""
        self.schliessen()
        vorhaben_loeschen(self.datei)


def vorhaben_loeschen(protokoll: Path) -> None:
    try:
        Path(protokoll).with_suffix(VORHABEN_ENDUNG).unlink(missing_ok=True)
    except OSError:
        pass


def vorhaben_lesen(protokoll: Path) -> dict | None:
    try:
        zeile = Path(protokoll).with_suffix(VORHABEN_ENDUNG).read_text("utf-8", errors="replace").split("\n")[0]
        v = json.loads(zeile)
    except (OSError, ValueError):
        return None
    return v if isinstance(v, dict) and v.get("op") and v.get("ziel") else None


def protokoll_zeilen(text: str) -> list[str]:
    """Zeilen eines Protokolls. Nicht splitlines(): das trennt auch an Sonderzeichen, die in Dateinamen vorkommen
    (U+2028 aus kopierten Webseiten-Titeln, U+0085). Der Eintrag war dann unlesbar und Rückgängig ließ die Datei liegen."""
    return [z for z in text.split("\n") if z.strip()]


def _fruehere_laeufe(protokoll_ordner: Path) -> tuple[set[str], dict[str, tuple[str, list | None]], dict[str, dict]]:
    """Aus den Protokollen früherer Läufe:
    - Sicherungen (*_original), die sie angelegt haben und die noch da sind (ein Rückgängig verbraucht sie).
      So schlägt ein zweites Taggen nicht für jede Datei fehl.
    - Kopien: Ziel -> (Quelle, Stand der Quelle beim Kopieren). Eine Kopie mit eingebetteten Tags ist nicht
      mehr bytegleich zum Original; ohne das kopiert ein zweiter Lauf alles noch einmal (Bild_2.jpg).
    - Letzter Eintrag je beschriebenem Bild (Bild -> Protokolleintrag), siehe _nur_getaggt."""
    sicherungen: dict[str, list] = {}
    kopien: dict[str, tuple[str, list | None]] = {}
    zuletzt: dict[str, dict] = {}
    for datei in sorted(Path(protokoll_ordner).glob("protokoll-*.jsonl")) if Path(protokoll_ordner).is_dir() else []:
        try:
            text = datei.read_text("utf-8", errors="replace")
        except OSError:
            continue
        for zeile in protokoll_zeilen(text):
            if '"eingebettet"' not in zeile and '"kopie"' not in zeile and '"verschoben"' not in zeile:
                continue
            try:
                e = json.loads(zeile)
            except ValueError:
                continue
            if e.get("op") == "eingebettet" and e.get("ziel"):
                zuletzt[e["ziel"]] = e
            if e.get("op") == "eingebettet" and e.get("sicherung") and e.get("sicherung_stand"):
                sicherungen[e["sicherung"]] = e["sicherung_stand"]
            elif e.get("op") == "kopie" and e.get("quelle") and e.get("ziel"):
                kopien[e["ziel"]] = (e["quelle"], e.get("quelle_stand"))
            elif e.get("op") == "verschoben" and e.get("ziel"):
                # Dort liegt seitdem ein anderes Bild (die Kopie wurde zurückgenommen oder gelöscht): ohne das galt
                # das Original weiter als schon kopiert und fehlte still im Zielordner
                kopien.pop(e["ziel"], None)
    return {s for s, stand in sicherungen.items() if _stand(Path(s)) == stand}, kopien, zuletzt


def _nur_getaggt(bild: Path, eintrag: dict | None) -> bool:
    """Hat sich das Bild gegenüber seiner Sicherung (Bild_original) nur durch unser Taggen geändert? Dann darf
    Rückgängig eines weiteren Taggens diese Sicherung nehmen. Sonst (seitdem in einem anderen Programm oder im
    Metadaten-Editor bearbeitet) ginge mit ihr auch die Bearbeitung verloren."""
    return (eintrag is not None and eintrag.get("sicherung") == str(bild) + "_original"
            and not eintrag.get("pruefsumme") and bool(eintrag.get("stand")) and eintrag["stand"] == _stand(bild))


def _eigene_sicherungen(protokoll_ordner: Path) -> set[str]:
    return _fruehere_laeufe(protokoll_ordner)[0]


def _ist_eigene_xmp(xmp: Path) -> bool:
    """XMP-Datei, die ImgSortSearch selbst geschrieben hat (darf ohne exiftool neu geschrieben werden)."""
    try:
        text = xmp.read_text("utf-8")
    except (OSError, UnicodeDecodeError):
        return False
    return (text.startswith('<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?>\n<x:xmpmeta')
            and "ImgSortSearch|" in text and text.count("<rdf:Description") == 1 and len(text) < 200_000)


def _stand(p: Path) -> list | None:
    """Größe und Änderungszeit: erkennt, ob eine Sicherung noch dieselbe Datei ist."""
    try:
        st = p.stat()
    except OSError:
        return None
    return [st.st_size, st.st_mtime_ns]


def neue_protokolldatei(protokoll_ordner: Path) -> Path:
    prot_datei = protokoll_ordner / f"protokoll-{datetime.now():%Y%m%d-%H%M%S}.jsonl"
    n = 1
    while prot_datei.exists():  # zwei Läufe in derselben Sekunde: sonst nimmt Rückgängig beide zurück
        n += 1
        prot_datei = prot_datei.with_name(f"{prot_datei.stem.split('_')[0]}_{n}.jsonl")
    return prot_datei


def ausfuehren(auftraege: list[Auftrag], s: dict, protokoll_ordner: Path, echt: bool = False,
               fortschritt=None, protokoll_angelegt=None, pfade_melden=None, abbrechen=None) -> dict:
    """Führt die Aufträge aus (oder simuliert sie mit echt=False).

    ``s``: Sortier-Einstellungen (ziel, modus, umbenennen, name, ordner, tags).
    Liefert Zusammenfassung, Vorschau-Liste und bei echten Läufen Protokolldatei
    und Pfadänderungen (für den Index) als (bild_id, alter Pfad, neuer Pfad).

    ``protokoll_angelegt(datei)``: wird gleich zu Beginn aufgerufen, damit der Lauf auch nach einem Abbruch
    (Fenster zu, Absturz) unter den bisherigen Läufen steht und rückgängig gemacht werden kann.
    ``pfade_melden(liste)``: bekommt die Pfadänderungen laufend in Blöcken, damit der Index auch bei einem
    Abbruch zu den Dateien passt; die Rückgabe enthält sie dann nicht mehr."""
    modus = s.get("modus", "kopieren")
    if modus not in ("kopieren", "verschieben", "nur_taggen"):
        raise ValueError("Unbekannter Modus")
    ziel = Path(s["ziel"]) if s.get("ziel") else None
    if modus != "nur_taggen" and not ziel:
        raise ValueError("Bitte einen Zielordner wählen.")
    if modus == "nur_taggen" and s.get("tags") == "keine" and not s.get("umbenennen"):
        raise ValueError("Nichts zu tun: weder umbenennen noch Tags schreiben.")
    tags_modus = s.get("tags", "sidecar")
    schlagwoerter = s.get("schlagwoerter", True) is not False
    ueberschreiben = bool(s.get("beschreibung_ueberschreiben"))
    if modus == "nur_taggen" and not s.get("umbenennen") and not schlagwoerter \
            and s.get("beschreibung", "beste") == "keine":
        raise ValueError("Nichts zu tun: weder umbenennen noch Schlagwörter oder Beschreibung schreiben.")
    if s.get("umbenennen") and not str(s.get("name") or "").strip():
        raise ValueError("Bitte ein Namensschema eintragen, z. B. {datum:%Y-%m-%d}_{original}.")  # sonst hießen alle "_"
    if tags_modus == "einbetten" and not shutil.which("exiftool"):
        raise ValueError("Für eingebettete Tags wird exiftool gebraucht. Alternative: XMP-Datei daneben.")

    belegt: dict[Path, Path] = {}
    kopierte_xmp: set[Path] = set()
    begleiter_ordner: dict[Path, dict] = {}
    namen_merker = _Belegungen()
    eigene_sicherungen, frueher_kopiert, zuletzt_beschrieben = _fruehere_laeufe(protokoll_ordner)
    if modus != "kopieren":
        frueher_kopiert = {}
    sicherungs_ordner = None  # Sicherungen vorhandener XMP-Dateien vor dem Ergänzen (für Rückgängig)
    zaehler = {"ok": 0, "duplikat": 0, "fehlt": 0, "fehler": 0, "unveraendert": 0}
    vorschau, fehler, pfad_aenderungen = [], [], []
    prot_datei = prot = exif = vorhaben = None
    angehalten = False
    am_platz = 0  # Vorschau: liegen schon richtig, es werden nur Tags geschrieben
    angelegte_ordner: list[Path] = []
    aenderungen = 0  # Einträge im Protokoll, die etwas an Dateien geändert haben
    if echt:
        # ungültige Vorlage melden, bevor etwas geschieht. Auch mit dem ersten datierten Bild: das Namensschema gilt
        # nur für Bilder mit Datum, der Lauf brach sonst erst mittendrin ab
        for a in auftraege[:1] + [x for x in auftraege if x.datum][:1]:
            ziel_relativ(a, s)
        protokoll_ordner.mkdir(parents=True, exist_ok=True)
        prot_datei = neue_protokolldatei(protokoll_ordner)
        prot = open(prot_datei, "a", encoding="utf-8")
        # neue Protokolle führen angelegte Ordner auf: Rückgängig räumt nur diese weg
        prot.write(json.dumps({"op": "start", "ordner_protokolliert": True}) + "\n")
        prot.flush()
        vorhaben = Vorhaben(prot_datei)
        sicherungs_ordner = prot_datei.with_suffix(".sicherungen")
        if protokoll_angelegt:
            protokoll_angelegt(str(prot_datei))

    def melden(alles: bool = False):
        if pfade_melden and pfad_aenderungen and (alles or len(pfad_aenderungen) >= 50):
            try:
                pfade_melden(list(pfad_aenderungen))
            except Exception:
                # Datenbank gerade gesperrt: nicht den Lauf abbrechen und die neuen Pfade nicht vergessen, beim
                # nächsten Bild noch einmal versuchen. Erst am Ende ist es ein Fehler.
                if alles:
                    raise
                return
            pfad_aenderungen.clear()

    def zeigen(von: Path, nach: Path, art: str):
        # begrenzt, auch für schon vorhandene Bilder: die Liste steckt in jeder Statusabfrage der Oberfläche
        if len(vorschau) < 500:
            vorschau.append({"von": str(von), "nach": str(nach), "art": art})

    def schreibe(e: dict):
        nonlocal aenderungen
        if prot:
            e["zeit"] = datetime.now().isoformat(timespec="seconds")
            if e["op"] == "ordner":
                angelegte_ordner.append(Path(e["ziel"]))
            try:
                prot.write(json.dumps(e, ensure_ascii=False) + "\n")
                prot.flush()
            except OSError as ex:
                raise ProtokollFehler(f"Protokoll nicht schreibbar, angehalten ({fehler_text(ex)})") from ex
            if e["op"] == "einbetten_ende":  # hebt "einbetten_beginn" auf
                aenderungen -= 1
            elif e["op"] not in ("ordner", "stand"):
                aenderungen += 1

    def kopieren(q: Path, z: Path, **mehr):
        vorhaben.setzen(op="kopie", quelle=str(q), ziel=str(z), **mehr)
        _sicher_kopieren(q, z)
        try:
            schreibe({"op": "kopie", "quelle": str(q), "ziel": str(z), **mehr})
        except ProtokollFehler:  # ohne Eintrag fände Rückgängig die Kopie nie
            _loeschen(z)
            raise

    def verschieben(q: Path, z: Path, **mehr):
        vorhaben.setzen(op="verschoben", quelle=str(q), ziel=str(z), **mehr)
        _verschieben(q, z)
        try:
            schreibe({"op": "verschoben", "quelle": str(q), "ziel": str(z), **mehr})
        except ProtokollFehler:
            _verschieben(z, q)
            raise

    try:
        for n, a in enumerate(auftraege, 1):
            if abbrechen and abbrechen():
                angehalten = True
                break
            if fortschritt:
                fortschritt(n, len(auftraege))
            try:
                fehlt = not a.pfad.exists()
            except OSError as ex:  # kein Zugriff, Lesefehler der Platte: nur dieses Bild auslassen
                zaehler["fehler"] += 1
                fehler.append(f"{a.pfad}: {fehler_text(ex, a.pfad)}")
                continue
            if fehlt:
                zaehler["fehlt"] += 1
                continue
            rel = ziel_relativ(a, s)  # ungültige Vorlage: betrifft alle Bilder, der Lauf endet mit Meldung
            if modus == "kopieren" and _liegt_in(a.pfad, ziel):
                # Zielordner liegt in einem Bilder-Ordner: seine Kopien stehen selbst im Index. Sie nicht noch
                # einmal kopieren (sonst "Ziel inzwischen belegt" für jede Kopie oder Kopien von Kopien)
                zaehler["duplikat"] += 1
                zeigen(a.pfad, a.pfad, "duplikat")
                continue
            soll = (a.pfad.parent / rel) if modus == "nur_taggen" else (ziel / rel)
            if grund := _name_zu_lang(rel):
                zaehler["fehler"] += 1
                fehler.append(f"{a.pfad}: {grund}")
                continue
            try:
                neu, duplikat = _freier_pfad(soll, a.pfad, belegt, frueher_kopiert, namen_merker)
                if duplikat and modus == "nur_taggen":
                    # Umbenennen trifft auf ein gleiches Bild im selben Ordner: Namen behalten, trotzdem taggen
                    neu, duplikat = a.pfad, False
            except OSError as ex:  # z. B. Datei gerade nicht lesbar (Vergleich per Hash): nur dieses Bild auslassen
                zaehler["fehler"] += 1
                fehler.append(f"{a.pfad}: {fehler_text(ex, a.pfad)}")
                continue
            if duplikat:
                zaehler["duplikat"] += 1
                zeigen(a.pfad, neu, "duplikat")
                continue
            belegt[neu] = a.pfad
            if neu == a.pfad and (tags_modus == "keine" or not schlagwoerter and not a.beschreibung):
                zaehler["unveraendert"] += 1  # z. B. nur Beschreibungen schreiben, das Bild hat aber keine
                continue
            zeigen(a.pfad, neu, modus)
            if not echt:
                am_platz += neu == a.pfad
                zaehler["ok"] += 1
                continue
            neue_dateien = []  # Kopien und XMP-Dateien dieses Laufs: Stand am Ende merken
            try:
                ordner_anlegen(neu.parent, schreibe)
                def xmp_ziel(x: Path) -> Path:
                    return neu.with_name(neu.name + ".xmp") if x.name.lower().endswith(
                        a.pfad.name.lower() + ".xmp") else neu.with_suffix(x.suffix)

                def liegt_schon(x: Path, x_neu: Path):
                    # z. B. Film zu IMG_1.heic, im Ziel liegt schon der Film zu einem anderen IMG_1.jpg
                    if x.exists() and not _gleich(x, x_neu):
                        fehler.append(f"{x}: nicht mitgenommen, im Ziel gibt es schon eine andere Datei {x_neu.name}")

                if modus == "kopieren":
                    alte_xmp = _sidecars(a.pfad)
                    begleiter = _begleiter(a.pfad, begleiter_ordner)
                    quelle_stand = _stand(a.pfad)
                    kopieren(a.pfad, neu, quelle_stand=quelle_stand)
                    neue_dateien.append(neu)
                    if tags_modus == "einbetten":
                        _schreibschutz_weg(neu)  # sonst kann exiftool die Kopie nicht ersetzen
                    # vorhandene XMP-Dateien (z. B. Lightroom-Bearbeitungen), iPhone-Bearbeitungen (.AAE) und
                    # der Film eines Live-Fotos gehören zur Kopie dazu
                    for x in alte_xmp + begleiter:
                        x_neu = xmp_ziel(x) if x in alte_xmp else neu.with_suffix(x.suffix)
                        if x_neu.exists():
                            liegt_schon(x, x_neu)
                        else:
                            kopieren(x, x_neu)
                            _schreibschutz_weg(x_neu)
                            if x in alte_xmp:
                                kopierte_xmp.add(x_neu)
                            neue_dateien.append(x_neu)
                elif neu != a.pfad:
                    alte_xmp = _sidecars(a.pfad)
                    begleiter = _begleiter(a.pfad, begleiter_ordner)
                    verschieben(a.pfad, neu, bild_id=a.bild_id)
                    belegt[neu] = neu  # am alten Platz liegt womöglich bald ein anderes Bild
                    namen_merker.frei_geworden(a.pfad)
                    pfad_aenderungen.append((a.bild_id, str(a.pfad), str(neu)))
                    # vorhandene XMP-Dateien (z. B. Lightroom-Bearbeitungen), .AAE und Live-Foto-Filme
                    # mitnehmen, sonst gehen sie verloren bzw. passen nach dem Umbenennen nicht mehr zum Bild
                    for x in alte_xmp + begleiter:
                        x_neu = xmp_ziel(x) if x in alte_xmp else neu.with_suffix(x.suffix)
                        if x_neu.exists():
                            liegt_schon(x, x_neu)
                        else:
                            verschieben(x, x_neu)
                art = tags_modus
                if art == "einbetten" and neu.suffix.lower() not in EINBETTEN_ENDUNGEN:
                    art = "sidecar"  # RAW-Dateien nie direkt verändern; BMP u. a. kann exiftool nicht schreiben
                if art == "sidecar" and not schlagwoerter and not a.beschreibung:
                    pass  # nichts zu schreiben: keine leere XMP-Datei anlegen
                elif art == "sidecar":
                    xmp = neu.with_name(neu.name + ".xmp")
                    if not xmp.exists():
                        vorhaben.setzen(op="sidecar", ziel=str(xmp))
                        try:
                            xmp.write_text(xmp_sidecar(a, schlagwoerter), encoding="utf-8")
                            schreibe({"op": "sidecar", "ziel": str(xmp)})
                        except (OSError, ValueError):  # Platte voll: keine halbe oder nicht protokollierte XMP-Datei
                            xmp.unlink(missing_ok=True)
                            raise
                        neue_dateien.append(xmp)
                    elif xmp in kopierte_xmp and shutil.which("exiftool"):
                        # mitkopierte XMP (z. B. Lightroom): Tags in die Kopie ergänzen, das Original bleibt
                        if exif is None:
                            exif = _Exiftool()
                        vorhaben.setzen(op="einbetten", ziel=str(xmp))
                        try:
                            _einbetten(xmp, a, False, exif, schlagwoerter, ueberschreiben)
                        except RuntimeError as ex:  # z. B. kaputte XMP: die Kopie selbst ist trotzdem gut
                            fehler.append(f"{a.pfad}: kopiert, Tags aber nicht in die vorhandene XMP-Datei "
                                          f"geschrieben ({ex})")
                    else:
                        # schon vorhandene XMP (früherer Lauf oder z. B. Lightroom): auf den neuen Stand bringen,
                        # vorher sichern, damit Rückgängig sie wiederherstellt
                        sicherungs_ordner.mkdir(parents=True, exist_ok=True)
                        sich = sicherungs_ordner / f"{n}.xmp"
                        gesichert = False
                        vorhaben.setzen(op="xmp_ergaenzt", ziel=str(xmp), sicherung=str(sich), stand=_stand(xmp))
                        try:
                            if shutil.which("exiftool"):
                                shutil.copy2(xmp, sich)
                                gesichert = True
                                if exif is None:
                                    exif = _Exiftool()
                                try:
                                    _einbetten(xmp, a, False, exif, schlagwoerter, ueberschreiben)
                                except RuntimeError as ex:  # z. B. kaputte XMP: das Bild selbst ist trotzdem gut
                                    fehler.append(f"{a.pfad}: Tags nicht in die vorhandene XMP-Datei geschrieben ({ex})")
                            elif _ist_eigene_xmp(xmp):
                                if xmp.read_text("utf-8") != xmp_sidecar(a, schlagwoerter):
                                    shutil.copy2(xmp, sich)
                                    gesichert = True
                                    _text_ersetzen(xmp, xmp_sidecar(a, schlagwoerter))
                            else:
                                fehler.append(f"{a.pfad}: Neben dem Bild liegt schon eine XMP-Datei (z. B. von "
                                              "Lightroom). Um Tags darin zu ergänzen, wird exiftool gebraucht.")
                            ergaenzt = sich.exists() and xmp.read_bytes() != sich.read_bytes()
                            if ergaenzt:
                                schreibe({"op": "xmp_ergaenzt", "ziel": str(xmp), "sicherung": str(sich),
                                          "stand": _stand(xmp)})
                        except BaseException:
                            # z. B. Protokoll nicht schreibbar: ohne Eintrag holte Rückgängig die Fassung von vorher
                            # nie zurück
                            if gesichert:
                                _zurueckholen(sich, xmp)
                            elif sich.exists():
                                _loeschen(sich)  # Sicherung selbst nur halb geschrieben
                            raise
                        if not ergaenzt:
                            if sich.exists():  # gleicher Inhalt noch einmal geschrieben: auch die Zeit wie vorher,
                                shutil.copystat(sich, xmp)  # sonst hält Rückgängig die Datei für bearbeitet
                                _loeschen(sich)
                            if neu == a.pfad:  # XMP-Datei war schon auf diesem Stand (oder ließ sich nicht ergänzen)
                                zaehler["unveraendert"] += 1
                                continue
                elif art == "einbetten":
                    sicherung = modus != "kopieren"  # Kopien dürfen direkt geändert werden
                    sich_vorher = Path(str(neu) + "_original").exists()
                    if sicherung and sich_vorher and str(neu) + "_original" not in eigene_sicherungen:
                        raise RuntimeError(f"Neben dem Bild liegt schon {neu.name}_original (Sicherung von exiftool, "
                                           "z. B. nach einem abgebrochenen Lauf oder aus einem anderen Programm). "
                                           "Bitte prüfen und die Datei löschen oder zurückbenennen, dann erneut "
                                           "sortieren.")
                    # Eigene Sicherung eines früheren Laufs: exiftool lässt sie stehen, sie bleibt also
                    # das unveränderte Original, und Rückgängig stellt diesen Zustand wieder her.
                    # Wurde das Bild seitdem bearbeitet, bekommt dieser Lauf eine eigene Sicherung.
                    sich = Path(str(neu) + "_original")
                    # Ebenso, wenn es eben erst hierher kam: die Sicherung gehört dann zu einem anderen Bild,
                    # das vorher so hieß, und Rückgängig setzte dessen Inhalt in dieses ein.
                    if sicherung and sich_vorher and not (
                            neu == a.pfad and _nur_getaggt(neu, zuletzt_beschrieben.get(str(neu)))):
                        sicherungs_ordner.mkdir(parents=True, exist_ok=True)
                        sich = sicherungs_ordner / f"{n}{neu.suffix}"
                        shutil.copy2(neu, sich)
                        sich_vorher = False
                    eigene = sich.parent == sicherungs_ordner
                    if exif is None:
                        exif = _Exiftool()
                    if sicherung:  # vorher eintragen: bricht der Lauf mitten im Schreiben ab, findet Rückgängig sie
                        schreibe({"op": "einbetten_beginn", "ziel": str(neu), "sicherung": str(sich),
                                  "sicherung_vorher": sich_vorher, "bild_id": a.bild_id, "mit_ende": True})

                    vorhaben.setzen(op="einbetten", ziel=str(neu), sicherung=str(sich), sicherung_vorher=sich_vorher,
                                    bild_id=a.bild_id, stand=_stand(neu))

                    def nichts_geschrieben():
                        # Ohne diesen Eintrag hielte Rückgängig die Sicherung, die ein späterer Lauf unter
                        # demselben Namen anlegt, für die eigene und setzte sie ein
                        if sicherung:
                            schreibe({"op": "einbetten_ende", "ziel": str(neu)})

                    try:
                        geschrieben = _einbetten(neu, a, sicherung and not eigene, exif, schlagwoerter, ueberschreiben)
                    except Exception as ex:
                        if sicherung and not sich_vorher and sich.exists():
                            if neu.exists() and _gleich(sich, neu):
                                _loeschen(sich)
                            else:  # nur zum Teil geschrieben: Bild wie vorher
                                _zurueckholen(sich, neu)
                        nichts_geschrieben()
                        if isinstance(ex, RuntimeError):  # die Datei selbst ist schon am neuen Platz
                            getan = ("" if neu == a.pfad else "kopiert, aber " if modus == "kopieren"
                                     else "umbenannt, aber " if neu.parent == a.pfad.parent else "verschoben, aber ")
                            raise RuntimeError(f"{getan}Tags nicht geschrieben ({_exiftool_grund(str(ex))})") from ex
                        raise
                    if not geschrieben:
                        if eigene:
                            _loeschen(sich)
                        nichts_geschrieben()
                        # nichts zu schreiben (vorhandene Beschreibung bleibt): Datei unverändert
                        if neu == a.pfad:
                            zaehler["unveraendert"] += 1
                            continue
                    elif sicherung:
                        if not sich_vorher:  # sonst älter: der Stand vor einem früheren Taggen
                            belegt[neu] = sich
                        schreibe({"op": "eingebettet", "ziel": str(neu), "sicherung": str(sich),
                                  "sicherung_stand": _stand(sich), "bild_id": a.bild_id,
                                  "stand": _stand(neu)})
                        # Dateigröße hat sich geändert: Index nachführen, sonst wird neu analysiert
                        pfad_aenderungen.append((a.bild_id, str(neu), str(neu)))
                zaehler["ok"] += 1
            except ProtokollFehler as ex:
                zaehler["fehler"] += 1
                fehler.insert(0, f"{a.pfad}: {ex}")
                angehalten = True
                break
            except Exception as ex:
                zaehler["fehler"] += 1
                fehler.append(f"{a.pfad}: {fehler_text(ex, a.pfad)}{_zu_lang(neu, ex)}")
                if not vorhanden(neu):  # nicht angekommen: ein gleiches Bild danach ist dort noch nicht vorhanden
                    belegt.pop(neu, None)
            finally:
                # Rückgängig löscht nur, was seitdem niemand verändert hat (z. B. in Lightroom bearbeitet).
                # Auch nach einem Fehler: die Kopie liegt ja da, nur ohne Tags
                try:
                    for x in neue_dateien:
                        schreibe({"op": "stand", "ziel": str(x), "stand": _stand(x)})
                except ProtokollFehler:
                    pass  # der nächste Eintrag scheitert auch und hält den Lauf an
            melden()
    finally:
        gemeldet = False
        try:
            melden(alles=True)
            gemeldet = True
        finally:
            if prot:
                try:
                    prot.close()
                except OSError:  # Platte voll: steht schon in den Fehlern
                    pass
                for o in [sicherungs_ordner] + (angelegte_ordner[::-1] if not aenderungen else []):
                    try:
                        o.rmdir()  # nur, wenn leer
                    except OSError:
                        pass
                if not aenderungen:  # nichts zurückzunehmen: keinen Lauf mit 0 Dateien stehen lassen
                    try:
                        prot_datei.unlink(missing_ok=True)
                        prot_datei = None
                    except OSError:
                        pass
            if vorhaben and gemeldet:
                vorhaben.fertig()
            elif vorhaben:  # der Index kennt die letzten Pfade nicht: beim nächsten Start nachholen (absturz.py)
                vorhaben.schliessen()
        if exif is not None:
            exif.schliessen()
    return {"zaehler": zaehler, "vorschau": vorschau, "fehler": fehler[:100], "angehalten": angehalten,
            "am_platz": am_platz,
            "protokoll": str(prot_datei) if prot_datei else None, "pfad_aenderungen": pfad_aenderungen}


def _zeitpunkt(text) -> float | None:
    try:
        return datetime.fromisoformat(text).timestamp()
    except (TypeError, ValueError, OSError, OverflowError):
        return None


def _bild_von(datei: str) -> str:
    """Bild, XMP-Datei und Film (x.jpg, x.jpg.xmp, x.xmp, x.mov) -> derselbe Schlüssel: Pfad ohne Endung."""
    p = Path(datei)
    if p.suffix.lower() == ".xmp":
        p = p.with_suffix("")
    return str(p.with_suffix(""))


def _im_papierkorb(e: dict, merker: dict) -> bool:
    """Lässt sich die Datei dieses Eintrags noch aus dem Papierkorb holen? Wurde er geleert, hielt der Lauf, der sie
    hineingelegt hatte, frühere Läufe für immer auf: „Bitte zuerst den späteren Lauf rückgängig machen“, was nicht ging."""
    from . import papierkorb
    if vorhanden(e["ziel"]):
        return False
    # Laufwerk abgezogen: samt seinem Papierkorb, die Datei ist nicht weg
    return not _laufwerk_da(Path(e["ziel"])) or papierkorb.noch_drin(Path(e["ziel"]), _zeitpunkt(e.get("zeit")), merker)


def _spaeter_geaendert(eintraege: list[dict], protokolle) -> dict[Path, set[str]]:
    """Bilder dieses Laufs (siehe _bild_von), die spätere Läufe weiterverschoben haben, an deren Platz sie ein
    anderes Bild gelegt haben oder deren Tags sie nach diesem Lauf noch einmal geschrieben haben:
    späteres Protokoll -> Bilder. Wurde ein nur verschobenes Bild später bearbeitet, zählt das nicht: es kann mit
    der Bearbeitung zurück. ``protokolle``: die späteren Läufe, ältester zuerst. Bilder werden über mehrere Läufe
    hinweg verfolgt (umbenannt, danach aussortiert): sonst sah es aus, als wäre das Bild gelöscht, und dieser Lauf
    galt als zurückgenommen."""
    ziele, beschrieben = set(), {}  # beschrieben: Datei -> Stand nach diesem Lauf
    plaetze: dict[str, str] = {}  # alter Platz -> Bild: dorthin kann es nicht zurück, solange ein anderes da liegt
    wo: dict[str, set[str]] = {}  # wo eine Datei nach den späteren Läufen liegt -> Bilder dieses Laufs
    for e in eintraege:
        if e.get("op") in ("verschoben", "kopie", "eingebettet", "xmp_ergaenzt", "sidecar") and e.get("ziel"):
            ziele.add(e["ziel"])
            wo.setdefault(e["ziel"], set()).add(_bild_von(e["ziel"]))
            if e["op"] == "verschoben" and e.get("quelle"):
                plaetze[e["quelle"]] = _bild_von(e["ziel"])
            if e["op"] == "kopie" and e.get("quelle"):  # die Kopie darf nur weg, solange das Original da ist
                wo.setdefault(e["quelle"], set()).add(_bild_von(e["ziel"]))
            if e["op"] not in ("verschoben", "kopie"):
                beschrieben[e["ziel"]] = e.get("stand") or beschrieben.get(e["ziel"])
        elif e.get("op") == "stand" and e.get("ziel") in beschrieben:
            beschrieben[e["ziel"]] = e.get("stand")
    # Seitdem geänderte: der spätere Lauf kennt die Datei womöglich unter einem anderen Pfad (dazwischen verschoben und
    # schon wieder zurück), dann verrät ihn der Stand der Datei
    veraendert: dict[tuple, set[str]] = {}
    for z, alt in beschrieben.items():
        if alt and (st := _stand(Path(z))) and st != alt:
            veraendert.setdefault(tuple(st), set()).add(z)
    erg: dict[Path, set[str]] = {}
    korb: dict = {}  # Inhalt des Papierkorbs, nur einmal gelesen
    weiter: dict[str, set[Path]] = {}  # jetziger Pfad -> Läufe, die die Datei dorthin gebracht haben
    for datei in protokolle if ziele else ():
        datei = Path(datei)
        try:
            zeilen = _offene_zeilen(datei)
        except OSError:
            continue
        for zeile in zeilen:
            try:
                e = json.loads(zeile)
            except ValueError:
                continue
            op, ziel = e.get("op"), e.get("ziel")
            if op == "verschoben" and e.get("quelle") in wo:
                wo[ziel] = wo.pop(e["quelle"])
                weiter[ziel] = weiter.pop(e["quelle"], set()) | {datei}
            elif op == "papierkorb" and ziel in wo and _im_papierkorb(e, korb):
                for lauf in weiter.get(ziel, set()) | {datei}:
                    erg.setdefault(lauf, set()).update(wo[ziel])
            if op in ("verschoben", "kopie", "sidecar") and ziel in plaetze and vorhanden(ziel):
                erg.setdefault(datei, set()).add(plaetze[ziel])
            if op == "verschoben" and e.get("quelle") in plaetze and vorhanden(ziel):
                # von dort hat der spätere Lauf ein anderes Bild weggeholt: es muss zuerst zurück, sonst ist sein Platz belegt
                erg.setdefault(datei, set()).add(plaetze[e["quelle"]])
            if op in ("verschoben", "kopie") and ziel in ziele and vorhanden(ziel):
                erg.setdefault(datei, set()).add(_bild_von(ziel))
            elif op in ("eingebettet", "xmp_ergaenzt") and e.get("sicherung") and vorhanden(e["sicherung"]):
                treffer = set(veraendert.get(tuple(e.get("stand") or ()), ()))
                if ziel in beschrieben and vorhanden(ziel):
                    treffer.add(ziel)
                if treffer:
                    erg.setdefault(datei, set()).update(_bild_von(t) for t in treffer)
    for ziel, laeufe in weiter.items():
        if vorhanden(ziel):
            for lauf in laeufe:
                erg.setdefault(lauf, set()).update(wo[ziel])
    # jedes Bild nur beim letzten Lauf, der es angefasst hat: der muss als erster zurückgenommen werden
    gezaehlt: set[str] = set()
    for datei in reversed([Path(p) for p in protokolle]):
        if datei in erg:
            erg[datei] -= gezaehlt
            gezaehlt |= erg[datei]
    return {datei: bilder for datei, bilder in erg.items() if bilder}


def _fruehere_plaetze(pfad: str, frueher: dict[str, list[str | None]]) -> tuple[list[Path], bool]:
    """Dateien an den Plätzen, von denen frühere Läufe die Datei nach ``pfad`` gebracht haben. Wurde ein früherer Lauf
    vor diesem zurückgenommen, liegt sie wieder dort. ``frueher``: siehe _verschiebungen.
    Zweiter Wert: die Datei hat ein früherer Lauf angelegt (XMP-Datei), beim Rückgängig verschwand sie also."""
    da, angelegt, gesehen, offen = [], False, {pfad}, list(frueher.get(pfad, []))
    while offen:
        p = offen.pop()
        if p is None:
            angelegt = True
        elif p not in gesehen:
            gesehen.add(p)
            if Path(p).is_file():
                da.append(Path(p))
            offen += frueher.get(p, [])
    return da, angelegt


def _original_gewandert(eintrag: dict, frueher: dict[str, list[str | None]], vor_dem_taggen: dict,
                        kopien: dict[str, list[str | None]]) -> bool:
    """Original einer Kopie nicht mehr am Platz: liegt es nach dem Rückgängig eines früheren Laufs wieder an seinem
    alten? Ohne das blieb die Kopie liegen ("Original fehlt"). ``vor_dem_taggen``: siehe _staende_vor_dem_taggen.
    ``kopien``: wie ``frueher``, auch über Kopien. War das Original selbst die Kopie eines früheren, schon
    zurückgenommenen Laufs, zählt das Bild, von dem sie stammt, wenn es nachweislich dasselbe ist."""
    da, angelegt = _fruehere_plaetze(eintrag["quelle"], frueher)
    stand = eintrag.get("quelle_stand")
    if not stand and (angelegt or da or any(_gleich(p, Path(eintrag["ziel"]))  # XMP-Dateien und Filme: ohne Stand
                                            for p in _fruehere_plaetze(eintrag["quelle"], kopien)[0])):
        return True
    # gerettete Kopie: nie bytegleich mit dem Original, dessen Stand steht deshalb eigens dabei
    stand = stand or eintrag.get("original_stand")
    if not stand:
        return False

    def fassungen(st) -> set[tuple]:
        """Dieser Stand und die davor, bevor frühere Läufe Metadaten hineinschrieben."""
        erg, offen = set(), [tuple(st)] if st else []
        while offen:
            s = offen.pop()
            if s not in erg:
                erg.add(s)
                offen += vor_dem_taggen.get(s, [])
        return erg

    # Bild: nur, wenn es nachweislich dasselbe ist (abgesehen von Metadaten, die wir geschrieben oder zurückgesetzt haben)
    damals = fassungen(stand)
    return any(damals & fassungen(_stand(p)) or _gleich(p, Path(eintrag["ziel"]))
               for p in da + _fruehere_plaetze(eintrag["quelle"], kopien)[0])


def _staende_vor_dem_taggen(protokolle) -> dict[tuple, list[tuple]]:
    """Stand (Größe, Zeit) eines Bildes nach dem Schreiben von Metadaten -> Stände seiner Sicherungen davor. Die Zeit
    in Nanosekunden bleibt dabei gleich, die Größe ändert sich. Kopien haben keine Sicherung: ihr Stand nach dem
    Lauf -> Stand der Quelle beim Kopieren."""
    erg: dict[tuple, list[tuple]] = {}
    for datei in protokolle:
        quelle_stand: dict[str, tuple] = {}
        try:
            text = Path(datei).read_text("utf-8", errors="replace")
        except OSError:
            continue
        for zeile in protokoll_zeilen(text):
            if not any(f'"{op}"' in zeile for op in ("eingebettet", "kopie", "stand")):
                continue
            try:
                e = json.loads(zeile)
            except ValueError:
                continue
            if e.get("op") == "eingebettet" and e.get("stand") and e.get("sicherung_stand"):
                erg.setdefault(tuple(e["stand"]), []).append(tuple(e["sicherung_stand"]))
            elif e.get("op") == "kopie" and e.get("ziel") and e.get("quelle_stand"):
                quelle_stand[e["ziel"]] = tuple(e["quelle_stand"])
            elif e.get("op") == "stand" and e.get("stand") and e.get("ziel") in quelle_stand:
                erg.setdefault(tuple(e["stand"]), []).append(quelle_stand[e["ziel"]])
    return erg


def _verschiebungen(protokolle, kopien: bool = False) -> dict[str, list[str | None]]:
    """Ziel -> Quellen aller Verschiebungen; None steht für eine XMP-Datei, die der Lauf dort angelegt hat.
    ``kopien``: auch die Quellen von Kopien."""
    ops = ("verschoben", "kopie") if kopien else ("verschoben",)
    erg: dict[str, list[str | None]] = {}
    for datei in protokolle:
        try:
            text = Path(datei).read_text("utf-8", errors="replace")
        except OSError:
            continue
        for zeile in protokoll_zeilen(text):
            if '"sidecar"' not in zeile and not any(f'"{op}"' in zeile for op in ops):
                continue
            try:
                e = json.loads(zeile)
            except ValueError:
                continue
            if e.get("op") == "sidecar" and e.get("ziel"):
                erg.setdefault(e["ziel"], []).append(None)
            if e.get("op") in ops and e.get("quelle") and e.get("ziel"):
                erg.setdefault(e["ziel"], []).append(e["quelle"])
    return erg


def _merkdatei(protokoll: Path) -> Path:
    """Neben dem Protokoll: Nummern der Einträge, die ein unvollständiges Rückgängig schon erledigt hat."""
    return Path(protokoll).with_suffix(".zurueck")


def _schon_zurueck(protokoll: Path) -> set[int]:
    try:
        return {int(z) for z in _merkdatei(protokoll).read_text("utf-8").split("\n") if z.strip().isdigit()}
    except (OSError, ValueError):
        return set()


def _zurueckgesetzt(protokoll: Path) -> dict[str, list]:
    """XMP-Dateien, die ein unvollständiges Rückgängig schon wiederhergestellt hat -> Stand danach."""
    erg = {}
    try:
        for z in _merkdatei(protokoll).read_text("utf-8").split("\n"):
            if z.startswith("{"):
                e = json.loads(z)
                erg[e["ziel"]] = e["stand"]
    except (OSError, ValueError, KeyError):
        pass
    return erg


def _offene_zeilen(protokoll: Path) -> list[str]:
    """Zeilen des Protokolls ohne die, die schon zurückgenommen sind. OSError, wenn es nicht lesbar ist."""
    erledigt = _schon_zurueck(protokoll)
    return [z for n, z in enumerate(protokoll_zeilen(Path(protokoll).read_text("utf-8", errors="replace")))
            if n not in erledigt]


def merker_loeschen(protokoll: Path) -> None:
    """Nach dem vollständigen Rückgängig: der Merker wird nicht mehr gebraucht."""
    try:
        _merkdatei(protokoll).unlink(missing_ok=True)
    except OSError:
        pass


def _angelegte_ordner(protokolle) -> set[Path]:
    erg = set()
    for datei in protokolle:
        try:
            text = Path(datei).read_text("utf-8", errors="replace")
        except OSError:
            continue
        for zeile in protokoll_zeilen(text):
            if '"ordner"' in zeile:
                try:
                    e = json.loads(zeile)
                except ValueError:
                    continue
                if e.get("op") == "ordner" and e.get("ziel"):
                    erg.add(Path(e["ziel"]))
    return erg


def rueckgaengig(protokoll: Path, echt: bool = False, abbrechen=None, spaetere=(), fruehere=()) -> dict:
    """Lauf zurücknehmen (oder mit echt=False nur zeigen, was geschähe). ``abbrechen``: Programmende, nach der
    aktuellen Datei aufhören; der Rest zählt als nicht erledigt und lässt sich später zurückholen.
    ``spaetere``: Protokolle späterer, noch nicht zurückgenommener Läufe, ältester zuerst. Bilder, die sie noch einmal geändert haben,
    bleiben liegen, bis der spätere Lauf zurückgenommen ist: sonst landete z. B. ein anderes Bild, das jetzt am
    Platz des ersten liegt, unter dessen altem Namen. "spaeter" im Ergebnis: Protokoll -> Anzahl solcher Bilder.
    ``fruehere``: Protokolle früherer Läufe. Wurden sie vor diesem zurückgenommen, liegen Bilder wieder an ihrem alten
    Platz, siehe _fruehere_plaetze."""
    if not protokoll.exists():
        raise FileNotFoundError(f"Die Protokolldatei gibt es nicht mehr: {protokoll}")
    ordner, schritte, probleme, pfad_aenderungen, geloescht = set(), [], [], [], []
    # Was ein früherer, unvollständiger Versuch schon zurückgelegt hat, nicht noch einmal: an dem Platz kann
    # inzwischen ein anderes Bild liegen, das dann falsch verschoben würde
    schon_zurueck = _schon_zurueck(protokoll)
    eintraege = []
    for n, z in enumerate(protokoll_zeilen(protokoll.read_text("utf-8", errors="replace"))):
        try:
            eintraege.append(dict(json.loads(z), nr=n))
        except ValueError:  # z. B. letzte Zeile bei Stromausfall nur halb geschrieben
            probleme.append(f"Unlesbare Zeile im Protokoll übersprungen: {z[:120]}")
    if not eintraege and not probleme:  # jeder Lauf beginnt mit einem Eintrag
        probleme.append(f"Die Protokolldatei ist leer: {protokoll}")
    eingebettet = {e.get("ziel") for e in eintraege if e.get("op") in ("eingebettet", "einbetten_ende")}
    spaeter = _spaeter_geaendert([e for e in eintraege if e["nr"] not in schon_zurueck], spaetere)
    belegt = set().union(*spaeter.values())
    gemeldet = set()
    frueher = vor_dem_taggen = auch_kopien = None  # erst lesen, wenn es gebraucht wird
    korb: dict = {}  # Inhalt des Papierkorbs, nur einmal gelesen
    # neuere Protokolle nennen die Ordner, die der Lauf angelegt hat: nur die werden (leer) entfernt
    angelegt = [Path(e["ziel"]) for e in eintraege if e.get("op") == "ordner"]
    nur_angelegte = any(e.get("op") == "start" and e.get("ordner_protokolliert") for e in eintraege)
    letzter = eintraege[-1] if eintraege else None
    sicherungs_orte: set[Path] = set()
    fehlgeschlagen = 0
    vom_spaeteren = 0  # Metadaten, die das Rückgängig eines späteren Laufs schon mit zurückgesetzt hat
    verloren = 0  # nicht mehr im Papierkorb (geleert): das zeigt sich erst beim Zurückholen
    uebersprungen: set[str] = set()  # Dateien, die nicht im Zustand dieses Laufs sind (siehe haengt_an)
    # Stand (Größe, Zeit) neu angelegter Dateien nach dem Lauf: nur unveränderte werden gelöscht
    staende = {}
    for e in eintraege:
        if e.get("stand") and e.get("op") in ("kopie", "sidecar", "stand"):
            staende[e["ziel"]] = e["stand"]
    for e in eintraege:
        if e["nr"] not in schon_zurueck:
            continue
        if e.get("op") == "verschoben" and echt and e.get("quelle") and e.get("ziel") \
                and vorhanden(e["quelle"]) and not vorhanden(e["ziel"]):
            # Endete das Programm mitten im ersten Versuch (Absturz, Stromausfall), erfuhr der Index die Pfade der
            # schon zurückgelegten Bilder nie. Kennt er sie schon, ändert die Meldung nichts
            pfad_aenderungen.append((e.get("bild_id"), e["ziel"], e["quelle"]))
        elif e.get("op") == "eingebettet" and echt and e.get("ziel"):  # Metadaten zurückgesetzt: neue Größe
            pfad_aenderungen.append((e.get("bild_id"), e["ziel"], e["ziel"]))

    # Kopie einer XMP-Datei: der erste Versuch hat sie auf die Fassung vor dem Ergänzen gesetzt, konnte sie dann aber
    # nicht löschen. Sie gilt nicht als seit dem Lauf verändert, sonst bliebe sie für immer liegen
    staende.update({z: s for z, s in _zurueckgesetzt(protokoll).items() if z in staende})

    def veraendert(ziel: Path) -> bool:
        soll = staende.get(str(ziel))
        return bool(soll) and _stand(ziel) != soll

    def wege() -> dict:
        nonlocal frueher
        if frueher is None:
            frueher = _verschiebungen(fruehere)
        return frueher

    # Bilder, deren Metadaten sich nicht wiederherstellen ließen (z. B. Sicherung gerade gesperrt): sie bleiben, wo sie
    # sind. Zurückgelegt fände der nächste Versuch sie nicht mehr neben ihrer Sicherung, der Lauf galt als erledigt,
    # und das Bild behielt die Tags
    festgehalten: set[str] = set()
    merker = vorhaben = None
    if echt:
        try:
            vorhaben = Vorhaben(protokoll)
        except OSError:  # Platte voll: Zurücklegen geht trotzdem
            pass

    def gleich(e: dict, datei: Path) -> None:
        """Vor dem Schritt aufrufen: danach lässt sich nach einem Absturz erkennen, ob er schon getan war."""
        try:
            if vorhaben:
                vorhaben.setzen(op="zurueck", nr=e["nr"], ziel=str(datei))
        except OSError:
            pass

    def erledigt(e: dict, stand: list | None = None) -> None:
        nonlocal merker
        try:
            merker = merker or open(_merkdatei(protokoll), "a", encoding="utf-8")
            merker.write(f"{e['nr']}\n")
            if stand:
                merker.write(json.dumps({"ziel": e["ziel"], "stand": stand}, ensure_ascii=False) + "\n")
            merker.flush()
        except OSError:  # Platte voll: ohne Merker wie früher
            pass

    for e in reversed(eintraege):
        op = e.get("op")
        if op in ("start", "ordner") or "ziel" not in e or e["nr"] in schon_zurueck:
            continue
        if echt and abbrechen and abbrechen():
            fehlgeschlagen += 1
            probleme.append("Angehalten (Programm beendet), der Rest ist noch nicht zurückgelegt.")
            break
        ziel = Path(e["ziel"])
        try:
            if op in ("stand", "einbetten_ende"):
                continue
            fern = [p for p in [ziel] + ([Path(e["quelle"])] if op in ("kopie", "verschoben") else [])
                    if not _laufwerk_da(p)]
            if fern:
                # Externe Platte abgezogen: die Dateien sind nicht weg. Als gescheitert zählen, damit der Lauf
                # offen bleibt und sich nach dem Anschließen zurücknehmen lässt
                fehlgeschlagen += 1
                probleme.append(f"Fehler: Laufwerk {fern[0].anchor} ist nicht angeschlossen: {ziel}")
                continue
            if belegt and _bild_von(e["ziel"]) in belegt:
                if _bild_von(e["ziel"]) not in gemeldet:
                    gemeldet.add(_bild_von(e["ziel"]))
                    probleme.append(f"Übersprungen (von einem späteren Lauf noch einmal geändert): {ziel}")
                continue
            if festgehalten and op not in ("eingebettet", "xmp_ergaenzt", "einbetten_beginn") \
                    and _bild_von(e["ziel"]) in festgehalten:
                fehlgeschlagen += 1
                continue
            if op in ("eingebettet", "xmp_ergaenzt") and e.get("stand") and not ziel.exists():
                # Ein früherer Lauf wurde schon zurückgenommen, das Bild (mit den Tags dieses Laufs) liegt wieder am
                # alten Platz. Ohne das behielt es die Tags, und die Sicherung blieb für immer liegen
                ziel = next((p for p in _fruehere_plaetze(e["ziel"], wege())[0] if _stand(p) == e["stand"]), ziel)
            if op in ("kopie", "sidecar") and ziel.exists() and veraendert(ziel) and not (
                    # wieder bytegleich mit dem Original: ein erster Versuch hat die ergänzte XMP-Datei schon
                    # zurückgesetzt, konnte sie dann aber nicht löschen (gerade geöffnet)
                    op == "kopie" and Path(e["quelle"]).is_file() and _gleich(ziel, Path(e["quelle"]))):
                probleme.append(f"Übersprungen (seit dem Lauf verändert, bleibt erhalten): {ziel}")
                uebersprungen.add(str(ziel))
                continue
            if op == "kopie":
                original_da = Path(e["quelle"]).exists()
                if ziel.exists() and not original_da:
                    if vor_dem_taggen is None:
                        vor_dem_taggen = _staende_vor_dem_taggen(fruehere)
                        auch_kopien = _verschiebungen(fruehere, kopien=True)
                    original_da = _original_gewandert(e, wege(), vor_dem_taggen, auch_kopien)
                if ziel.exists() and original_da:  # Original muss noch da sein
                    schritte.append(f"Kopie löschen: {ziel}")
                    if echt:
                        gleich(e, ziel)
                        _loeschen(ziel)
                        erledigt(e)
                        geloescht.append(str(ziel))
                    ordner.add(ziel.parent)
                else:
                    probleme.append(f"Übersprungen (Kopie oder Original fehlt): {ziel}")
                    # Kopie da, Original weg: ein späterer Lauf hat womöglich das Original verschoben (haengt_an)
                    uebersprungen.add(e["quelle"] if ziel.exists() else str(ziel))
            elif op == "verschoben":
                quelle = Path(e["quelle"])
                if ziel.exists() and not quelle.exists():
                    schritte.append(f"Zurück: {ziel} -> {quelle}")
                    if echt:
                        quelle.parent.mkdir(parents=True, exist_ok=True)
                        gleich(e, ziel)
                        _verschieben(ziel, quelle)  # über Laufwerke: nie eine halbe Datei am alten Platz
                        erledigt(e)
                        pfad_aenderungen.append((e.get("bild_id"), str(ziel), str(quelle)))
                    ordner.add(ziel.parent)
                elif ziel.exists() and not _selbe_datei(ziel, quelle) and not _gleich(ziel, quelle):
                    # noch nicht zurück: der Lauf bleibt offen, bis der Platz frei ist
                    fehlgeschlagen += 1
                    probleme.append(f"Fehler: Am alten Platz {quelle} liegt inzwischen eine andere Datei, bleibt hier: "
                                    f"{ziel}")
                    uebersprungen.add(str(ziel))
                else:
                    probleme.append(f"Übersprungen (Ziel fehlt oder Quelle belegt): {ziel}")
                    uebersprungen.add(str(ziel))
            elif op == "papierkorb":
                from . import papierkorb
                if ziel.exists():
                    probleme.append(f"Übersprungen (Platz schon belegt): {ziel}")
                else:
                    schritte.append(f"Aus dem Papierkorb zurück: {ziel}")
                    if echt:
                        gleich(e, ziel)
                    if echt and papierkorb.herausholen(ziel, zeit=_zeitpunkt(e.get("zeit")), merker=korb):
                        erledigt(e)
                    elif echt:
                        schritte.pop()
                        verloren += 1
                        probleme.append(f"Nicht mehr im Papierkorb: {ziel}")
            elif op == "sidecar":
                if ziel.exists():
                    schritte.append(f"XMP löschen: {ziel}")
                    if echt:
                        gleich(e, ziel)
                        _loeschen(ziel)
                        erledigt(e)
                    ordner.add(ziel.parent)
                else:  # vielleicht mit dem Bild weitergewandert (späterer Lauf), siehe haengt_an
                    uebersprungen.add(str(ziel))
            elif op == "xmp_ergaenzt":
                sicherung = Path(e["sicherung"])
                if not sicherung.exists():
                    probleme.append(f"Übersprungen (Sicherung der XMP-Datei fehlt): {ziel}")
                elif not ziel.exists():
                    probleme.append(f"Übersprungen (XMP-Datei nicht mehr da; Fassung vor dem Lauf: {sicherung}): "
                                    f"{ziel}")
                    uebersprungen.add(str(ziel))
                elif _stand(ziel) != e.get("stand"):
                    probleme.append(f"Übersprungen (XMP-Datei seit dem Lauf verändert, bleibt erhalten): {ziel}")
                    uebersprungen.add(str(ziel))
                else:
                    schritte.append(f"XMP-Datei wiederherstellen: {ziel}")
                    # die Kopie derselben XMP-Datei aus diesem Lauf (davor im Protokoll) gilt damit nicht mehr
                    # als "seit dem Lauf verändert", sonst blieb sie nach dem Rückgängig im Ziel liegen
                    staende.pop(str(ziel), None)
                    if echt:
                        gleich(e, ziel)
                        # in einem Schritt: bei voller Platte blieb sonst eine halbe XMP-Datei stehen, die der
                        # nächste Versuch für seitdem bearbeitet hielt
                        _zurueckholen(sicherung, ziel)
                        erledigt(e, _stand(ziel))
            elif op == "einbetten_beginn":
                # Lauf brach mitten im Schreiben ab (kein "eingebettet" danach): Sicherung dieses Laufs zurück
                sicherung = Path(e["sicherung"])
                if e["ziel"] in eingebettet or not sicherung.exists():
                    continue
                if e.get("sicherung_vorher"):  # gehört zu einem früheren Lauf: dessen Rückgängig nutzt sie
                    continue
                if not e.get("mit_ende") and e is not letzter:
                    # Protokoll von früher, ohne "einbetten_ende": der Lauf ging danach weiter, brach hier also nicht
                    # ab. Es wurde nichts geschrieben, die Sicherung stammt von einem späteren Lauf
                    continue
                schritte.append(f"Metadaten wiederherstellen (Lauf war abgebrochen): {ziel}")
                if echt:
                    gleich(e, ziel)
                    _zurueckholen(sicherung, ziel)
                    erledigt(e)
                    pfad_aenderungen.append((e.get("bild_id"), str(ziel), str(ziel)))
            elif op == "eingebettet":
                sicherung = Path(e["sicherung"])
                # "pruefsumme": Bearbeitungen im Metadaten-Editor ändern oft weder Größe noch Zeit (-P, gleich
                # lange Texte); ohne sie ging eine spätere Bearbeitung beim Rückgängig einer früheren verloren
                if sicherung.exists() and ziel.exists() and (
                        (e.get("stand") and _stand(ziel) != e["stand"])
                        or (e.get("pruefsumme") and _hash(ziel) != e["pruefsumme"])):
                    # seit dem Lauf bearbeitet: nicht mit dem alten Stand überschreiben, beide bleiben
                    probleme.append(f"Übersprungen (seit dem Lauf verändert, bleibt erhalten; "
                                    f"Fassung vor dem Lauf: {sicherung}): {ziel}")
                    uebersprungen.add(str(ziel))
                elif sicherung.exists() and not ziel.exists():
                    # verschoben, aussortiert oder gelöscht: die Sicherung zurückzulegen hieße, das Bild
                    # doppelt zu haben, und das Zurückverschieben fände seinen Platz belegt
                    probleme.append(f"Übersprungen (Bild nicht mehr da; Fassung vor dem Lauf: {sicherung}): {ziel}")
                    uebersprungen.add(str(ziel))
                elif sicherung.exists():  # fehlt sie, hat ein späterer Lauf sie beim Rückgängig verbraucht
                    schritte.append(f"Metadaten wiederherstellen: {ziel}")
                    if echt:
                        gleich(e, ziel)
                        _zurueckholen(sicherung, ziel)
                        erledigt(e)
                        pfad_aenderungen.append((e.get("bild_id"), str(ziel), str(ziel)))
                        if sicherung.parent != ziel.parent:
                            # die Sicherung lag noch dort, wohin ein früherer, schon zurückgenommener Lauf das Bild
                            # gebracht hatte, und hielt dessen Ordner fest
                            sicherungs_orte.add(sicherung.parent)
                elif e.get("sicherung_stand") and _stand(ziel) == e["sicherung_stand"]:
                    # Zweimal getaggt teilen sich beide Läufe eine Sicherung: der spätere hat das Bild schon ganz
                    # zurückgesetzt. Ohne das Mitzählen blieb dieser Lauf für immer offen ("hat keine Dateien verändert")
                    vom_spaeteren += 1
        except OSError as ex:
            if op in ("eingebettet", "xmp_ergaenzt", "einbetten_beginn"):
                festgehalten.add(_bild_von(e["ziel"]))
            fehlgeschlagen += 1
            probleme.append(f"Fehler {ziel}: {fehler_text(ex, ziel)}")
    if merker:
        try:
            merker.close()
        except OSError:
            pass
    if vorhaben:  # die Datei bleibt, bis auch der Index Bescheid weiß: der Aufrufer löscht sie (vorhaben_loeschen)
        vorhaben.schliessen()
    if echt:
        # Leere Ordner wegräumen. Ein Fehler hier (Ordner im Explorer offen, keine Rechte) darf das Ergebnis
        # nicht verschlucken: die Dateien sind schon zurück, der Index muss das erfahren.
        if nur_angelegte or sicherungs_orte:
            # Auch Ordner früherer Läufe, die jetzt leer sind: wurden sie vor diesem zurückgenommen, lagen damals noch
            # Dateien dieses Laufs darin, und sie blieben für immer stehen
            hier = {o for p in ordner | sicherungs_orte for o in (p, *p.parents)}
            kandidaten = sorted(set(angelegt) | (hier & _angelegte_ordner(fruehere)),
                                key=lambda p: len(p.parts), reverse=True)
            for o in kandidaten:
                _leeren_ordner_entfernen(o)
        if not nur_angelegte:  # ältere Protokolle: wie früher nach oben, solange leer
            for o in sorted(ordner, key=lambda p: len(p.parts), reverse=True):
                try:
                    while o.exists() and o.is_dir() and _leer(o) and len(o.parts) > 2:
                        (o / MARKER).unlink(missing_ok=True)
                        o.rmdir()
                        o = o.parent
                except OSError:
                    pass
    if echt:
        try:
            protokoll.with_suffix(".sicherungen").rmdir()  # nur, wenn alle XMP-Sicherungen zurück sind
        except OSError:
            pass
    probleme_anzahl = len(probleme)
    if probleme_anzahl > 100:  # gekürzt: was gescheitert ist, darf nicht hinter Übersprungenem verschwinden
        probleme.sort(key=lambda t: not t.startswith(("Fehler", "Nicht mehr im Papierkorb", "Angehalten")))
    return {"schritte": schritte[:500], "anzahl": len(schritte), "probleme": probleme[:100],
            "probleme_anzahl": probleme_anzahl,
            "pfad_aenderungen": pfad_aenderungen, "geloescht": geloescht, "fehlgeschlagen": fehlgeschlagen,
            "schon_zurueck": len(schon_zurueck) + vom_spaeteren,
            "leer": bool(eintraege) and all(e.get("op") in ("start", "ordner") for e in eintraege),
            "verloren": verloren, "uebersprungen": uebersprungen,
            "spaeter": {p: len(b) for p, b in spaeter.items()}}


def haengt_an(protokoll: Path, dateien: set[str]) -> int:
    """Wie viele von ``dateien`` hat der (spätere) Lauf in ``protokoll`` weiterbewegt oder verändert, und liegen
    noch so da? Dann muss erst dieser Lauf zurückgenommen werden, bevor ein früherer sie zurückholen kann."""
    treffer, korb = set(), {}
    try:
        zeilen = _offene_zeilen(protokoll)
    except OSError:
        return 0
    for zeile in zeilen:
        try:
            e = json.loads(zeile)
        except ValueError:
            continue
        op = e.get("op")
        if op == "verschoben" and e.get("quelle") in dateien and vorhanden(e["ziel"]) \
                and not vorhanden(e["quelle"]):
            treffer.add(e["quelle"])
        elif op == "papierkorb" and e.get("ziel") in dateien and _im_papierkorb(e, korb):
            treffer.add(e["ziel"])
        elif op in ("xmp_ergaenzt", "eingebettet") and e.get("ziel") in dateien and vorhanden(e["ziel"]) \
                and vorhanden(e["sicherung"]):
            treffer.add(e["ziel"])
    return len(treffer)
