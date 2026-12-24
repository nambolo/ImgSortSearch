"""Arbeit / Privat bestimmen: aus Themen (Bildinhalt), Uhrzeit und eigenen Regeln.

Themen sind kurze Beschreibungen wie "Whiteboard" oder "Familie". Das
Bildmodell (CLIP) schätzt, wie gut jedes Thema zu einem Bild passt. In der
Oberfläche legt man fest, welche Themen für Arbeit und welche für Privat
sprechen. Weil dafür nur die gespeicherten Bildvektoren gebraucht werden,
lässt sich nach jeder Änderung sofort neu einordnen, ohne neu zu analysieren.
"""
from __future__ import annotations

import math
import re
from datetime import datetime, time
from pathlib import Path

import numpy as np

from .datenbank import normalisiere
from .modelle import softmax

UNKLAR = "Unklar"


def haupt_kategorien(e: dict) -> list[str]:
    """Kategorien, von denen jedes Bild genau eine bekommt (z. B. Arbeit, Privat). Sie bestimmen den Zielordner."""
    return [k["name"] for k in e.get("kategorien", []) if not k.get("zusatz")]


def zusatz_kategorien(e: dict) -> list[str]:
    """Kategorien, die ein Bild zusätzlich haben kann, beliebig viele (z. B. Natur, Familie)."""
    return [k["name"] for k in e.get("kategorien", []) if k.get("zusatz")]

def thema_prompt(t: dict) -> str:
    # nur Leerzeichen in der Beschreibung heißt: keine
    return f"ein Foto: {t['prompt'] if (t.get('prompt') or '').strip() else t['name']}"


class Themen:
    """Themenliste mit Textvektoren."""

    def __init__(self, themen: list[dict], vektoren: np.ndarray):
        self.themen = themen
        self.vektoren = vektoren  # T x D
        self.kategorie = np.array([t.get("kategorie") or "" for t in themen])

    def wahrscheinlichkeiten(self, bild_vek: np.ndarray) -> np.ndarray:
        """N x T, jede Zeile summiert sich zu 1."""
        if bild_vek.ndim == 1:
            bild_vek = bild_vek[None, :]
        return softmax(bild_vek @ self.vektoren.T)

    def auswerten(self, bild_vek: np.ndarray, tag_schwelle: float = 0.15, max_tags: int = 3) -> list[dict]:
        p = self.wahrscheinlichkeiten(bild_vek)
        kats = sorted(set(self.kategorie) - {""})
        summen = {k: p[:, self.kategorie == k].sum(axis=1) for k in kats}
        ordnung, dabei = self.schlagwoerter(p, tag_schwelle, max_tags)
        erg = []
        for i in range(len(p)):
            tags = [self.themen[j]["name"] for j in ordnung[i][dabei[i]]]
            erg.append({"kategorien": {k: float(summen[k][i]) for k in kats}, "tags": tags,
                        "top": self.themen[ordnung[i, 0]]["name"]})
        return erg

    @staticmethod
    def schlagwoerter(p: np.ndarray, tag_schwelle: float = 0.15, max_tags: int = 3) -> tuple[np.ndarray, np.ndarray]:
        """Welche Themen ein Bild als Schlagwort bekommt: (Themen-Nummern, Maske), je N x max_tags, wahrscheinlichstes
        zuerst. Das wahrscheinlichste zählt immer, weitere ab ``tag_schwelle``."""
        ordnung = np.argsort(-p, axis=1)[:, :max_tags]
        dabei = np.take_along_axis(p, ordnung, axis=1) >= tag_schwelle
        dabei[:, 0] = True
        return ordnung, dabei


# ------------------------------------------------------------------ Regeln

def abstand_m(lat1, lon1, lat2, lon2) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def _enthaelt(text, liste) -> bool:
    """Groß-/Kleinschreibung und Umlaute egal: der Suchtext ist schon vereinfacht ("Müller" steht dort als
    "muller"), ein Begriff mit Umlaut traf deshalb nie. Ein einzelner Begriff statt einer Liste
    ("iPhone") wurde Buchstabe für Buchstabe geprüft und traf so fast jedes Bild."""
    if isinstance(liste, str):
        liste = [liste]
    text = normalisiere(text or "")
    return any(normalisiere(str(s)) in text for s in liste if str(s).strip())


def _datum(zeile) -> datetime | None:
    if not zeile.get("datum") or zeile.get("datum_quelle") == "dateidatum":
        return None  # Dateidatum ist für Zeitregeln zu unzuverlässig
    try:
        return datetime.fromisoformat(zeile["datum"])
    except ValueError:
        return None


def _uhrzeit_bekannt(dt: datetime) -> bool:
    """Genau 00:00:00 heißt: nur der Tag ist bekannt (WhatsApp "IMG-20230514-WA0001.jpg", eingescannte Fotos)."""
    return dt.time() != time(0, 0)


def _im_zeitfenster(t: time, von: time, bis: time) -> bool:
    """Auch Fenster über Mitternacht (Nachtschicht 22:00-06:00)."""
    return von <= t <= bis if von <= bis else (t >= von or t <= bis)


def _uhrzeit(text: str) -> time:
    """"08:00", auch "8:00", "8" oder "8.30" (so schreibt man es in der Konfigurationsdatei gern)."""
    teile = [int(t) for t in text.strip().replace(".", ":").split(":")]
    if teile[0] == 24 and not any(teile[1:]):  # "18:00-24:00": bis zum Ende des Tages
        return time.max
    return time(*teile)


def in_arbeitszeit(dt: datetime, az: dict) -> bool:
    # "8:00" (Konfigurationsdatei) lehnte time.fromisoformat ab und brach damit das Einordnen aller Bilder ab
    von, bis = _uhrzeit(az.get("von") or "07:30"), _uhrzeit(az.get("bis") or "17:30")
    tag = dt.isoweekday()
    if von > bis and dt.time() <= bis:  # Nachtschicht nach Mitternacht zählt zum Vortag
        tag = tag - 1 or 7
    if tag not in az.get("wochentage", [1, 2, 3, 4, 5]):
        return False
    return _im_zeitfenster(dt.time(), von, bis)


def regel_trifft(regel: dict, z: dict) -> bool:
    """Alle Bedingungen einer Regel müssen erfüllt sein. ``z`` ist eine Bildzeile (dict).
    Eine fehlerhaft eingetragene Regel (Uhrzeit "8-17", Ort ohne "lat") trifft nie, statt das Einordnen
    aller Bilder und damit den ganzen Indexlauf abzubrechen."""
    try:
        return _regel_trifft(regel, z)
    except (ValueError, TypeError, KeyError, AttributeError):
        return False


def _regel_trifft(regel: dict, z: dict) -> bool:
    n = 0
    if "kamera_enthaelt" in regel:
        n += 1
        # auch der Kurzname, wie ihn die Oberfläche zeigt ("iPhone15"): in den Metadaten steht "iPhone 15"
        if not _enthaelt(f"{z.get('hersteller') or ''} {z.get('modell') or ''} {z.get('kamera') or ''}",
                         regel["kamera_enthaelt"]):
            return False
    if "pfad_enthaelt" in regel:
        n += 1
        # "Projekte/2023" trifft auch "Projekte\\2023": in der Einstellungsdatei müsste man \\ doppelt schreiben
        gesucht = regel["pfad_enthaelt"]
        gesucht = [gesucht] if isinstance(gesucht, str) else gesucht
        if not _enthaelt((z.get("pfad") or "").replace("\\", "/"), [str(s).replace("\\", "/") for s in gesucht]):
            return False
    if "dateiname_regex" in regel:
        n += 1
        try:
            if not re.search(regel["dateiname_regex"], Path(z.get("pfad") or "").name):
                return False
        except re.error:  # Tippfehler in der Regel soll nicht das Einordnen aller Bilder abbrechen
            return False
    if "gps" in regel:
        n += 1
        orte = regel["gps"] if isinstance(regel["gps"], list) else [regel["gps"]]
        if z.get("gps_lat") is None or not any(
                abstand_m(z["gps_lat"], z["gps_lon"], o["lat"], o["lon"]) <= o.get("radius_m", 300) for o in orte):
            return False
    if "wochentage" in regel or "uhrzeit" in regel:
        dt = _datum(z)
        if dt is None:
            return False
        tag = dt.isoweekday()
        if "uhrzeit" in regel:
            n += 1
            von, bis = (_uhrzeit(s) for s in regel["uhrzeit"].replace("–", "-").split("-"))
            if von > bis and dt.time() <= bis:  # "Freitag 22:00-06:00": Samstag früh gehört noch dazu (wie Arbeitszeit)
                tag = tag - 1 or 7
            if not _uhrzeit_bekannt(dt) or not _im_zeitfenster(dt.time(), von, bis):
                return False
        if "wochentage" in regel:
            n += 1
            if tag not in regel["wochentage"]:
                return False
    if "mit_gesichtern" in regel:
        n += 1
        if (int(z.get("anzahl_gesichter") or 0) > 0) != bool(regel["mit_gesichtern"]):
            return False
    if "beschreibung_enthaelt" in regel:
        n += 1
        if not _enthaelt(z.get("suchtext"), regel["beschreibung_enthaelt"]):
            return False
    return n > 0


def einordnen(z: dict, inhalt: dict | None, e: dict) -> dict:
    """Bewertet ein Bild und wählt die Kategorie mit den meisten Punkten.

    ``z``: Bildzeile, ``inhalt``: Ergebnis von ``Themen.auswerten``, ``e``: Einstellungen."""
    # Zusatzkategorien (z. B. Natur) schließen andere nicht aus und laufen nicht in diesen Wettbewerb
    namen = [k["name"] for k in e.get("kategorien", []) if not k.get("zusatz")]
    punkte = {k: 0.0 for k in namen}
    gruende = []

    if inhalt and e["inhalt"].get("aktiv", True):
        gewicht = float(e["inhalt"].get("gewicht", 3))
        werte = {k: v for k, v in inhalt.get("kategorien", {}).items() if k in punkte}
        if werte:
            # nur der Vorsprung des Inhalts zählt: ein Bild, das zu allem ein bisschen passt, sagt wenig
            # (bei nur einer Hauptkategorie gegen eine gedachte leere zweite, sonst wäre der Vorsprung immer 0)
            mittel = sum(werte.values()) / max(2, len(punkte))
            for k, v in werte.items():
                g = gewicht * max(0.0, v - mittel)
                if g >= 0.05:
                    punkte[k] += g
                    gruende.append(f"Inhalt {', '.join(inhalt['tags'])} (+{g:.1f} {k})")

    az = e["arbeitszeit"]
    dt = _datum(z)
    try:
        arbeit = in_arbeitszeit(dt, az) if az.get("aktiv", True) and dt is not None else None
    except (ValueError, TypeError, AttributeError):  # unlesbare Arbeitszeit: zählt nicht, bricht aber nichts ab
        arbeit = None
    if arbeit is not None and not _uhrzeit_bekannt(dt):
        # Nur der Tag steht fest: an einem freien Tag ist es Freizeit, an einem Arbeitstag weiß man es nicht. Früher
        # zählte Mitternacht, und jedes WhatsApp-Bild von einem Arbeitstag bekam Punkte für Privat
        arbeit = None if dt.isoweekday() in az.get("wochentage", [1, 2, 3, 4, 5]) else False
    if arbeit is not None:
        if arbeit:
            k, g, wort = az.get("kategorie", "Arbeit"), float(az.get("gewicht", 1.5)), "Arbeitszeit"
        else:
            k, g, wort = az.get("kategorie_freizeit", "Privat"), float(az.get("gewicht_freizeit", 1.0)), "Freizeit"
        if k in punkte and g:
            punkte[k] += g
            zeit = f"{dt:%d.%m. %H:%M}" if _uhrzeit_bekannt(dt) else f"{dt:%d.%m.}"
            gruende.append(f"{wort} {zeit} (+{g:g} {k})")

    for regel in e.get("regeln", []):
        try:
            if regel.get("kategorie") not in punkte or not regel_trifft(regel, z):
                continue
            g = float(regel.get("gewicht", 1))
        except (ValueError, TypeError):  # "gewicht": "viel": die Regel zählt nicht, bricht aber nichts ab
            continue
        if math.isfinite(g):
            punkte[regel["kategorie"]] += g
            gruende.append(f"{regel.get('name', 'Regel')} (+{g:g} {regel['kategorie']})")

    schwelle = float(e.get("schwelle", 1.5))
    rang = sorted(punkte.items(), key=lambda kv: kv[1], reverse=True)
    if not rang:
        return {"kategorie": UNKLAR, "sicherheit": 0.0, "gruende": "keine Kategorien angelegt"}
    vorsprung = rang[0][1] - (rang[1][1] if len(rang) > 1 else 0.0)
    if vorsprung < schwelle or vorsprung <= 0:  # Schwelle 0: Gleichstand bleibt unklar (und teilt nicht durch 0)
        kat, sicherheit = UNKLAR, 0.0
    else:
        kat, sicherheit = rang[0][0], min(1.0, vorsprung / (2 * schwelle)) if schwelle > 0 else 1.0
    return {"kategorie": kat, "sicherheit": round(sicherheit, 2), "gruende": " | ".join(gruende)}
