"""Programmordner verschoben oder umbenannt: Verweise in den Datenordner nachführen.

Protokolle (für Rückgängig), Sicherungen und die Quarantäne liegen im Datenordner, stehen aber mit vollem Pfad
in Datenbank, Protokolldateien und Einstellungen. Nach einem Umzug fand Rückgängig sein Protokoll nicht mehr
(aussortierte Bilder ließen sich nicht zurückholen), und neu Aussortiertes landete im alten Ordner.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path

from .sortieren import VORHABEN_ENDUNG

log = logging.getLogger(__name__)
PFAD_FELDER = ("quelle", "ziel", "sicherung")


def norm(p) -> str:
    return os.path.normcase(os.path.abspath(str(p))).rstrip("\\/")


def _umschreiben(pfad, alte: list[str], neu: str):
    """``pfad`` unter einem der alten Datenordner -> derselbe Pfad unter dem neuen (sonst unverändert)."""
    if not isinstance(pfad, str):
        return pfad
    klein = os.path.normcase(pfad)
    for alt in alte:
        a = os.path.normcase(alt)
        if klein == a or klein.startswith((a + os.sep, a + "/")):
            return neu + pfad[len(alt):]
    return pfad


def _protokoll_anpassen(datei: Path, alte: list[str], neu: str) -> None:
    zeilen, geaendert = [], False
    for zeile in datei.read_text("utf-8", errors="surrogateescape").split("\n"):  # nicht splitlines(), siehe sortieren.protokoll_zeilen
        try:
            e = json.loads(zeile)
        except ValueError:  # halb geschriebene Zeile: unverändert lassen
            e = None
        if isinstance(e, dict):
            ersatz = {k: _umschreiben(e[k], alte, neu) for k in PFAD_FELDER if k in e}
            if any(ersatz[k] != e[k] for k in ersatz):
                zeile, geaendert = json.dumps(dict(e, **ersatz), ensure_ascii=False), True
        zeilen.append(zeile)
    if geaendert:
        tmp = datei.with_name(datei.name + ".tmp")
        tmp.write_text("\n".join(zeilen), "utf-8", errors="surrogateescape")
        tmp.replace(datei)


def nachfuehren(db, e, ordner: Path) -> bool:
    """Beim Start: liegt der Datenordner woanders als beim letzten Mal, alle Verweise anpassen."""
    neu = os.path.abspath(str(ordner)).rstrip("\\/")
    bisher = db.meta("daten_ordner")
    alte = {norm(bisher): bisher} if bisher and norm(bisher) != norm(neu) else {}
    # Umzug vor dieser Programmversion: am Pfad der Protokolle zu erkennen, die jetzt hier liegen
    zeilen = db.abfrage("SELECT id, datei FROM protokolle WHERE datei IS NOT NULL")
    for r in zeilen:
        teile = r["datei"].replace("\\", "/").rsplit("/", 2)
        if len(teile) == 3 and teile[1] == "protokolle":
            wurzel = r["datei"][:len(teile[0])]
            if norm(wurzel) != norm(neu) and (ordner / "protokolle" / teile[2]).is_file():
                alte.setdefault(norm(wurzel), wurzel)
    if alte:
        liste = sorted(alte.values(), key=len, reverse=True)
        log.info("Datenordner liegt jetzt in %s (vorher %s), passe Protokolle an", neu, ", ".join(liste))
        # auch das Vorhaben eines abgebrochenen Laufs (absturz.py): sonst fehlte sein letzter Schritt im Protokoll für
        # immer, und das zuletzt aussortierte Bild ließ sich nicht mehr zurückholen
        for muster in ("*.jsonl", "*" + VORHABEN_ENDUNG):
            for datei in (ordner / "protokolle").glob(muster):
                _protokoll_anpassen(datei, liste, neu)
        with db.verbindung() as v:
            v.executemany("UPDATE protokolle SET datei=? WHERE id=?",
                          [(_umschreiben(r["datei"], liste, neu), r["id"]) for r in zeilen])
        q = (e.get("dubletten") or {}).get("quarantaene")
        if q and _umschreiben(q, liste, neu) != q:
            e.aktualisieren({"dubletten": {"quarantaene": _umschreiben(q, liste, neu)}})
    if bisher is None or bisher != neu:
        db.meta_setzen("daten_ordner", neu)  # zuletzt: nach einem Abbruch beginnt der nächste Start von vorn
    return bool(alte)
