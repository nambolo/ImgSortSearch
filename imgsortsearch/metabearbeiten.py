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
# Schlagwort-Felder mit mehreren Einträgen. Steht erst einer drin, liefert exiftool einen einfachen Text:
# ohne diese Liste würde aus „Urlaub, Strand“ dann ein einziges Schlagwort
LISTEN_NAMEN = {"subject", "keywords", "supplementalcategories", "hierarchicalsubject", "weightedflatsubject",
                "tagslist", "lastkeywordxmp", "lastkeywordiptc", "catalogsets", "personinimage"}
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


def _kann_liste(bereich: str) -> bool:
    """Mehrere Einträge gibt es nur in XMP und IPTC (in EXIF bliebe von „a, b“ nur der letzte übrig)."""
    b = bereich.upper()
    return b.startswith(("XMP", "IPTC")) and b != "XMP-PDF"


def _text(wert) -> str:
    if isinstance(wert, (dict, list)) and not (isinstance(wert, list) and all(
            not isinstance(x, (dict, list)) for x in wert)):
        return json.dumps(wert, ensure_ascii=False)
    if isinstance(wert, list):
        return _liste_text(wert)
    return str(wert)


# Ein Eintrag: in Anführungszeichen (darin sind Kommas erlaubt, "" steht für ein Anführungszeichen) oder bis zum Komma
_EINTRAG = re.compile(r'\s*(?:"((?:[^"]|"")*)"\s*(?=,|$)|([^,]*))(?:,|$)')


def _liste_text(eintraege) -> str:
    """Einträge mit Komma getrennt; einer, der selbst ein Komma enthält, in Anführungszeichen: "Berlin, Mitte", Urlaub"""
    texte = [str(x) for x in eintraege]
    return ", ".join('"' + t.replace('"', '""') + '"' if "," in t or t.startswith('"') else t for t in texte)


def _liste_teile(text: str) -> list[str]:
    """Gegenstück zu _liste_text (gleiche Regel in app.js metaListe). Leere Einträge fallen weg."""
    teile = [m.group(1).replace('""', '"') if m.group(1) is not None else m.group(2)
             for m in _EINTRAG.finditer(text)]
    return [t.strip() for t in teile if t.strip()]


def felder(pfad: Path, exif: sortieren._Exiftool) -> list[dict]:
    """Alle Metadaten als Liste: schluessel (zum Schreiben, z. B. XMP-dc:Description), gruppe (Familie 0),
    bereich (Familie 1), name, wert (Text), liste (mehrere Einträge), schreibbar."""
    d = exif.lesen_json(["-G0:1", str(pfad)], zahlen_als_text=True)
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
        liste = (isinstance(wert, list) and not struktur) or (
            isinstance(wert, str) and name.lower() in LISTEN_NAMEN and _kann_liste(g1))
        if liste and isinstance(wert, str):
            text = _liste_text([wert])  # ein einziges Schlagwort „Berlin, Mitte“ bleibt eines
        schreibbar = (darf and g0 in SCHREIBBAR_GRUPPEN and g1 not in NIE_GRUPPEN1 and name not in NIE_NAMEN
                      and name.lower() in namen and not binaer and not struktur)
        erg.append({"schluessel": f"{g1}:{name}", "gruppe": g0, "bereich": g1, "name": name, "wert": text,
                    "liste": liste, "schreibbar": schreibbar})
    return erg


def _wert(aenderung: dict) -> str:
    """Neuer Wert als Text, Zeilenumbrüche einheitlich als \\n. In einer Liste trennt nur das Komma."""
    wert = "\n".join(str(aenderung.get("wert") or "").splitlines()).strip()
    return " ".join(wert.split("\n")) if aenderung.get("liste") else wert


def _argumente(pfad: Path, aenderungen: list[dict], namen: set[str], sprachen: set[str] = frozenset()) -> list[str]:
    """``sprachen``: Felder, die es zusätzlich mit Sprachangabe gibt (XMP-dc:Description-de). Dort nur den
    Standardtext ändern: ohne die Angabe löscht exiftool alle anderen Sprachen."""
    args = ["-P", "-charset", "filename=utf8", "-charset", "iptc=utf8"]
    if any(str(a.get("schluessel", "")).upper().startswith("IPTC") for a in aenderungen):
        # nur wenn IPTC geschrieben wird: sonst bekäme jedes JPG IPTC-Einträge, und eine Änderung, die
        # exiftool ablehnt (z. B. ungültiges Datum), gälte trotzdem als gespeichert
        args.append("-codedcharacterset=utf8")
    # Zeilenumbrüche: exiftool liest ein Argument je Zeile, deshalb als HTML-Zeichen (&#10;) übergeben
    umbruch = any("\n" in _wert(a) for a in aenderungen)
    if umbruch:
        args.append("-E")
    for a in aenderungen:
        schluessel = str(a.get("schluessel", "")).strip()
        if not _SCHLUESSEL.match(schluessel):
            raise ValueError(f"Ungültiger Feldname: {schluessel or '(leer)'} (Form: Bereich:Name, "
                             f"z. B. XMP-dc:Title)")
        bereich, name = schluessel.split(":")
        if bereich in NIE_GRUPPEN1 or name in NIE_NAMEN or bereich in ("File", "System", "Composite", "ExifTool") \
                or name.lower() not in namen:
            raise ValueError(f"Das Feld {schluessel} lässt sich nicht bearbeiten.")
        wert = _wert(a)
        if umbruch:
            wert = wert.replace("&", "&amp;").replace("\n", "&#10;")
        if a.get("liste") and wert and _kann_liste(bereich):
            teile = _liste_teile(wert)
            args += [f"-{schluessel}={t}" for t in teile]  # erste Zuweisung ersetzt die alte Liste
        else:
            args.append(f"-{schluessel}{'-x-default' if schluessel in sprachen else ''}={wert}")  # leer: Feld löschen
    args.append(str(pfad))
    return args


def schreiben(pfad: Path, aenderungen: list[dict], protokoll_ordner: Path, bild_id: int | None,
              exif: sortieren._Exiftool) -> dict:
    """Schreibt die Änderungen mit Sicherung. Liefert {"protokoll": Datei oder None, "warnungen": [...]}. Wurde etwas
    geändert, bleibt <Protokoll>.vorhaben liegen, bis der Aufrufer den Lauf eingetragen hat (sortieren.vorhaben_loeschen)."""
    darf, grund = datei_schreibbar(pfad)
    if not darf:
        raise ValueError(grund)
    if not aenderungen:
        raise ValueError("Keine Änderungen.")
    geaendert = [str(a.get("schluessel", "")).strip() for a in aenderungen]
    sprachen = set()
    if any(k.startswith("XMP") for k in geaendert):
        vorhanden = exif.lesen_json(["-G1", "-XMP:all", str(pfad)])
        sprachen = {k for k in geaendert if any(re.fullmatch(re.escape(k) + r"-[a-z]{2,3}(-[A-Za-z0-9]+)*", v)
                                                for v in vorhanden)}
    args = _argumente(pfad, aenderungen, _schreibbare_namen(exif), sprachen)
    sicherung = Path(str(pfad) + "_original")
    if sicherung.exists() and str(sicherung) not in sortieren._eigene_sicherungen(protokoll_ordner):
        raise ValueError(f"Neben dem Bild liegt schon eine Sicherung ({sicherung.name}), die nicht von "
                         f"ImgSortSearch stammt. Bitte erst prüfen und ggf. entfernen.")
    sicherung_neu = not sicherung.exists()
    protokoll_ordner.mkdir(parents=True, exist_ok=True)
    datei = sortieren.neue_protokolldatei(protokoll_ordner)
    vorhaben = sortieren.Vorhaben(datei)
    try:
        erg = _schreiben(pfad, args, geaendert, datei, bild_id, exif, sicherung, sicherung_neu, vorhaben)
    except BaseException:
        vorhaben.fertig()
        raise
    if erg["protokoll"]:
        vorhaben.schliessen()
    else:
        vorhaben.fertig()
    return erg


def _schreiben(pfad: Path, args: list[str], geaendert: list[str], datei: Path, bild_id: int | None,
               exif: sortieren._Exiftool, sicherung: Path, sicherung_neu: bool, vorhaben: sortieren.Vorhaben) -> dict:
    zwischen = None
    if not sicherung_neu:
        # Die Sicherung neben dem Bild stammt von einer früheren Bearbeitung (exiftool lässt sie stehen).
        # Rückgängig dieser Bearbeitung soll nur sie zurücknehmen, nicht auch alle früheren: den jetzigen
        # Stand eigens sichern (beim Protokoll) und ohne neue Sicherung schreiben.
        zwischen = datei.with_suffix(".sicherungen") / pfad.name
        zwischen.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(pfad, zwischen)
        args = ["-overwrite_original_in_place"] + args
    umgestellt = False
    sortieren._rest_entfernen(pfad)

    def verwerfen():
        """Nichts gespeichert: auch das Umstellen der alten IPTC-Texte zurücknehmen."""
        if umgestellt and vorher.exists():
            sortieren._zurueckholen(vorher, pfad)
        _weg(zwischen)

    vorher = sicherung if sicherung_neu else zwischen
    vorhaben.setzen(op="metadaten", ziel=str(pfad), sicherung=str(vorher), bild_id=bild_id)
    try:
        if any(k.upper().startswith("IPTC") for k in geaendert):
            umgestellt = sortieren._iptc_umstellen(pfad, sicherung_neu, exif)
            if umgestellt:  # Zeichensatz steht jetzt drin; noch einmal gesetzt gälte jede Ablehnung als gespeichert
                args.remove("-codedcharacterset=utf8")
        meldung = exif.befehl(args)
    except Exception:
        verwerfen()
        raise
    warnungen = [z.split(":", 1)[-1].strip() for z in meldung.splitlines()
                 if z.startswith("Warning") and "[minor]" not in z.lower()]
    m = re.search(r"(\d+) image files? updated", meldung)
    nichts = "Nothing to do" in meldung  # z. B. nur ein ungültiges Datum: exiftool schreibt gar nichts
    if not nichts and ("Error" in meldung or ("updated" not in meldung and "unchanged" not in meldung)):
        verwerfen()
        raise ValueError(" ".join(meldung.split()) or "exiftool: keine Rückmeldung")
    if m and int(m.group(1)) and vorher.exists() and sortieren._gleich(pfad, vorher):
        m = None  # exiftool hat dieselben Werte noch einmal geschrieben: nichts zurückzunehmen
        if sicherung_neu:
            sortieren._loeschen(sicherung)
    if not (m and int(m.group(1))) or not vorher.exists():
        verwerfen()
        return {"protokoll": None, "warnungen": warnungen or ["Nichts geändert."]}
    eintrag = {"op": "eingebettet", "ziel": str(pfad), "sicherung": str(vorher),
               "sicherung_stand": sortieren._stand(vorher), "bild_id": bild_id, "stand": sortieren._stand(pfad),
               "pruefsumme": sortieren._hash(pfad),
               "zeit": datetime.now().isoformat(timespec="seconds")}
    try:
        with open(datei, "a", encoding="utf-8") as f:
            f.write(json.dumps(eintrag, ensure_ascii=False) + "\n")
    except OSError as ex:  # Platte voll: ohne Protokoll keine Änderung, sie ließe sich nicht zurücknehmen
        sortieren._zurueckholen(vorher, pfad)
        datei.unlink(missing_ok=True)
        _weg(zwischen)
        raise ValueError(f"Nicht gespeichert, das Protokoll lässt sich nicht schreiben ({ex}).") from ex
    return {"protokoll": str(datei), "warnungen": warnungen}


def _weg(zwischen: Path | None) -> None:
    """Nicht gebrauchte Zwischensicherung (und ihren Ordner, wenn leer) wieder entfernen."""
    if zwischen is None:
        return
    if zwischen.exists():
        sortieren._loeschen(zwischen)
    try:
        zwischen.parent.rmdir()
    except OSError:
        pass
