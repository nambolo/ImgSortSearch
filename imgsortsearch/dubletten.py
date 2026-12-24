"""Dubletten finden und bereinigen.

Exakt gleich: gleiche Dateigröße und gleicher Inhalt (SHA-1). Gelesen werden nur Dateien,
deren Größe mehrfach vorkommt.

Ähnlich (verkleinert, neu komprimiert, WhatsApp-Kopie): Bildfingerabdruck (dHash, 128 Bit)
aus dem vorhandenen Vorschaubild, bestätigt über den Bildvektor aus dem Index (CLIP).
Serienbilder werden ausgeschlossen: Haben beide Bilder eine Aufnahmezeit aus der Kamera
und liegen mehr als ein paar Sekunden auseinander, sind es verschiedene Aufnahmen.

Es wird nichts gelöscht. Aussortierte Dateien wandern in einen Quarantäne-Ordner oder in den
Windows-Papierkorb. Jeder Lauf hat ein Protokoll und lässt sich rückgängig machen.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
from PIL import Image

from . import dateipruefung, modelle, papierkorb
from .datenbank import Datenbank, blob_zu_vektor
from .drossel import OHNE
from .sortieren import (MARKER, ProtokollFehler, _hash, _laufwerk_da, _sidecars, _verschieben, fehler_text,
                        ordner_anlegen, vorhanden, Vorhaben)

SCHEMA = """
CREATE TABLE IF NOT EXISTS dubletten_cache (
    bild_id INTEGER PRIMARY KEY REFERENCES bilder(id) ON DELETE CASCADE,
    groesse INTEGER, mtime REAL,
    sha1 TEXT,
    dhash TEXT
);
"""

DHASH_BITS = 128
GRENZE_SICHER = 10      # so wenige abweichende Bits: auch ohne Bildvektor dasselbe Bild
GRENZE_MIT_CLIP = 18    # mit Bildvektor-Bestätigung
CLIP_MIN = 0.93
FLACH = 4.0             # Helligkeitsstreuung, unter der ein Bild als einfarbig gilt
KEIN_HASH = "-"
SERIE_SEKUNDEN = 3
KOPIE_MUSTER = re.compile(r"(kopie|copy|\(\d+\)|[-_ ]\d{1,2}$|whatsapp|-wa\d+|bearbeitet|edited)", re.I)


def schema(db: Datenbank) -> None:
    with db.verbindung() as v:
        v.executescript(SCHEMA)


# ---------------------------------------------------------------- Fingerabdruck

def dhash(img: Image.Image) -> str:
    """128-Bit-Differenz-Hash (waagerecht + senkrecht) als Hex-Text, ``KEIN_HASH`` bei einfarbigen Bildern."""
    g = img.convert("L")
    klein = np.asarray(g.resize((32, 32), Image.Resampling.BILINEAR), dtype=np.float32)
    if klein.std() < FLACH:
        return KEIN_HASH  # fast einfarbig (schwarzes Bild, leere Seite): nur exakt vergleichen
    w = np.asarray(g.resize((9, 8), Image.Resampling.LANCZOS), dtype=np.int16)
    s = np.asarray(g.resize((8, 9), Image.Resampling.LANCZOS), dtype=np.int16)
    bits = np.concatenate([(w[:, 1:] > w[:, :-1]).ravel(), (s[1:, :] > s[:-1, :]).ravel()])
    return np.packbits(bits).tobytes().hex()


def _bits(hexe: list[str]) -> np.ndarray:
    roh = np.frombuffer(bytes.fromhex("".join(hexe)), dtype=np.uint8).reshape(len(hexe), DHASH_BITS // 8)
    return np.unpackbits(roh, axis=1).astype(np.float32)


# ---------------------------------------------------------------- Suche

class Suche:
    """Sucht im Hintergrund; ``status`` zeigt den Fortschritt für die Oberfläche."""

    def __init__(self, db: Datenbank, vorschau_pfad, stop=None):
        self.db = db
        self.vorschau_pfad = vorschau_pfad
        self.stop = stop
        self.drossel = OHNE  # Rechner schonen: setzt der Server (Pausen nach jedem Bild)
        # bekommt das Ergebnis, bevor der Status auf fertig springt: die Oberfläche holt es dann sofort ab
        self.ablegen = None
        self.status = {"laeuft": False, "phase": "", "fertig": 0, "gesamt": 0, "meldung": ""}

    def _abbruch(self) -> bool:
        return bool(self.stop and self.stop.is_set())

    def _cache(self, zeilen) -> dict[int, dict]:
        alt = {r["bild_id"]: dict(r) for r in self.db.abfrage("SELECT * FROM dubletten_cache")}
        erg = {}
        for z in zeilen:
            c = alt.get(z["id"])
            if c and c["groesse"] == z["groesse"] and abs((c["mtime"] or 0) - (z["mtime"] or 0)) <= 1:
                erg[z["id"]] = c
            else:
                erg[z["id"]] = {"bild_id": z["id"], "groesse": z["groesse"], "mtime": z["mtime"],
                                "sha1": None, "dhash": None, "neu": True}
        return erg

    def _speichern(self, eintraege: list[dict]) -> None:
        if eintraege:
            with self.db.verbindung() as v:
                # nur Bilder, die noch im Index stehen: während der Suche ausgetragene (Indexlauf, Ordner
                # entfernt, kaputte aussortiert) ließen sonst den ganzen Lauf am Fremdschlüssel scheitern
                v.executemany("INSERT OR REPLACE INTO dubletten_cache SELECT ?,?,?,?,? "
                              "WHERE EXISTS (SELECT 1 FROM bilder WHERE id=?)",
                              [(e["bild_id"], e["groesse"], e["mtime"], e["sha1"], e["dhash"], e["bild_id"])
                               for e in eintraege])

    def ausfuehren(self) -> dict:
        schema(self.db)
        st = self.status
        st.update(laeuft=True, phase="hash", fertig=0, gesamt=0, meldung="Suche gleiche Dateien ...")
        zeilen = self.db.abfrage("SELECT id, pfad, groesse, mtime, breite, hoehe, datum, datum_quelle, clip "
                                 "FROM bilder WHERE fehler IS NULL OR fehler=''")
        info = {z["id"]: z for z in zeilen}
        cache = self._cache(zeilen)

        # 1. exakt gleich: nur Dateien mit gleicher Größe lesen
        nach_groesse: dict[int, list[int]] = {}
        for z in zeilen:
            if z["groesse"]:
                nach_groesse.setdefault(z["groesse"], []).append(z["id"])
        kandidaten = [i for ids in nach_groesse.values() if len(ids) > 1 for i in ids]
        st.update(gesamt=len(kandidaten))
        geaendert = []
        for n, i in enumerate(kandidaten, 1):
            if self._abbruch():
                return self._fertig(None)
            c = cache[i]
            # Seit dem letzten Indexlauf bearbeitet (z. B. Bewertung im Explorer: gleich groß, anderer Inhalt)? Dann
            # gilt die gemerkte Prüfsumme nicht, und die neue gehört nicht zum Stand im Index: nicht merken
            anders = seitdem_geaendert(info[i])
            if anders:
                c["sha1"] = None
            if not c["sha1"]:
                try:
                    with self.drossel.arbeit(self.stop):
                        c["sha1"] = _hash(Path(info[i]["pfad"]))
                    if not anders:
                        geaendert.append(c)
                except OSError:
                    pass
            if n % 200 == 0:
                st.update(fertig=n)
                self._speichern(geaendert)
                geaendert = []
        self._speichern(geaendert)
        kanten: list[tuple[int, int, str, float]] = []
        nach_sha: dict[str, list[int]] = {}
        for i in kandidaten:
            if cache[i]["sha1"]:
                nach_sha.setdefault(cache[i]["sha1"], []).append(i)
        for ids in nach_sha.values():
            for j in ids[1:]:
                kanten.append((ids[0], j, "exakt", 0))

        # 2. Fingerabdrücke (aus der Vorschau, sonst aus der Datei)
        st.update(phase="fingerabdruck", fertig=0, gesamt=len(zeilen), meldung="Bilder werden verglichen ...")
        geaendert = []
        for n, z in enumerate(zeilen, 1):
            if self._abbruch():
                return self._fertig(None)
            c = cache[z["id"]]
            if not c["dhash"]:
                try:
                    with self.drossel.arbeit(self.stop):
                        vp = self.vorschau_pfad(z["id"])
                        if vp.exists():
                            with Image.open(vp) as img:
                                c["dhash"] = dhash(img)
                        else:
                            c["dhash"] = dhash(modelle.bild_laden(Path(z["pfad"]), max_kante=720))
                    geaendert.append(dict(c, sha1=None) if c["sha1"] and seitdem_geaendert(z) else c)
                except Exception:
                    pass
            if n % 200 == 0:
                st.update(fertig=n)
                self._speichern(geaendert)
                geaendert = []
        self._speichern(geaendert)

        mit = [z["id"] for z in zeilen if cache[z["id"]]["dhash"] not in (None, "", KEIN_HASH)]
        # Angehalten: kein halbes Ergebnis melden. Früher galt es als fertig (nur die exakten Gruppen) und
        # ersetzte das vollständige Ergebnis der letzten Suche.
        paare = self._aehnliche_paare(mit, cache, info)
        gruppen = None if paare is None else self._gruppieren(kanten + paare, info, cache)
        return self._fertig(gruppen)

    def _aehnliche_paare(self, ids, cache, info) -> list[tuple[int, int, str, float]] | None:
        """None: angehalten."""
        if len(ids) < 2:
            return []
        self.status.update(phase="vergleich", meldung="Ähnliche Bilder werden gesucht ...", fertig=0, gesamt=len(ids))
        bits = _bits([cache[i]["dhash"] for i in ids])
        anzahl = bits.sum(axis=1)
        clip = [info[i]["clip"] for i in ids]
        dim = next((len(blob_zu_vektor(c)) for c in clip if c is not None), 0)
        vek = np.zeros((len(ids), max(dim, 1)), dtype=np.float32)
        hat_clip = np.zeros(len(ids), dtype=bool)
        for k, c in enumerate(clip):
            if c is not None:
                v = blob_zu_vektor(c)
                if len(v) == dim:
                    vek[k] = v / (np.linalg.norm(v) + 1e-9)
                    hat_clip[k] = True
        seitenv = np.array([_seitenverhaeltnis(info[i]) for i in ids], dtype=np.float32)
        zeit = [_kamerazeit(info[i]) for i in ids]
        paare: list[tuple[int, int, str, float]] = []
        # Ein Block (Zeilen x alle Bilder) soll höchstens rund 150 MB je Zwischenergebnis belegen:
        # mit festen 1000 Zeilen waren es bei 180.000 Bildern über 2 GB
        block = int(max(32, min(1000, 4e7 // len(ids))))
        for a in range(0, len(ids), block):
            if self._abbruch():
                return None
            e = min(a + block, len(ids))
            # Hamming-Abstand = gesetzte Bits in a + in b - 2 * gemeinsame; nur gegen die späteren Bilder
            # (j > i), jedes Paar also einmal. Halb so viele Multiplikationen wie vorher, ein Viertel der Paare.
            abstand = anzahl[a:e, None] + anzahl[None, a:] - 2 * (bits[a:e] @ bits[a:].T)
            breite = len(ids) - a
            for k in np.flatnonzero(abstand <= GRENZE_MIT_CLIP).tolist():
                zi, sj = divmod(k, breite)
                i = a + zi
                j = a + sj
                if j <= i:
                    continue
                d = abstand[zi, sj]
                if seitenv[i] and seitenv[j] and abs(seitenv[i] - seitenv[j]) > 0.03 * max(seitenv[i], seitenv[j]):
                    continue  # anderer Ausschnitt
                if zeit[i] and zeit[j] and abs((zeit[i] - zeit[j]).total_seconds()) > SERIE_SEKUNDEN:
                    continue  # Serienbild: andere Aufnahme
                if hat_clip[i] and hat_clip[j]:
                    if float(vek[i] @ vek[j]) < CLIP_MIN:
                        continue
                elif d > GRENZE_SICHER:
                    continue
                paare.append((ids[i], ids[j], "aehnlich", float(d)))
            self.status.update(fertig=min(len(ids), a + block))
        return paare

    def _gruppieren(self, kanten, info, cache) -> list[dict] | None:
        eltern: dict[int, int] = {}

        def wurzel(x):
            while eltern.setdefault(x, x) != x:
                eltern[x] = eltern[eltern[x]]
                x = eltern[x]
            return x

        # Kamerazeiten je Gruppe: über eine Kopie ohne EXIF dürfen zwei Serienbilder
        # nicht in dieselbe Gruppe rutschen. Exakte Paare zuerst, dann die ähnlichsten.
        zeiten: dict[int, list] = {}
        for a, b, _art, _d in sorted(kanten, key=lambda k: (k[2] != "exakt", k[3])):
            ra, rb = wurzel(a), wurzel(b)
            if ra == rb:
                continue
            za = zeiten.get(ra, [t for t in [_kamerazeit(info[ra])] if t])
            zb = zeiten.get(rb, [t for t in [_kamerazeit(info[rb])] if t])
            if any(abs((x - y).total_seconds()) > SERIE_SEKUNDEN for x in za for y in zb):
                continue
            eltern[ra] = rb
            zeiten[rb] = za + zb
            zeiten.pop(ra, None)
        gruppen: dict[int, list[int]] = {}
        for x in list(eltern):
            gruppen.setdefault(wurzel(x), []).append(x)
        erg = []
        # ähnliche Fassungen werden dabei auf Bildfehler geprüft (ganze Dateien lesen): das kann dauern
        self.status.update(phase="gruppen", meldung="Gruppen werden geprüft ...", fertig=0, gesamt=len(gruppen))
        for n, ids in enumerate(gruppen.values(), 1):
            if self._abbruch():
                return None
            self.status.update(fertig=n)
            ids = [i for i in ids if vorhanden(info[i]["pfad"])]
            if len(ids) < 2:
                continue
            shas = {cache[i]["sha1"] for i in ids}
            art = "exakt" if len(shas) == 1 and None not in shas else "aehnlich"
            with self.drossel.arbeit(self.stop):
                g = gruppe_bauen(self.db, ids, art)
            if g is not None:
                erg.append(g)
        erg.sort(key=lambda g: (g["art"] != "exakt", -g["sparen"]))
        for n, g in enumerate(erg, 1):
            g["nr"] = n
        return erg

    def _fertig(self, gruppen):
        abgebrochen = gruppen is None
        erg = {"gruppen": gruppen or [], "zeit": datetime.now().isoformat(timespec="seconds"),
               "abgebrochen": abgebrochen}
        if self.ablegen:
            self.ablegen(erg)
        self.status.update(laeuft=False, phase="angehalten" if abgebrochen else "fertig",
                           meldung="Angehalten." if abgebrochen else
                           (f"{len(gruppen)} Gruppen gefunden." if gruppen else "Keine Dubletten gefunden."))
        return erg


def seitdem_geaendert(z) -> bool:
    """Hat die Datei eine andere Größe oder Änderungszeit als im Index?"""
    try:
        st = os.stat(z["pfad"])
    except OSError:
        return False
    return st.st_size != z["groesse"] or abs(st.st_mtime - (z["mtime"] or 0)) > 1


def nicht_mehr_gleich(db: Datenbank, behalten: int, weg: list[int]) -> set[int]:
    """Exakt gleiche Gruppe vor dem Aussortieren: welche von ``weg`` haben nicht mehr denselben Inhalt wie das Bild,
    das bleibt? Gelesen werden nur Dateien, wenn eine Änderungszeit nicht mehr zum Index passt."""
    ids = [behalten] + [i for i in weg if i != behalten]
    zeilen = {}
    for a in range(0, len(ids), 900):
        teil = ids[a:a + 900]
        zeilen.update({r["id"]: r for r in db.abfrage(
            f"SELECT id, pfad, groesse, mtime FROM bilder WHERE id IN ({','.join('?' * len(teil))})", teil)})
    anders = {i for i, z in zeilen.items() if seitdem_geaendert(z)}
    if not anders or behalten not in zeilen:
        return set()

    def summe(i: int) -> str | None:
        try:
            return _hash(Path(zeilen[i]["pfad"]))
        except OSError:
            return None

    soll = summe(behalten)
    erg = {i for i in anders - {behalten} if summe(i) != soll}
    if behalten in anders:  # die unveränderten sind untereinander gleich: eines vergleichen reicht
        gleich = [i for i in ids if i in zeilen and i not in anders and vorhanden(zeilen[i]["pfad"])]
        if gleich and summe(gleich[0]) != soll:
            erg |= set(gleich)
    return erg


def _seitenverhaeltnis(z) -> float:
    if not z["breite"] or not z["hoehe"]:
        return 0.0
    a, b = sorted((z["breite"], z["hoehe"]))
    return b / a


def _kamerazeit(z):
    if z["datum_quelle"] != "exif" or not z["datum"]:
        return None
    try:
        return datetime.fromisoformat(z["datum"])
    except ValueError:
        return None


# ---------------------------------------------------------------- Vorschlag

def gruppe_bauen(db: Datenbank, ids: list[int], art: str) -> dict | None:
    """Gruppe mit Vorschlag. None, wenn davon keine zwei Bilder mehr im Index stehen (z. B. Bilder-Ordner
    inzwischen entfernt)."""
    platz = ",".join("?" * len(ids))
    zeilen = [dict(r) for r in db.abfrage(
        f"SELECT id, pfad, groesse, mtime, breite, hoehe, datum, datum_quelle, kamera FROM bilder "
        f"WHERE id IN ({platz})", ids)]
    if len(zeilen) < 2:
        return None
    beschaedigt = _beschaedigt(db, zeilen, pruefen=art != "exakt")
    bilder = []
    for z in zeilen:
        p = Path(z["pfad"])
        bilder.append({"id": z["id"], "pfad": z["pfad"], "name": p.name, "ordner": str(p.parent),
                       "groesse": z["groesse"] or 0, "breite": z["breite"], "hoehe": z["hoehe"],
                       "datum": z["datum"], "datum_quelle": z["datum_quelle"], "kamera": z["kamera"] or "",
                       "geaendert": datetime.fromtimestamp(z["mtime"]).isoformat(sep=" ", timespec="seconds")
                       if z["mtime"] else None, "_mtime": z["mtime"] or 0,
                       "beschaedigt": z["id"] in beschaedigt})
    behalten, gruende = vorschlag(bilder)
    for b in bilder:
        b.pop("_mtime")
        b["behalten"] = b["id"] == behalten
    bilder.sort(key=lambda b: (not b["behalten"], b["pfad"]))
    sparen = sum(b["groesse"] for b in bilder if not b["behalten"])
    return {"art": art, "bilder": bilder, "behalten": behalten, "gruende": gruende, "sparen": sparen}


def _beschaedigt(db: Datenbank, zeilen: list[dict], pruefen: bool) -> set[int]:
    """Bilder der Gruppe, die die Dateiprüfung als kaputt/beschädigt kennt. Bei ähnlichen (nicht
    bytegleichen) Bildern werden ungeprüfte jetzt geprüft: eine Fassung mit Bitfehlern sieht im
    kleinen Vorschaubild gleich aus, darf aber nie die sein, die bleibt, während die heile Fassung
    in die Quarantäne wandert."""
    ids = [z["id"] for z in zeilen]
    try:
        befunde = {r["bild_id"]: r for r in db.abfrage(
            f"SELECT bild_id, groesse, mtime, befund FROM dateipruefung WHERE bild_id IN ({','.join('?' * len(ids))})",
            ids)}
    except sqlite3.OperationalError:  # Dateiprüfung nie benutzt: Tabelle fehlt
        befunde = {}
    erg = set()
    for z in zeilen:
        r = befunde.get(z["id"])
        if r is not None and r["groesse"] == z["groesse"] and abs((r["mtime"] or 0) - (z["mtime"] or 0)) <= 1 \
                and r["befund"] not in dateipruefung.UEBERSPRUNGEN:
            if r["befund"] in dateipruefung.BEFUNDE:
                erg.add(z["id"])
            continue
        if pruefen:
            try:
                neu = dateipruefung.pruefen(Path(z["pfad"]), "gruendlich")
            except Exception:  # Prüfung selbst gescheitert: lieber als fraglich einstufen
                neu = {"befund": "defekt"}
            if neu and neu["befund"] in dateipruefung.BEFUNDE:
                erg.add(z["id"])
    return erg


def _kopie_name(b) -> bool:
    return bool(KOPIE_MUSTER.search(Path(b["name"]).stem)) or "whatsapp" in b["ordner"].lower()


def vorschlag(bilder: list[dict]) -> tuple[int, list[str]]:
    """Welches Bild behalten? Nicht beschädigt, höchste Auflösung, Original-EXIF, größte Datei, Name ohne
    Kopie-Kennzeichen, älteste Datei, kürzester Pfad (in dieser Reihenfolge)."""
    def punkte(b):
        return (not b.get("beschaedigt"), (b["breite"] or 0) * (b["hoehe"] or 0), b["datum_quelle"] == "exif", b["groesse"],
                not _kopie_name(b), -b["_mtime"], -len(b["pfad"]))

    beste = max(bilder, key=punkte)
    andere = [b for b in bilder if b is not beste]
    gruende = []
    if not beste.get("beschaedigt") and any(b.get("beschaedigt") for b in andere):
        gruende.append("nicht beschädigt")
    px = (beste["breite"] or 0) * (beste["hoehe"] or 0)
    if any((b["breite"] or 0) * (b["hoehe"] or 0) < px for b in andere):
        gruende.append("höchste Auflösung")
    if beste["datum_quelle"] == "exif" and any(b["datum_quelle"] != "exif" for b in andere):
        gruende.append("Aufnahmedaten der Kamera")
    if any(b["groesse"] < beste["groesse"] for b in andere):
        gruende.append("größte Datei")
    if not _kopie_name(beste) and any(_kopie_name(b) for b in andere):
        gruende.append("Name ohne Kopie-Kennzeichen")
    if any(b["_mtime"] > beste["_mtime"] for b in andere):
        gruende.append("älteste Datei")
    return beste["id"], gruende or ["kürzester Pfad"]


# ---------------------------------------------------------------- Bereinigen

# Windows erlaubt 259 Zeichen je Pfad; etwas Luft für XMP-Dateien daneben und die Zwischendatei beim Kopieren
MAX_PFAD = 230 if sys.platform == "win32" else 0


def _quarantaene_ziel(quarantaene: Path, lauf: str, pfad: Path) -> Path:
    """Ursprüngliche Ordnerstruktur nachbauen: D:\\Fotos\\a.jpg -> <Q>\\<lauf>\\D\\Fotos\\a.jpg"""
    laufwerk, rest = os.path.splitdrive(str(pfad))
    teile = [t for t in Path(rest).parts if t not in ("\\", "/")]
    kopf = laufwerk.replace(":", "").strip("\\/").replace("\\", "_") or "_"
    ziel = quarantaene / lauf / kopf / Path(*teile)
    if MAX_PFAD and len(str(ziel)) > MAX_PFAD:
        # Windows lehnt Pfade ab 260 Zeichen ab: tief liegende Dateien ließen sich sonst nie aussortieren.
        # Kurzer Ordner statt der nachgebauten Struktur; den alten Platz kennt das Protokoll.
        kennung = hashlib.sha1(str(pfad.parent).encode("utf-8", "replace")).hexdigest()[:8]
        ziel = quarantaene / lauf / "lange-pfade" / kennung / pfad.name
        zu_viel = len(str(ziel)) - MAX_PFAD
        if zu_viel > 0:
            # Prüfsumme des vollen Namens: gekürzte Namen (auch "…_2") bleiben verschieden
            eigen = hashlib.sha1(pfad.name.encode("utf-8", "replace")).hexdigest()[:6]
            ziel = ziel.with_name(f"{pfad.stem[:max(8, len(pfad.stem) - zu_viel - 7)].rstrip(' .')}-{eigen}{pfad.suffix}")
    return ziel


def bereinigen(db: Datenbank, weg_ids: list[int], behalten_ids: set[int], art: str, quarantaene: Path,
               protokoll_ordner: Path, name: str = "dubletten", protokoll_angelegt=None,
               abbrechen=None) -> dict:
    """Dateien in Quarantäne oder Papierkorb legen. Ein Bild, das zum Behalten markiert ist,
    wird nie angefasst. Liefert Protokolldatei, verschobene Bild-ids und Fehler.
    ``name``: Anfang des Protokollnamens; bei anderen als Dubletten auch Anfang des Quarantäne-Unterordners.
    ``protokoll_angelegt(datei)``: gleich zu Beginn, damit auch ein abgebrochener Lauf (Fenster zu) unter den
    bisherigen Läufen steht und sich rückgängig machen lässt.
    ``abbrechen``: Programmende, nach der aktuellen Datei aufhören (der Rest bleibt liegen)."""
    if art not in ("quarantaene", "papierkorb"):
        raise ValueError("Unbekanntes Ziel")
    if art == "papierkorb" and not papierkorb.verfuegbar():
        raise ValueError("Den Papierkorb gibt es nur unter Windows. Bitte den Quarantäne-Ordner wählen.")
    weg_ids = [i for i in dict.fromkeys(int(x) for x in weg_ids) if i not in behalten_ids]
    if not weg_ids:
        raise ValueError("Keine Dateien zum Aussortieren gewählt.")
    pfade = {}
    for a in range(0, len(weg_ids), 900):  # in Blöcken: SQLite unter Windows nimmt höchstens 32766 Werte je Abfrage
        teil = weg_ids[a:a + 900]
        pfade.update({r["id"]: Path(r["pfad"]) for r in db.abfrage(
            f"SELECT id, pfad FROM bilder WHERE id IN ({','.join('?' * len(teil))})", teil)})
    # Dieselbe Datei über zwei Wege im Index (Verknüpfung, Junction, zweimal eingetragener Ordner):
    # die "Kopie" ist in Wahrheit das behaltene Bild selbst und darf nicht weg
    behalten_dateien = set()
    behalten_liste = list(behalten_ids)
    for a in range(0, len(behalten_liste), 900):
        teil = behalten_liste[a:a + 900]
        for r in db.abfrage(f"SELECT pfad FROM bilder WHERE id IN ({','.join('?' * len(teil))})", teil):
            k = _datei_kennung(Path(r["pfad"]))
            if k:
                behalten_dateien.add(k)
    protokoll_ordner.mkdir(parents=True, exist_ok=True)
    # eigener Name je Lauf, auch bei zwei Läufen in derselben Sekunde: sonst landen beide im selben
    # Protokoll (Rückgängig nimmt beide zurück) und im selben Quarantäne-Ordner
    basis = ("" if name == "dubletten" else f"{name}-") + f"{datetime.now():%Y%m%d-%H%M%S}"
    lauf, n = basis, 1
    def prot_name(x):
        return f"dubletten-{x}.jsonl" if name == "dubletten" else f"{x}.jsonl"

    while (protokoll_ordner / prot_name(lauf)).exists() or (quarantaene / lauf).exists():
        n += 1
        lauf = f"{basis}_{n}"
    prot_datei = protokoll_ordner / prot_name(lauf)
    erledigt, fehler, bytes_ = [], [], 0
    lauf_ordner = quarantaene / lauf
    angelegt: list[Path] = []
    prot = open(prot_datei, "a", encoding="utf-8")
    vorhaben = None
    try:
        vorhaben = Vorhaben(prot_datei)

        def schreibe(e):
            e["zeit"] = datetime.now().isoformat(timespec="seconds")
            if e["op"] == "ordner":
                angelegt.append(Path(e["ziel"]))
            try:
                prot.write(json.dumps(e, ensure_ascii=False) + "\n")
                prot.flush()
            except OSError as ex:
                raise ProtokollFehler(f"Protokoll nicht schreibbar, angehalten ({fehler_text(ex)})") from ex

        def verschieben(q: Path, z: Path):
            vorhaben.setzen(op="verschoben", quelle=str(q), ziel=str(z))
            _verschieben(q, z)  # über Laufwerke: nie eine halbe Datei unter dem Zielnamen
            try:
                schreibe({"op": "verschoben", "quelle": str(q), "ziel": str(z)})
            except ProtokollFehler:  # Platte voll: ohne Eintrag ließe es sich nicht rückgängig machen
                _verschieben(z, q)
                raise

        schreibe({"op": "start", "ordner_protokolliert": True})
        if protokoll_angelegt:
            protokoll_angelegt(str(prot_datei))

        for i in weg_ids:
            if abbrechen and abbrechen():
                fehler.append("Angehalten (Programm beendet), der Rest bleibt liegen.")
                break
            p = pfade.get(i)
            try:
                fehlt = p is None or not p.exists()
            except OSError as ex:  # kein Zugriff, Lesefehler der Platte: nur diese Datei auslassen
                fehler.append(f"{p}: {fehler_text(ex, p)}")
                continue
            if fehlt:
                fehler.append(f"Nicht gefunden: {p or i}")
                continue
            if _datei_kennung(p) in behalten_dateien:
                fehler.append(f"Ist dieselbe Datei wie das behaltene Bild (Verknüpfung), bleibt liegen: {p}")
                continue
            try:
                groesse = p.stat().st_size
                begleiter = _sidecars(p)
                if art == "papierkorb":
                    # vorher eintragen: aus dem Papierkorb kommt sie sonst nur über den Explorer zurück. Klappt das
                    # Hineinlegen nicht, liegt die Datei noch da, und Rückgängig überspringt sie
                    schreibe({"op": "papierkorb", "quelle": str(p), "ziel": str(p)})
                    papierkorb.hineinlegen(p)
                    erledigt.append(i)  # Bild ist weg: zählt, auch wenn eine XMP-Datei danach scheitert
                    bytes_ += groesse
                    for x in begleiter:
                        try:
                            schreibe({"op": "papierkorb", "quelle": str(x), "ziel": str(x)})  # vorher, wie beim Bild
                            papierkorb.hineinlegen(x)
                        except ProtokollFehler:
                            raise
                        except OSError as ex:
                            fehler.append(f"{x}: {fehler_text(ex, x)}")
                else:
                    ziel = _quarantaene_ziel(quarantaene, lauf, p)
                    k = 1
                    while ziel.exists():  # nie eine Datei in der Quarantäne überschreiben
                        k += 1
                        ziel = _quarantaene_ziel(quarantaene, lauf, p.with_name(f"{p.stem}_{k}{p.suffix}"))
                    if not lauf_ordner.exists():
                        ordner_anlegen(lauf_ordner, schreibe)
                        # Kennung: auch nach einem Wechsel des Quarantäne-Ordners liest der Indexlauf
                        # die aussortierten Dateien nicht wieder ein (z. B. Quarantäne in einem Bilder-Ordner)
                        (lauf_ordner / MARKER).write_text("Von ImgSortSearch aussortiert.\n", encoding="utf-8")
                    ordner_anlegen(ziel.parent, schreibe)
                    verschieben(p, ziel)
                    erledigt.append(i)
                    bytes_ += groesse
                    for x in begleiter:
                        x_ziel = ziel.parent / (ziel.name + x.name[len(p.name):]
                                                if x.name.startswith(p.name) else x.name)
                        if x_ziel.exists():
                            fehler.append(f"XMP-Datei bleibt liegen (Name in der Quarantäne belegt): {x}")
                            continue
                        try:
                            verschieben(x, x_ziel)
                        except ProtokollFehler:
                            raise
                        except OSError as ex:
                            fehler.append(f"{x}: {fehler_text(ex, x)}")
            except ProtokollFehler as ex:
                fehler.insert(0, f"{p}: {ex}")
                break
            except Exception as ex:
                fehler.append(f"{p}: {fehler_text(ex, p)}")
    finally:
        try:
            prot.close()
        except OSError:  # Platte voll: steht schon in den Fehlern
            pass
        if vorhaben:
            vorhaben.schliessen()
    if not erledigt:
        prot_datei.unlink(missing_ok=True)
        # auch die für diesen Lauf angelegten, leer gebliebenen Quarantäne-Ordner wieder entfernen
        for o in reversed(angelegt):
            try:
                if all(x.name == MARKER for x in o.iterdir()):
                    (o / MARKER).unlink(missing_ok=True)
                    o.rmdir()
            except OSError:
                pass
    vorhaben.fertig()
    return {"protokoll": str(prot_datei) if erledigt else None, "erledigt": erledigt, "bytes": bytes_,
            "fehler": fehler[:100], "fehler_anzahl": len(fehler)}


def _datei_kennung(p: Path) -> tuple[int, int] | None:
    """Laufwerk und Dateinummer: gleich, wenn zwei Pfade auf dieselbe Datei zeigen."""
    try:
        st = os.stat(p)
    except OSError:
        return None
    return (st.st_dev, st.st_ino) if st.st_ino else None


# ---------------------------------------------------------------- Ergebnis merken

def ergebnis_speichern(datei: Path, erg: dict | None) -> None:
    """Letztes Suchergebnis aufheben, damit nach einem Neustart nicht neu gesucht werden muss."""
    info = _info_datei(datei)
    if not erg:
        Path(datei).unlink(missing_ok=True)
        info.unlink(missing_ok=True)
        return
    tmp = Path(datei).with_suffix(".tmp")
    tmp.write_text(json.dumps(erg, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, datei)
    tmp.write_text(json.dumps(zusammenfassung(erg), ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, info)


def _info_datei(datei: Path) -> Path:
    return Path(datei).with_name(Path(datei).stem + "-info.json")


def zusammenfassung(erg: dict | None) -> dict | None:
    """Nur die Zahlen, ohne die Gruppen: so muss die Oberfläche beim Öffnen nicht alles laden."""
    if not erg:
        return None
    gruppen = erg.get("gruppen") or []
    return {"zeit": erg.get("zeit"), "abgebrochen": erg.get("abgebrochen", False),
            "zurueckgelegt": erg.get("zurueckgelegt", False),
            "gespeichert": erg.get("gespeichert", False), "anzahl": len(gruppen),
            "exakt": sum(1 for g in gruppen if g.get("art") == "exakt"),
            "sparen": sum(g.get("sparen", 0) for g in gruppen)}


def gespeicherte_zusammenfassung(datei: Path) -> dict | None:
    """Zahlen des gespeicherten Ergebnisses, ohne die große Datei zu lesen und zu prüfen."""
    try:
        z = json.loads(_info_datei(datei).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        if not Path(datei).is_file():
            return None
        z = {"zeit": datetime.fromtimestamp(Path(datei).stat().st_mtime).isoformat(timespec="seconds"),
             "anzahl": None}
    return dict(z, gespeichert=True, ungeprueft=True)


def ergebnis_laden(datei: Path, db: Datenbank) -> dict | None:
    """Gespeichertes Ergebnis lesen und an den heutigen Stand anpassen: Bilder, die nicht mehr im Index
    oder nicht mehr auf der Platte sind, fallen heraus; Gruppen mit weniger als zwei Bildern auch.
    Hat sich eine Gruppe verändert, wird der Vorschlag (welches Bild bleibt) neu berechnet."""
    try:
        erg = json.loads(Path(datei).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    gruppen = erg.get("gruppen") or []
    alle = [b["id"] for g in gruppen for b in g["bilder"]]
    pfade = {}
    for a in range(0, len(alle), 900):
        teil = alle[a:a + 900]
        pfade.update({r["id"]: r["pfad"] for r in db.abfrage(
            f"SELECT id, pfad FROM bilder WHERE id IN ({','.join('?' * len(teil))})", teil)})
    neu = []
    for g in gruppen:
        ids = [b["id"] for b in g["bilder"]
               if b["id"] in pfade and pfade[b["id"]] == b["pfad"]
               # externe Platte beim Start nicht angesteckt: die Bilder sind nicht weg, ihre Gruppen behalten
               and (vorhanden(b["pfad"]) or not _laufwerk_da(Path(b["pfad"])))]
        if len(ids) < 2:
            continue
        if len(ids) != len(g["bilder"]):
            neue = gruppe_bauen(db, ids, g["art"])
            if neue is None:
                continue
            g = dict(neue, nr=g["nr"])
        neu.append(g)
    erg["gruppen"] = neu
    erg["gespeichert"] = True
    return erg


def seit_dem_index_anders(db: Datenbank, erg: dict) -> tuple[set[int], dict[int, str]]:
    """Was ein Indexlauf seit der Suche geändert hat: Bilder, die nicht mehr im Index stehen (im Explorer gelöscht,
    Ordner entfernt), und neue Pfade (im Explorer verschoben). Die Nummer eines gelöschten Bildes vergibt SQLite neu:
    nur bei gleicher Größe, gleichen Maßen und gleichem Datum ist es noch dasselbe Bild."""
    bilder = {b["id"]: b for g in erg.get("gruppen") or [] for b in g["bilder"]}
    ids, weg, umzug = list(bilder), set(), {}
    for a in range(0, len(ids), 900):
        teil = ids[a:a + 900]
        zeilen = {r["id"]: r for r in db.abfrage(
            f"SELECT id, pfad, groesse, breite, hoehe, datum FROM bilder WHERE id IN ({','.join('?' * len(teil))})", teil)}
        for i in teil:
            r, b = zeilen.get(i), bilder[i]
            if r is None:
                weg.add(i)
            elif r["pfad"] != b["pfad"]:
                if (r["groesse"] or 0) == b["groesse"] and all(r[k] == b[k] for k in ("breite", "hoehe", "datum")):
                    umzug[i] = r["pfad"]
                else:
                    weg.add(i)
    return weg, umzug


def pfade_auffrischen(db: Datenbank, erg: dict) -> None:
    """Wurde während der Suche sortiert, stehen im Ergebnis noch alte Pfade: an den Index anpassen (gleiche
    Nummer und Größe). Sonst hieße es beim Bereinigen „Das Bild zum Behalten ist nicht mehr da“."""
    bilder = [b for g in erg.get("gruppen") or [] for b in g["bilder"]]
    for a in range(0, len(bilder), 900):
        teil = bilder[a:a + 900]
        zeilen = {r["id"]: r for r in db.abfrage(
            f"SELECT id, pfad, groesse FROM bilder WHERE id IN ({','.join('?' * len(teil))})", [b["id"] for b in teil])}
        for b in teil:
            r = zeilen.get(b["id"])
            if r and r["pfad"] != b["pfad"] and r["groesse"] == b["groesse"]:
                p = Path(r["pfad"])
                b.update(pfad=r["pfad"], name=p.name, ordner=str(p.parent))
