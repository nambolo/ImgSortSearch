"""Alle Metadaten eines Bildes anzeigen und bearbeiten (über exiftool).

Bearbeitbar sind nur Text-Felder aus EXIF, XMP und IPTC, die exiftool schreiben kann. Dateiangaben,
berechnete Werte, Herstellerdaten (MakerNotes) und Binärdaten (Vorschaubilder, Farbprofile) bleiben
schreibgeschützt. Jede Änderung legt wie „Nur taggen“ eine Sicherung (Datei_original) an und steht
unter „Bisherige Läufe“, lässt sich also rückgängig machen.
"""
from __future__ import annotations

import json
import re
import shutil
import threading
from datetime import datetime
from pathlib import Path

from . import sortieren

SCHREIBBAR_GRUPPEN = {"EXIF", "XMP", "IPTC"}
NIE_GRUPPEN1 = {"IFD1", "SubIFD1", "MakerNotes"}          # IFD1 = eingebettetes Vorschaubild
NIE_NAMEN = {"XMPToolkit", "ExifByteOrder", "CurrentIPTCDigest", "ThumbnailImage", "ThumbnailOffset",
             "ThumbnailLength", "PreviewImage", "CodedCharacterSet", "EnvelopeRecordVersion",
             "ApplicationRecordVersion", "ExifVersion", "FlashpixVersion", "InteropVersion", "GPSVersionID"}
_SCHLUESSEL = re.compile(r"^[A-Za-z0-9-]+:[A-Za-z0-9_-]+$")

_schreibbar: set[str] | None = None
_schreibbar_lock = threading.Lock()


def _schreibbare_namen(exif: sortieren._Exiftool) -> set[str]:
    """Namen aller Tags, die exiftool schreiben kann (einmal je Programmstart abgefragt)."""
    global _schreibbar
    with _schreibbar_lock:
        if _schreibbar is None:
            text = exif.befehl(["-listw"])
            namen = {w.lower() for w in text.split() if re.fullmatch(r"[A-Za-z0-9_-]+", w)}
            if len(namen) < 100:  # Ausgabe nicht verstanden: lieber nichts als bearbeitbar zeigen
                return namen
            _schreibbar = namen
        return _schreibbar


def datei_schreibbar(pfad: Path) -> tuple[bool, str]:
    endung = pfad.suffix.lower()
    if endung in sortieren.RAW_ENDUNGEN:
        return False, "RAW-Dateien werden nie verändert (Metadaten dafür gehören in die XMP-Datei daneben)."
    if endung not in sortieren.EINBETTEN_ENDUNGEN:
        return False, "In dieses Dateiformat kann exiftool keine Metadaten schreiben."
    return True, ""


def _text(wert) -> str:
    if isinstance(wert, (dict, list)) and not (isinstance(wert, list) and all(
            not isinstance(x, (dict, list)) for x in wert)):
        return json.dumps(wert, ensure_ascii=False)
    if isinstance(wert, list):
        return ", ".join(str(x) for x in wert)
    return str(wert)


def felder(pfad: Path, exif: sortieren._Exiftool) -> list[dict]:
    """Alle Metadaten als Liste: schluessel (zum Schreiben, z. B. XMP-dc:Description), gruppe (Familie 0),
    bereich (Familie 1), name, wert (Text), liste (mehrere Einträge), schreibbar."""
    d = exif.lesen_json(["-G0:1", str(pfad)])
    darf, _ = datei_schreibbar(pfad)
    namen = _schreibbare_namen(exif) if darf else set()
    erg = []
    for k, wert in d.items():
        teile = k.split(":")
        if k == "SourceFile" or len(teile) not in (2, 3) or teile[0] == "ExifTool":
            continue
        g0, name = teile[0], teile[-1]
        g1 = teile[1] if len(teile) == 3 else g0
        text = _text(wert)
        binaer = isinstance(wert, str) and wert.startswith("(Binary data")
        struktur = isinstance(wert, dict) or (isinstance(wert, list) and any(isinstance(x, (dict, list)) for x in wert))
        schreibbar = (darf and g0 in SCHREIBBAR_GRUPPEN and g1 not in NIE_GRUPPEN1 and name not in NIE_NAMEN
                      and name.lower() in namen and not binaer and not struktur)
        erg.append({"schluessel": f"{g1}:{name}", "gruppe": g0, "bereich": g1, "name": name, "wert": text,
                    "liste": isinstance(wert, list) and not struktur, "schreibbar": schreibbar})
    return erg


def _argumente(pfad: Path, aenderungen: list[dict], namen: set[str]) -> list[str]:
    args = ["-P", "-charset", "filename=utf8", "-charset", "iptc=utf8", "-codedcharacterset=utf8"]
    for a in aenderungen:
        schluessel = str(a.get("schluessel", "")).strip()
        if not _SCHLUESSEL.match(schluessel):
            raise ValueError(f"Ungültiger Feldname: {schluessel or '(leer)'} (Form: Bereich:Name, "
                             f"z. B. XMP-dc:Title)")
        bereich, name = schluessel.split(":")
        if bereich in NIE_GRUPPEN1 or name in NIE_NAMEN or bereich in ("File", "System", "Composite", "ExifTool") \
                or name.lower() not in namen:
            raise ValueError(f"Das Feld {schluessel} lässt sich nicht bearbeiten.")
        wert = " ".join(str(a.get("wert") or "").splitlines()).strip()  # eine Zeile je Argument
        if a.get("liste") and wert:
            teile = [t.strip() for t in wert.split(",") if t.strip()]
            args += [f"-{schluessel}={t}" for t in teile]  # erste Zuweisung ersetzt die alte Liste
        else:
            args.append(f"-{schluessel}={wert}")  # leer: Feld löschen
    args.append(str(pfad))
    return args


def schreiben(pfad: Path, aenderungen: list[dict], protokoll_ordner: Path, bild_id: int | None,
              exif: sortieren._Exiftool) -> dict:
    """Schreibt die Änderungen mit Sicherung. Liefert {"protokoll": Datei oder None, "warnungen": [...]}."""
    darf, grund = datei_schreibbar(pfad)
    if not darf:
        raise ValueError(grund)
    if not aenderungen:
        raise ValueError("Keine Änderungen.")
    args = _argumente(pfad, aenderungen, _schreibbare_namen(exif))
    sicherung = Path(str(pfad) + "_original")
    if sicherung.exists() and str(sicherung) not in sortieren._eigene_sicherungen(protokoll_ordner):
        raise ValueError(f"Neben dem Bild liegt schon eine Sicherung ({sicherung.name}), die nicht von "
                         f"ImgSortSearch stammt. Bitte erst prüfen und ggf. entfernen.")
    protokoll_ordner.mkdir(parents=True, exist_ok=True)
    datei = sortieren.neue_protokolldatei(protokoll_ordner)
    eigene = None
    if sicherung.exists():
        # Die Sicherung neben dem Bild gehört zu einer früheren Änderung (exiftool lässt sie stehen). Ohne
        # eigene Sicherung nahm das Rückgängig dieser Änderung auch alle früheren zurück, und deren
        # Rückgängig tat danach nichts mehr. Deshalb den jetzigen Stand im Protokollordner sichern.
        eigene = datei.with_suffix(".sicherungen") / f"1{pfad.suffix}"
        eigene.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(pfad, eigene)
        args = ["-overwrite_original"] + args
    sicherung_neu = not sicherung.exists()

    def aufraeumen():
        if eigene is not None:
            eigene.unlink(missing_ok=True)
            try:
                eigene.parent.rmdir()
            except OSError:
                pass

    try:
        meldung = exif.befehl(args)
    except BaseException:
        aufraeumen()
        raise
    warnungen = [z.split(":", 1)[-1].strip() for z in meldung.splitlines()
                 if z.startswith("Warning") and "[minor]" not in z.lower()]
    if "Error" in meldung or ("updated" not in meldung and "unchanged" not in meldung):
        aufraeumen()
        raise ValueError(" ".join(meldung.split()) or "exiftool: keine Rückmeldung")
    m = re.search(r"(\d+) image files? updated", meldung)
    geaendert = bool(m and int(m.group(1)))
    vorher = eigene if eigene is not None else sicherung
    if geaendert and vorher.exists() and (eigene is not None or sicherung_neu) and sortieren._gleich(pfad, vorher):
        geaendert = False  # exiftool hat dieselben Werte noch einmal geschrieben: nichts zurückzunehmen
        if eigene is None:
            sicherung.unlink()
    if not geaendert or not vorher.exists():
        aufraeumen()
        return {"protokoll": None, "warnungen": warnungen or ["Nichts geändert."]}
    eintrag = {"op": "eingebettet", "ziel": str(pfad), "sicherung": str(vorher),
               "sicherung_stand": sortieren._stand(vorher), "bild_id": bild_id, "stand": sortieren._stand(pfad),
               "pruefsumme": sortieren._hash(pfad),
               "zeit": datetime.now().isoformat(timespec="seconds")}
    with open(datei, "a", encoding="utf-8") as f:
        f.write(json.dumps(eintrag, ensure_ascii=False) + "\n")
    return {"protokoll": str(datei), "warnungen": warnungen}
