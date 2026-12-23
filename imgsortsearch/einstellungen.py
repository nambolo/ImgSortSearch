"""Einstellungen und Datenordner.

Alles (Datenbank, Vorschaubilder, Modelle, Protokolle) liegt in einem Ordner.
Standard: ``daten`` neben dem Programm. Über die Umgebungsvariable
``IMGSORTSEARCH_HOME`` lässt er sich verlegen (das Startskript setzt sie).
"""
from __future__ import annotations

import copy
import json
import logging
import math
import os
import shutil
import threading
import time
from pathlib import Path

from .themen_standard import STANDARD_KATEGORIEN, STANDARD_THEMEN

log = logging.getLogger(__name__)

PROGRAMM_ORDNER = Path(__file__).resolve().parent.parent

STANDARD = {
    "quellen": [],                       # Ordner mit dem Bilder-Backup
    "videos": False,
    "kategorien": STANDARD_KATEGORIEN,
    "arbeitszeit": {
        "aktiv": True,
        "kategorie": "Arbeit",           # Kategorie für Bilder in der Arbeitszeit
        "kategorie_freizeit": "Privat",  # und außerhalb
        "wochentage": [1, 2, 3, 4, 5],   # 1 = Montag
        "von": "07:30",
        "bis": "17:30",
        "gewicht": 1.5,
        "gewicht_freizeit": 1.0,
    },
    "inhalt": {
        "aktiv": True,
        "gewicht": 3.0,                  # Punkte für das Urteil der Bildanalyse (mal Sicherheit)
    },
    "themen": STANDARD_THEMEN,
    "schwelle": 1.5,                     # nötiger Punktevorsprung, sonst "Unklar"
    "regeln": [],                        # zusätzliche Regeln (Kamera, GPS, Ordner ...)
    "ocr": {
        "modus": "text_bilder",          # aus | text_bilder | alle
        "backend": "auto",               # auto | windows | rapidocr
        "sprache": "de",
    },
    "beschreibung": {
        "aktiv": True,
        "modell": "Salesforce/blip-image-captioning-base",
        "uebersetzer": "Helsinki-NLP/opus-mt-en-de",   # leer = englisch lassen
        # Ausführliche Beschreibungen (mehrere Sätze). Aus: das Modell wird erst geladen, wenn man es einschaltet.
        "ausfuehrlich": {
            "aktiv": False,
            "modell": "microsoft/Florence-2-large",     # oder microsoft/Florence-2-base (ca. 3x schneller)
            "stufe": "sehr_detailliert",                # detailliert (2-3 Sätze) | sehr_detailliert (Absatz)
            "genauigkeit": "auto",                      # auto (Grafikkarte: halbe) | fp16 | fp32
            "strahlen": 3,                              # Suchbreite beim Formulieren: 1 = schneller, 3 = besser
            "stapel": 2,
            "such_strenge": 3.0,                        # Bedeutungssuche: so weit über dem Durchschnitt (Std.-Abw.)
        },
    },
    "gesichter": {"aktiv": True, "min_groesse": 40},  # Schwellen: siehe personen.STANDARD (überschreibbar)
    "clip": {
        "modell": "xlm-roberta-base-ViT-B-32",
        "pretrained": "laion5b_s13b_b90k",
        "stapel": 16,
    },
    "sortieren": {
        "ziel": "",
        "modus": "kopieren",             # kopieren | verschieben | nur_taggen
        "umbenennen": False,
        "name": "{datum:%Y-%m-%d_%H%M%S}_{kategorie}_{kamera}",
        "ordner": "{kategorie}/{datum:%Y}/{datum:%Y-%m}",
        "tags": "sidecar",               # sidecar | einbetten | keine
        "schlagwoerter": True,           # Kategorie, Themen, Personen als Schlagwörter schreiben
        "beschreibung": "beste",         # beste (ausführlich, sonst kurz) | kurz | keine
        "beschreibung_ueberschreiben": False,  # fremde Beschreibungen im Bild (z. B. von Hand) ersetzen
    },
    "fruehere_ziele": [],                # Zielordner von früher (führt das Programm selbst): dort liegen Bilder aus dem Index
    "dubletten": {
        "ziel": "quarantaene",           # quarantaene | papierkorb
        "quarantaene": "",               # leer = Ordner "dubletten-quarantaene" im Datenordner
    },
    "karte": {
        "online": False,                 # Kartenkacheln von OpenStreetMap laden (braucht Internet)
        "detail": True,                  # kleine Karte in der Detailansicht
        "kachel_url": "https://tile.openstreetmap.org/{z}/{x}/{y}.png",
    },
    "beschleunigung": "auto",            # auto | cuda | directml | xpu | cpu
    # Rechner schonen: niedrige Priorität, weniger Threads, Pausen (leicht ~75 %, stark ~50 %); siehe drossel.py
    "drosselung": {"aktiv": True, "stufe": "leicht"},
    "port": 8765,
}


def daten_ordner() -> Path:
    pfad = Path(os.environ.get("IMGSORTSEARCH_HOME") or (PROGRAMM_ORDNER / "daten"))
    pfad.mkdir(parents=True, exist_ok=True)
    return pfad


# Listen, deren Einträge das Programm ohne weitere Prüfung benutzt
_LISTEN = {
    "quellen": lambda x: isinstance(x, str) and bool(x.strip()),
    "fruehere_ziele": lambda x: isinstance(x, str) and bool(x.strip()),
    "themen": lambda x: isinstance(x, dict) and isinstance(x.get("name"), str) and bool(x["name"].strip()),
    "kategorien": lambda x: isinstance(x, dict) and isinstance(x.get("name"), str) and bool(x["name"].strip()),
    "regeln": lambda x: isinstance(x, dict),
    "arbeitszeit.wochentage": lambda x: isinstance(x, int),
}


def _endlich(wert) -> bool:
    if isinstance(wert, float):
        return math.isfinite(wert)
    if isinstance(wert, dict):
        return all(_endlich(x) for x in wert.values())
    return all(_endlich(x) for x in wert) if isinstance(wert, list) else True


def _passt(name: str, bisher, neu) -> bool:
    """Hat der neue Wert dieselbe Art wie der bisherige? Ein Text, wo eine Gruppe oder Zahl stehen muss, oder
    ein leerer Wert (null) ließ sonst nach dem Speichern jede Anfrage scheitern, auch nach einem Neustart."""
    if not _endlich(neu):  # unendlich lässt sich nicht als JSON an die Oberfläche schicken
        return False
    if isinstance(bisher, bool):
        return isinstance(neu, bool)
    if isinstance(bisher, (int, float)):
        return isinstance(neu, (int, float)) and not isinstance(neu, bool)
    if isinstance(bisher, list):
        return isinstance(neu, list) and all(_LISTEN.get(name, lambda x: True)(x) for x in neu)
    return bisher is None or isinstance(neu, type(bisher))


def _mische(basis: dict, neu: dict, streng: bool = False, vorsatz: str = "") -> dict:
    """``neu`` über ``basis`` legen. Unpassende Werte: mit ``streng`` ein ValueError (Anfrage der Oberfläche),
    sonst bleibt der bisherige Wert (Einstellungsdatei: das Programm muss trotzdem starten)."""
    erg = copy.deepcopy(basis)
    for k, v in (neu or {}).items():
        name = f"{vorsatz}{k}"
        if k in erg and not _passt(name, erg[k], v):
            if streng:
                raise ValueError(f"Ungültiger Wert für die Einstellung „{name}“.")
            if isinstance(v, list) and name in _LISTEN:  # brauchbare Einträge behalten
                erg[k] = [x for x in v if _endlich(x) and _LISTEN[name](x)]
            log.warning("Einstellung %s hat einen ungültigen Wert und wird übergangen", name)
        elif isinstance(v, dict) and isinstance(erg.get(k), dict):
            erg[k] = _mische(erg[k], v, streng, f"{name}.")
        elif _endlich(v):
            erg[k] = v
    return erg


MAX_FRUEHERE_ZIELE = 30


def _ziel_merken(werte: dict, bisher: dict) -> None:
    """Zielordner geändert: den alten merken. Dorthin verschobene Bilder stehen weiter im Index, der Indexlauf muss den
    Ordner also weiter ansehen."""
    alt = str(bisher["sortieren"].get("ziel") or "").strip()
    neu = str(werte["sortieren"].get("ziel") or "").strip()
    # aus dem bisherigen Stand, nicht aus der Anfrage: ein zweites Fenster kennt womöglich nur eine ältere Liste
    liste = list(bisher["fruehere_ziele"])
    if alt != neu:
        liste = [z for z in liste if z not in (alt, neu)] + ([alt] if alt else [])
    werte["fruehere_ziele"] = liste[-MAX_FRUEHERE_ZIELE:]


class Einstellungen:
    def __init__(self, datei: Path | None = None):
        self.datei = datei or daten_ordner() / "einstellungen.json"
        self._lock = threading.Lock()
        self.werte = copy.deepcopy(STANDARD)
        self.sicherung = self.datei.with_name(self.datei.name + ".sicherung")  # vorletzter Stand
        if self.datei.exists():
            try:
                self.werte = _mische(STANDARD, self._lesen(self.datei))
            except ValueError:  # auch JSONDecodeError und UnicodeDecodeError
                # beschädigte Datei sichern, sonst wäre sie beim nächsten Speichern weg. Als Kopie: lässt sich der vorige
                # Stand gerade nicht schreiben (Platte voll), versucht es der nächste Start noch einmal
                try:
                    shutil.copyfile(self.datei, self.datei.with_name(self.datei.name + ".defekt"))
                except OSError:
                    pass
                self._aus_sicherung()
        elif self.sicherung.exists():  # Datei verschwunden (Stromausfall, von der Datenträgerprüfung entfernt)
            self._aus_sicherung()

    @staticmethod
    def _lesen(datei: Path) -> dict:
        for versuch in range(10):
            try:
                text = datei.read_text("utf-8-sig")
                break
            except PermissionError:  # Windows: Virenscanner oder Datensicherung hat die Datei gerade offen
                if versuch == 9:
                    raise
                time.sleep(0.1)
        werte = json.loads(text)
        if not isinstance(werte, dict):
            raise ValueError("keine Einstellungen")
        return werte

    def _aus_sicherung(self) -> None:
        """Einstellungsdatei beschädigt (z. B. Stromausfall beim Speichern): den Stand davor nehmen, sonst wären
        Bilder-Ordner, Themen und Kategorien weg."""
        try:
            self.werte = _mische(STANDARD, self._lesen(self.sicherung))
        except (OSError, ValueError):
            log.warning("Einstellungsdatei beschädigt oder verschwunden, Standardwerte werden benutzt")
            return
        try:
            self._schreiben(self.werte)
            log.warning("Einstellungsdatei beschädigt oder verschwunden, vorherigen Stand wiederhergestellt")
        except OSError as ex:
            log.warning("Einstellungsdatei beschädigt oder verschwunden, vorheriger Stand gilt, ließ sich aber nicht speichern: %s", ex)

    def _schreiben(self, werte: dict) -> None:
        tmp = self.datei.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(werte, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())  # sonst steht nach einem Stromausfall womöglich eine leere Datei da
        for versuch in range(10):
            try:
                tmp.replace(self.datei)
                return
            except PermissionError:  # Windows: Virenscanner oder Datensicherung liest die Datei gerade
                if versuch == 9:
                    raise
                time.sleep(0.1)

    def __getitem__(self, k):
        return self.werte[k]

    def get(self, k, default=None):
        return self.werte.get(k, default)

    def aktualisieren(self, neu: dict) -> dict:
        with self._lock:
            werte = _mische(self.werte, neu, streng=True)
            _ziel_merken(werte, self.werte)
            try:
                if self.datei.exists():
                    self._lesen(self.datei)  # eine beschädigte Datei nicht über den heilen Stand davor legen
                    shutil.copyfile(self.datei, self.sicherung)
            except (OSError, ValueError):
                pass
            # erst speichern, dann übernehmen: sonst galt nach einem Fehler (Platte voll) bis zum Neustart etwas
            # anderes, als in der Datei steht
            self._schreiben(werte)
            self.werte = werte
            return self.werte
