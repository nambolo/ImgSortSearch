"""Halb installierte Pakete finden (von install.ps1 aufgerufen, nur Standardbibliothek).

Wird das Fenster mitten im Installieren geschlossen oder fällt der Strom aus, liegt ein Paket nur teilweise da.
uv hält es trotzdem für installiert: das Programm startete nicht mehr, und auch install.bat half nicht. Hier wird
der Eintrag solcher Pakete entfernt, damit uv sie im nächsten Schritt noch einmal vollständig installiert.

Aufruf: python -I imgsortsearch/paketpruefung.py   (gibt die Namen der beschädigten Pakete aus)
"""
from __future__ import annotations

import csv
import os
import shutil
import sysconfig
from pathlib import Path


def _groesse(pfad: str) -> int:
    if os.name == "nt":  # auch Pfade über 260 Zeichen: sonst gälte eine vorhandene Datei als fehlend
        pfad = "\\\\?\\" + os.path.abspath(pfad)
    try:
        return os.stat(pfad).st_size
    except OSError:
        return -1


def unvollstaendig(info: Path) -> bool:
    """``info``: Ordner <Paket>-<Version>.dist-info. Fehlt eine Datei des Pakets oder ist sie leer, obwohl sie
    es nicht sein darf? Die genaue Größe zählt nicht: zwei Pakete können dieselbe Datei mitbringen (opencv)."""
    if _groesse(str(info / "METADATA")) <= 0:
        return True
    try:
        zeilen = list(csv.reader((info / "RECORD").read_text("utf-8").splitlines()))
    except (OSError, ValueError, csv.Error):
        return True
    if not zeilen:
        return True
    for zeile in zeilen:
        name = zeile[0] if zeile else ""
        # außerhalb (Scripts\*.exe) und Übersetztes (.pyc) ist für das Programm entbehrlich
        if not name or name.startswith("..") or os.path.isabs(name) or name.endswith(".pyc"):
            continue
        soll = zeile[2] if len(zeile) > 2 else ""
        ist = _groesse(str(info.parent / name))
        if ist < 0 or (ist == 0 and soll.isdigit() and int(soll) > 0):
            return True
    return False


def bereinigen(pakete: Path) -> list[str]:
    """Einträge beschädigter Pakete entfernen, liefert ihre Namen."""
    namen = []
    for info in sorted(pakete.glob("*.dist-info")):
        if info.is_dir() and unvollstaendig(info):
            shutil.rmtree(info)
            namen.append(info.name.removesuffix(".dist-info"))
    return namen


if __name__ == "__main__":
    print("\n".join(bereinigen(Path(sysconfig.get_paths()["purelib"]))))
