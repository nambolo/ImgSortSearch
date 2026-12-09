"""Sortieren: kopieren / verschieben / nur taggen, optional umbenennen, Tags schreiben, rückgängig.

Jede echte Änderung landet in einem Protokoll (JSON Lines). Damit lässt sich
ein Lauf vollständig zurücknehmen. Originale werden nie gelöscht.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from xml.sax.saxutils import escape

from .metadata import QUARANTAENE_KENNUNG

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


class _Datum:
    def __init__(self, dt):
        self.dt = dt

    def __format__(self, spec):
        if self.dt is None:
            return "ohne-Datum"
        return self.dt.strftime(spec) if spec else self.dt.isoformat()


def _sauber(text: str) -> str:
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "", str(text)).strip().rstrip(".")
    return re.sub(r"\s+", "-", text) or "_"


def _fuellen(vorlage: str, werte: dict) -> str:
    try:
        return vorlage.format(**werte)
    except (KeyError, IndexError, ValueError) as ex:
        erlaubt = ", ".join("{" + k + "}" for k in werte)
        raise ValueError(f"Ungültige Vorlage '{vorlage}' ({ex}). Erlaubt: {erlaubt}") from None


def ziel_relativ(a: Auftrag, s: dict) -> Path:
    """Relativer Zielpfad nach Namens- und Ordnerschema."""
    werte = {"datum": _Datum(a.datum), "kategorie": _sauber(a.kategorie), "kamera": _sauber(a.kamera or "Unbekannt"),
             "original": _sauber(a.pfad.stem)}
    vorlage = s.get("name", "{original}") if a.datum else "{original}"  # ohne Datum: alten Namen behalten
    name = (_sauber(_fuellen(vorlage, werte)) + a.pfad.suffix.lower()) if s.get("umbenennen") else a.pfad.name
    if s.get("modus") == "nur_taggen":
        return Path(name)
    ordner = _fuellen(s.get("ordner", "{kategorie}"), werte)
    return Path(*[_sauber(t) for t in ordner.replace("\\", "/").split("/") if t.strip()]) / name


def _hash(p: Path) -> str:
    h = hashlib.sha1()
    with open(p, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _gleich(a: Path, b: Path) -> bool:
    return a.stat().st_size == b.stat().st_size and _hash(a) == _hash(b)


def _freier_pfad(ziel: Path, quelle: Path, belegt: dict) -> tuple[Path, bool]:
    """Freier Zielpfad und ob dort schon dasselbe Bild liegt. ``belegt``: in diesem Lauf vergebene Ziele
    -> ihre Quelle. So erkennt auch die Vorschau (die nichts kopiert) gleiche Bilder innerhalb des Laufs."""
    kandidat, n = ziel, 1
    while kandidat in belegt or kandidat.exists():
        vorhanden = kandidat if kandidat.exists() else belegt.get(kandidat)
        if kandidat != quelle and vorhanden != quelle and _gleich(vorhanden, quelle):
            return kandidat, True
        if kandidat == quelle:
            return kandidat, False
        n += 1
        kandidat = ziel.with_name(f"{ziel.stem}_{n}{ziel.suffix}")
    return kandidat, False


def alle_tags(a: Auftrag) -> list[str]:
    return list(dict.fromkeys([a.kategorie] + a.zusatz + a.tags + a.personen))


def xmp_sidecar(a: Auftrag) -> str:
    bag = "".join(f"<rdf:li>{escape(t)}</rdf:li>" for t in alle_tags(a))
    hier = [f"ImgSortSearch|Kategorie|{k}" for k in [a.kategorie] + a.zusatz] \
        + [f"ImgSortSearch|Thema|{t}" for t in a.tags] \
        + [f"Personen|{p}" for p in a.personen]
    hier_xml = "".join(f"<rdf:li>{escape(x)}</rdf:li>" for x in hier)
    beschr = (f'<dc:description><rdf:Alt><rdf:li xml:lang="x-default">{escape(a.beschreibung)}'
              f"</rdf:li></rdf:Alt></dc:description>") if a.beschreibung else ""
    return ('<?xpacket begin="﻿" id="W5M0MpCehiHzreSzNTczkc9d"?>\n'
            '<x:xmpmeta xmlns:x="adobe:ns:meta/">\n'
            ' <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">\n'
            '  <rdf:Description rdf:about=""\n'
            '    xmlns:dc="http://purl.org/dc/elements/1.1/"\n'
            '    xmlns:lr="http://ns.adobe.com/lightroom/1.0/">\n'
            f"   <dc:subject><rdf:Bag>{bag}</rdf:Bag></dc:subject>\n"
            f"   <lr:hierarchicalSubject><rdf:Bag>{hier_xml}</rdf:Bag></lr:hierarchicalSubject>\n"
            f"   {beschr}\n"
            "  </rdf:Description>\n"
            " </rdf:RDF>\n"
            "</x:xmpmeta>\n"
            '<?xpacket end="w"?>\n')


def _einbetten_argumente(datei: Path, a: Auftrag, sicherung: bool) -> list[str]:
    args = ["-P", "-charset", "filename=utf8", "-charset", "iptc=utf8", "-codedcharacterset=utf8"]
    if not sicherung:
        args.append("-overwrite_original")
    # erst entfernen, dann hinzufügen: so entstehen bei einem zweiten Lauf keine doppelten Einträge
    for t in alle_tags(a):
        args += [f"-XMP-dc:Subject-={t}", f"-XMP-dc:Subject+={t}", f"-IPTC:Keywords-={t}", f"-IPTC:Keywords+={t}"]
    hier = [f"ImgSortSearch|Kategorie|{k}" for k in [a.kategorie] + a.zusatz] + [f"Personen|{p}" for p in a.personen]
    for h in hier:
        args += [f"-XMP-lr:HierarchicalSubject-={h}", f"-XMP-lr:HierarchicalSubject+={h}"]
    if a.beschreibung:
        args.append(f"-XMP-dc:Description={a.beschreibung}")
    args.append(str(datei))
    return [" ".join(x.splitlines()) for x in args]  # eine Zeile pro Argument


# Formate, in die exiftool Metadaten schreiben kann (BMP z. B. nicht: dafür XMP-Datei daneben)
EINBETTEN_ENDUNGEN = {".jpg", ".jpeg", ".tif", ".tiff", ".png", ".heic", ".heif", ".webp", ".gif"}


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

        def lesen():
            for zeile in iter(proc.stdout.readline, b""):
                self.zeilen.put(zeile)
            self.zeilen.put(None)  # Prozess beendet

        threading.Thread(target=lesen, daemon=True).start()

    def schreiben(self, args: list[str]) -> None:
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
        meldung = " ".join(ausgabe)
        if "Error" in meldung or "weren't updated" in meldung or "updated" not in meldung and "unchanged" not in meldung:
            raise RuntimeError(meldung or "exiftool: keine Rückmeldung")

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


def _einbetten(datei: Path, a: Auftrag, sicherung: bool, exiftool: _Exiftool | None = None) -> None:
    eigenes = exiftool is None
    exiftool = exiftool or _Exiftool()
    try:
        exiftool.schreiben(_einbetten_argumente(datei, a, sicherung))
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


def _begleiter(pfad: Path) -> list[Path]:
    """Begleitdateien mit gleichem Namen: iPhone-Bearbeitungen (.AAE) und der Film eines Live-Fotos
    (.MOV/.MP4). Sie gehören zum Bild und wandern mit, sonst geht die Zuordnung verloren."""
    erg: list[Path] = []
    try:
        namen = {x.name.lower(): x for x in pfad.parent.iterdir()
                 if x.suffix.lower() in BEGLEIT_ENDUNGEN and x.stem.lower() == pfad.stem.lower()}
    except OSError:
        return erg
    for e in BEGLEIT_ENDUNGEN:
        x = namen.get(pfad.stem.lower() + e)
        if x is not None and x.is_file() and x != pfad:
            erg.append(x)
    return erg


TEIL_ENDUNG = ".imgsortsearch-teil"


def _sicher_kopieren(quelle, ziel, **_) -> str:
    """Wie shutil.copy2, aber erst in eine Zwischendatei: bricht das Kopieren ab (Platte voll, Laufwerk
    abgezogen, Programm beendet), bleibt keine halbe Datei unter dem richtigen Namen liegen."""
    ziel = Path(ziel)
    teil = ziel.with_name(ziel.name + TEIL_ENDUNG)
    try:
        shutil.copy2(quelle, teil)
        if ziel.exists():  # in der Zwischenzeit belegt: nie überschreiben
            raise FileExistsError(f"Ziel inzwischen belegt: {ziel}")
        os.replace(teil, ziel)
    except BaseException:
        try:
            teil.unlink()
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
    Path(ordner).mkdir(parents=True, exist_ok=True)
    for x in reversed(neu):
        schreibe({"op": "ordner", "ziel": str(x)})


MARKER = QUARANTAENE_KENNUNG  # liegt in jedem Quarantäne-Lauf: der Indexlauf lässt den Ordner aus


def _leer(o: Path) -> bool:
    """Leer bis auf die Quarantäne-Kennung."""
    return all(x.name == MARKER for x in o.iterdir())


def _verschieben(quelle: Path, ziel: Path) -> None:
    """shutil.move, über Laufwerke hinweg mit sicherem Kopieren (keine Teildatei unter dem Zielnamen)."""
    shutil.move(str(quelle), str(ziel), copy_function=_sicher_kopieren)


def _eigene_sicherungen(protokoll_ordner: Path) -> set[str]:
    """Sicherungen (*_original), die frühere Läufe angelegt haben und die noch da sind
    (ein Rückgängig verbraucht sie). So schlägt ein zweites Taggen nicht für jede Datei fehl."""
    erg: dict[str, list] = {}
    for datei in sorted(Path(protokoll_ordner).glob("protokoll-*.jsonl")) if Path(protokoll_ordner).is_dir() else []:
        try:
            for zeile in datei.read_text("utf-8").splitlines():
                if '"eingebettet"' in zeile:
                    e = json.loads(zeile)
                    if e.get("op") == "eingebettet" and e.get("sicherung") and e.get("sicherung_stand"):
                        erg[e["sicherung"]] = e["sicherung_stand"]
        except (OSError, ValueError):
            continue
    return {s for s, stand in erg.items() if _stand(Path(s)) == stand}


def _stand(p: Path) -> list | None:
    """Größe und Änderungszeit: erkennt, ob eine Sicherung noch dieselbe Datei ist."""
    try:
        st = p.stat()
    except OSError:
        return None
    return [st.st_size, st.st_mtime_ns]


def ausfuehren(auftraege: list[Auftrag], s: dict, protokoll_ordner: Path, echt: bool = False,
               fortschritt=None, protokoll_angelegt=None, pfade_melden=None) -> dict:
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
    if tags_modus == "einbetten" and not shutil.which("exiftool"):
        raise ValueError("Für eingebettete Tags wird exiftool gebraucht. Alternative: XMP-Datei daneben.")

    belegt: dict[Path, Path] = {}
    kopierte_xmp: set[Path] = set()
    eigene_sicherungen = _eigene_sicherungen(protokoll_ordner) if echt and tags_modus == "einbetten" else set()
    zaehler = {"ok": 0, "duplikat": 0, "fehlt": 0, "fehler": 0, "unveraendert": 0}
    vorschau, fehler, pfad_aenderungen = [], [], []
    prot_datei = prot = exif = None
    if echt:
        if auftraege:
            ziel_relativ(auftraege[0], s)  # ungültige Vorlage melden, bevor ein leeres Protokoll entsteht
        protokoll_ordner.mkdir(parents=True, exist_ok=True)
        prot_datei = protokoll_ordner / f"protokoll-{datetime.now():%Y%m%d-%H%M%S}.jsonl"
        n = 1
        while prot_datei.exists():  # zwei Läufe in derselben Sekunde: sonst nimmt Rückgängig beide zurück
            n += 1
            prot_datei = prot_datei.with_name(f"{prot_datei.stem.split('_')[0]}_{n}.jsonl")
        prot = open(prot_datei, "a", encoding="utf-8")
        # neue Protokolle führen angelegte Ordner auf: Rückgängig räumt nur diese weg
        prot.write(json.dumps({"op": "start", "ordner_protokolliert": True}) + "\n")
        prot.flush()
        if protokoll_angelegt:
            protokoll_angelegt(str(prot_datei))

    def melden(alles: bool = False):
        if pfade_melden and pfad_aenderungen and (alles or len(pfad_aenderungen) >= 50):
            teil = list(pfad_aenderungen)
            pfad_aenderungen.clear()
            pfade_melden(teil)

    def schreibe(e: dict):
        if prot:
            e["zeit"] = datetime.now().isoformat(timespec="seconds")
            prot.write(json.dumps(e, ensure_ascii=False) + "\n")
            prot.flush()

    try:
        for n, a in enumerate(auftraege, 1):
            if fortschritt:
                fortschritt(n, len(auftraege))
            if not a.pfad.exists():
                zaehler["fehlt"] += 1
                continue
            rel = ziel_relativ(a, s)  # ungültige Vorlage: betrifft alle Bilder, der Lauf endet mit Meldung
            soll = (a.pfad.parent / rel) if modus == "nur_taggen" else (ziel / rel)
            try:
                neu, duplikat = _freier_pfad(soll, a.pfad, belegt)
            except OSError as ex:  # z. B. Datei gerade nicht lesbar (Vergleich per Hash): nur dieses Bild auslassen
                zaehler["fehler"] += 1
                fehler.append(f"{a.pfad}: {ex}")
                continue
            if duplikat:
                zaehler["duplikat"] += 1
                vorschau.append({"von": str(a.pfad), "nach": str(neu), "art": "duplikat"})
                continue
            belegt[neu] = a.pfad
            if neu == a.pfad and tags_modus == "keine":
                zaehler["unveraendert"] += 1
                continue
            if len(vorschau) < 500:
                vorschau.append({"von": str(a.pfad), "nach": str(neu), "art": modus})
            if not echt:
                zaehler["ok"] += 1
                continue
            try:
                ordner_anlegen(neu.parent, schreibe)
                def xmp_ziel(x: Path) -> Path:
                    return neu.with_name(neu.name + ".xmp") if x.name.lower().endswith(
                        a.pfad.name.lower() + ".xmp") else neu.with_suffix(x.suffix)

                neue_dateien = []  # Kopien und XMP-Dateien dieses Laufs: Stand am Ende merken
                if modus == "kopieren":
                    alte_xmp = _sidecars(a.pfad)
                    begleiter = _begleiter(a.pfad)
                    _sicher_kopieren(a.pfad, neu)
                    schreibe({"op": "kopie", "quelle": str(a.pfad), "ziel": str(neu)})
                    neue_dateien.append(neu)
                    # vorhandene XMP-Dateien (z. B. Lightroom-Bearbeitungen), iPhone-Bearbeitungen (.AAE) und
                    # der Film eines Live-Fotos gehören zur Kopie dazu
                    for x in alte_xmp + begleiter:
                        x_neu = xmp_ziel(x) if x in alte_xmp else neu.with_suffix(x.suffix)
                        if not x_neu.exists():
                            _sicher_kopieren(x, x_neu)
                            schreibe({"op": "kopie", "quelle": str(x), "ziel": str(x_neu)})
                            if x in alte_xmp:
                                kopierte_xmp.add(x_neu)
                            neue_dateien.append(x_neu)
                elif neu != a.pfad:
                    alte_xmp = _sidecars(a.pfad)
                    begleiter = _begleiter(a.pfad)
                    _verschieben(a.pfad, neu)
                    schreibe({"op": "verschoben", "quelle": str(a.pfad), "ziel": str(neu), "bild_id": a.bild_id})
                    pfad_aenderungen.append((a.bild_id, str(a.pfad), str(neu)))
                    # vorhandene XMP-Dateien (z. B. Lightroom-Bearbeitungen), .AAE und Live-Foto-Filme
                    # mitnehmen, sonst gehen sie verloren bzw. passen nach dem Umbenennen nicht mehr zum Bild
                    for x in alte_xmp + begleiter:
                        x_neu = xmp_ziel(x) if x in alte_xmp else neu.with_suffix(x.suffix)
                        if not x_neu.exists():
                            _verschieben(x, x_neu)
                            schreibe({"op": "verschoben", "quelle": str(x), "ziel": str(x_neu)})
                art = tags_modus
                if art == "einbetten" and neu.suffix.lower() not in EINBETTEN_ENDUNGEN:
                    art = "sidecar"  # RAW-Dateien nie direkt verändern; BMP u. a. kann exiftool nicht schreiben
                if art == "sidecar":
                    xmp = neu.with_name(neu.name + ".xmp")
                    if not xmp.exists():
                        xmp.write_text(xmp_sidecar(a), encoding="utf-8")
                        schreibe({"op": "sidecar", "ziel": str(xmp)})
                        neue_dateien.append(xmp)
                    elif xmp in kopierte_xmp and shutil.which("exiftool"):
                        # mitkopierte XMP (z. B. Lightroom): Tags in die Kopie ergänzen, das Original bleibt
                        if exif is None:
                            exif = _Exiftool()
                        try:
                            _einbetten(xmp, a, False, exif)
                        except RuntimeError as ex:  # z. B. kaputte XMP: die Kopie selbst ist trotzdem gut
                            fehler.append(f"{a.pfad}: kopiert, Tags aber nicht in die vorhandene XMP-Datei "
                                          f"geschrieben ({ex})")
                elif art == "einbetten":
                    sicherung = modus != "kopieren"  # Kopien dürfen direkt geändert werden
                    if sicherung and Path(str(neu) + "_original").exists() \
                            and str(neu) + "_original" not in eigene_sicherungen:
                        raise RuntimeError("Sicherung von einem früheren Lauf vorhanden, bitte erst prüfen")
                    # Eigene Sicherung eines früheren Laufs: exiftool lässt sie stehen, sie bleibt also
                    # das unveränderte Original, und Rückgängig stellt diesen Zustand wieder her.
                    if exif is None:
                        exif = _Exiftool()
                    _einbetten(neu, a, sicherung, exif)
                    if sicherung:
                        schreibe({"op": "eingebettet", "ziel": str(neu), "sicherung": str(neu) + "_original",
                                  "sicherung_stand": _stand(Path(str(neu) + "_original")), "bild_id": a.bild_id,
                                  "stand": _stand(neu)})
                        # Dateigröße hat sich geändert: Index nachführen, sonst wird neu analysiert
                        pfad_aenderungen.append((a.bild_id, str(neu), str(neu)))
                for x in neue_dateien:
                    # Rückgängig löscht nur, was seitdem niemand verändert hat (z. B. in Lightroom bearbeitet)
                    schreibe({"op": "stand", "ziel": str(x), "stand": _stand(x)})
                zaehler["ok"] += 1
            except Exception as ex:
                zaehler["fehler"] += 1
                fehler.append(f"{a.pfad}: {ex}")
            melden()
    finally:
        melden(alles=True)
        if prot:
            prot.close()
        if exif is not None:
            exif.schliessen()
    return {"zaehler": zaehler, "vorschau": vorschau, "fehler": fehler[:100],
            "protokoll": str(prot_datei) if prot_datei else None, "pfad_aenderungen": pfad_aenderungen}


def rueckgaengig(protokoll: Path, echt: bool = False) -> dict:
    eintraege = [json.loads(z) for z in protokoll.read_text("utf-8").splitlines() if z.strip()]
    ordner, schritte, probleme, pfad_aenderungen, geloescht = set(), [], [], [], []
    # neuere Protokolle nennen die Ordner, die der Lauf angelegt hat: nur die werden (leer) entfernt
    angelegt = [Path(e["ziel"]) for e in eintraege if e.get("op") == "ordner"]
    nur_angelegte = any(e.get("op") == "start" and e.get("ordner_protokolliert") for e in eintraege)
    fehlgeschlagen = 0
    # Stand (Größe, Zeit) neu angelegter Dateien nach dem Lauf: nur unveränderte werden gelöscht
    staende = {}
    for e in eintraege:
        if e.get("stand") and e["op"] in ("kopie", "sidecar", "stand"):
            staende[e["ziel"]] = e["stand"]

    def veraendert(ziel: Path) -> bool:
        soll = staende.get(str(ziel))
        return bool(soll) and _stand(ziel) != soll

    for e in reversed(eintraege):
        op = e.get("op")
        if op in ("start", "ordner") or "ziel" not in e:
            continue
        ziel = Path(e["ziel"])
        try:
            if op == "stand":
                continue
            if op in ("kopie", "sidecar") and ziel.exists() and veraendert(ziel):
                probleme.append(f"Übersprungen (seit dem Lauf verändert, bleibt erhalten): {ziel}")
                continue
            if op == "kopie":
                if ziel.exists() and Path(e["quelle"]).exists():  # Original muss noch da sein
                    schritte.append(f"Kopie löschen: {ziel}")
                    if echt:
                        ziel.unlink()
                        geloescht.append(str(ziel))
                    ordner.add(ziel.parent)
                else:
                    probleme.append(f"Übersprungen (Kopie oder Original fehlt): {ziel}")
            elif op == "verschoben":
                quelle = Path(e["quelle"])
                if ziel.exists() and not quelle.exists():
                    schritte.append(f"Zurück: {ziel} -> {quelle}")
                    if echt:
                        quelle.parent.mkdir(parents=True, exist_ok=True)
                        _verschieben(ziel, quelle)  # über Laufwerke: nie eine halbe Datei am alten Platz
                        pfad_aenderungen.append((e.get("bild_id"), str(ziel), str(quelle)))
                    ordner.add(ziel.parent)
                else:
                    probleme.append(f"Übersprungen (Ziel fehlt oder Quelle belegt): {ziel}")
            elif op == "papierkorb":
                from . import papierkorb
                if ziel.exists():
                    probleme.append(f"Übersprungen (Platz schon belegt): {ziel}")
                else:
                    schritte.append(f"Aus dem Papierkorb zurück: {ziel}")
                    if echt and not papierkorb.herausholen(ziel):
                        probleme.append(f"Nicht mehr im Papierkorb: {ziel}")
            elif op == "sidecar":
                if ziel.exists():
                    schritte.append(f"XMP löschen: {ziel}")
                    if echt:
                        ziel.unlink()
            elif op == "eingebettet":
                sicherung = Path(e["sicherung"])
                if sicherung.exists() and ziel.exists() and e.get("stand") and _stand(ziel) != e["stand"]:
                    # seit dem Lauf bearbeitet: nicht mit dem alten Stand überschreiben, beide bleiben
                    probleme.append(f"Übersprungen (seit dem Lauf verändert, bleibt erhalten; "
                                    f"Fassung vor dem Lauf: {sicherung}): {ziel}")
                elif sicherung.exists():  # fehlt sie, hat ein späterer Lauf sie beim Rückgängig verbraucht
                    schritte.append(f"Metadaten wiederherstellen: {ziel}")
                    if echt:
                        sicherung.replace(ziel)
                        pfad_aenderungen.append((e.get("bild_id"), str(ziel), str(ziel)))
        except OSError as ex:
            fehlgeschlagen += 1
            probleme.append(f"Fehler {ziel}: {ex}")
    if echt:
        # Leere Ordner wegräumen. Ein Fehler hier (Ordner im Explorer offen, keine Rechte) darf das Ergebnis
        # nicht verschlucken: die Dateien sind schon zurück, der Index muss das erfahren.
        if nur_angelegte:
            kandidaten = sorted(set(angelegt), key=lambda p: len(p.parts), reverse=True)
            for o in kandidaten:
                try:
                    if o.is_dir() and _leer(o):
                        (o / MARKER).unlink(missing_ok=True)
                        o.rmdir()
                except OSError:
                    pass
        else:  # ältere Protokolle: wie früher nach oben, solange leer
            for o in sorted(ordner, key=lambda p: len(p.parts), reverse=True):
                try:
                    while o.exists() and o.is_dir() and _leer(o) and len(o.parts) > 2:
                        (o / MARKER).unlink(missing_ok=True)
                        o.rmdir()
                        o = o.parent
                except OSError:
                    pass
    return {"schritte": schritte[:500], "anzahl": len(schritte), "probleme": probleme[:100],
            "pfad_aenderungen": pfad_aenderungen, "geloescht": geloescht, "fehlgeschlagen": fehlgeschlagen}
