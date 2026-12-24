"""Windows-Papierkorb: Dateien hineinlegen und wieder herausholen.

Hineinlegen geht über die Windows-Shell (wie „Löschen“ im Explorer, mit Rückgängig).
Herausholen liest die Einträge des Papierkorbs direkt: Zu jeder Datei ``$R…`` gibt es
eine kleine Datei ``$I…`` mit dem ursprünglichen Pfad. So lässt sich eine Datei gezielt
an ihren alten Platz zurücklegen, ohne die Explorer-Oberfläche zu bemühen.
"""
from __future__ import annotations

import os
import shutil
import struct
import sys
from pathlib import Path


def verfuegbar() -> bool:
    return sys.platform == "win32"


def hineinlegen(pfad: Path) -> None:
    """Datei in den Papierkorb legen. Wirft OSError, wenn Windows das ablehnt
    (z. B. Netzlaufwerk ohne Papierkorb: dort würde Windows sonst endgültig löschen)."""
    if not verfuegbar():
        raise OSError("Den Papierkorb gibt es nur unter Windows.")
    import ctypes
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", wintypes.LPCWSTR),
                    ("pTo", wintypes.LPCWSTR), ("fFlags", ctypes.c_ushort), ("fAnyOperationsAborted", wintypes.BOOL),
                    ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", wintypes.LPCWSTR)]

    if not _hat_papierkorb(pfad):
        raise OSError(f"Laufwerk ohne Papierkorb, Datei bleibt liegen: {pfad}")
    FO_DELETE, FOF_SILENT, FOF_NOCONFIRMATION, FOF_ALLOWUNDO, FOF_NOERRORUI = 3, 0x4, 0x10, 0x40, 0x400
    # Ohne diese Kennung löscht Windows stillschweigend endgültig, wenn die Datei nicht in den Papierkorb
    # passt oder der Papierkorb abgeschaltet ist. So fragt Windows in diesem Fall nach (Nein = bleibt liegen).
    FOF_WANTNUKEWARNING = 0x4000
    # nur den Ordner auflösen: ist die Datei selbst eine Verknüpfung (Symlink), kommt sie weg, nicht ihr Ziel
    op = SHFILEOPSTRUCTW(wFunc=FO_DELETE, pFrom=str(Path(pfad).parent.resolve() / Path(pfad).name) + "\0",
                         fFlags=FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI | FOF_WANTNUKEWARNING)
    erg = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    if erg != 0 or op.fAnyOperationsAborted or Path(pfad).exists():
        raise OSError(f"Konnte nicht in den Papierkorb gelegt werden (Code {erg}): {pfad}")


def _hat_papierkorb(pfad: Path) -> bool:
    """Nur Festplatten haben einen Papierkorb. Auf Netzlaufwerken, USB-Sticks und Speicherkarten
    löscht Windows sofort endgültig (externe USB-Festplatten melden sich als Festplatte)."""
    import ctypes
    laufwerk = os.path.splitdrive(str(Path(pfad).resolve()))[0]
    if not laufwerk or laufwerk.startswith("\\\\"):
        return False
    art = ctypes.windll.kernel32.GetDriveTypeW(laufwerk + "\\")
    return art == 3  # DRIVE_FIXED; 2 = Wechseldatenträger (Stick, SD-Karte) hat keinen Papierkorb


def _ordner(laufwerk: str) -> list[Path]:
    """Papierkorb-Ordner des Laufwerks, die das Programm lesen darf (in der Regel der eigene)."""
    basis = Path(laufwerk + "\\") / "$Recycle.Bin" if laufwerk else None
    if basis is None or not basis.is_dir():
        return []
    erg = []
    try:
        for o in basis.iterdir():
            try:
                if o.is_dir():
                    next(iter(o.iterdir()), None)
                    erg.append(o)
            except OSError:
                pass  # Papierkörbe anderer Benutzer
    except OSError:
        pass
    return erg


def lies_info(datei: Path) -> tuple[str, float]:
    """Ursprünglicher Pfad und Löschzeit aus einer ``$I``-Datei (Windows Vista bis 11)."""
    daten = datei.read_bytes()
    version, _groesse, zeit = struct.unpack_from("<qqq", daten, 0)
    if version == 2:
        (laenge,) = struct.unpack_from("<i", daten, 24)
        pfad = daten[28:28 + 2 * laenge].decode("utf-16-le")
    else:
        pfad = daten[24:24 + 520].decode("utf-16-le")
    return pfad.rstrip("\0"), zeit / 1e7


ZEITFENSTER = 2 * 3600  # so weit darf die Löschzeit vom Protokoll abweichen (große Dateien, Zeitumstellung)
_FILETIME_1970 = 11644473600  # Sekunden zwischen 1601 (Windows) und 1970


def _einlesen(ordner: Path) -> dict[str, list[tuple[float, Path]]]:
    """Alle Einträge eines Papierkorb-Ordners: ursprünglicher Pfad -> [(Löschzeit, $I-Datei)]."""
    erg: dict[str, list[tuple[float, Path]]] = {}
    for info in ordner.glob("$I*"):
        try:
            orig, zeit = lies_info(info)
        except (OSError, struct.error, UnicodeDecodeError):
            continue
        erg.setdefault(os.path.normcase(orig), []).append((zeit, info))
    return erg


def herausholen(pfad: Path, ordner: list[Path] | None = None, zeit: float | None = None,
                merker: dict | None = None) -> bool:
    """Die zuletzt gelöschte Datei mit diesem ursprünglichen Pfad zurücklegen.
    Liefert False, wenn sie nicht (mehr) im Papierkorb liegt oder der Platz belegt ist.
    ``zeit``: wann sie hineingelegt wurde (Sekunden seit 1970). Dann kommt nur die Datei von damals zurück, nicht
    eine andere, die später unter demselben Namen gelöscht wurde.
    ``merker``: Zwischenspeicher für einen Lauf. Ohne ihn wird für jede Datei der ganze Papierkorb gelesen, bei
    tausenden aussortierten Bildern dauerte das Rückgängigmachen Stunden."""
    pfad = Path(pfad)
    if pfad.exists():
        return False
    info = _suchen(pfad, ordner, zeit, {} if merker is None else merker)
    if info is None:
        return False
    pfad.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(info.with_name("$R" + info.name[2:])), str(pfad))
    info.unlink(missing_ok=True)
    return True


def noch_drin(pfad: Path, zeit: float | None = None, merker: dict | None = None) -> bool:
    """Liegt die Datei noch im Papierkorb? Im Zweifel (nicht lesbar) ja."""
    if not verfuegbar():
        return True
    try:
        return _suchen(Path(pfad), None, zeit, {} if merker is None else merker) is not None
    except OSError:
        return True


def _suchen(pfad: Path, ordner: list[Path] | None, zeit: float | None, merker: dict) -> Path | None:
    """$I-Datei zu der Datei, die zuletzt (oder zur Zeit ``zeit``) von ``pfad`` gelöscht wurde, siehe herausholen."""
    # hineinlegen übergibt Windows den aufgelösten Pfad; liegt der Bilder-Ordner hinter einer Verknüpfung
    # (Junction, subst-Laufwerk), steht im Papierkorb also nicht der Pfad aus dem Index
    pfade = [pfad]
    try:
        pfade.append(pfad.resolve())
    except OSError:
        pass
    if ordner is None:
        ordner = []
        for lw in dict.fromkeys(os.path.splitdrive(str(p))[0].upper() for p in pfade):
            if lw not in merker:
                merker[lw] = _ordner(lw)
            ordner += merker[lw]
    ziele = {os.path.normcase(str(p)) for p in pfade}
    kandidaten = []
    for o in ordner:
        if o not in merker:
            merker[o] = _einlesen(o)
        for z in ziele:
            kandidaten += merker[o].get(z, [])
    if zeit is not None:
        abstand = {info: abs(t - _FILETIME_1970 - zeit) for t, info in kandidaten}
        kandidaten = sorted((k for k in kandidaten if abstand[k[1]] <= ZEITFENSTER), key=lambda k: abstand[k[1]])
    else:
        kandidaten.sort(key=lambda k: -k[0])
    for _zeit, info in kandidaten:
        if info.with_name("$R" + info.name[2:]).exists():
            return info
    return None
