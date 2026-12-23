"""Nach einem Absturz (Stromausfall, Programm im Task-Manager beendet) mitten im Sortieren, Aussortieren, Retten oder
Rückgängig: Protokoll und Index wieder an die Dateien anpassen.

Zwischen einer Änderung an einer Datei und ihrem Eintrag im Protokoll liegt ein kleiner Moment. Deshalb steht jeder Schritt
vorher als Vorhaben neben dem Protokoll (``<Protokoll>.vorhaben``). Ist der Lauf zu Ende, wird die Datei gelöscht; liegt sie
beim nächsten Start noch da, ist der Lauf abgebrochen, und ``reparieren`` trägt den letzten Schritt nach oder räumt ihn weg.
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from . import sortieren as so

ENDUNG = so.VORHABEN_ENDUNG


def abgebrochene(ordner: Path) -> list[Path]:
    """Protokolle der Läufe, die nicht zu Ende gekommen sind, ältester zuerst."""
    return sorted(p.with_suffix(".jsonl") for p in Path(ordner).glob("*" + ENDUNG))


def _eintraege(protokoll: Path) -> list[dict]:
    """Lesbare Einträge mit ihrer Nummer ("nr", wie in sortieren.rueckgaengig)."""
    try:
        text = protokoll.read_text("utf-8", errors="replace")
    except FileNotFoundError:
        return []
    erg = []
    for n, zeile in enumerate(so.protokoll_zeilen(text)):
        try:
            erg.append(dict(json.loads(zeile), nr=n))
        except ValueError:
            pass
    return erg


def _anhaengen(datei: Path, zeilen: list[str]) -> None:
    if zeilen:
        with open(datei, "a", encoding="utf-8") as f:
            # die letzte Zeile ist womöglich nur halb geschrieben: nicht an sie anhängen (leere Zeilen zählen nicht)
            f.write("\n" + "\n".join(zeilen) + "\n")


def _aufraeumen(datei: Path) -> None:
    """Zwischendateien, die beim Schreiben von ``datei`` liegen geblieben sind."""
    for rest in (so._teil_datei(datei), datei.with_name(datei.name + so.TEIL_ENDUNG),
                 datei.with_name(datei.name + so.ZURUECK_ENDUNG)):
        if rest.is_file():
            so._loeschen(rest)
    so._rest_entfernen(datei)


def _schritt_nachtragen(v: dict, eintraege: list[dict]) -> list[dict]:
    """Letzter Schritt eines abgebrochenen Laufs -> Einträge, die im Protokoll noch fehlen."""
    op, ziel = v["op"], Path(v["ziel"])
    _aufraeumen(ziel)
    fuer_ziel = [e for e in eintraege if e.get("ziel") == v["ziel"]]
    if op in ("einbetten", "metadaten"):
        if op == "einbetten" and (not fuer_ziel or fuer_ziel[-1].get("op") != "einbetten_beginn"):
            return []  # Kopie (ohne Sicherung) oder schon eingetragen
        if op == "metadaten" and fuer_ziel:
            return []
        sicherung, ende = Path(v["sicherung"]), {"op": "einbetten_ende", "ziel": v["ziel"]}
        if sicherung.exists() and not ziel.exists():  # zwischen den beiden Umbenennungen von exiftool
            so._zurueckholen(sicherung, ziel)
        elif v.get("sicherung_vorher"):
            if so._stand(ziel) != v.get("stand"):
                return [dict(v, op="eingebettet", sicherung_stand=so._stand(sicherung), stand=so._stand(ziel))]
        elif sicherung.exists() and so._gleich(sicherung, ziel):
            so._loeschen(sicherung)
        elif sicherung.exists():
            neu = dict(v, op="eingebettet", sicherung_stand=so._stand(sicherung), stand=so._stand(ziel))
            return [dict(neu, pruefsumme=so._hash(ziel)) if op == "metadaten" else neu]
        return [ende] if op == "einbetten" else []
    if any(e.get("op") == ("kopie" if op == "gerettet" else op) for e in fuer_ziel):
        return []
    if op == "xmp_ergaenzt":
        sicherung = Path(v["sicherung"])
        if not sicherung.exists():
            return []
        if not ziel.exists():
            so._zurueckholen(sicherung, ziel)
        elif so._stand(ziel) == v.get("stand"):  # noch nichts geändert, die Sicherung ist womöglich nur halb da
            so._loeschen(sicherung)
        else:
            return [dict(v, stand=so._stand(ziel))]
        return []
    if not ziel.exists():
        return []
    if op in ("sidecar", "gerettet"):  # neue Datei, womöglich nur halb geschrieben
        so._loeschen(ziel)
        return []
    quelle = Path(v["quelle"])
    if not quelle.exists():
        return [v] if op == "verschoben" else []
    if so._selbe_datei(quelle, ziel) or not so._gleich(quelle, ziel):
        return []
    if op == "verschoben":  # anderes Laufwerk: schon kopiert, das Original noch nicht gelöscht
        so._loeschen(ziel)
        return []
    return [v]


def _zurueck_nachtragen(v: dict, eintraege: list[dict]) -> list[str]:
    """Letzter Schritt eines abgebrochenen Rückgängig -> Zeilen für den Merker, wenn er schon getan war."""
    e = next((e for e in eintraege if e["nr"] == v["nr"]), None)
    if e is None:
        return []
    op, ziel = e.get("op"), Path(v["ziel"])
    zeile = str(e["nr"])
    if op == "verschoben":
        quelle = Path(e["quelle"])
        _aufraeumen(quelle)
        if quelle.exists() and not ziel.exists():
            return [zeile]
        if quelle.exists() and not so._selbe_datei(quelle, ziel) and so._gleich(quelle, ziel):
            so._loeschen(quelle)  # anderes Laufwerk: nur kopiert, der nächste Versuch beginnt von vorn
    elif op in ("kopie", "sidecar"):
        return [] if ziel.exists() else [zeile]
    elif op == "papierkorb":
        return [zeile] if ziel.exists() else []
    elif op in ("eingebettet", "xmp_ergaenzt", "einbetten_beginn") and ziel.exists():
        _aufraeumen(ziel)
        sicherung = Path(e["sicherung"])
        if sicherung.exists():
            if not so._gleich(sicherung, ziel):
                return []
            so._loeschen(sicherung)
        return [zeile, json.dumps({"ziel": e["ziel"], "stand": so._stand(ziel)}, ensure_ascii=False)]
    return []


def _geaendert(eintraege: list[dict]) -> bool:
    """Hat der Lauf etwas an Dateien geändert?"""
    offen = set()
    for e in eintraege:
        op = e.get("op")
        if op == "einbetten_beginn":
            offen.add(e.get("ziel"))
        elif op == "einbetten_ende":
            offen.discard(e.get("ziel"))
        elif op == "papierkorb":  # wird vorher eingetragen: liegt die Datei noch da, ist nichts geschehen
            if not so.vorhanden(e["ziel"]):
                return True
        elif op not in ("start", "ordner", "stand"):
            return True
    return bool(offen)


def reparieren(protokoll: Path) -> bool:
    """Protokoll eines abgebrochenen Laufs vervollständigen. Hat der Lauf nichts geändert, wird es gelöscht. Liefert False,
    wenn das gerade nicht geht (Laufwerk abgezogen); dann beim nächsten Start noch einmal."""
    protokoll = Path(protokoll)
    eintraege, v = _eintraege(protokoll), so.vorhaben_lesen(protokoll)
    if v:
        if not all(so._laufwerk_da(Path(v[k])) for k in ("ziel", "quelle", "sicherung") if v.get(k)):
            return False
        if v["op"] == "zurueck":
            if v["nr"] not in so._schon_zurueck(protokoll):
                _anhaengen(so._merkdatei(protokoll), _zurueck_nachtragen(v, eintraege))
            return True
    neu = _schritt_nachtragen(v, eintraege) if v else []
    # Stand neuer Dateien, den der Lauf erst nach dem Bild einträgt: ohne ihn löschte Rückgängig die Kopie auch dann,
    # wenn sie inzwischen bearbeitet wurde
    alle = eintraege + neu
    mit_stand = {e["ziel"] for e in alle if e.get("stand") and e.get("op") in ("kopie", "sidecar", "stand")}
    for z in dict.fromkeys(e["ziel"] for e in alle if e.get("op") in ("kopie", "sidecar") and e["ziel"] not in mit_stand):
        if stand := so._stand(Path(z)):
            neu.append({"op": "stand", "ziel": z, "stand": stand})
    jetzt = datetime.now().isoformat(timespec="seconds")
    _anhaengen(protokoll, [json.dumps(dict({k: w for k, w in e.items() if k != "nr"}, zeit=e.get("zeit") or jetzt),
                                      ensure_ascii=False) for e in neu])
    if not _geaendert(alle) and protokoll.exists() and not so._schon_zurueck(protokoll):
        for e in reversed(eintraege):
            if e.get("op") == "ordner":
                so._leeren_ordner_entfernen(Path(e["ziel"]))
        protokoll.unlink()
    try:
        protokoll.with_suffix(".sicherungen").rmdir()  # nur, wenn leer
    except OSError:
        pass
    return True


def ausgeraeumt(protokoll: Path) -> list[str]:
    """Alte Pfade der Dateien, die dieser Lauf aussortiert hat und die noch aussortiert sind."""
    zurueck = so._schon_zurueck(protokoll)
    return [e["quelle"] for e in _eintraege(Path(protokoll)) if e.get("op") in ("verschoben", "papierkorb")
            and e["nr"] not in zurueck and e.get("quelle") and so._laufwerk_da(Path(e["quelle"]))
            and not so.vorhanden(e["quelle"])]


def pfad_aenderungen(protokoll: Path, pfade: dict[int, str]) -> list[tuple[int, str, str]]:
    """Was der Index von diesem Lauf noch nicht weiß: (Bild, alter, neuer Pfad), gleicher Pfad heißt "Metadaten
    geschrieben". Der Index erfährt neue Pfade nur in Blöcken und beim Rückgängig erst am Schluss. Ohne das hielt der
    nächste Indexlauf verschobene Bilder für gelöscht: Kategorien von Hand und Personen waren weg.
    ``pfade``: Bildnummer -> Pfad im Index."""
    zurueck = so._schon_zurueck(protokoll)
    wo, erg = dict(pfade), []

    def bewegen(e: dict, von: str, nach: str) -> None:
        if e.get("bild_id") is not None and wo.get(e["bild_id"]) == von:
            wo[e["bild_id"]] = nach
            erg.append((e["bild_id"], von, nach))

    eintraege = _eintraege(Path(protokoll))
    for e in eintraege:
        if e["nr"] in zurueck:
            continue
        if e.get("op") == "verschoben":
            bewegen(e, e["quelle"], e["ziel"])
        elif e.get("op") == "eingebettet":
            bewegen(e, e["ziel"], e["ziel"])
    for e in reversed(eintraege):
        if e["nr"] not in zurueck:
            continue
        if e.get("op") == "verschoben":
            bewegen(e, e["ziel"], e["quelle"])
        elif e.get("op") in ("eingebettet", "einbetten_beginn"):
            bewegen(e, e["ziel"], e["ziel"])
    return erg
