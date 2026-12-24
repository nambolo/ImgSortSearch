"""Lokaler Webserver für die Oberfläche (nur auf 127.0.0.1 erreichbar)."""
from __future__ import annotations

import io
import itertools
import json
import logging
import os
import re
import shutil
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

import numpy as np
from fastapi import Body, FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from PIL import Image

from . import absturz, ausgetragen, dateipruefung, dubletten, metabearbeiten, metadata, modellpflege, modelle, orte, papierkorb, personen, sortieren, umzug, zwischenablage
from .version import programm_version
from .datenbank import SCHADEN_TEXT, fehler_text
from .drossel import Drossel
from .einstellungen import Einstellungen, daten_ordner
from .indexer import HAENGT, Indexer, Modelle, alle_neu_einordnen, bilder_entfernen, bilder_im_ordner, lade_themen, \
    bekannte_themen, jpeg_speichern, quarantaene_ordner, text_suche_bedingung, vorschau_erzeugen, \
    vorschau_pfad, vorschau_stand
from .sicherung import OFFEN, WIEDERHERGESTELLT, einsortierte_merken, index_oeffnen
from .klassifizierung import UNKLAR, haupt_kategorien, zusatz_kategorien

log = logging.getLogger(__name__)
STATIC = Path(__file__).with_name("static")
KAT = "COALESCE(kategorie_manuell, kategorie_auto, 'Unklar')"


_FOTOS_VON = re.compile(r"^\s*(?:alle\s+)?(?:fotos?|bild(?:er)?)\s+(?:von|vom|mit|aus)\s+(?=\w)", re.IGNORECASE)


class Zustand:
    def __init__(self):
        self.e = Einstellungen()
        self.db, self.sicherung = index_oeffnen(daten_ordner(), self.e)
        if self.db.meta("wiederhergestellt"):  # Personen und Kategorien gleich zeigen und finden
            self.db.zusatz_aktualisieren(zusatz_kategorien(self.e.werte))
        try:
            umzug.nachfuehren(self.db, self.e, daten_ordner())
        except Exception:
            log.exception("Pfade nach dem Verschieben des Programmordners nicht angepasst")
        self.m = Modelle(self.e)
        self.indexer = Indexer(self.db, self.e, self.m)
        self.regeln_nachholen = threading.Event()  # am Ende des laufenden Indexlaufs noch einmal einordnen
        self.indexer.nach_lauf.append(self._personen_zuordnen)
        self.indexer.nach_umzug.append(lambda umzug: self.pfad_umzug.extend(umzug))  # für das Dubletten-Ergebnis
        self.m.download.nach_download.append(self._nach_download)
        # neues Gesichtsmodell: nur den Gesichtsschritt neu einplanen, der Rest des Index bleibt
        if personen.modellwechsel_pruefen(self.db):
            log.info("Gesichtsmodell gewechselt, Gesichter werden beim nächsten Indexlauf neu erkannt")
        self.fenster = None           # pywebview-Fenster, falls vorhanden
        self.im_browser = False       # ohne eigenes Fenster: die Oberfläche bietet „Programm beenden“ an
        self.einordnungen = 0         # fertige Neu-Einordnungen nach geänderten Einstellungen (für die Oberfläche)
        self.sortier_status = {"laeuft": False, "fertig": 0, "gesamt": 0, "ergebnis": None}
        # Prüfen und Setzen von "läuft" in einem Schritt: sonst starten zwei Anfragen zwei Läufe
        self.sortier_lock = threading.Lock()
        self.sortier_stop = threading.Event()
        self.retten_lock = threading.Lock()
        self.karte_auswahl: dict[str, list[int]] = {}
        self.karte_auswahl_nr = itertools.count(1)
        self.aussortieren_lock = threading.Lock()  # Aussortieren und Rückgängig (verschieben Dateien)
        # was unter der Sperre läuft: {"text", "protokoll_id", "zurueck"}, für die Oberfläche (siehe dateien_lauf)
        self.dateien_lauf_stand: dict | None = None
        # Während Dateien verschoben werden, keinen Indexlauf starten (auch nicht automatisch nach einem
        # Download oder über "Neu beschreiben"): er läse die Ordner halb verschoben ein und trüge Bilder aus
        self.indexer.sperre = self.dateien_sperre
        self.beenden = threading.Event()  # Programm wird geschlossen: Aussortieren/Rückgängig hören auf
        self.dubletten_stop = threading.Event()
        self.dubletten = dubletten.Suche(self.db, vorschau_pfad, self.dubletten_stop)
        self.dubletten.drossel = Drossel(self.e)
        # letztes Suchergebnis von der Platte, damit nach dem Neustart nicht neu gesucht werden muss
        self.dubletten_datei = daten_ordner() / "dubletten-ergebnis.json"
        self.dubletten_ergebnis = None
        self.dubletten_geladen = False
        self.dubletten_lade_lock = threading.Lock()
        self.pfad_umzug: list[tuple[int, str, str]] = []  # (Bild, alter, neuer Pfad) seit dem letzten Abgleich
        self.pruef_stop = threading.Event()
        self.pruefung = dateipruefung.Pruefung(self.db, self.pruef_stop, lambda: self.e["quellen"])
        self.pruefung.drossel = Drossel(self.e)
        dateipruefung.schema(self.db)
        self.kacheln = orte.Kacheln()
        self.indexer.nach_metadaten.append(lambda: self._orte_zuordnen(im_lauf=True))
        # ältere Indexe: Ortsnamen und Suchtext einmal nachtragen (geht schnell, es wird kein Bild geöffnet)
        threading.Thread(target=self._nachtragen, daemon=True).start()

    def sicherung_starten(self) -> None:
        threading.Thread(target=self.sicherung.laufend, args=(self.db, self.beenden), daemon=True).start()

    def hinweis(self) -> dict | None:
        """Meldung über der ganzen Oberfläche: Index beschädigt bzw. nach einem Schaden wiederhergestellt."""
        if self.db.beschaedigt:
            return {"art": "beschaedigt", "text": SCHADEN_TEXT}
        wert = self.db.meta("wiederhergestellt")
        if not wert:
            return None
        i = json.loads(wert)
        if i.get("gelesen"):  # geschlossen; dass die Bilder noch fehlen, steht weiter am Index-Knopf (neu_einlesen)
            return None
        n, m = i["personen"], i["bilder"]
        zeit = datetime.fromisoformat(i["zeit"]).strftime("%d.%m.%Y, %H:%M Uhr")
        return {"art": "wiederhergestellt", "text":
                f"Die Index-Datei war beschädigt oder verschwunden und wurde neu angelegt. Aus der Sicherung vom {zeit} "
                f"wiederhergestellt: {n} benannte {'Person' if n == 1 else 'Personen'} und {m} {'Bild' if m == 1 else 'Bilder'} mit Kategorien von Hand. "
                "Bitte links unten „Index aktualisieren“ anklicken, damit alle Bilder wieder eingelesen werden."}

    @contextmanager
    def dateien_lauf(self, text: str, protokoll_id: int | None = None):
        """Aussortieren, Retten oder Rückgängig für die Oberfläche sichtbar machen, auch nach dem Neuladen der Seite.
        Nur aufrufen, wer ``aussortieren_lock`` hält. ``protokoll_id``: dieser Lauf wird gerade zurückgenommen."""
        self.dateien_lauf_stand = {"text": text, "protokoll_id": protokoll_id, "zurueck": protokoll_id is not None}
        try:
            yield
        finally:
            self.dateien_lauf_stand = None

    def dateien_sperre(self) -> str:
        if self.sortier_status["laeuft"]:
            return "Das Sortieren läuft noch. Bitte warten, bis es fertig ist."
        if self.aussortieren_lock.locked():
            return "Es werden gerade Dateien aussortiert oder zurückgelegt. Bitte kurz warten."
        return ""

    def _nachtragen(self):
        try:
            t = time.monotonic()
            neu = self.db.indexe_anlegen()
            if neu:
                log.info("Indexe für die Oberfläche angelegt (%s) in %.1f s", ", ".join(neu), time.monotonic() - t)
        except Exception:
            log.exception("Indexe anlegen fehlgeschlagen")
        self._orte_zuordnen()
        try:
            self.db.suchtext_auffrischen()
        except Exception:
            log.exception("Suchtext auffrischen fehlgeschlagen")
        if self.db.meta("einordnen_offen"):  # nach geänderten Einstellungen beim letzten Mal nicht fertig geworden
            self.neu_einordnen()

    def neu_einordnen(self):
        """Alle Bilder nach den aktuellen Themen, Zeiten und Regeln einordnen (nach geänderten Einstellungen)."""
        try:
            offen = self.db.meta("einordnen_offen")
            vollstaendig = True
            if lade_themen(self.db, self.e, self.m, laden=False) is None and self.e["themen"] and self.db.eins(
                    "SELECT 1 FROM bilder WHERE clip IS NOT NULL LIMIT 1"):
                # neue Themen brauchen das Modell
                vollstaendig = lade_themen(self.db, self.e, self.m, laden=True) is not None
            alle_neu_einordnen(self.db, self.e, self.m)
            self.einordnungen += 1
            if offen and vollstaendig:  # währenddessen erneut Geändertes (anderer Wert) bleibt vorgemerkt
                with self.db.verbindung() as v:
                    v.execute("DELETE FROM meta WHERE schluessel='einordnen_offen' AND wert=?", (offen,))
        except Exception:
            log.exception("Neu einordnen fehlgeschlagen")

    def _orte_zuordnen(self, im_lauf: bool = False):
        def fortschritt(fertig, gesamt):
            self.indexer._setze(fertig=fertig, gesamt=gesamt,
                                meldung=f"Ortsnamen zu den GPS-Daten ... {fertig:,} von {gesamt:,}".replace(",", "."))
        try:
            if im_lauf:
                orte.orte_zuordnen(self.db, stop=self.indexer._stop, fortschritt=fortschritt)
            else:
                orte.orte_zuordnen(self.db)
        except Exception:
            log.exception("Ortsnamen zuordnen fehlgeschlagen")

    def _nach_download(self, modell: str):
        """Modell für ausführliche Beschreibungen ist da: gleich loslegen, falls es noch gewählt ist."""
        a = self.e["beschreibung"]["ausfuehrlich"]
        if a["aktiv"] and a["modell"] == modell and self.e["quellen"] and self.indexer.offen_lang():
            self.indexer.starten()

    def ausfuehrlich_info(self, zahlen: dict | None = None) -> dict:
        a = self.e["beschreibung"]["ausfuehrlich"]
        sek = self.db.meta("lang_sek_pro_bild")
        if zahlen is None:
            zahlen = self.db.zahlen(zusatz_kategorien(self.e.werte), drosseln=self.indexer.status["laeuft"])
        return {"aktiv": a["aktiv"], "modell": a["modell"], "vorhanden": modelle.ausfuehrlich_vorhanden(a["modell"]),
                "offen": zahlen["offen_lang"], "fertig": zahlen["lang_fertig"],
                "sek_pro_bild": float(sek) if sek else None, "download": self.m.download.status}

    def _personen_zuordnen(self):
        self.indexer.status["meldung"] = "Gesichter werden Personen zugeordnet ..."
        erg = personen.neu_gruppieren(self.db, self.e.werte, nur_wenn_geaendert=True)
        # Eingeordnet wurde vor dem Gruppieren: eine Regel "beschreibung_enthaelt: Anna" kannte die neuen Bilder von
        # Anna da noch nicht und griff erst beim nächsten Indexlauf
        if erg.get("geaendert") and self.regeln_mit("beschreibung_enthaelt"):
            self.regeln_nachholen.set()
        # auch für Korrekturen von Hand, die nach dem Einordnen dieses Laufs kamen (siehe _regeln_anwenden)
        while self.regeln_nachholen.is_set():
            self.regeln_nachholen.clear()
            alle_neu_einordnen(self.db, self.e, self.m)

    def regeln_mit(self, *bedingungen: str) -> bool:
        return any(b in r for r in self.e.get("regeln") or [] for b in bedingungen)


def _pfad_eingabe(text) -> str:
    """Eingetippter oder eingefügter Pfad ohne Leerzeichen und Anführungszeichen am Rand
    (der Explorer kopiert Pfade mit „Als Pfad kopieren“ in Anführungszeichen)."""
    return str(text or "").strip().strip('"').strip()


def _schritte(werte: dict) -> set[str]:
    """Eingeschaltete Analysen, die schon eingelesenen Bildern fehlen können."""
    ocr = werte["ocr"]["modus"]
    return {name for name, an in (("gesichter", werte["gesichter"]["aktiv"]), ("beschreibung", werte["beschreibung"]["aktiv"]),
                                  ("ocr", ocr != "aus"), ("ocr_alle", ocr == "alle")) if an}


def _dateien(n: int) -> str:
    """Anzahl für die Beschreibung eines Laufs: „1 Datei“, „2 Dateien“."""
    return "1 Datei" if n == 1 else f"{n} Dateien"


def erstelle_app(z: Zustand | None = None) -> FastAPI:
    z = z or Zustand()
    app = FastAPI(title="ImgSortSearch")
    app.state.z = z

    @app.middleware("http")
    async def nur_lokal(request, call_next):
        # Schutz gegen fremde Webseiten im Browser: DNS-Rebinding (falscher Host) und
        # Cross-Site-Anfragen, die sonst z. B. ein Sortieren auslösen könnten.
        host = (request.headers.get("host") or "").rsplit(":", 1)[0].strip("[]").lower()
        if host not in ("127.0.0.1", "localhost", "::1", "testserver"):
            return JSONResponse({"detail": "Nur lokal erreichbar"}, status_code=403)
        if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get("x-imgsortsearch") != "1":
            return JSONResponse({"detail": "Anfrage abgelehnt"}, status_code=403)
        # Fremde Seiten können Antworten zwar nicht lesen, aber Bilder einbinden (<img src="…/api/ansicht/1">)
        # und Suchen auslösen. Der Browser nennt die Herkunft selbst; die eigene Oberfläche ist "same-origin".
        if request.url.path.startswith("/api/") and request.headers.get("sec-fetch-site") in ("cross-site", "same-site"):
            return JSONResponse({"detail": "Anfrage abgelehnt"}, status_code=403)
        antwort = await call_next(request)
        antwort.headers["X-Frame-Options"] = "DENY"  # nicht unsichtbar in fremde Seiten einbetten lassen
        # Oberfläche (index.html, app.js, app.css) nach einem Update nie veraltet aus dem Zwischenspeicher
        # des Fensters nehmen: jedes Mal nachfragen, unverändert kommt nur ein kurzes 304 zurück
        if not request.url.path.startswith("/api/") and "cache-control" not in antwort.headers:
            antwort.headers["Cache-Control"] = "no-cache"
        return antwort

    def bild_oder_404(bild_id: int):
        r = z.db.eins(f"SELECT *, {KAT} AS kategorie FROM bilder WHERE id=?", (bild_id,))
        if not r:
            raise HTTPException(404, "Bild nicht gefunden")
        return r

    def zusatz_liste(r) -> list[str]:
        return [k for k in (r["zusatz"] or "").split(",") if k]

    def bild_stand(r) -> str:
        """Hängt an den Bildadressen: ändert sich die Datei oder ihre Vorschau (entsteht erst bei der Analyse), ändert
        sich die Adresse. Sonst zeigte der Browser bis zum Neuladen der Seite weiter das alte Bild."""
        return f'{int((r["mtime"] or 0) * 1000):x}-{r["groesse"] or 0:x}-{r["schritt_clip"] or 0}'

    def kurz(r) -> dict:
        return {"id": r["id"], "stand": bild_stand(r), "pfad": r["pfad"], "name": Path(r["pfad"]).name, "datum": r["datum"],
                "kategorie": r["kategorie"], "manuell": r["kategorie_manuell"] is not None,
                "zusatz": zusatz_liste(r),
                "sicherheit": r["sicherheit"], "tags": r["tags"] or "", "beschreibung": r["beschreibung"] or "",
                "kamera": r["kamera"], "gesichter": r["anzahl_gesichter"] or 0, "ort": r["ort"] or "",
                "gps": [r["gps_lat"], r["gps_lon"]] if r["gps_lat"] is not None else None}

    # ------------------------------------------------------------ Status / Einstellungen

    @app.get("/api/status")
    def status():
        # Stand des Laufs einmal festhalten: endete er mitten in dieser Anfrage, meldete die Antwort schon
        # "fertig", aber noch die (während des Laufs nur alle paar Sekunden gezählten) alten Zahlen
        index = dict(z.indexer.status)
        zahlen = z.db.zahlen(zusatz_kategorien(z.e.werte), drosseln=index["laeuft"])
        return {"hinweis": z.hinweis(), "index": index, "kategorien": zahlen["kategorien"], "gesamt": zahlen["gesamt"],
                "offen": zahlen["offen"], "modell_fehler": z.m.fehler, "geraete": z.m.geraete(), "exiftool": shutil.which("exiftool") is not None,
                "vorschau_stand": str(vorschau_stand), "einordnungen": z.einordnungen, "sicherungen": z.sicherung.zaehler,
                "neu_einlesen": bool(z.db.meta("wiederhergestellt")), "laeufe": _laeufe_stand(),
                "sortieren": z.sortier_status, "ausfuehrlich": z.ausfuehrlich_info(zahlen),
                "quellen_fehlen": [q for q in z.e["quellen"] if not os.path.isdir(q)]}

    def _laeufe_stand() -> str:
        """Ändert sich, sobald unter „Bisherige Läufe“ etwas dazukommt, zurückgenommen wird oder gerade läuft."""
        r = z.db.eins("SELECT COUNT(*) AS n, MAX(id) AS letzter, SUM(COALESCE(rueckgaengig,0)) AS zurueck FROM protokolle")
        lauf = z.dateien_lauf_stand
        return f"{r['n']}-{r['letzter'] or 0}-{r['zurueck'] or 0}-{lauf['text'] if lauf else ''}"

    @app.get("/api/index/nachholen")
    def index_nachholen():
        return {"anzahl": z.indexer.nachzuholen(), "laeuft": z.indexer.status["laeuft"],
                "gemerkt": bool(z.db.meta("nachholen"))}

    @app.get("/api/sicherung")
    def sicherung_info():
        stand = z.sicherung.neueste()
        return {"stand": stand[1] if stand else None, "fehler": z.sicherung.fehler}

    @app.post("/api/sicherung/gelesen")
    def sicherung_gelesen():
        wert = z.db.meta("wiederhergestellt")
        if wert:
            z.db.meta_setzen("wiederhergestellt", json.dumps(dict(json.loads(wert), gelesen=True)))
        return {"ok": True}

    @app.get("/api/version")
    def version():
        return dict(programm_version(), im_browser=z.im_browser)

    @app.post("/api/beenden")
    def programm_beenden():
        """Nur im Browser: dort gibt es kein Fenster zum Schließen, und mit pythonw.exe auch keine Konsole für
        Strg+C. Das Programm lief bis zum Neustart des Rechners weiter, und update.bat verweigerte das Update."""
        if not z.im_browser:
            raise HTTPException(409, "Bitte das Programmfenster schließen.")
        z.beenden.set()  # app.main wartet darauf und hält alles ordentlich an
        return {"ok": True}

    @app.get("/api/einstellungen")
    def einstellungen_lesen():
        return z.e.werte

    @app.post("/api/einstellungen")
    def einstellungen_schreiben(neu: dict = Body(...)):
        alt_beschl = z.e.get("beschleunigung")
        alt_lang = dict(z.e["beschreibung"]["ausfuehrlich"])
        alt_ocr = z.e["ocr"]["modus"]
        alt_schritte = _schritte(z.e.werte)
        quellen_neu = neu.get("quellen") if isinstance(neu.get("quellen"), list) else None
        if isinstance(neu.get("dubletten"), dict) and "quarantaene" in neu["dubletten"]:
            _quarantaene_pruefen(neu["dubletten"]["quarantaene"], quellen_neu)
            neu["dubletten"] = dict(neu["dubletten"], quarantaene=_quarantaene_wert(neu["dubletten"]["quarantaene"]))
        if quellen_neu is not None:
            _quellen_pruefen(quellen_neu)
        _namen_pruefen(neu)
        alt_namen = {k["name"] for k in z.e["kategorien"]}
        alt_zusatz = set(zusatz_kategorien(z.e.werte))
        try:
            werte = z.e.aktualisieren(neu)
        except ValueError as ex:
            raise HTTPException(400, str(ex))
        if _schritte(werte) - alt_schritte:  # etwas neu eingeschaltet: fehlt den schon eingelesenen Bildern noch
            z.db.meta_setzen("nachholen", str(time.time()))
        # zuletzt benutzte Art merken, auch wenn die Texterkennung zwischendurch aus war
        ocr_zuletzt = alt_ocr if alt_ocr != "aus" else z.db.meta("ocr_modus") or "text_bilder"
        if werte["ocr"]["modus"] != alt_ocr:
            z.db.meta_setzen("ocr_modus", ocr_zuletzt)
        if alt_ocr != "alle" and ocr_zuletzt == "text_bilder" and werte["ocr"]["modus"] == "alle":
            # Bisher wurde nur bei Bildern mit Text gelesen. Die übrigen sind schon "erledigt" und kämen
            # sonst nie dran: Texterkennung für Bilder ohne erkannten Text neu einplanen.
            with z.db.verbindung() as v:
                v.execute("UPDATE bilder SET schritt_ocr=0 WHERE schritt_ocr=1 AND (ocr_text IS NULL OR ocr_text='')")
        if "kategorien" in neu:
            # Wurde eine Kategorie zur Zusatzkategorie, werden von Hand gesetzte Zuordnungen mitgenommen
            zusatz = zusatz_kategorien(werte)
            for k in zusatz:
                ids = [r["id"] for r in z.db.abfrage("SELECT id FROM bilder WHERE kategorie_manuell=?", (k,))]
                if ids:
                    with z.db.verbindung() as v:
                        v.execute("UPDATE bilder SET kategorie_manuell=NULL WHERE kategorie_manuell=?", (k,))
                    z.db.zusatz_setzen(ids, k, True, zusatz)
            # Umgekehrt: wird eine Zusatzkategorie (wieder) Hauptkategorie, gilt die Zuordnung von Hand dort weiter,
            # außer das Bild liegt schon von Hand in einer anderen Hauptkategorie
            for k in haupt_kategorien(werte):
                if k in alt_zusatz:
                    with z.db.verbindung() as v:
                        ids = [r[0] for r in v.execute(
                            "SELECT b.id FROM bilder b JOIN bild_zusatz x ON x.bild_id=b.id AND x.kategorie=? AND x.an=1 "
                            "WHERE b.kategorie_manuell IS NULL", (k,)).fetchall()]
                        v.executemany("UPDATE bilder SET kategorie_manuell=? WHERE id=?", [(k, i) for i in ids])
                        v.executemany("DELETE FROM bild_zusatz WHERE bild_id=? AND kategorie=?", [(i, k) for i in ids])
            # Entfernte Kategorie: von Hand dorthin gelegte Bilder blieben sonst in einer Kategorie, die es nicht
            # mehr gibt (links gezählt, im Filter nicht wählbar, beim Sortieren ein eigener Ordner)
            weg = alt_namen - {k["name"] for k in werte["kategorien"]} - {UNKLAR}
            if weg:
                with z.db.verbindung() as v:
                    v.executemany("UPDATE bilder SET kategorie_manuell=NULL WHERE kategorie_manuell=?", [(k,) for k in weg])
        if "drosselung" in neu:
            z.indexer.drossel.anwenden()  # Priorität und Threads sofort, Pausen gelten ohnehin sofort
        if werte.get("beschleunigung") != alt_beschl and not z.indexer.status["laeuft"]:
            z.m.entladen()  # beim nächsten Gebrauch auf dem neuen Gerät laden
        a = werte["beschreibung"]["ausfuehrlich"]
        if alt_lang["aktiv"] and not a["aktiv"] and z.m.download.status.get("laeuft"):
            z.m.download.abbrechen()  # ausgeschaltet: nicht 1,6 GB weiterladen, die keiner mehr braucht
        if a["aktiv"] and (not alt_lang["aktiv"] or alt_lang["modell"] != a["modell"]):
            # erst jetzt (gewählt und noch nicht da) herunterladen; ist es schon da, gleich beschreiben
            if not z.m.download.starten(a["modell"]) and modelle.ausfuehrlich_vorhanden(a["modell"]):
                z._nach_download(a["modell"])
        if any(k in neu for k in ("kategorien", "arbeitszeit", "inhalt", "schwelle", "regeln", "themen")):
            # Vormerken: wird das Programm vor dem Ende geschlossen, standen die Bilder sonst weiter nach den alten
            # Einstellungen da, bis zum nächsten Indexlauf
            z.db.meta_setzen("einordnen_offen", str(time.time_ns()))
            threading.Thread(target=z.neu_einordnen, daemon=True).start()
        return werte

    def _namen_pruefen(neu: dict):
        """Themen und Kategorien stehen kommagetrennt beim Bild (Schlagwörter, Zusatzkategorien):
        ein Komma im Namen zerlegte „Auto, Motorrad“ in zwei Themen, die es nicht gibt."""
        for feld, art in (("themen", "Thema"), ("kategorien", "Kategorie")):
            for x in neu.get(feld) or []:
                name = x.get("name", "") if isinstance(x, dict) else ""
                if "," in str(name):
                    raise HTTPException(400, f"{art} „{name}“: Namen dürfen kein Komma enthalten.")

    @app.get("/api/quellen/anzahl")
    def quelle_anzahl(pfad: str):
        """Wie viele Bilder im Index aus diesem Bilder-Ordner stammen (für die Abfrage beim Entfernen)."""
        andere = [q for q in z.e["quellen"] if q != pfad]
        return {"anzahl": len(bilder_im_ordner(z.db, pfad, andere))}

    @app.post("/api/quellen/entfernen")
    def quelle_entfernen(daten: dict = Body(...)):
        """Bilder-Ordner austragen; mit ``aus_index`` auch seine Bilder aus dem Index (Dateien bleiben)."""
        pfad = daten.get("pfad") or ""
        aus_index = bool(daten.get("aus_index"))
        if aus_index and z.indexer.status["laeuft"]:
            raise HTTPException(409, "Der Index läuft gerade. Bitte erst anhalten.")
        andere = [q for q in z.e["quellen"] if q != pfad]
        werte = z.e.aktualisieren({"quellen": andere})
        entfernt = 0
        if aus_index and pfad:
            ids = bilder_im_ordner(z.db, pfad, andere)
            entfernt = bilder_entfernen(z.db, ids)
            _dubletten_ohne(set(ids))
        return {"einstellungen": werte, "entfernt": entfernt}

    @app.post("/api/fenster/vorholen")
    def fenster_vorholen():
        """Zweiter Start (start.bat doppelt geklickt): das vorhandene Fenster nach vorne holen."""
        if z.beenden.is_set():  # wird gerade geschlossen: der neue Start wartet und übernimmt dann
            raise HTTPException(503, "Das Programm wird gerade beendet.")
        f = z.fenster
        if f is None:
            return {"fenster": False}
        try:
            f.restore()      # falls minimiert
            f.on_top = True  # kurz in den Vordergrund, danach wieder normal
            f.on_top = False
            return {"fenster": True}
        except Exception:
            log.exception("Fenster nach vorne holen fehlgeschlagen")
            return {"fenster": False}

    @app.post("/api/ordner-waehlen")
    def ordner_waehlen():
        if z.fenster is not None:
            import webview
            art = getattr(getattr(webview, "FileDialog", None), "FOLDER", None)
            erg = z.fenster.create_file_dialog(art if art is not None else webview.FOLDER_DIALOG)
            if isinstance(erg, str):  # je nach pywebview-Version Text oder Liste
                return {"pfad": erg or None}
            return {"pfad": erg[0] if erg else None}
        try:  # Fallback ohne eigenes Fenster
            import tkinter
            from tkinter import filedialog
            root = tkinter.Tk()
            root.withdraw()
            root.attributes("-topmost", True)
            pfad = filedialog.askdirectory()
            root.destroy()
            return {"pfad": pfad or None}
        except Exception:
            return {"pfad": None}

    # ------------------------------------------------------------ Index

    @app.post("/api/index/start")
    def index_start():
        if not z.e["quellen"]:
            raise HTTPException(400, "Bitte zuerst einen Bilder-Ordner hinzufügen.")
        _nicht_beim_sortieren()
        gestartet = z.indexer.starten()
        if not gestartet and not z.indexer.status["laeuft"] and (grund := z.dateien_sperre()):
            raise HTTPException(409, grund)
        return {"gestartet": gestartet}

    @app.post("/api/index/stop")
    def index_stop():
        z.indexer.stoppen()
        return {"ok": True}

    @app.post("/api/einordnen")
    def einordnen_jetzt():
        z.neu_einordnen()
        return {"ok": True}

    # ------------------------------------------------------------ Bilder & Suche

    filter_cache: dict = {}

    @app.get("/api/filter")
    def filter_werte():
        # Die Listen ändern sich nur, wenn sich der Index ändert: so lange die letzte Antwort wiederverwenden
        schluessel = (z.db.stand, json.dumps([t["name"] for t in z.e["themen"]]), json.dumps(z.e["kategorien"]))
        if filter_cache.get("schluessel") != schluessel:
            filter_cache["wert"] = _filter_berechnen()
            filter_cache["schluessel"] = schluessel
        return filter_cache["wert"]

    def _filter_berechnen():
        jahre = [r["j"] for r in z.db.abfrage(
            "SELECT DISTINCT substr(datum,1,4) AS j FROM bilder WHERE datum IS NOT NULL ORDER BY j DESC")]
        kameras = [r["kamera"] for r in z.db.abfrage(
            "SELECT kamera, COUNT(*) n FROM bilder GROUP BY kamera ORDER BY n DESC, kamera LIMIT 50")]
        # Themen, die bei mindestens einem Bild unter den erkannten Themen sind, mit Anzahl
        zaehler: dict[str, int] = {}
        for r in z.db.abfrage("SELECT tags, COUNT(*) n FROM bilder WHERE tags IS NOT NULL AND tags != '' GROUP BY tags"):
            for t in {t.strip() for t in r["tags"].split(",")}:
                if t:
                    zaehler[t] = zaehler.get(t, 0) + r["n"]
        reihenfolge = [t["name"] for t in z.e["themen"]]
        themen = sorted(zaehler, key=lambda t: (reihenfolge.index(t) if t in reihenfolge else len(reihenfolge), t))
        laender = [{"name": r["ort_land"], "anzahl": r["n"]} for r in z.db.abfrage(
            "SELECT ort_land, COUNT(*) n FROM bilder WHERE ort_land IS NOT NULL AND ort_land != '' "
            "GROUP BY ort_land ORDER BY n DESC, ort_land")]
        orte_liste = [{"name": r["ort_stadt"], "land": r["ort_land"], "anzahl": r["n"]} for r in z.db.abfrage(
            "SELECT ort_stadt, ort_land, COUNT(*) n FROM bilder WHERE ort_stadt IS NOT NULL AND ort_stadt != '' "
            "GROUP BY ort_stadt, ort_land ORDER BY n DESC, ort_stadt LIMIT 300")]
        return {"jahre": jahre, "kameras": kameras, "laender": laender, "orte": orte_liste,
                "themen": [{"name": t, "anzahl": zaehler[t]} for t in themen],
                "kategorien": haupt_kategorien(z.e.werte) + [UNKLAR] + zusatz_kategorien(z.e.werte)}

    def bedingungen(kategorie="", jahr="", kamera="", person=0, thema="", nur_manuell=False, ort="", bereich=""):
        bed, par = ["1=1"], []
        if kategorie and kategorie in zusatz_kategorien(z.e.werte):
            bed.append("instr(zusatz, ?) > 0")
            par.append(f",{kategorie},")
        elif kategorie:
            bed.append(f"{KAT}=?")
            par.append(kategorie)
        if thema:  # eines der erkannten Themen des Bildes (Spalte tags: "Whiteboard, Technik")
            bed.append("instr(', ' || tags || ',', ?) > 0")
            par.append(f", {thema},")
        if jahr:
            bed.append("substr(datum,1,4)=?")
            par.append(jahr)
        if kamera:
            bed.append("kamera=?")
            par.append(kamera)
        if person:
            bed.append("id IN (SELECT bild_id FROM gesichter WHERE person_id=?)")
            par.append(person)
        if nur_manuell:
            bed.append("kategorie_manuell IS NOT NULL")
        if bereich.startswith("auswahl:"):
            # genau die Fotos einer Gruppe auf der Karte (siehe /api/karte/auswahl)
            bed.append("id IN (SELECT value FROM json_each(?))")
            par.append(json.dumps(z.karte_auswahl.get(bereich, [])))
            bereich = ""
        for wert, fn in ((ort, orte.ort_bedingung), (bereich, orte.bereich_bedingung)):
            if wert:
                b, p = fn(wert)
                bed.append(b)
                par += p
        return " AND ".join(bed), par

    @app.post("/api/karte/auswahl")
    def karte_auswahl(daten: dict = Body(...)):
        """Fotos einer Gruppe auf der Karte merken; die Suche filtert dann mit bereich=auswahl:<n> genau auf
        diese (ein Rechteck um die Gruppe enthielte auch Fotos der Nachbargruppen)."""
        ids = [int(i) for i in daten.get("ids", [])]
        schluessel = f"auswahl:{next(z.karte_auswahl_nr)}"
        z.karte_auswahl[schluessel] = ids
        while len(z.karte_auswahl) > 20:  # nur die letzten behalten
            z.karte_auswahl.pop(next(iter(z.karte_auswahl)))
        return {"bereich": schluessel}

    @app.get("/api/bilder")
    def bilder(q: str = "", kategorie: str = "", jahr: str = "", kamera: str = "", person: int = 0, thema: str = "",
               aehnlich_zu: int = 0, nur_manuell: bool = False, sortierung: str = "relevanz",
               offset: int = 0, limit: int = 200, art: str = "beides", ort: str = "", bereich: str = ""):
        # "Anna,Ben" und "Strand;Meer" ohne Leerzeichen sind zwei Begriffe, "12,50" ist einer
        q = re.sub(r"(?<!\d)[,;](?=\S)|[,;](?=[^\s\d])", lambda m: m[0] + " ", q)
        # "Fotos von Anna" fand nur Bilder, bei denen auch "Fotos" im Pfad oder Text steht
        q = _FOTOS_VON.sub("", q)
        wo, par = bedingungen(kategorie, jahr, kamera, person, thema, nur_manuell, ort, bereich)
        erlaubt = _filter_ids(wo, par) if aehnlich_zu or q.strip() else None

        rang: dict[int, float] | None = None
        if aehnlich_zu:
            r = z.db.eins("SELECT clip FROM bilder WHERE id=?", (aehnlich_zu,))
            if not r or r["clip"] is None:
                raise HTTPException(400, "Für dieses Bild gibt es noch keinen Bildvektor.")
            from .datenbank import blob_zu_vektor
            rang = _vektor_rang(blob_zu_vektor(r["clip"]), schwelle=0.0, max_n=1000, erlaubt=erlaubt)
        elif q.strip():
            rang = {}
            # Namen erkannter Personen: direkt über die Gesichter, egal welche Suchart eingestellt ist
            # und auch dann, wenn der Suchtext eines Bildes (noch) nicht aktuell ist
            pids, rest, exakt = personen.namen_treffer(z.db, q)
            if pids:
                bilder_p = personen.bilder_mit_namen(z.db, q)
                if rest and bilder_p:
                    tb, tp = text_suche_bedingung(personen.rest_wie_getippt(q, rest))
                    teil = set()
                    for i in range(0, len(bilder_p), 900):
                        stueck = bilder_p[i:i + 900]
                        teil |= {r["id"] for r in z.db.abfrage(
                            f"SELECT id FROM bilder WHERE {tb} AND id IN ({','.join('?' * len(stueck))})", (*tp, *stueck))}
                    # "Anna Strand": auch Bilder der Person, die nur dem Inhalt nach zum Rest passen
                    if art in ("beides", "bedeutung"):
                        clip = z.m.clip()
                        if clip is not None:
                            sem_p = _vektor_rang(clip.texte([personen.rest_wie_getippt(q, rest)])[0], schwelle=0.17, max_n=600, nur=bilder_p,
                                                 erlaubt=erlaubt, abstand=0.05)
                            for i, s in sem_p.items():
                                if i not in teil:
                                    rang[i] = 2.5 + s  # hinter den Textbefunden der Person
                    bilder_p = list(teil)
                for i in bilder_p:
                    rang[i] = 3.0
            # Nur ein Name gesucht: genau die Bilder dieser Person. Die Bedeutungssuche kennt keine Namen
            # und würde sonst zufällige Bilder beimischen, die Textsuche Teilwörter ("Anna" in "Johanna").
            # Name + weiterer Begriff ("Anna Strand"): ebenso nur Bilder dieser Person, die dazu passen
            nur_name = bool(pids) and (exakt or (bool(rest) and _name_teil_exakt(q, rest)))
            if art in ("beides", "text") and not nur_name:
                tb, tp = text_suche_bedingung(q)
                for r in z.db.abfrage(f"SELECT id FROM bilder WHERE {tb}", tp):
                    rang[r["id"]] = max(rang.get(r["id"], 0), 2.0)  # Textbefunde zuerst, Personentreffer davor
            if art in ("beides", "bedeutung") and not nur_name:
                clip = z.m.clip()
                if clip is not None:
                    qv = clip.texte([q.strip()])[0]
                    # nur Treffer nahe am besten: sonst kommt bei seltenen Begriffen viel Rauschen dazu
                    sem = _vektor_rang(qv, schwelle=0.17, max_n=600, erlaubt=erlaubt,
                                       abstand=0.08 if art == "bedeutung" else 0.05)
                    for i, s in sem.items():
                        rang[i] = max(rang.get(i, 0), s)
                    for i, s in _beschreibung_rang(qv, sem, erlaubt).items():
                        rang[i] = max(rang.get(i, 0), s)
        if rang is not None:
            if not rang:
                return {"gesamt": 0, "bilder": []}
            ids = list(rang)
            treffer = []
            # erst nur die Spalten fürs Sortieren (bei sehr vielen Treffern, z. B. "iphone" in 100.000 Bildern,
            # dauerte das Laden ganzer Zeilen mit Bildvektor Sekunden), danach die angezeigte Seite komplett
            for i in range(0, len(ids), 900):
                teil = ids[i:i + 900]
                treffer += z.db.abfrage(f"SELECT id, datum, pfad, kategorie_manuell, sicherheit FROM bilder "
                                        f"WHERE {wo} AND id IN ({','.join('?' * len(teil))})", (*par, *teil))
            # Standard: beste Treffer zuerst, bei gleichem Rang die neuesten. Eine andere gewählte
            # Sortierung gilt auch für die Treffer (früher wurde sie bei einer Suche still ignoriert).
            _sortieren(treffer, rang, sortierung)
            seite = [r["id"] for r in treffer[offset:offset + limit]]
            voll = {r["id"]: r for r in z.db.abfrage(f"SELECT *, {KAT} AS kategorie FROM bilder WHERE id IN "
                                                     f"({','.join('?' * len(seite))})", seite)} if seite else {}
            return {"gesamt": len(treffer), "bilder": [kurz(voll[i]) for i in seite if i in voll]}

        # immer eindeutig (id als letzter Schlüssel), sonst kann "Weitere laden" Bilder doppelt bringen
        ordnung = {"datum_ab": "datum DESC, id DESC", "datum_auf": "datum IS NULL, datum ASC, id ASC",
                   "name": "pfad COLLATE NOCASE ASC, id ASC",
                   "unsicher": "kategorie_manuell IS NOT NULL, sicherheit ASC, datum DESC, id DESC"
                   }.get(sortierung, "datum DESC, id DESC")
        gesamt = z.db.eins(f"SELECT COUNT(*) n FROM bilder WHERE {wo}", par)["n"]
        zeilen = z.db.abfrage(f"SELECT *, {KAT} AS kategorie FROM bilder WHERE {wo} ORDER BY {ordnung} "
                              f"LIMIT ? OFFSET ?", (*par, limit, offset))
        return {"gesamt": gesamt, "bilder": [kurz(r) for r in zeilen]}

    def _sortieren(treffer: list, rang: dict[int, float], sortierung: str) -> None:
        """Suchtreffer sortieren. Standard ("relevanz"): beste Treffer zuerst, bei gleichem Rang die neuesten.
        Eine andere gewählte Sortierung gilt auch für Suchtreffer (früher wurde sie bei einer Suche ignoriert)."""
        neueste = lambda r: (r["datum"] is not None, r["datum"] or "", r["id"])  # noqa: E731 (ohne Datum zuletzt)
        if sortierung == "datum_ab":
            treffer.sort(key=neueste, reverse=True)
        elif sortierung == "datum_auf":
            treffer.sort(key=lambda r: (r["datum"] is None, r["datum"] or "", r["id"]))
        elif sortierung == "name":
            treffer.sort(key=lambda r: (r["pfad"].lower(), r["id"]))
        elif sortierung == "unsicher":
            treffer.sort(key=neueste, reverse=True)
            treffer.sort(key=lambda r: (r["kategorie_manuell"] is not None, r["sicherheit"] or 0))
        else:
            treffer.sort(key=neueste, reverse=True)
            treffer.sort(key=lambda r: -rang[r["id"]])  # stabil: bei gleichem Rang bleiben die neuesten vorn

    def _name_teil_exakt(q: str, rest: str) -> bool:
        """Sind die Wörter der Anfrage, die zu einem Namen gehören, ganze Namen (nicht nur Wortanfänge)?"""
        from .datenbank import normalisiere
        uebrig = rest.split()
        name_woerter = []
        # Satzzeichen wie in namen_treffer abtrennen: sonst galt bei "Anna, Strand!" der Rest als Teil des Namens
        for w in filter(None, (personen._wortrand(w) for w in normalisiere(q).split())):
            if w in uebrig:
                uebrig.remove(w)
            else:
                name_woerter.append(w)
        return bool(name_woerter) and personen.namen_treffer(z.db, " ".join(name_woerter))[2]

    def _filter_ids(wo: str, par: list) -> set[int] | None:
        """Nummern der Bilder, die die Filter erfüllen (None: kein Filter gesetzt)."""
        return None if wo == "1=1" else {r["id"] for r in z.db.abfrage(f"SELECT id FROM bilder WHERE {wo}", par)}

    def _beschreibung_rang(v: np.ndarray, sem: dict[int, float], erlaubt: set[int] | None = None) -> dict[int, float]:
        """Bedeutungssuche in den ausführlichen Beschreibungen (Satz für Satz).
        Text-zu-Text-Ähnlichkeiten liegen höher als Text-zu-Bild, deshalb keine feste Schwelle:
        ein Satz zählt, wenn er deutlich über dem Durchschnitt aller Sätze liegt (in Standardabweichungen)
        und nahe am besten Satz. Treffer werden hinter den passenden Bildern einsortiert."""
        ids, mat = z.db.beschreibung_matrix()
        if len(ids) < 20 or mat.shape[1] != v.shape[0]:
            return {}
        norm = np.linalg.norm(mat, axis=1) + 1e-9
        sims = (mat @ (v / (np.linalg.norm(v) + 1e-9))) / norm
        strenge = float(z.e["beschreibung"]["ausfuehrlich"].get("such_strenge", 3.0))
        grenze = max(float(sims.mean() + strenge * sims.std()), float(sims.max()) - 0.06)
        bester: dict[int, float] = {}
        for i, s in zip(ids.tolist(), sims.tolist()):
            if s >= grenze and s > bester.get(i, -1) and (erlaubt is None or i in erlaubt):
                bester[i] = s
        basis = min(sem.values()) if sem else 0.2  # knapp unter dem schwächsten Bildtreffer
        top = max(bester.values(), default=0)
        return {i: basis - 0.001 - (top - s) for i, s in sorted(bester.items(), key=lambda x: -x[1])[:300]}

    def _vektor_rang(v: np.ndarray, schwelle: float, max_n: int, nur=None, erlaubt: set[int] | None = None,
                     abstand: float | None = None) -> dict[int, float]:
        """Die bis zu max_n ähnlichsten Bilder. ``nur``: nur unter diesen suchen. ``abstand``: höchstens so weit
        hinter dem besten davon. ``erlaubt``: Bilder, die die Filter erfüllen. Erst filtern, dann kürzen: von den
        600 besten "Strand"-Bildern des ganzen Index blieben für ein einzelnes Jahr sonst kaum welche übrig."""
        ids, sims = z.db.clip_aehnlichkeit(v / (np.linalg.norm(v) + 1e-9), ids_filter=nur)
        if not len(ids):
            return {}
        if abstand is not None:  # gemessen am besten Bild überhaupt, nicht am besten der gefilterten
            schwelle = max(schwelle, float(sims.max()) - abstand)
        if erlaubt is not None:
            maske = np.isin(ids, np.fromiter(erlaubt, dtype=np.int64, count=len(erlaubt)))
            ids, sims = ids[maske], sims[maske]
        if len(sims) > max_n:  # nur die besten max_n sortieren, nicht alle 180.000
            teil = np.argpartition(-sims, max_n - 1)[:max_n]
            ordnung = teil[np.argsort(-sims[teil])]
        else:
            ordnung = np.argsort(-sims)
        return {int(ids[i]): float(sims[i]) for i in ordnung if sims[i] >= schwelle}

    # Suchen mit Bild ohne "async": sie laufen dann in einem eigenen Thread. In der Ereignisschleife stand während
    # des Rechnens (beim ersten Mal: Laden des Modells) die ganze Oberfläche.
    @app.post("/api/suche-mit-bild")
    def suche_mit_bild(datei: UploadFile = File(...), kategorie: str = "", jahr: str = "", kamera: str = "",
                             thema: str = "", ort: str = "", bereich: str = "", sortierung: str = "relevanz"):
        img = _upload_bild(datei.file.read())
        clip = z.m.clip()
        if clip is None:
            raise HTTPException(503, "Bildmodell nicht verfügbar")
        wo, par = bedingungen(kategorie, jahr, kamera, 0, thema, False, ort, bereich)
        rang = _vektor_rang(clip.bilder([img])[0], schwelle=0.0, max_n=300, erlaubt=_filter_ids(wo, par))
        zeilen = _zeilen_mit_filter(rang, wo, par, max_n=300)
        _sortieren(zeilen, rang, sortierung)  # gewählte Sortierung gilt auch hier (wurde früher still übergangen)
        return {"gesamt": len(zeilen), "bilder": [kurz(r) for r in zeilen]}

    @app.get("/api/bild/{bild_id}")
    def bild_details(bild_id: int):
        r = bild_oder_404(bild_id)
        d = {k: r[k] for k in r.keys() if k not in ("clip", "suchtext", "beschreibung_lang_vek")}
        d["name"] = Path(r["pfad"]).name
        d["stand"] = bild_stand(r)
        d["aehnlich_moeglich"] = r["clip"] is not None
        d["zusatz"] = zusatz_liste(r)
        d["zusatz_hand"] = {h["kategorie"]: bool(h["an"]) for h in z.db.abfrage(
            "SELECT kategorie, an FROM bild_zusatz WHERE bild_id=?", (bild_id,))}
        d["gesichter"] = [dict(g) for g in z.db.abfrage(
            "SELECT g.id, g.x, g.y, g.w, g.h, g.person_id, p.name FROM gesichter g "
            "LEFT JOIN personen p ON p.id=g.person_id WHERE g.bild_id=? AND g.ignoriert=0", (bild_id,))]
        return d

    # ------------------------------------------------------------ Alle Metadaten eines Bildes

    meta_lock = threading.Lock()

    def _meta_datei(bild_id: int) -> tuple[dict, Path]:
        r = bild_oder_404(bild_id)
        p = Path(r["pfad"])
        if not p.is_file():
            raise HTTPException(404, "Die Datei ist nicht mehr da.")
        return r, p

    def _exiftool() -> sortieren._Exiftool:
        try:
            return sortieren._Exiftool()
        except RuntimeError:
            raise HTTPException(400, "Dafür wird exiftool gebraucht (exiftool-nachladen.bat im Programmordner).")

    @app.get("/api/bild/{bild_id}/metadaten")
    def metadaten_lesen(bild_id: int):
        _r, p = _meta_datei(bild_id)
        exif = _exiftool()
        try:
            felder = metabearbeiten.felder(p, exif)
        except RuntimeError as ex:
            raise HTTPException(400, f"Metadaten nicht lesbar: {ex}")
        finally:
            exif.schliessen()
        darf, grund = metabearbeiten.datei_schreibbar(p)
        return {"felder": felder, "schreibbar": darf, "grund": grund, "name": p.name}

    @app.post("/api/bild/{bild_id}/metadaten")
    def metadaten_schreiben(bild_id: int, daten: dict = Body(...)):
        r, p = _meta_datei(bild_id)
        if not meta_lock.acquire(blocking=False):
            raise HTTPException(409, "Es wird gerade schon gespeichert.")
        # solange geschrieben wird, darf weder ein Sortieren/Aussortieren starten (es verschöbe die Datei
        # unter exiftool weg) noch das Programm enden
        if not z.aussortieren_lock.acquire(blocking=False):
            meta_lock.release()
            raise HTTPException(409, "Es werden gerade Dateien aussortiert oder zurückgelegt. Bitte kurz warten.")
        try:
            _nicht_beim_sortieren()
            exif = _exiftool()
            try:
                erg = metabearbeiten.schreiben(p, list(daten.get("aenderungen") or []), daten_ordner() / "protokolle",
                                               bild_id, exif)
                if erg["protokoll"]:
                    with z.db.verbindung() as v:
                        v.execute("INSERT INTO protokolle (datei, zeit, beschreibung) VALUES (?,?,?)",
                                  (erg["protokoll"], datetime.now().isoformat(timespec="seconds"),
                                   f"Metadaten bearbeitet: {p.name}"))
                    sortieren.vorhaben_loeschen(Path(erg["protokoll"]))
                    _metadaten_nachtragen(r["id"], p)
                felder = metabearbeiten.felder(p, exif)
            except (ValueError, RuntimeError) as ex:
                raise HTTPException(400, str(ex))
            finally:
                exif.schliessen()
        finally:
            z.aussortieren_lock.release()
            meta_lock.release()
        return {"felder": felder, "warnungen": erg["warnungen"], "gespeichert": bool(erg["protokoll"])}

    def _metadaten_nachtragen(bild_id: int, p: Path) -> None:
        """Datum, Kamera, GPS und Schlagwörter im Index neu lesen, ohne das Bild neu zu analysieren."""
        try:
            info = metadata.lies_metadaten([p])[0]
            st = p.stat()
        except Exception:
            log.exception("Metadaten nach dem Bearbeiten nicht lesbar: %s", p)
            return
        with z.db.verbindung() as v:
            r = v.execute("SELECT groesse, mtime FROM bilder WHERE id=?", (bild_id,)).fetchone()
            groesse, mtime = st.st_size, st.st_mtime
            if r and _von_aussen_geaendert(r, st, True):  # das Bild selbst muss noch neu analysiert werden
                groesse, mtime = r["groesse"], r["mtime"]
            else:
                _pruefstand_mitfuehren(v, bild_id, st)
            v.execute("UPDATE bilder SET groesse=?, mtime=?, datum=?, datum_quelle=?, hersteller=?, modell=?, kamera=?, "
                      "gps_lat=?, gps_lon=?, schlagwoerter=? WHERE id=?",
                      (groesse, mtime, info.datum.isoformat(sep=" ") if info.datum else None,
                       info.datum_quelle, info.hersteller, info.modell, info.kamera, info.gps_lat, info.gps_lon,
                       ", ".join(info.schlagwoerter), bild_id))
            _pruefsumme_vergessen(v, [bild_id])
        z.db.suchtext_aktualisieren_viele([bild_id])
        # Ortsname zu geänderten GPS-Daten und Einordnung nach dem neuen Datum (Arbeitszeit) gleich
        # nachführen: sonst stimmten Karte, Ortsfilter und Kategorie erst nach dem nächsten Indexlauf
        try:
            orte.orte_zuordnen(z.db, nur=[bild_id])
            alle_neu_einordnen(z.db, z.e, z.m, nur=[bild_id])
        except Exception:
            log.exception("Einordnen nach dem Bearbeiten der Metadaten fehlgeschlagen: %s", p)
        try:
            _drehung_nachfuehren(bild_id, p)
        except Exception:
            log.exception("Vorschau nach dem Bearbeiten der Metadaten nicht erneuert: %s", p)

    def _drehung_nachfuehren(bild_id: int, p: Path) -> None:
        """Ausrichtung (Orientation) geändert: Vorschau neu, und beim nächsten Indexlauf neu analysieren (Gesichter
        lägen sonst an der falschen Stelle). exiftool lässt Zeit und oft auch die Größe der Datei gleich, der
        Indexlauf merkt davon nichts."""
        alt = vorschau_pfad(bild_id)
        if not alt.exists():
            z.indexer.gedreht(bild_id)  # wird womöglich gerade zum ersten Mal analysiert
            return
        img = modelle.bild_laden(p, max_kante=800)
        with Image.open(alt) as v:
            quer = (v.width > v.height) != (img.width > img.height) and v.width != v.height
            klein = [np.asarray(x.convert("L").resize((32, 32)), dtype=np.int16) for x in (v, img)]
        if not quer and np.abs(klein[0] - klein[1]).mean() < 4:  # bis auf Rundung und JPEG-Rauschen gleich
            return
        vorschau_erzeugen(bild_id, img)
        with z.db.verbindung() as v:
            v.execute("UPDATE bilder SET schritt_clip=0, schritt_ocr=0, schritt_gesichter=0, schritt_beschreibung=0, "
                      "schritt_lang=0 WHERE id=?", (bild_id,))
        z.indexer.gedreht(bild_id)

    def _bild_antwort(p: Path, request: Request):
        """Zwischengespeichertes Bild mit ETag; der Browser fragt jedes Mal kurz nach (no-cache)."""
        st = p.stat()
        etag = f'"{st.st_mtime_ns:x}-{st.st_size:x}"'
        kopf = {"Cache-Control": "no-cache", "ETag": etag}
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers=kopf)
        return FileResponse(p, media_type="image/jpeg", headers=kopf)

    @app.get("/api/vorschau/{bild_id}")
    def vorschau(bild_id: int, request: Request):
        p = vorschau_pfad(bild_id)
        if not p.exists():
            r = bild_oder_404(bild_id)
            try:
                vorschau_erzeugen(bild_id, modelle.bild_laden(Path(r["pfad"]), max_kante=800))
            except Exception:
                raise HTTPException(404, "Keine Vorschau möglich")
        # nicht blind zwischenspeichern: nach "Index zurücksetzen" oder Entfernen von Bildern vergibt die
        # Datenbank die Nummern neu, der Browser zeigte sonst einen Tag lang die alten Vorschaubilder.
        # "no-cache" heißt: kurz nachfragen (ETag), unverändert kommt nur "304" zurück.
        return _bild_antwort(p, request)

    @app.get("/api/ansicht/{bild_id}")
    def ansicht(bild_id: int, kante: int = 1600):
        r = bild_oder_404(bild_id)
        try:
            img = modelle.bild_laden(Path(r["pfad"]), max_kante=max(200, min(kante, 4000)))
        except Exception as ex:
            raise HTTPException(404, str(ex))
        puffer = io.BytesIO()
        img.save(puffer, "JPEG", quality=88)
        return Response(puffer.getvalue(), media_type="image/jpeg")

    @app.get("/api/gesicht/{gesicht_id}")
    def gesicht_bild(gesicht_id: int, request: Request):
        g = z.db.eins("SELECT g.*, b.pfad FROM gesichter g JOIN bilder b ON b.id=g.bild_id WHERE g.id=?",
                      (gesicht_id,))
        if not g:
            raise HTTPException(404)
        cache = daten_ordner() / "gesichter" / f"{gesicht_id}.jpg"
        if not cache.exists():
            aus_vorschau = False
            try:
                img = modelle.bild_laden(Path(g["pfad"]), max_kante=2000)
            except Exception:
                # Laufwerk abgezogen, Datei verschoben: grober Ausschnitt aus der gespeicherten Vorschau
                try:
                    img = modelle.bild_laden(vorschau_pfad(g["bild_id"]), max_kante=2000)
                    aus_vorschau = True
                except Exception:
                    raise HTTPException(404, "Bild nicht lesbar")
            w, h = img.size
            rand = 0.25
            x0, y0 = (g["x"] - g["w"] * rand) * w, (g["y"] - g["h"] * rand) * h
            x1, y1 = (g["x"] + g["w"] * (1 + rand)) * w, (g["y"] + g["h"] * (1 + rand)) * h
            ausschnitt = img.crop((max(0, int(x0)), max(0, int(y0)), min(w, int(x1)), min(h, int(y1))))
            ausschnitt.thumbnail((200, 200))
            if aus_vorschau:  # nicht behalten: ist die Datei wieder da, soll der scharfe Ausschnitt kommen
                puffer = io.BytesIO()
                ausschnitt.save(puffer, "JPEG", quality=85)
                return Response(puffer.getvalue(), media_type="image/jpeg", headers={"Cache-Control": "no-store"})
            jpeg_speichern(cache, ausschnitt, quality=85)
        return _bild_antwort(cache, request)

    @app.post("/api/bilder/zusatz")
    def zusatz_setzen(daten: dict = Body(...)):
        """Zusatzkategorie für mehrere Bilder: an=true hinzufügen, false entfernen, null wieder automatisch."""
        ids = [int(i) for i in daten.get("ids", [])]
        kat = daten.get("kategorie") or ""
        gueltig = zusatz_kategorien(z.e.werte)
        if kat not in gueltig:
            raise HTTPException(400, f"„{kat}“ ist keine Zusatzkategorie")
        an = daten.get("an")
        z.db.zusatz_setzen(ids, kat, None if an is None else bool(an), gueltig)
        _regeln_anwenden("beschreibung_enthaelt")  # Zusatzkategorien stehen im Suchtext
        return {"geaendert": len(ids)}

    @app.post("/api/bilder/neu-analysieren")
    def neu_analysieren(daten: dict = Body(...)):
        """Markierte Bilder komplett neu analysieren (Bildinhalt, Gesichter, Text, Beschreibung).
        Von Hand gesetzte Kategorien bleiben erhalten."""
        ids = [int(i) for i in daten.get("ids", [])]
        if not ids:
            raise HTTPException(400, "Keine Bilder ausgewählt")
        _nicht_beim_sortieren()
        with z.db.verbindung() as v:
            v.executemany("UPDATE bilder SET schritt_clip=0, schritt_ocr=0, schritt_gesichter=0, "
                          "schritt_beschreibung=0, schritt_lang=0, fehler=NULL, "
                          # hängen gebliebene Dateien: auch die Metadaten wurden nie gelesen
                          "mtime=CASE WHEN fehler IN (?,?) THEN 0 ELSE mtime END WHERE id=?",
                          [(HAENGT, WIEDERHERGESTELLT, i) for i in ids])
        gestartet = z.indexer.starten()
        return {"vorgemerkt": len(ids), "gestartet": gestartet}

    @app.post("/api/ausfuehrlich/download")
    def ausfuehrlich_download():
        a = z.e["beschreibung"]["ausfuehrlich"]
        return {"gestartet": z.m.download.starten(a["modell"]), "ausfuehrlich": z.ausfuehrlich_info()}

    # ------------------------------------------------------------ Modelle verwalten

    def modell_sperre() -> str:
        if z.indexer.status["laeuft"] or z.dubletten.status.get("laeuft"):
            return "Während der Index erstellt wird, können keine Modelle gelöscht werden. Bitte erst anhalten."
        return ""

    @app.get("/api/modelle")
    def modelle_liste():
        """Heruntergeladene Modelle mit Größe und ob sie nach den gespeicherten Einstellungen gebraucht werden."""
        liste = modellpflege.bestand(z.e.werte, z.m.download.status)
        return {"modelle": liste, "gesamt": sum(m["groesse"] for m in liste),
                "frei": sum(m["groesse"] for m in liste if not m["gebraucht"]), "gesperrt": modell_sperre()}

    @app.post("/api/modelle/entfernen")
    def modelle_entfernen(daten: dict = Body(...)):
        """Ungenutzte Modelle löschen. Gebrauchte werden nie gelöscht; eine wieder eingeschaltete Funktion
        lädt ihr Modell beim nächsten Gebrauch neu herunter."""
        if daten.get("bestaetigt") is not True:
            raise HTTPException(400, "Bitte bestätigen.")
        ids = [str(i) for i in daten.get("ids") or []]
        if not ids:
            raise HTTPException(400, "Keine Modelle ausgewählt.")
        with z.indexer._start_lock:  # währenddessen keinen Indexlauf starten
            if sperre := modell_sperre():
                raise HTTPException(409, sperre)
            erg = modellpflege.entfernen(ids, z.e.werte, z.m.download.status, z.m.entladen)
        return erg

    @app.post("/api/ausfuehrlich/abbrechen")
    def ausfuehrlich_abbrechen():
        z.m.download.abbrechen()
        return {"ok": True}

    @app.post("/api/bilder/neu-beschreiben")
    def neu_beschreiben(daten: dict = Body(...)):
        """Nur die ausführliche Beschreibung neu erzeugen, für markierte Bilder oder alle (alle=true).
        Bildinhalt, Gesichter, Text und Kategorien bleiben, wie sie sind."""
        if not z.e["beschreibung"]["ausfuehrlich"]["aktiv"]:
            raise HTTPException(400, "Ausführliche Beschreibungen sind in den Einstellungen ausgeschaltet.")
        with z.db.verbindung() as v:
            if daten.get("alle"):
                n = v.execute("UPDATE bilder SET schritt_lang=0").rowcount
            else:
                ids = [int(i) for i in daten.get("ids", [])]
                if not ids:
                    raise HTTPException(400, "Keine Bilder ausgewählt")
                v.executemany("UPDATE bilder SET schritt_lang=0 WHERE id=?", [(i,) for i in ids])
                n = len(ids)
        gestartet = z.indexer.starten() if z.e["quellen"] else False
        return {"vorgemerkt": n, "gestartet": gestartet}

    @app.post("/api/bilder/kategorie")
    def kategorie_setzen(daten: dict = Body(...)):
        ids = [int(i) for i in daten.get("ids", [])]
        kat = daten.get("kategorie") or None  # None = wieder automatisch
        if kat in zusatz_kategorien(z.e.werte):  # Zusatzkategorie: hinzufügen statt ersetzen
            z.db.zusatz_setzen(ids, kat, True, zusatz_kategorien(z.e.werte))
            _regeln_anwenden("beschreibung_enthaelt")
            return {"geaendert": len(ids)}
        if kat and kat != UNKLAR and kat not in haupt_kategorien(z.e.werte):
            # inzwischen gelöscht: die Bilder lägen sonst in einer Kategorie, die es im Filter nicht gibt
            raise HTTPException(400, f"Die Kategorie „{kat}“ gibt es nicht mehr.")
        with z.db.verbindung() as v:
            v.executemany("UPDATE bilder SET kategorie_manuell=? WHERE id=?", [(kat, i) for i in ids])
        return {"geaendert": len(ids)}

    @app.post("/api/bilder/kopieren")
    def in_zwischenablage(daten: dict = Body(...)):
        alle = [int(i) for i in daten.get("ids", [])]
        ids = alle[:5000]
        pfade = [r["pfad"] for r in z.db.abfrage(
            f"SELECT pfad FROM bilder WHERE id IN ({','.join('?' * len(ids))})", ids)] if ids else []
        try:
            kopiert = zwischenablage.dateien_kopieren(pfade)
        except Exception as ex:
            raise HTTPException(400, str(ex))
        # gelöschte oder verschobene Dateien nicht als kopiert melden
        return {"kopiert": kopiert, "fehlen": len(ids) - kopiert, "zuviel": len(alle) - len(ids)}

    @app.post("/api/bilder/{bild_id}/explorer")
    def explorer(bild_id: int):
        try:
            zwischenablage.im_explorer_zeigen(bild_oder_404(bild_id)["pfad"])
        except (OSError, RuntimeError) as ex:
            raise HTTPException(400, str(ex))
        return {"ok": True}

    # ------------------------------------------------------------ Karte

    @app.get("/api/karte/punkte")
    def karte_punkte(kategorie: str = "", jahr: str = "", kamera: str = "", person: int = 0, thema: str = ""):
        """Alle Bilder mit GPS-Daten, kompakt: [id, Breite, Länge, Ortsnummer] und die Liste der Ortsnamen."""
        stand = str(vorschau_stand)
        wo, par = bedingungen(kategorie, jahr, kamera, person, thema)
        namen: dict[str, int] = {}
        # schmaler Index (ix_bilder_karte) statt ganzer Zeilen; Antwort direkt als JSON (bei 100.000+ Punkten
        # kostete FastAPIs allgemeine Umwandlung jedes einzelnen Werts spürbar Zeit)
        zeilen = z.db.abfrage(f"SELECT id, gps_lat, gps_lon, ort FROM bilder WHERE {wo} AND gps_lat IS NOT NULL "
                              "AND gps_lon IS NOT NULL ORDER BY datum DESC", par)
        if zeilen:
            ids_, lat, lon, ort = zip(*zeilen)
            nummer = [namen.setdefault(o or "", len(namen)) for o in ort]
            punkte = [list(x) for x in zip(ids_, np.round(lat, 6).tolist(), np.round(lon, 6).tolist(), nummer)]
        else:
            punkte = []
        ohne = z.db.eins(f"SELECT COUNT(*) n FROM bilder WHERE {wo} AND (gps_lat IS NULL OR gps_lon IS NULL)", par)["n"]
        return JSONResponse({"vorschau_stand": stand, "punkte": punkte, "orte": list(namen), "ohne_gps": ohne})

    @app.get("/api/karte/info")
    def karte_info():
        anzahl, groesse = z.kacheln.groesse()
        k = z.e["karte"]
        return {"online": bool(k.get("online")), "detail": bool(k.get("detail", True)),
                "kacheln": anzahl, "bytes": groesse,
                "offline": time.time() < z.kacheln.offline_bis, "fehler": z.kacheln.letzter_fehler}

    @app.get("/api/karte/kachel/{kz}/{kx}/{ky}.png")
    def karte_kachel(kz: int, kx: int, ky: int):
        k = z.e["karte"]
        daten = z.kacheln.kachel(kz, kx, ky, online=bool(k.get("online")),
                                 url=k.get("kachel_url") or orte.KACHEL_URL)
        if daten is None:
            return Response(status_code=404)
        art = "image/jpeg" if daten.startswith(b"\xff\xd8") else "image/png"
        # nicht im Browser aufheben: sonst blieben Kartenbilder nach „Gespeicherte Kartenbilder löschen“ noch
        # einen Tag lang sichtbar. Sie liegen ohnehin im Datenordner auf diesem Rechner.
        return Response(daten, media_type=art, headers={"Cache-Control": "no-store"})

    @app.post("/api/karte/leeren")
    def karte_leeren():
        z.kacheln.leeren()
        return {"ok": True}

    # ------------------------------------------------------------ Themen

    themen_cache: dict = {}

    def _themen_zaehlen(themen, ids, mat) -> tuple[dict, dict]:
        """Je Thema: wie viele Bilder es als Schlagwort haben, und die 6 deutlichsten. Gezählt wie beim Einordnen (bis
        zu drei Themen je Bild): ein Klick auf die Zahl zeigt genau diese Bilder.
        Blockweise gerechnet: die ganze Matrix als float32 wären bei 260.000 Bildern über 500 MB."""
        anzahl_t = len(themen.themen)
        zaehl = np.zeros(anzahl_t, dtype=np.int64)
        kandidaten = [[] for _ in range(anzahl_t)]  # je Thema (Wahrscheinlichkeit, Index) der besten
        for a in range(0, len(ids), 20000):
            p = themen.wahrscheinlichkeiten(mat[a:a + 20000].astype(np.float32))
            ordnung, dabei = themen.schlagwoerter(p)
            zaehl += np.bincount(ordnung[dabei], minlength=anzahl_t)
            for j in np.unique(ordnung[dabei]):
                treffer = np.where(((ordnung == j) & dabei).any(axis=1))[0]
                beste = treffer[np.argsort(-p[treffer, j])][:6]
                kandidaten[j] += [(float(p[i, j]), a + int(i)) for i in beste]
        zaehler, beispiele = {}, {}
        for j, t in enumerate(themen.themen):
            zaehler[t["name"]] = int(zaehl[j])
            beispiele[t["name"]] = [int(ids[i]) for _, i in sorted(kandidaten[j], key=lambda x: -x[0])[:6]]
        return zaehler, beispiele

    @app.get("/api/themen")
    def themen_uebersicht():
        themen = lade_themen(z.db, z.e, z.m, laden=False)
        offen = set()
        if themen is None and z.e["themen"]:
            # Neues Thema, und das Bildmodell lädt noch oder fehlt: nur dieses ist offen. Sonst stand bei allen „0 Bilder“
            themen = bekannte_themen(z.db, z.e, z.m)
            offen = {t["name"] for t in z.e["themen"]} - {t["name"] for t in (themen.themen if themen else [])}
        ids, mat = z.db.clip_matrix(halb=True)
        zaehler, beispiele = {}, {}
        # nach einem Wechsel des Bildmodells passen die alten Bildvektoren bis zum nächsten Indexlauf nicht
        if themen is not None and len(ids) and mat.shape[1] == themen.vektoren.shape[1]:
            # gleiche Bildvektoren und gleiche Themen: Ergebnis vom letzten Mal (Rechnen kostet ~1 s)
            schluessel = (getattr(z.db, "_clip_stand", 0), len(ids), themen.vektoren.tobytes(), json.dumps(themen.themen, sort_keys=True, default=str))
            if themen_cache.get("schluessel") != schluessel:
                themen_cache["wert"] = _themen_zaehlen(themen, ids, mat)
                themen_cache["schluessel"] = schluessel
            zaehler, beispiele = themen_cache["wert"]
        return {"themen": [dict(t, anzahl=zaehler.get(t["name"], 0), beispiele=beispiele.get(t["name"], []),
                                offen=bool(len(ids)) and t["name"] in offen)
                           for t in z.e["themen"]],
                "kategorien": z.e["kategorien"], "vorschau_stand": str(vorschau_stand)}

    # ------------------------------------------------------------ Personen

    @app.get("/api/personen")
    def personen_liste():
        offen = z.db.eins("SELECT COUNT(*) AS n FROM bilder WHERE schritt_gesichter=0 AND fehler IS NULL")["n"]
        offen = offen if z.e["gesichter"]["aktiv"] else 0
        # nur dann „werden neu erkannt“: offene Bilder können auch einfach neu sein (erster Indexlauf, angehalten)
        wechsel = offen and z.db.eins(
            "SELECT 1 FROM bilder b JOIN gesichter g ON g.bild_id=b.id WHERE b.schritt_gesichter=0 AND b.fehler IS NULL "
            "AND g.modell IS NOT ? LIMIT 1", (modelle.GESICHT_KENNUNG,)) is not None
        return {"personen": personen.personen_liste(z.db), "gesichter_offen": offen, "modellwechsel": bool(wechsel)}

    regeln_wartet = threading.Event()

    def _regeln_anwenden(*bedingungen: str):
        """Personen oder Gesichtszahlen haben sich geändert: Regeln, die davon abhängen (Name im Suchtext, "mit/ohne
        Gesichter"), gleich neu anwenden. Ein laufender Indexlauf ordnet am Ende neu ein, auch wenn er die Bilder
        gerade schon eingeordnet hat und nur noch Gesichter gruppiert."""
        def lauf():
            with z.db.einordnen_lock:
                regeln_wartet.clear()  # ab hier Geändertes braucht einen weiteren Durchgang
                z.neu_einordnen()
        if not z.regeln_mit(*bedingungen):
            return
        if z.indexer.status["laeuft"]:
            z.regeln_nachholen.set()
            if z.indexer.status["laeuft"]:
                return
            z.regeln_nachholen.clear()  # der Lauf ist gerade zu Ende gegangen: selbst einordnen
        if not regeln_wartet.is_set():
            regeln_wartet.set()  # viele Korrekturen nacheinander: nicht für jede alle Bilder durchgehen
            threading.Thread(target=lauf, daemon=True).start()

    @app.post("/api/personen/neu-gruppieren")
    def personen_gruppieren():
        erg = personen.neu_gruppieren(z.db, z.e.werte)
        if erg.get("geaendert"):
            _regeln_anwenden("beschreibung_enthaelt")
        return erg

    def personen_pruefen(*ids) -> None:
        """Gibt es diese Personen noch? Nach einem Neugruppieren (läuft nach jedem Indexlauf von selbst)
        oder Zusammenführen kann die angezeigte Liste veraltet sein: dann eine verständliche Meldung
        statt eines Serverfehlers oder einer Änderung, die still ins Leere geht.
        Vor einer Änderung mit z.db.schreib_lock aufrufen und die Sperre bis zu ihrem Ende halten: sonst löst ein
        gerade endendes Neugruppieren die Person zwischen Prüfen und Ändern auf."""
        ids = {int(i) for i in ids}
        if not ids:
            return
        da = {r["id"] for r in z.db.abfrage(
            f"SELECT id FROM personen WHERE id IN ({','.join('?' * len(ids))})", list(ids))}
        if ids - da:
            raise HTTPException(409, "Die Personen wurden inzwischen neu gruppiert. Bitte die Ansicht "
                                     "neu laden und es noch einmal versuchen.")

    @app.post("/api/personen/{person_id}/name")
    def person_benennen(person_id: int, daten: dict = Body(...)):
        with z.db.schreib_lock:
            personen_pruefen(person_id)
            pid = personen.umbenennen(z.db, person_id, daten.get("name", ""))
        _regeln_anwenden("beschreibung_enthaelt")
        return {"id": pid}

    vorschlag_cache: dict = {}

    @app.get("/api/personen/vorschlaege")
    def personen_vorschlaege():
        # liest alle Gesichtsvektoren; unverändert seit dem letzten Mal: dieselbe Antwort
        schluessel = (z.db.stand, json.dumps(z.e.werte, sort_keys=True, default=str))
        if vorschlag_cache.get("schluessel") != schluessel:
            vorschlag_cache["wert"] = personen.vorschlaege(z.db, z.e.werte)
            vorschlag_cache["schluessel"] = schluessel
        return vorschlag_cache["wert"]

    @app.post("/api/personen/vorschlag")
    def personen_vorschlag_anwenden(daten: dict = Body(...)):
        with z.db.schreib_lock:
            personen_pruefen(daten["ziel"], *daten.get("ja", []), *daten.get("nein", []))
            ziel = personen.vorschlag_anwenden(z.db, int(daten["ziel"]), [int(i) for i in daten.get("ja", [])],
                                               [int(i) for i in daten.get("nein", [])])
        _regeln_anwenden("beschreibung_enthaelt")
        return {"ziel": ziel}

    @app.post("/api/personen/verschieden")
    def personen_verschieden(daten: dict = Body(...)):
        with z.db.schreib_lock:
            personen_pruefen(daten["a"], daten["b"])
            personen.verschieden_merken(z.db, int(daten["a"]), int(daten["b"]))
        return {"ok": True}

    @app.post("/api/personen/zusammenfuehren")
    def person_zusammen(daten: dict = Body(...)):
        with z.db.schreib_lock:
            personen_pruefen(daten["ziel"], *daten["quellen"])
            ziel = personen.zusammenfuehren(z.db, int(daten["ziel"]), [int(i) for i in daten["quellen"]])
        _regeln_anwenden("beschreibung_enthaelt")
        return {"ok": True, "ziel": ziel}

    @app.get("/api/personen/{person_id}/gesichter")
    def person_gesichter(person_id: int):
        personen_pruefen(person_id)
        n = z.db.eins("SELECT COUNT(*) AS n FROM gesichter WHERE person_id=? AND ignoriert=0", (person_id,))["n"]
        return {"gesichter": personen.person_gesichter(z.db, person_id), "gesamt": n}

    @app.get("/api/personen/{person_id}/typisch")
    def person_typisch(person_id: int, anzahl: int = 8):
        """Typische Gesichter einer Person (zum Vergleichen)."""
        return {"gesichter": personen._vertreter(z.db, person_id, max(1, min(anzahl, 24)))}

    def _gesicht_ids(daten: dict) -> list[int]:
        ids = [int(i) for i in daten.get("gesichter", [])]
        if not ids:
            raise HTTPException(400, "Keine Gesichter ausgewählt")
        # neu analysierte Bilder bekommen neue Gesichter: eine Korrektur an den alten ginge sonst still ins Leere
        # (und "Neue Person" legte eine Person ohne Bilder an)
        da = z.db.eins("SELECT COUNT(*) n FROM gesichter WHERE id IN (SELECT value FROM json_each(?))",
                       (json.dumps(ids),))["n"]
        if da < len(set(ids)):
            raise HTTPException(409, "Die Gesichter wurden inzwischen neu erkannt. Bitte die Ansicht neu laden "
                                     "und es noch einmal versuchen.")
        return ids

    @app.post("/api/gesichter/nicht-diese-person")
    def gesichter_ablehnen(daten: dict = Body(...)):
        with z.db.schreib_lock:  # wie bei personen_pruefen: zwischen Prüfen und Ändern darf nichts dazwischenkommen
            ids = _gesicht_ids(daten)
            if daten.get("person"):
                # Nach einem Neugruppieren gehört ein Gesicht der offenen Ansicht womöglich schon jemand anderem: es
                # würde sonst dort abgelehnt, bei der Person, zu der es richtig gehört
                da = z.db.eins("SELECT COUNT(*) n FROM gesichter WHERE person_id=? AND id IN (SELECT value FROM "
                               "json_each(?))", (int(daten["person"]), json.dumps(ids)))["n"]
                if da < len(set(ids)):
                    raise HTTPException(409, "Die Personen wurden inzwischen neu gruppiert. Bitte die Ansicht "
                                             "neu laden und es noch einmal versuchen.")
            personen.nicht_diese_person(z.db, ids)
        _regeln_anwenden("beschreibung_enthaelt")
        return {"ok": True}

    @app.post("/api/gesichter/kein-gesicht")
    def gesichter_ignorieren(daten: dict = Body(...)):
        with z.db.schreib_lock:
            personen.kein_gesicht(z.db, _gesicht_ids(daten))
        _regeln_anwenden("mit_gesichtern", "beschreibung_enthaelt")
        return {"ok": True}

    @app.post("/api/gesichter/zuweisen")
    def gesichter_zuweisen(daten: dict = Body(...)):
        with z.db.schreib_lock:
            if int(daten.get("person") or 0):
                personen_pruefen(daten["person"])
            pid = personen.zuweisen(z.db, _gesicht_ids(daten), int(daten.get("person") or 0) or None,
                                    daten.get("name", ""))
        _regeln_anwenden("mit_gesichtern", "beschreibung_enthaelt")
        return {"person": pid}

    @app.post("/api/gesicht/{gesicht_id}/entfernen")
    def gesicht_entfernen(gesicht_id: int):
        personen.nicht_diese_person(z.db, [gesicht_id])
        return {"ok": True}

    @app.post("/api/personensuche")
    def personensuche(datei: UploadFile = File(...), gesicht: int = 0, kategorie: str = "", jahr: str = "",
                      kamera: str = "", thema: str = "", ort: str = "", bereich: str = "",
                      sortierung: str = "relevanz"):
        img = _upload_bild(datei.file.read())
        modell = z.m.gesichter()
        if modell is None:
            raise HTTPException(503, f"Gesichtserkennung nicht verfügbar: {z.m.fehler.get('gesichter')}")
        gef = modell.finde(img)
        if not gef:
            return {"gesichter": [], "bilder": [], "gesamt": 0}
        gef.sort(key=lambda g: -g["w"] * g["h"])
        gesicht = max(0, min(gesicht, len(gef) - 1))
        wahl = gef[gesicht]
        wo, par = bedingungen(kategorie, jahr, kamera, 0, thema, False, ort, bereich)
        # mit Filtern unter allen ähnlichen Gesichtern suchen und erst danach kürzen: sonst blieben z. B. von
        # den 2000 ähnlichsten (bei einer Person mit 20.000 Bildern) für ein bestimmtes Jahr kaum welche übrig
        rang = dict(personen.aehnliche_gesichter(z.db, wahl["vektor"], personen.schwellen(z.e.werte)["suche"],
                                                 limit=2000 if wo == "1=1" else None))
        zeilen = _zeilen_mit_filter(rang, wo, par, max_n=2000)
        _sortieren(zeilen, rang, sortierung)
        w, h = img.size
        return {"gesichter": [{"x": g["x"] / w, "y": g["y"] / h, "w": g["w"] / w, "h": g["h"] / h} for g in gef],
                "gewaehlt": gesicht, "gesamt": len(zeilen), "bilder": [kurz(r) for r in zeilen]}

    def _zeilen_mit_filter(rang: dict, wo: str, par: list, max_n: int | None = None) -> list:
        """Bilder aus rang (id -> Ähnlichkeit), die die Filter erfüllen, die ähnlichsten zuerst (höchstens max_n).
        Erst nur die Nummern filtern, dann die ganzen (breiten) Zeilen der behaltenen laden."""
        ids, passend = list(rang), []
        if wo == "1=1":
            passend = ids
        else:
            for i in range(0, len(ids), 900):
                teil = ids[i:i + 900]
                passend += [r["id"] for r in z.db.abfrage(
                    f"SELECT id FROM bilder WHERE {wo} AND id IN ({','.join('?' * len(teil))})", (*par, *teil))]
        passend = sorted(passend, key=lambda i: -rang[i])[:max_n]
        zeilen = []
        for i in range(0, len(passend), 900):
            teil = passend[i:i + 900]
            zeilen += z.db.abfrage(f"SELECT *, {KAT} AS kategorie FROM bilder WHERE id IN "
                                   f"({','.join('?' * len(teil))})", teil)
        return sorted(zeilen, key=lambda r: -rang[r["id"]])

    def _upload_bild(daten: bytes) -> Image.Image:
        try:
            img = Image.open(io.BytesIO(daten))
            img = modelle._als_rgb(modelle.richtig_drehen(img))  # Transparenz und 16 Bit wie beim Einlesen
            img.thumbnail((2000, 2000))
            return img
        except Exception:
            raise HTTPException(400, "Bild konnte nicht gelesen werden")

    # ------------------------------------------------------------ Sortieren

    def _auftraege(nur: list[str] | None, s: dict | None = None,
                   ids: list[int] | None = None) -> list[sortieren.Auftrag]:
        """``s["beschreibung"]``: beste (ausführlich, sonst kurz) | kurz | keine. ``ids``: nur diese Bilder."""
        wahl = (s or {}).get("beschreibung", "beste")
        if ids is not None:
            # nicht kürzen: sonst blieben bei sehr vielen markierten Bildern still welche aus. Doppelte nur einmal
            ids = list(dict.fromkeys(int(i) for i in ids))
            zeilen = []
            for start in range(0, len(ids), 500):
                teil = ids[start:start + 500]
                zeilen += z.db.abfrage(f"SELECT id, pfad, datum, kamera, tags, beschreibung, beschreibung_lang, "
                                       f"zusatz, {KAT} AS kategorie FROM bilder "
                                       f"WHERE id IN ({','.join('?' * len(teil))})", teil)
            nur = None
        else:
            zeilen = z.db.abfrage(f"SELECT id, pfad, datum, kamera, tags, beschreibung, beschreibung_lang, zusatz, "
                                  f"{KAT} AS kategorie FROM bilder")
        namen = {}
        for r in z.db.abfrage("SELECT g.bild_id, p.name FROM gesichter g JOIN personen p ON p.id=g.person_id "
                              "WHERE p.name IS NOT NULL"):
            namen.setdefault(r["bild_id"], []).append(r["name"])
        erg = []
        for r in zeilen:
            zusatz = zusatz_liste(r)
            if nur and r["kategorie"] not in nur and not set(zusatz) & set(nur):
                continue
            erg.append(sortieren.Auftrag(
                pfad=Path(r["pfad"]), kategorie=r["kategorie"],
                datum=datetime.fromisoformat(r["datum"]) if r["datum"] else None, kamera=r["kamera"] or "",
                tags=[t.strip() for t in (r["tags"] or "").split(",") if t.strip()],
                personen=sorted(set(namen.get(r["id"], []))),
                beschreibung="" if wahl == "keine" else ((r["beschreibung_lang"] if wahl != "kurz" else "")
                                                         or r["beschreibung"] or ""),
                beschreibung_bekannt=[x for x in (r["beschreibung"], r["beschreibung_lang"]) if x],
                bild_id=r["id"], zusatz=zusatz))
        return erg

    def _sortier_ziel_pruefen(s: dict):
        """Zielordner: vollständiger Pfad (ein relativer landete im Ordner, aus dem das Programm startet)."""
        ziel = s["ziel"] = _pfad_eingabe(s.get("ziel"))
        if s.get("modus") == "nur_taggen" or not ziel:
            return
        if not Path(ziel).is_absolute():
            raise HTTPException(400, f"Bitte für den Zielordner einen vollständigen Pfad angeben, z. B. "
                                     f"D:\\Fotos sortiert (nicht nur „{ziel}“).")
        # sonst versprach die Vorschau, dass alles klappt, und der Lauf scheiterte an jedem einzelnen Bild
        da = Path(ziel)
        while not os.path.lexists(da) and da != da.parent:
            da = da.parent
        if not os.path.lexists(da):
            raise HTTPException(400, f"Das Laufwerk {da} ist nicht da. Bitte anschließen oder einen anderen Zielordner "
                                     "wählen.")
        if da.is_file():
            raise HTTPException(400, f"Der Zielordner geht so nicht: {da} ist eine Datei, kein Ordner.")
        def norm(p):
            return os.path.normcase(os.path.abspath(str(p))).rstrip("\\/")
        q = norm(quarantaene_ordner(z.e))
        if norm(ziel) == q or norm(ziel).startswith(q + os.sep):
            raise HTTPException(400, "Der Zielordner liegt im Quarantäne-Ordner. Was dort liegt, liest der Index nie "
                                     "ein. Bitte einen anderen Zielordner wählen.")

    @app.post("/api/sortieren/vorschau")
    def sortieren_vorschau(daten: dict = Body(...)):
        _nicht_beim_sortieren()  # die Pfade im Index hinken dann hinterher: gerade verschobene Bilder „fehlten“
        s = dict(z.e["sortieren"], **daten.get("einstellungen", {}))
        _sortier_ziel_pruefen(s)
        stand = _laeufe_stand()  # vorher: ein Lauf während der Berechnung macht die Vorschau hinfällig
        try:
            erg = sortieren.ausfuehren(_auftraege(daten.get("nur"), s, daten.get("ids")), s,
                                       daten_ordner() / "protokolle", echt=False)
        except ValueError as ex:
            raise HTTPException(400, str(ex))
        return dict(erg, laeufe=stand)

    @app.post("/api/sortieren/ausfuehren")
    def sortieren_start(daten: dict = Body(...)):
        # beide Sperren: sonst könnte ein Indexlauf genau zwischen Prüfen und Setzen starten
        with z.sortier_lock, z.indexer._start_lock:
            if z.sortier_status["laeuft"]:
                raise HTTPException(409, "Läuft bereits")
            if z.aussortieren_lock.locked():
                raise HTTPException(409, "Es werden gerade Dateien aussortiert oder zurückgelegt. Bitte kurz "
                                         "warten.")
            if z.indexer.status["laeuft"]:
                # der Indexlauf liest die Ordner ein: verschobene Bilder fielen sonst aus dem Index
                # (mit ihren von Hand gesetzten Kategorien und Namen)
                raise HTTPException(409, "Der Index wird gerade erstellt. Bitte warten oder den Lauf anhalten, "
                                         "dann sortieren.")
            _nicht_bei_dublettensuche()
            _nicht_bei_dateipruefung()
            s = dict(z.e["sortieren"], **daten.get("einstellungen", {}))
            _sortier_ziel_pruefen(s)
            # schon hier setzen: sonst sieht die Oberfläche kurz "läuft nicht" und zeigt ein altes Ergebnis
            z.sortier_status.update(laeuft=True, fertig=0, gesamt=0, ergebnis=None, protokoll_id=None)
            z.sortier_stop.clear()
        try:
            if daten.get("merken", True):  # "Beschreibung in die Datei" für markierte Bilder: nicht merken
                z.e.aktualisieren({"sortieren": s})
            auftraege = _auftraege(daten.get("nur"), s, daten.get("ids"))
        except BaseException:
            z.sortier_status["laeuft"] = False
            raise
        z.sortier_status.update(gesamt=len(auftraege))
        beschreibung = _lauf_text(s)
        prot_id, prot_datei = [], []

        def angelegt(datei):
            prot_datei.append(datei)
            # gleich eintragen: auch ein abgebrochener Lauf (Fenster zu) lässt sich rückgängig machen
            with z.db.verbindung() as v:
                c = v.execute("INSERT INTO protokolle (datei, zeit, beschreibung) VALUES (?,?,?)",
                              (datei, datetime.now().isoformat(timespec="seconds"),
                               beschreibung + ", abgebrochen"))
                prot_id.append(c.lastrowid)
            z.sortier_status["protokoll_id"] = prot_id[0]

        def lauf():
            st = z.sortier_status
            try:
                # Der Zielordner ist womöglich neu, und welche Bilder in die Sicherung gehören, hängt von ihm ab: ging der
                # Index während des Laufs kaputt, fehlten die schon im Zielordner liegenden danach in der Suche
                z.sicherung.bei_bedarf(z.db, sofort=True)
                dubletten_auffrischen()  # vor dem Verschieben laden: danach passten die Pfade nicht mehr
                erg = sortieren.ausfuehren(auftraege, s, daten_ordner() / "protokolle", echt=True,
                                           fortschritt=lambda n, g: st.update(fertig=n, gesamt=g),
                                           protokoll_angelegt=angelegt, pfade_melden=_pfade_aktualisieren,
                                           abbrechen=z.sortier_stop.is_set)
                _pfade_aktualisieren(erg.pop("pfad_aenderungen"))
                erg["pfade_geaendert"] = bool(z.pfad_umzug)  # Oberfläche: Suchergebnis neu holen
                if prot_id:
                    with z.db.verbindung() as v:
                        v.execute("UPDATE protokolle SET beschreibung=? WHERE id=?",
                                  (_lauf_text(s, erg['zaehler']['ok'])
                                   + (", angehalten" if erg.get("angehalten") else ""), prot_id[0]))
                st["ergebnis"] = erg
            except Exception as ex:
                log.exception("Sortieren fehlgeschlagen")
                st["ergebnis"] = {"fehler": [str(ex)], "pfade_geaendert": bool(z.pfad_umzug)}
            finally:
                try:
                    if prot_id and not Path(prot_datei[0]).exists():  # nichts geändert, kein Protokoll
                        with z.db.verbindung() as v:
                            v.execute("DELETE FROM protokolle WHERE id=?", (prot_id[0],))
                except Exception:
                    log.exception("Lauf ohne Änderungen nicht ausgetragen")
                try:
                    _dubletten_umziehen()
                except Exception:
                    log.exception("Dubletten-Ergebnis nicht an die neuen Pfade angepasst")
                z.sicherung.bei_bedarf(z.db, sofort=True)  # neue Pfade verschobener Bilder
                st["laeuft"] = False
                # ein Modell für ausführliche Beschreibungen kam während des Sortierens: jetzt loslegen
                try:
                    z._nach_download(z.e["beschreibung"]["ausfuehrlich"]["modell"])
                except Exception:
                    log.exception("Indexlauf nach dem Sortieren nicht gestartet")

        threading.Thread(target=lauf, daemon=True).start()
        return {"gestartet": True}

    @app.post("/api/sortieren/stop")
    def sortieren_stop():
        """Hält den Lauf nach dem aktuellen Bild an; das bisher Erledigte bleibt und ist rückgängig machbar."""
        if z.sortier_status["laeuft"]:
            z.sortier_stop.set()
        return {"ok": True}

    def _lauf_text(s: dict, n: int | None = None) -> str:
        """Text für „Bisherige Läufe“."""
        if s.get("modus") == "nur_taggen" and not s.get("umbenennen") and s.get("tags") != "keine" \
                and s.get("schlagwoerter", True) is False:
            text = "Beschreibungen geschrieben" + (" (XMP-Datei)" if s.get("tags") == "sidecar" else "")
        else:
            text = {"kopieren": "kopiert", "verschieben": "verschoben",
                    "nur_taggen": "an Ort und Stelle"}.get(s.get("modus"), str(s.get("modus")))
        return (text + (f", {_dateien(n)}" if n is not None else "")
                + (", umbenannt" if s.get("umbenennen") else ""))

    def _pfade_aktualisieren(aenderungen):
        """(bild_id, alter Pfad, neuer Pfad). Das Bild wird über den alten Pfad gefunden, nicht über die
        Nummer: nach einem Zurücksetzen des Index gehört die Nummer womöglich einem anderen Bild."""
        geaendert, veraltet, neuer_inhalt = [], [], []
        if not aenderungen:
            return
        beschrieben = {pfad for _id, alt, pfad in aenderungen if pfad == alt}  # Metadaten geschrieben oder zurückgesetzt
        with z.db.verbindung() as v:
            for _bild_id, alt, pfad in aenderungen:
                if pfad == alt:  # vor stat(): beim Rückgängig ist die Datei hier oft schon weitergewandert
                    r = v.execute("SELECT id FROM bilder WHERE pfad=?", (alt,)).fetchone()
                    if r:
                        neuer_inhalt.append(r[0])
                try:
                    st = Path(pfad).stat()
                except OSError:  # Datei inzwischen weg: der nächste Indexlauf räumt auf
                    continue
                r = v.execute("SELECT id, groesse, mtime FROM bilder WHERE pfad=?", (alt,)).fetchone()
                if not r:  # nicht (mehr) im Index: der nächste Indexlauf nimmt die Datei auf
                    continue
                if pfad != alt:
                    # Unter dem neuen Pfad steht noch ein veralteter Eintrag (die Datei dort wurde z. B. im
                    # Explorer gelöscht; außerhalb der Bilder-Ordner räumt kein Indexlauf auf). Der Platz war
                    # beim Verschieben frei, der Eintrag gehört also zu keiner Datei mehr: entfernen, sonst
                    # bliebe die Änderung still aus und Kategorien/Personen hingen am falschen Bild.
                    alt_eintrag = v.execute("SELECT id FROM bilder WHERE pfad=? AND id<>?", (pfad, r[0])).fetchone()
                    if alt_eintrag:
                        veraltet.append(alt_eintrag[0])
                        v.execute("UPDATE bilder SET pfad=? WHERE id=?",
                                  (f"{pfad}\0veraltet{alt_eintrag[0]}", alt_eintrag[0]))
                if _von_aussen_geaendert(r, st, bool(beschrieben & {alt, pfad})):
                    # Größe und Zeit bleiben die alten: daran erkennt der nächste Indexlauf die Änderung
                    v.execute("UPDATE OR IGNORE bilder SET pfad=? WHERE id=?", (pfad, r[0]))
                else:
                    # Größe mitführen (eingebettete Tags ändern sie), sonst gilt das Bild als geändert
                    # und wird beim nächsten Lauf komplett neu analysiert
                    _pruefstand_mitfuehren(v, r[0], st)
                    v.execute("UPDATE OR IGNORE bilder SET pfad=?, mtime=?, groesse=? WHERE id=?",
                              (pfad, st.st_mtime, st.st_size, r[0]))
                geaendert.append(r[0])
                if pfad != alt:
                    z.pfad_umzug.append((r[0], alt, pfad))
            _pruefsumme_vergessen(v, neuer_inhalt)
        if veraltet:
            bilder_entfernen(z.db, veraltet)
        z.db.suchtext_aktualisieren_viele(geaendert)  # neuer Dateiname soll gefunden werden

    def _von_aussen_geaendert(zeile, st: os.stat_result, beschrieben: bool) -> bool:
        """Wurde die Datei seit dem letzten Indexlauf in einem anderen Programm bearbeitet (z. B. zugeschnitten)? Beim
        Verschieben, Taggen und Rückgängig bleibt die Änderungszeit gleich (exiftool -P; FAT rundet auf 2 Sekunden),
        die Größe ändert sich nur, wenn wir Metadaten geschrieben haben (``beschrieben``). Übernähme der Index den
        neuen Stand trotzdem, bemerkte kein Indexlauf die Bearbeitung: Vorschau, Gesichter und Suche blieben alt."""
        return (abs(st.st_mtime - (zeile["mtime"] or 0)) > 2
                or not beschrieben and zeile["groesse"] is not None and st.st_size != zeile["groesse"])

    def _pruefstand_mitfuehren(v, bild_id: int, st: os.stat_result) -> None:
        """Nur Metadaten geändert, die Bilddaten nicht: das Ergebnis der Dateiprüfung gilt weiter. Sonst meldete sie
        nach dem Taggen alles, was als „Ist in Ordnung“ markiert war, wieder als kaputt und las jede Datei neu.
        Vor dem Ändern der Größe in ``bilder`` aufrufen."""
        v.execute("UPDATE dateipruefung SET groesse=?, mtime=? WHERE bild_id=? AND EXISTS (SELECT 1 FROM bilder b "
                  "WHERE b.id=bild_id AND b.groesse=dateipruefung.groesse "
                  "AND ABS(COALESCE(b.mtime,0)-COALESCE(dateipruefung.mtime,0))<=1)", (st.st_size, st.st_mtime, bild_id))

    def _pruefsumme_vergessen(v, ids: list[int]) -> None:
        """Metadaten in der Datei geändert: oft bleiben Größe und Zeit dabei gleich (exiftool -P, gleich langer Text).
        Die Dublettensuche nahm dann die alte Prüfsumme und meldete zwei verschiedene Dateien als exakt gleich."""
        if ids and v.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='dubletten_cache'").fetchone():
            v.executemany("UPDATE dubletten_cache SET sha1=NULL WHERE bild_id=?", [(i,) for i in ids])

    # ------------------------------------------------------------ Index zurücksetzen

    @app.post("/api/index/zuruecksetzen")
    def index_zuruecksetzen(daten: dict = Body(...)):
        """Index leeren (Bilder, Gesichter, Personen, Vorschaubilder), um von vorn anzufangen.
        Bleiben: Einstellungen, heruntergeladene Modelle, Protokolle (Rückgängig), Quarantäne, Kartenbilder.
        Die Bilddateien selbst werden nicht angefasst."""
        if daten.get("bestaetigt") is not True:
            raise HTTPException(400, "Bitte bestätigen.")
        # Sperren halten, bis alles leer ist: sonst begann ein Indexlauf oder Sortieren mitten im Zurücksetzen, und
        # seine Bilder oder Vorschaubilder verschwanden wieder. Ein laufendes Neueinordnen erst abwarten.
        with z.sortier_lock, z.indexer._start_lock:
            if (z.indexer.status["laeuft"] or z.sortier_status["laeuft"] or z.dubletten.status.get("laeuft")
                    or z.pruefung.status.get("laeuft")):
                raise HTTPException(409, "Es läuft gerade etwas (Index, Sortieren, Dublettensuche oder "
                                         "Dateiprüfung). Bitte erst anhalten.")
            # Aussortieren/Rückgängig verschieben gerade Dateien und tragen sie danach um
            if not z.aussortieren_lock.acquire(blocking=False):
                raise HTTPException(409, z.dateien_sperre() or "Bitte kurz warten.")
            try:
                with z.db.einordnen_lock:
                    n = z.db.zuruecksetzen({OFFEN: einsortierte_merken(z.db, daten_ordner(), z.e)})
                for ordner in ("vorschau", "gesichter"):
                    shutil.rmtree(daten_ordner() / ordner, ignore_errors=True)
                vorschau_stand.weiter()
                z.dubletten_ergebnis = None
                z.dubletten_geladen = True
                dubletten_merken()
                z.indexer.status.update(phase="bereit", fertig=0, gesamt=0, meldung="Index zurückgesetzt.", fehler=[],
                                        aktuell=None, aktuell_pfad="")
            finally:
                z.aussortieren_lock.release()
        log.info("Index zurückgesetzt (%d Bilder entfernt)", n)
        return {"entfernt": n}

    @app.get("/api/protokolle")
    def protokolle():
        liste = [dict(r) for r in z.db.abfrage("SELECT * FROM protokolle ORDER BY id DESC")]
        if z.sortier_status["laeuft"]:  # der laufende Lauf heißt in der DB bis zum Ende "…, abgebrochen"
            for p in liste:
                if p["id"] == z.sortier_status.get("protokoll_id"):
                    p["beschreibung"] = p["beschreibung"].replace(", abgebrochen", ", läuft …")
                    p["laeuft"] = True
        lauf = z.dateien_lauf_stand
        for p in liste if lauf else ():
            if p["id"] != lauf["protokoll_id"]:
                continue
            if lauf["zurueck"]:
                p["zurueck_laeuft"] = True
            else:  # heißt in der DB bis zum Ende "…, abgebrochen"
                p["beschreibung"] = p["beschreibung"].replace(", abgebrochen", ", läuft …")
                p["laeuft"] = p["aussortieren"] = True
        return {"protokolle": liste}

    @app.post("/api/protokolle/{pid}/rueckgaengig")
    def protokoll_rueckgaengig(pid: int, echt: bool = False):
        if not echt:
            return _rueckgaengig(pid, False)
        # Doppelklick oder gleichzeitiges Aussortieren: Dateien nie von zwei Seiten zugleich verschieben
        if not z.aussortieren_lock.acquire(blocking=False):
            raise HTTPException(409, "Es werden gerade Dateien aussortiert oder zurückgelegt. Bitte kurz warten.")
        try:
            _nicht_beim_sortieren()
            if z.indexer.status["laeuft"]:
                # Bilder wandern zurück in die Bilder-Ordner: der Indexlauf trüge sie sonst halb aus
                raise HTTPException(409, "Der Index wird gerade erstellt. Bitte warten oder den Lauf anhalten, "
                                         "dann rückgängig machen.")
            _nicht_bei_dublettensuche()
            _nicht_bei_dateipruefung()
            with z.dateien_lauf("Ein Lauf wird rückgängig gemacht …", pid):
                return _rueckgaengig(pid, True)
        finally:
            z.aussortieren_lock.release()

    def _rueckgaengig(pid: int, echt: bool):
        r = z.db.eins("SELECT * FROM protokolle WHERE id=?", (pid,))
        if not r:
            raise HTTPException(404)
        if r["rueckgaengig"]:  # z. B. in einem zweiten Fenster: nicht noch einmal, sonst träfe es spätere Läufe
            raise HTTPException(400, "Dieser Lauf ist schon rückgängig gemacht.")
        if echt:
            _abstuerze_nachholen()  # beim Start war das Laufwerk womöglich abgezogen
            dubletten_auffrischen()  # vor dem Zurücklegen, siehe sortieren_start
        spaetere = z.db.abfrage("SELECT * FROM protokolle WHERE id>? AND COALESCE(rueckgaengig,0)=0 "
                                "ORDER BY id DESC", (pid,))
        try:
            erg = sortieren.rueckgaengig(Path(r["datei"]), echt=echt, abbrechen=z.beenden.is_set,
                                         spaetere=[Path(x["datei"]) for x in reversed(spaetere)],
                                         fruehere=[Path(x["datei"]) for x in z.db.abfrage(
                                             "SELECT datei FROM protokolle WHERE id<? ORDER BY id", (pid,))])
        except FileNotFoundError as ex:
            raise HTTPException(404, str(ex))
        # Ein späterer Lauf hat Dateien dieses Laufs weiterverschoben oder verändert: erst der muss zurück.
        # Ohne den Hinweis galt dieser Lauf als rückgängig gemacht, obwohl nichts zurückkam, und der Knopf war weg.
        offen, geaendert = erg.pop("uebersprungen"), erg.pop("spaeter")
        if offen or geaendert:
            for spaeter in reversed(spaetere):  # der letzte Lauf zuoberst: er muss zuerst zurück
                n = geaendert.get(Path(spaeter["datei"]), 0) + sortieren.haengt_an(Path(spaeter["datei"]), offen)
                if n:
                    erg["fehlgeschlagen"] += n
                    erg["probleme_anzahl"] += 1
                    erg["probleme"].insert(0, f"Fehler bei {_dateien(n)}: Der spätere Lauf „{spaeter['beschreibung']}“ vom "
                                              f"{datetime.fromisoformat(spaeter['zeit']):%d.%m.%Y %H:%M} hat sie noch "
                                              "einmal geändert. Bitte zuerst den späteren Lauf rückgängig machen.")
        if echt:
            _pfade_aktualisieren(erg["pfad_aenderungen"])
            _dubletten_umziehen()
            _index_zuruecklegen(Path(r["datei"]))
            # zurückgeholte Bilder, die nicht (mehr) im Index stehen (z. B. Index inzwischen zurückgesetzt):
            # die Oberfläche startet dann einen Indexlauf
            erg["nicht_im_index"] = sum(1 for _i, alt, pfad in erg["pfad_aenderungen"] if alt != pfad
                                        and not z.db.eins("SELECT 1 FROM bilder WHERE pfad=?", (pfad,)))
            if (r["beschreibung"] or "").startswith("Metadaten bearbeitet"):
                # zurückgeholte Fassung: Datum, Kamera, GPS im Index wieder passend machen
                for _i, _alt, pfad in erg["pfad_aenderungen"]:
                    b = z.db.eins("SELECT id FROM bilder WHERE pfad=?", (pfad,))
                    if b:
                        _metadaten_nachtragen(b["id"], Path(pfad))
            # gelöschte Kopien, die im Index stehen (z. B. gerettete Kopien neben dem Original), austragen
            weg = []
            for start in range(0, len(erg["geloescht"]), 500):
                teil = erg["geloescht"][start:start + 500]
                weg += [b["id"] for b in z.db.abfrage(
                    f"SELECT id FROM bilder WHERE pfad IN ({','.join('?' * len(teil))})", teil)]
            if weg:
                bilder_entfernen(z.db, weg)
                _dubletten_ohne(set(weg))
            if z.dubletten_ergebnis and ((r["beschreibung"] or "").startswith("Dubletten aussortiert")
                                         or (r["beschreibung"] or "").startswith("Kaputte Dateien aussortiert")
                                         and z.dubletten_ergebnis.get("kaputte_weg")) \
                    and erg["anzahl"]:  # nicht pfad_aenderungen: die gibt es beim Papierkorb nicht
                # zurückgelegte Kopien fehlen im gespeicherten Ergebnis: darauf hinweisen
                z.dubletten_ergebnis["zurueckgelegt"] = True
                dubletten_merken()
            # nur als erledigt markieren, wenn nichts gescheitert ist (z. B. Datei in einem Bildbetrachter
            # offen, Laufwerk abgezogen): sonst bleibt der Knopf, ein zweiter Versuch holt den Rest zurück
            # (und nicht, wenn gar nichts zurückkam, z. B. Papierkorb geleert oder Laufwerk fehlt)
            # Fand ein zweiter Versuch nichts mehr zu tun, weil der erste alles übrige schon zurückgelegt hatte, ist
            # der Lauf auch erledigt: sonst blieb er für immer offen und hielt frühere Läufe auf
            if not erg.get("fehlgeschlagen") and (erg["anzahl"] or erg["schon_zurueck"] or erg["leer"]):
                with z.db.verbindung() as v:
                    v.execute("UPDATE protokolle SET rueckgaengig=1 WHERE id=?", (pid,))
                _merker_aufraeumen(Path(r["datei"]))
            sortieren.vorhaben_loeschen(Path(r["datei"]))
        erg.pop("leer")
        erg.pop("pfad_aenderungen")
        erg.pop("geloescht")
        return erg

    def _index_zuruecklegen(protokoll: Path) -> None:
        """Zurückgeholte aussortierte Bilder mit Kategorien, Personen und Analyse wieder in den Index aufnehmen. Was
        nicht klappt, nimmt der nächste Indexlauf als neues Bild auf."""
        try:
            ids = ausgetragen.zuruecklegen(z.db, ausgetragen.datei_zu(protokoll), z.e["quellen"])
            if ids:
                z.db.suchtext_aktualisieren_viele(ids)
                alle_neu_einordnen(z.db, z.e, z.m, nur=ids)
        except Exception:
            log.exception("Index-Einträge der zurückgeholten Bilder nicht wiederhergestellt")

    def _merker_aufraeumen(protokoll: Path) -> None:
        """Lauf ganz zurückgenommen. Erst sichern, dann die Merker löschen: ging der Index vor der nächsten Sicherung
        kaputt, stand der Lauf danach wieder als offen da und ließ sich nie mehr abschließen, und die Kategorien und
        Personen zurückgeholter Bilder waren weg."""
        if z.sicherung.bei_bedarf(z.db, sofort=True):
            # das Vorhaben zuerst: ohne Merker sähe der Lauf nach einem Absturz aus wie nie zurückgenommen
            sortieren.vorhaben_loeschen(protokoll)
            sortieren.merker_loeschen(protokoll)
            try:
                ausgetragen.datei_zu(protokoll).unlink(missing_ok=True)
            except OSError:
                pass

    def _abstuerze_nachholen() -> None:
        """Läufe, bei denen das Programm mittendrin endete (Absturz, Stromausfall): Protokoll vervollständigen und dem Index
        sagen, wo die Bilder jetzt liegen, bevor ein Indexlauf sie für gelöscht hält."""
        for datei in absturz.abgebrochene(daten_ordner() / "protokolle"):
            try:
                _absturz_nachholen(datei)
            except Exception:
                log.exception("Abgebrochener Lauf %s nicht nachgetragen", datei.name)
        # endete das Programm, als ein Lauf ohne Änderungen gerade ausgetragen wurde: sein Protokoll ist schon weg
        try:
            ohne = [r["id"] for r in z.db.abfrage("SELECT id, datei FROM protokolle WHERE COALESCE(rueckgaengig,0)=0 "
                                                  "AND beschreibung LIKE '%, abgebrochen'")
                    if sortieren._laufwerk_da(Path(r["datei"])) and not sortieren.vorhanden(r["datei"])]
            if ohne:
                with z.db.verbindung() as v:
                    v.executemany("DELETE FROM protokolle WHERE id=?", [(i,) for i in ohne])
        except sqlite3.Error:  # Index beschädigt: das Programm muss trotzdem starten
            log.exception("Leere Läufe nicht ausgetragen")

    def _aussortierte_austragen(datei: Path) -> None:
        """Endete das Programm mitten im Aussortieren, standen die schon aussortierten Bilder bis zum nächsten Indexlauf
        weiter in der Suche und ließen sich nicht öffnen. Nur Bilder, deren Einträge für Rückgängig aufgehoben sind."""
        try:
            gemerkt = ausgetragen.gemerkte(ausgetragen.datei_zu(datei))
            ids = [gemerkt[p] for p in absturz.ausgeraeumt(datei) if p in gemerkt] if gemerkt else []
            pfade = _pfade_von(ids)
            weg = [i for p, i in gemerkt.items() if pfade.get(i) == p]
        except (sqlite3.Error, OSError):
            log.exception("Aussortierte Bilder von %s nicht ausgetragen", datei.name)
            return
        if weg:
            bilder_entfernen(z.db, weg)

    def _absturz_nachholen(datei: Path) -> None:
        if not absturz.reparieren(datei):
            return
        lauf = z.db.eins("SELECT * FROM protokolle WHERE datei=?", (str(datei),))
        if not datei.exists():  # nichts geändert
            with z.db.verbindung() as v:
                v.execute("DELETE FROM protokolle WHERE datei=?", (str(datei),))
            ausgetragen.datei_zu(datei).unlink(missing_ok=True)
        else:
            if not lauf:  # Absturz, bevor der Lauf unter „Bisherige Läufe“ stand
                with z.db.verbindung() as v:
                    v.execute("INSERT INTO protokolle (datei, zeit, beschreibung) VALUES (?,?,?)",
                              (str(datei), datetime.fromtimestamp(datei.stat().st_mtime).isoformat(timespec="seconds"),
                               ("Kaputte Bilder gerettet (Kopien)" if datei.name.startswith("gerettet-")
                                else "Metadaten bearbeitet") + ", abgebrochen"))
            _pfade_aktualisieren(absturz.pfad_aenderungen(
                datei, {r["id"]: r["pfad"] for r in z.db.abfrage("SELECT id, pfad FROM bilder")}))
            _dubletten_umziehen()
            _aussortierte_austragen(datei)
            if sortieren._schon_zurueck(datei):
                _index_zuruecklegen(datei)
            if lauf and lauf["rueckgaengig"]:
                _merker_aufraeumen(datei)
        sortieren.vorhaben_loeschen(datei)
        log.info("Abgebrochenen Lauf %s nachgetragen", datei.name)

    # ------------------------------------------------------------ Dubletten

    def dubletten_merken():
        try:
            dubletten.ergebnis_speichern(z.dubletten_datei, z.dubletten_ergebnis)
        except OSError:
            log.exception("Dubletten-Ergebnis konnte nicht gespeichert werden")

    def dubletten_auffrischen():
        """Gespeichertes Ergebnis einmal laden (beim ersten Öffnen der Ansicht nach dem Start)."""
        with z.dubletten_lade_lock:
            if not z.dubletten_geladen and not z.dubletten.status["laeuft"]:
                if z.dubletten_ergebnis is None:
                    z.dubletten_ergebnis = dubletten.ergebnis_laden(z.dubletten_datei, z.db)
                z.dubletten_geladen = True

    def _dubletten_umziehen():
        """Sortieren und Rückgängig ändern Pfade: im Dublettenergebnis nachführen, sonst hieße es beim
        Bereinigen „Das Bild zum Behalten ist nicht mehr da“. Die Größe bleibt die von der Suche: daran
        erkennt das Bereinigen Dateien, die sich seitdem verändert haben."""
        umzug, z.pfad_umzug = z.pfad_umzug, []
        _gerettet_umziehen(umzug)
        if not umzug or not z.dubletten_ergebnis:
            return
        eintraege: dict[int, list[dict]] = {}
        for g in z.dubletten_ergebnis["gruppen"]:
            for b in g["bilder"]:
                eintraege.setdefault(b["id"], []).append(b)
        geaendert = False
        for bild_id, alt, neu in umzug:
            for b in eintraege.get(bild_id, []):
                if b["pfad"] == alt:
                    p = Path(neu)
                    b.update(pfad=neu, name=p.name, ordner=str(p.parent))
                    geaendert = True
        if geaendert:
            dubletten_merken()

    def _dubletten_abgleichen():
        """Ein Indexlauf hat gelöschte Bilder ausgetragen oder verschobene umgetragen: im Ergebnis nachführen. Sonst
        blieben ihre Gruppen bis zum Neustart stehen, und das Bereinigen scheiterte jedes Mal wieder daran."""
        if (not z.dubletten_ergebnis or z.dubletten.status["laeuft"] or z.indexer.status["laeuft"]
                or z.sortier_status["laeuft"] or z.aussortieren_lock.locked()):
            return
        erg = z.dubletten_ergebnis
        if not any(dubletten.seit_dem_index_anders(z.db, erg)):
            return
        if not z.aussortieren_lock.acquire(blocking=False):  # nur zum Ändern sperren, das Bereinigen gäbe sonst 409
            return
        try:
            if z.dubletten_ergebnis is not erg or z.sortier_status["laeuft"]:
                return
            weg, umzug = dubletten.seit_dem_index_anders(z.db, erg)
            for g in erg["gruppen"]:
                for b in g["bilder"]:
                    if b["id"] in umzug:
                        p = Path(umzug[b["id"]])
                        b.update(pfad=str(p), name=p.name, ordner=str(p.parent))
            if weg:
                _dubletten_ohne(weg)
            else:
                dubletten_merken()
        finally:
            z.aussortieren_lock.release()

    @app.get("/api/dubletten")
    def dubletten_lesen(gruppen: bool = False):
        """Ohne ``gruppen`` nur Status und Zahlen (schnell, auch beim Abfragen während der Suche).
        Mit ``gruppen=true`` das ganze Ergebnis; ein gespeichertes wird dabei erst geladen und geprüft."""
        if gruppen:
            dubletten_auffrischen()
        _dubletten_abgleichen()
        if gruppen:
            ergebnis = z.dubletten_ergebnis
        elif z.dubletten_ergebnis is not None or z.dubletten_geladen:
            ergebnis = dubletten.zusammenfassung(z.dubletten_ergebnis)
        else:
            ergebnis = dubletten.gespeicherte_zusammenfassung(z.dubletten_datei)
        d = z.e.get("dubletten") or {}
        return {"status": z.dubletten.status, "ergebnis": ergebnis, "mit_gruppen": gruppen,
                "vorschau_stand": str(vorschau_stand),
                "arbeitet": (z.dateien_lauf_stand or {}).get("text"),
                "ziel": d.get("ziel", "quarantaene"), "quarantaene": str(quarantaene_ordner(z.e)),
                "papierkorb": papierkorb.verfuegbar()}

    @app.post("/api/dubletten/suchen")
    def dubletten_suchen():
        _index_nicht_leer()
        with z.sortier_lock:  # Prüfen und Setzen in einem Schritt: sonst zwei Suchen, oder das Sortieren startet dazwischen
            if z.dubletten.status["laeuft"]:
                return {"gestartet": False}
            if grund := z.dateien_sperre():  # Dateien wandern gerade: was die Suche dabei verpasst, fehlte still
                raise HTTPException(409, grund)
            z.dubletten_stop.clear()
            z.dubletten.status.update(laeuft=True, phase="start", fertig=0, gesamt=0, meldung="Wird gestartet ...")

        def ablegen(erg):
            # Noch während „läuft“: vorher sprang der Status zuerst auf fertig, und die Oberfläche holte in dem
            # Moment das alte Ergebnis ab
            if erg["abgebrochen"] and not z.dubletten_geladen:
                # seit dem Start noch nicht gelesen: das gespeicherte Ergebnis nicht mit einem leeren ersetzen
                z.dubletten_ergebnis = dubletten.ergebnis_laden(z.dubletten_datei, z.db)
            z.dubletten_geladen = True
            if not erg["abgebrochen"] or z.dubletten_ergebnis is None:
                dubletten.pfade_auffrischen(z.db, erg)
                z.dubletten_ergebnis = erg
                dubletten_merken()

        def lauf():
            try:
                z.dubletten.ablegen = ablegen
                with z.dubletten.drossel.hintergrund():
                    z.dubletten.ausfuehren()
            except Exception as ex:
                log.exception("Dublettensuche fehlgeschlagen")
                z.dubletten.status.update(laeuft=False, phase="fehler", meldung=f"Fehler: {ex}")

        threading.Thread(target=lauf, daemon=True).start()
        return {"gestartet": True}

    @app.post("/api/dubletten/stop")
    def dubletten_stop():
        z.dubletten_stop.set()
        return {"ok": True}

    @app.post("/api/dubletten/bereinigen")
    def dubletten_bereinigen(daten: dict = Body(...)):
        """``gruppen``: [{"behalten": [ids], "weg": [ids]}]. Jede Gruppe muss ein Bild behalten."""
        # zwei Aufrufe gleichzeitig (Doppelklick) bekämen denselben Laufnamen und teilten sich ein Protokoll
        if not z.aussortieren_lock.acquire(blocking=False):
            raise HTTPException(409, "Es wird gerade schon aussortiert.")
        try:
            with z.dateien_lauf("Dateien werden aussortiert …"):
                return _dubletten_bereinigen(daten)
        finally:
            z.aussortieren_lock.release()

    def _dubletten_bereinigen(daten: dict):
        if z.dubletten.status["laeuft"]:
            raise HTTPException(409, "Die Dublettensuche läuft noch.")
        _nicht_beim_sortieren()
        _nicht_bei_dateipruefung()
        dubletten_auffrischen()
        if daten.get("stand") and z.dubletten_ergebnis and daten["stand"] != z.dubletten_ergebnis.get("zeit"):
            # Liste von vor einer neuen Suche (zweites Fenster, Rückfrage stand noch offen): die Gruppennummern
            # gehören jetzt zu anderen Gruppen
            raise HTTPException(409, "Inzwischen wurde neu nach Dubletten gesucht. Die Liste wird aktualisiert, "
                                     "bitte noch einmal ansehen.")
        neu = {k: daten[k] for k in ("ziel", "quarantaene") if k in daten}
        if "quarantaene" in neu:
            neu["quarantaene"] = _pfad_eingabe(neu["quarantaene"])
        _quarantaene_pruefen(neu.get("quarantaene"))
        if "quarantaene" in neu:
            neu["quarantaene"] = _quarantaene_wert(neu["quarantaene"])
        if neu:
            z.e.aktualisieren({"dubletten": neu})
        d = z.e["dubletten"]
        weg, behalten, ausgelassen, fertig_nr = [], set(), [], []
        ungleich: set[int] = set()  # aus exakt gleichen Gruppen, seit der Suche bearbeitet
        exakt = {g["nr"] for g in (z.dubletten_ergebnis or {}).get("gruppen", []) if g["art"] == "exakt"}
        schon_weg = 0  # Gruppen, die es im Ergebnis nicht mehr gibt
        fehlen = set()  # Dateien, die es nicht mehr gibt (z. B. im Explorer gelöscht)
        bekannt = {g["nr"]: {b["id"] for b in g["bilder"]} for g in (z.dubletten_ergebnis or {}).get("gruppen", [])}
        ordner_von = {b["id"]: b.get("ordner") for g in (z.dubletten_ergebnis or {}).get("gruppen", [])
                      for b in g["bilder"]}
        erwartet = {bb["id"]: bb for gg in (z.dubletten_ergebnis or {}).get("gruppen", []) for bb in gg["bilder"]}
        for g in daten.get("gruppen", []):
            if g.get("teil") and isinstance(g.get("ordner"), list):
                # „Gewählte Ordner bereinigen“: nur Dateien in diesen Ordnern, auch wenn die Auswahl in der
                # Oberfläche veraltet ist (z. B. nach „Erneut suchen“)
                gewaehlt = set(g["ordner"])
                g = dict(g, weg=[i for i in g.get("weg", []) if ordner_von.get(int(i)) in gewaehlt])
            b = {int(i) for i in g.get("behalten", [])}
            mitglieder = bekannt.get(g.get("nr"))
            if mitglieder is None and g.get("nr") is not None and z.dubletten_ergebnis:
                schon_weg += 1  # Liste in der Oberfläche veraltet, z. B. in einem zweiten Fenster bereinigt
                continue
            if mitglieder is not None:
                # Ordner-Auswahl: das behaltene Bild muss aus derselben Gruppe stammen, sonst bliebe von
                # dieser Gruppe nichts übrig; aussortiert wird nur, was wirklich zur Gruppe gehört
                b &= mitglieder
                g = dict(g, weg=[i for i in g.get("weg", []) if int(i) in mitglieder])
            if not b:
                raise HTTPException(400, "In jeder Gruppe muss mindestens ein Bild behalten werden.")
            # das behaltene Bild muss wirklich noch da sein, sonst wäre danach keine Fassung mehr übrig
            # (z. B. veraltetes Ergebnis, Datei inzwischen woanders)
            # Und es muss dieselbe Datei wie bei der Suche sein: die Nummer eines gelöschten Bildes vergibt
            # SQLite neu, dann gehörte sie einer fremden Datei und alle Exemplare kämen weg.
            # Ebenso darf es seit der Suche nicht verändert sein (zugeschnitten, abgeschnitten, ersetzt): sonst
            # kämen die unveränderten Fassungen weg, und nur die veränderte bliebe.
            da, veraendert, vermisst = None, None, None
            for r in z.db.abfrage(f"SELECT id, pfad FROM bilder WHERE id IN ({','.join('?' * len(b))})", list(b)):
                e = erwartet.get(r["id"])
                if not sortieren.vorhanden(r["pfad"]):
                    vermisst = r["pfad"]
                    if _wirklich_weg(r["pfad"]):
                        fehlen.add(r["id"])
                    continue
                if e is not None and e["pfad"] != r["pfad"]:
                    continue
                stand = sortieren._stand(Path(r["pfad"]))
                if stand is None:  # gerade nicht lesbar (Plattenfehler, keine Rechte): lieber nichts aussortieren
                    vermisst = r["pfad"]
                    continue
                if e is not None and stand[0] != e["groesse"]:
                    veraendert = r["pfad"]
                    continue
                da = r["id"]
            if da is None:
                # nur diese Gruppe auslassen: bei tausenden Gruppen scheiterte sonst alles an einer
                ausgelassen.append(f"Bild zum Behalten seit der Suche verändert, Gruppe bleibt unverändert: {veraendert}"
                                   if veraendert else "Das Bild zum Behalten ist nicht mehr da, aus dieser Gruppe wurde "
                                                      f"nichts aussortiert{f': {vermisst}' if vermisst else '.'}")
                continue
            behalten |= b
            weg += [int(i) for i in g.get("weg", [])]
            if g.get("nr") in exakt:
                # gleich groß, aber anderer Inhalt (z. B. Bewertung im Explorer, gleich lange Beschreibung)
                ungleich |= dubletten.nicht_mehr_gleich(z.db, da, [int(i) for i in g.get("weg", [])])
            fertig_nr.append(g)
        if schon_weg:
            ausgelassen.append("Schon bereinigt oder nicht mehr vorhanden: "
                               + ("1 Gruppe." if schon_weg == 1 else f"{schon_weg} Gruppen."))
            if not weg and len(ausgelassen) == 1:
                raise HTTPException(400, ausgelassen[0] + " Die Liste wird aktualisiert.")
        if ausgelassen and not weg:
            _dubletten_ohne(fehlen)
            if fehlen:
                raise HTTPException(400, ausgelassen[0] + " Die Gruppe ist jetzt aktualisiert, bitte neu ansehen.")
            raise HTTPException(400, ausgelassen[0] + " Bitte die Dublettensuche neu starten.")
        # Seit der Suche verändert (bearbeitet) oder die Bildnummer gehört inzwischen einer anderen Datei
        # (SQLite vergibt die Nummer gelöschter Bilder neu): solche Dateien bleiben liegen
        erwartet_alle = {bb["id"]: bb["pfad"] for gg in (z.dubletten_ergebnis or {}).get("gruppen", [])
                         for bb in gg["bilder"]}
        weg, veraltet = _wie_bei_der_suche([i for i in weg if i not in behalten])
        veraltet += [f"Seit der Suche verändert, bleibt liegen: {p}"
                     for p in _pfade_von([i for i in weg if i in ungleich]).values()]
        weg = [i for i in weg if i not in ungleich]
        veraltet = ausgelassen + veraltet
        quarantaene = quarantaene_ordner(z.e)
        ort = "Papierkorb" if d.get("ziel") == "papierkorb" else "Quarantäne"
        eintrag = _aussortier_eintrag(f"Dubletten aussortiert ({ort})", weg)
        try:
            erg = dubletten.bereinigen(z.db, weg, behalten, d.get("ziel", "quarantaene"), quarantaene,
                                       daten_ordner() / "protokolle", protokoll_angelegt=eintrag,
                                       abbrechen=z.beenden.is_set)
        except ValueError as ex:
            if veraltet:
                raise HTTPException(400, veraltet[0] + " Bitte die Dublettensuche neu starten.")
            raise HTTPException(400, str(ex))
        erg["fehler"] = (veraltet + erg["fehler"])[:100]
        erg["fehler_anzahl"] += len(veraltet)
        eintrag.abschliessen(erg)
        bilder_entfernen(z.db, erg["erledigt"])  # Rückgängig legt sie zurück, der nächste Indexlauf nimmt sie auf
        # Dateien, die es nicht mehr gibt, aus den Gruppen nehmen: sonst scheiterte dieselbe Gruppe jedes Mal wieder.
        # Im Index bleiben sie bis zum nächsten Lauf (der erkennt, ob sie nur woanders liegen).
        erledigt = set(erg["erledigt"])
        weg_fehlt = {i for i, p in _pfade_von(set(weg) - erledigt).items() if _wirklich_weg(p)}
        fehlen |= weg_fehlt
        erg["fehlen"] = len(weg_fehlt)
        # erledigte Gruppen aus der Liste nehmen (nicht verschobene Dateien bleiben in ihrer Gruppe sichtbar)
        # nur nach Ordnern bereinigt ("teil"): übrige Kopien in anderen Ordnern sind weiter Dubletten
        fertig = {int(g["nr"]) for g in fertig_nr if g.get("nr") is not None and not g.get("teil")}
        _dubletten_ohne(erledigt | fehlen, fertig, set(weg))
        # „Nicht gefunden: 85“: statt der nackten Nummer den Pfad nennen
        pfad_von = {b["id"]: b["pfad"] for g in (z.dubletten_ergebnis or {}).get("gruppen", []) for b in g["bilder"]}
        pfad_von.update(erwartet_alle)
        erg["fehler"] = [f"Datei nicht mehr vorhanden: {f[16:]}" if f.startswith("Nicht gefunden: ")
                         and not f[16:].isdigit() else f for f in erg["fehler"]]
        erg["fehler"] = [f"Nicht mehr im Index (inzwischen aussortiert oder verschoben): {pfad_von[int(f[16:])]}"
                         if f.startswith("Nicht gefunden: ") and f[16:].isdigit() and int(f[16:]) in pfad_von else f
                         for f in erg["fehler"]]
        return erg

    def _dubletten_ohne(erledigt: set, fertig: set = frozenset(), weg: set = frozenset()):
        """Bilder, die nicht mehr da sind (aussortiert, gelöschte Rettungskopien), aus dem Dublettenergebnis
        nehmen; Gruppen mit nur noch einem Bild fallen weg. ``fertig``: ganz bereinigte Gruppen.
        Liefert, ob eines der Bilder in einer Gruppe stand."""
        if not z.dubletten_ergebnis or not erledigt:
            return False
        betroffen = any(b["id"] in erledigt for g in z.dubletten_ergebnis["gruppen"] for b in g["bilder"])
        rest = []
        for g in z.dubletten_ergebnis["gruppen"]:
            bilder = [b for b in g["bilder"] if b["id"] not in erledigt]
            offen_weg = [b for b in g["bilder"] if b["id"] in weg and b["id"] not in erledigt]
            if len(bilder) >= 2 and (g["nr"] not in fertig or offen_weg):
                if len(bilder) < len(g["bilder"]):
                    # Vorschlag neu bestimmen: das vorgeschlagene Bild kann gerade aussortiert worden sein
                    neue = dubletten.gruppe_bauen(z.db, [b["id"] for b in bilder], g["art"])
                    if neue is not None:  # None: die übrigen Bilder stehen auch nicht mehr im Index
                        rest.append(dict(g, **neue))
                else:
                    rest.append(g)
        z.dubletten_ergebnis["gruppen"] = rest
        dubletten_merken()
        return betroffen

    class _aussortier_eintrag:
        """Lauf gleich zu Beginn unter den bisherigen Läufen eintragen ("…, abgebrochen"): wird das Fenster
        mitten im Aussortieren geschlossen, lassen sich die schon verschobenen Dateien zurückholen."""

        def __init__(self, text: str, ids: list[int]):
            self.text, self.id, self.ids = text, None, ids

        def __call__(self, datei: str):
            with z.db.verbindung() as v:
                self.id = v.execute("INSERT INTO protokolle (datei, zeit, beschreibung) VALUES (?,?,?)",
                                    (datei, datetime.now().isoformat(timespec="seconds"),
                                     self.text + ", abgebrochen")).lastrowid
            if z.dateien_lauf_stand:
                z.dateien_lauf_stand["protokoll_id"] = self.id
            try:  # für Rückgängig: Kategorien, Personen und Analyse der Bilder, die gleich aus dem Index fallen
                ausgetragen.merken(z.db, self.ids, ausgetragen.datei_zu(datei), z.e["quellen"])
            except (sqlite3.Error, OSError):
                log.exception("Index-Einträge der aussortierten Bilder nicht gemerkt")
                ausgetragen.datei_zu(datei).unlink(missing_ok=True)
            self.datei = datei

        def abschliessen(self, erg: dict):
            if self.id is None:
                return
            with z.db.verbindung() as v:
                if erg["protokoll"]:
                    v.execute("UPDATE protokolle SET beschreibung=? WHERE id=?",
                              (f"{self.text}, {_dateien(len(erg['erledigt']))}", self.id))
                else:  # nichts verschoben: Protokoll ist schon gelöscht
                    v.execute("DELETE FROM protokolle WHERE id=?", (self.id,))
            if erg["protokoll"]:
                erg["protokoll_id"] = self.id
            else:
                ausgetragen.datei_zu(self.datei).unlink(missing_ok=True)

    def _wie_bei_der_suche(ids: list[int]) -> tuple[list[int], list[str]]:
        """Nur Bilder, deren Datei noch so groß ist wie bei der Dublettensuche."""
        erwartet = {b["id"]: b for g in (z.dubletten_ergebnis or {}).get("gruppen", []) for b in g["bilder"]}
        pfade = {}
        for a in range(0, len(ids), 900):
            teil = ids[a:a + 900]
            pfade.update({r["id"]: r["pfad"] for r in z.db.abfrage(
                f"SELECT id, pfad FROM bilder WHERE id IN ({','.join('?' * len(teil))})", teil)})
        ok, veraltet = [], []
        for i in ids:
            e, p = erwartet.get(i), pfade.get(i)
            if e is not None and p is not None and e.get("pfad") and p != e["pfad"]:
                veraltet.append(f"Bildnummer gehört inzwischen einer anderen Datei, bleibt liegen: {p}")
                continue
            if e is not None and p is not None:
                try:
                    groesse = Path(p).stat().st_size
                except OSError:
                    groesse = None  # fehlt: meldet bereinigen
                if groesse is not None and groesse != e["groesse"]:
                    veraltet.append(f"Seit der Suche verändert, bleibt liegen: {p}")
                    continue
            ok.append(i)
        return ok, veraltet

    def _quellen_pruefen(quellen: list):
        """Ein neuer Bilder-Ordner darf nicht in der Quarantäne liegen: der Indexlauf lässt alles darunter
        aus, die Bilder kämen still nie in den Index."""
        def norm(p):
            return os.path.normcase(os.path.abspath(str(p))).rstrip("\\/")
        qn = norm(quarantaene_ordner(z.e))
        alt = {norm(x) for x in z.e["quellen"]}
        for quelle in quellen:
            qu = norm(quelle)
            if qu not in alt and not Path(str(quelle)).is_absolute():
                # ein relativer Pfad hinge davon ab, aus welchem Ordner das Programm gestartet wurde
                raise HTTPException(400, f"„{quelle}“ ist kein vollständiger Pfad. Bitte den ganzen Pfad angeben, "
                                         "z. B. D:\\Bilder, oder den Ordner über „Wählen …“ aussuchen.")
            if qu not in alt and os.path.isfile(qu):
                raise HTTPException(400, f"„{quelle}“ ist eine Datei, kein Ordner. Bitte den Ordner angeben, in dem sie liegt.")
            if qu not in alt and (qu == qn or qu.startswith(qn + os.sep)):
                raise HTTPException(400, f"Dieser Ordner liegt im Quarantäne-Ordner ({quarantaene_ordner(z.e)}). "
                                         "Dort aussortierte Dateien liest der Index nie ein. Bitte einen anderen "
                                         "Ordner wählen oder in der Ansicht „Dubletten“ einen anderen "
                                         "Quarantäne-Ordner festlegen.")

    def _quarantaene_pruefen(q, quellen: list | None = None):
        """Die Quarantäne darf kein Bilder-Ordner sein und keinen enthalten: der Indexlauf lässt alles
        darunter aus, neue Fotos kämen sonst still nie mehr in den Index. Ein Unterordner geht."""
        if not q:
            return
        if not Path(str(q)).is_absolute():
            # ein relativer Pfad landete im Ordner, aus dem das Programm gestartet wurde
            raise HTTPException(400, "Bitte für den Quarantäne-Ordner einen vollständigen Pfad angeben, "
                                     "z. B. D:\\Aussortiert.")
        def norm(p):
            return os.path.normcase(os.path.abspath(str(p))).rstrip("\\/")
        qn = norm(q)
        for quelle in (z.e["quellen"] if quellen is None else quellen):
            qu = norm(quelle)
            if qu == qn or qu.startswith(qn + os.sep):
                raise HTTPException(400, f"Der Quarantäne-Ordner darf kein Bilder-Ordner sein und keinen "
                                         f"enthalten ({quelle}). Bitte einen eigenen Ordner wählen, z. B. "
                                         f"einen Unterordner wie {Path(quelle) / '_Aussortiert'}.")

    def _index_nicht_leer():
        # sonst hieße es nach der Suche „keine Dubletten“, obwohl noch gar kein Bild eingelesen ist
        if not z.db.eins("SELECT 1 FROM bilder LIMIT 1"):
            raise HTTPException(400, "Es sind noch keine Bilder im Index. Bitte zuerst links unten den Index erstellen.")

    def _nicht_bei_dublettensuche():
        # die Suche liest die Dateien am alten Platz: verschobene fehlten sonst still im Ergebnis
        if z.dubletten.status["laeuft"]:
            raise HTTPException(409, "Die Dublettensuche läuft noch. Bitte warten oder sie anhalten.")

    def _nicht_bei_dateipruefung():
        # verschobene Dateien fände die Prüfung nicht mehr und hielte sie für gelöscht; unter Windows ließe sich eine
        # Datei, die sie gerade liest, auch nicht verschieben
        if z.pruefung.status["laeuft"]:
            raise HTTPException(409, "Die Prüfung auf kaputte Dateien läuft noch. Bitte warten oder sie anhalten "
                                     "(sie macht später an derselben Stelle weiter).")

    def _quarantaene_wert(q) -> str:
        """Den Standardordner nicht mit vollem Pfad speichern (die Oberfläche schickt ihn so): nach dem
        Verschieben des Programmordners landete Aussortiertes sonst weiter am alten Ort."""
        q = str(q or "")
        return "" if q and umzug.norm(q) == umzug.norm(daten_ordner() / "dubletten-quarantaene") else q

    def _nicht_beim_sortieren():
        with z.sortier_lock:  # nicht zwischen Prüfen und Setzen in sortieren_start
            laeuft = z.sortier_status["laeuft"]
        if laeuft:
            raise HTTPException(409, "Das Sortieren läuft noch. Bitte warten, bis es fertig ist.")

    @app.get("/api/dateien-sperre")
    def dateien_sperre(fuer: str):
        """Warum sich gerade nicht sortieren, aussortieren oder zurücknehmen lässt (leer: geht). Die Oberfläche fragt
        vor der Rückfrage; entscheidend bleiben die Prüfungen beim Ausführen selbst."""
        if fuer not in ("sortieren", "rueckgaengig", "dubletten", "kaputt"):
            raise HTTPException(400, "Unbekannter Vorgang")
        if grund := z.dateien_sperre():
            return {"grund": grund}
        if fuer in ("sortieren", "rueckgaengig") and z.indexer.status["laeuft"]:
            return {"grund": "Der Index wird gerade erstellt. Bitte warten oder den Lauf anhalten."}
        try:
            if fuer != "kaputt":  # kaputte Dateien darf man auch während der Dublettensuche aussortieren
                _nicht_bei_dublettensuche()
            _nicht_bei_dateipruefung()
        except HTTPException as ex:
            return {"grund": ex.detail}
        return {"grund": ""}

    # ------------------------------------------------------------ Kaputte Dateien

    @app.get("/api/dateipruefung")
    def pruefung_lesen(liste: bool = False):
        """``liste``: die bisherigen Funde auch während einer Prüfung mitschicken (einmal nach dem Öffnen der Seite)."""
        d = z.e.get("dubletten") or {}
        # während des Laufs nur den Fortschritt (die Liste braucht den ganzen Index, die Oberfläche fragt oft)
        arbeitet = (z.dateien_lauf_stand or {}).get("text")
        laeuft = z.pruefung.status["laeuft"] or bool(arbeitet)
        dateien = None if arbeitet or (laeuft and not liste) else dateipruefung.liste(z.db)
        if dateien:
            # schon gerettet: die Oberfläche bietet „Retten“ dann nicht erneut an und warnt beim Aussortieren nicht
            schon = _schon_gerettet()
            for x in dateien:
                if x["pfad"] in schon:
                    x["gerettet"] = schon[x["pfad"]]
        return {"status": z.pruefung.status, "arbeitet": arbeitet, "ueberblick": None if laeuft else dateipruefung.ueberblick(z.db),
                "dateien": dateien, "vorschau_stand": str(vorschau_stand),
                "ziel": d.get("ziel", "quarantaene"), "quarantaene": str(quarantaene_ordner(z.e)),
                "papierkorb": papierkorb.verfuegbar()}

    @app.post("/api/dateipruefung/starten")
    def pruefung_starten(daten: dict = Body(default={})):
        _index_nicht_leer()
        modus = daten.get("modus", "gruendlich")
        if modus not in ("schnell", "gruendlich"):
            raise HTTPException(400, "Unbekannte Prüfart")
        with z.sortier_lock:
            if z.pruefung.status["laeuft"]:
                return {"gestartet": False}
            if grund := z.dateien_sperre():  # Dateien wandern gerade, siehe _nicht_bei_dateipruefung
                raise HTTPException(409, grund)
            z.pruef_stop.clear()
            z.pruefung.status.update(laeuft=True, phase="start", fertig=0, gesamt=0, gefunden=0, modus=modus,
                                     meldung="Wird gestartet ...")

        def lauf():
            try:
                with z.pruefung.drossel.hintergrund():
                    z.pruefung.ausfuehren(modus, alles=bool(daten.get("alles")))
            except Exception as ex:
                log.exception("Dateiprüfung fehlgeschlagen")
                z.pruefung.status.update(laeuft=False, phase="fehler", meldung=f"Fehler: {ex}")

        threading.Thread(target=lauf, daemon=True).start()
        return {"gestartet": True}

    @app.post("/api/dateipruefung/stop")
    def pruefung_stop():
        z.pruef_stop.set()
        return {"ok": True}

    def _auffaellig(ids) -> list[int]:
        """Nur Bilder, die die Prüfung als kaputt oder beschädigt gemeldet hat."""
        ids = [int(i) for i in ids]
        erg = []
        for a in range(0, len(ids), 900):
            teil = ids[a:a + 900]
            erg += [r["bild_id"] for r in z.db.abfrage(
                f"SELECT bild_id FROM dateipruefung WHERE bild_id IN ({','.join('?' * len(teil))}) "
                f"AND befund IN ({','.join('?' * len(dateipruefung.BEFUNDE))})", teil + list(dateipruefung.BEFUNDE))]
        return erg

    @app.post("/api/dateipruefung/aussortieren")
    def pruefung_aussortieren(daten: dict = Body(...)):
        """Kaputte Dateien in Quarantäne oder Papierkorb (wie bei den Dubletten, mit Rückgängig)."""
        if not z.aussortieren_lock.acquire(blocking=False):
            raise HTTPException(409, "Es wird gerade schon aussortiert.")
        try:
            with z.dateien_lauf("Dateien werden aussortiert …"):
                return _pruefung_aussortieren(daten)
        finally:
            z.aussortieren_lock.release()

    def _pruefung_aussortieren(daten: dict):
        if z.pruefung.status["laeuft"]:
            raise HTTPException(409, "Die Prüfung läuft noch.")
        _nicht_beim_sortieren()
        dateipruefung.schema(z.db)
        neu = {k: daten[k] for k in ("ziel", "quarantaene") if k in daten}
        if "quarantaene" in neu:
            neu["quarantaene"] = _pfad_eingabe(neu["quarantaene"])
        _quarantaene_pruefen(neu.get("quarantaene"))
        if "quarantaene" in neu:
            neu["quarantaene"] = _quarantaene_wert(neu["quarantaene"])
        if neu:
            z.e.aktualisieren({"dubletten": neu})
        d = z.e["dubletten"]
        # nach der Prüfung ersetzt oder repariert? Dann jetzt neu prüfen, eine heile Datei bleibt liegen
        gewaehlt = _auffaellig(daten.get("ids", []))
        weg = dateipruefung.noch_kaputt(z.db, gewaehlt)
        # seitdem geändert und gerade nicht lesbar (in einem anderen Programm geöffnet, nur in der Cloud)
        unklar = [f"Lässt sich gerade nicht prüfen (gesperrt oder nur in der Cloud), bleibt liegen: {p}"
                  for p in _pfade_von(set(_auffaellig(gewaehlt)) - set(weg)).values()]
        if unklar and not weg:
            raise HTTPException(400, unklar[0] + (f" (und {_dateien(len(unklar) - 1)} mehr)" if len(unklar) > 1 else ""))
        if gewaehlt and not weg:
            raise HTTPException(400, "Die gewählten Dateien sind inzwischen in Ordnung und bleiben liegen.")
        ort = "Papierkorb" if d.get("ziel") == "papierkorb" else "Quarantäne"
        eintrag = _aussortier_eintrag(f"Kaputte Dateien aussortiert ({ort})", weg)
        try:
            erg = dubletten.bereinigen(z.db, weg, set(), d.get("ziel", "quarantaene"), quarantaene_ordner(z.e),
                                       daten_ordner() / "protokolle", name="kaputt", protokoll_angelegt=eintrag,
                                       abbrechen=z.beenden.is_set)
        except ValueError as ex:
            raise HTTPException(400, str(ex))
        eintrag.abschliessen(erg)
        # Dateien, die es gar nicht mehr gibt (z. B. im Explorer gelöscht), aus dem Index nehmen: sonst
        # stünden sie bis zum nächsten Indexlauf weiter in der Liste
        erledigt = set(erg["erledigt"])
        # (nicht, wenn das ganze Laufwerk fehlt: abgezogene Platte, die Bilder sind nicht weg)
        fehlen = [i for i, p in _pfade_von(weg).items() if i not in erledigt and _wirklich_weg(p)]
        erg["fehlen"] = len(fehlen)
        erg["in_ordnung"] = len(gewaehlt) - len(weg) - len(unklar)  # seit der Prüfung ersetzt: bleiben liegen
        bilder_entfernen(z.db, erg["erledigt"] + fehlen)
        if _dubletten_ohne(set(erg["erledigt"]) | set(fehlen)):
            z.dubletten_ergebnis["kaputte_weg"] = True  # Rückgängig: dann fehlen sie dort, siehe _rueckgaengig
            dubletten_merken()
        erg["fehler_anzahl"] += len(unklar)
        erg["fehler"] = [("Datei nicht mehr vorhanden: " + f[16:]) if f.startswith("Nicht gefunden: ") else f
                         for f in (unklar + erg["fehler"])[:100]]
        return erg

    def _wirklich_weg(pfad: str) -> bool:
        """Datei gelöscht oder verschoben, nicht nur das Laufwerk abgezogen."""
        return not sortieren.vorhanden(pfad) and dateipruefung.erreichbar(pfad, z.e["quellen"])

    def _pfade_von(ids) -> dict[int, str]:
        """Bildnummer -> Pfad, in Blöcken (SQLite unter Windows nimmt höchstens 32766 Werte je Abfrage)."""
        ids, erg = list(ids), {}
        for a in range(0, len(ids), 900):
            teil = ids[a:a + 900]
            erg.update({r["id"]: r["pfad"] for r in z.db.abfrage(
                f"SELECT id, pfad FROM bilder WHERE id IN ({','.join('?' * len(teil))})", teil)})
        return erg

    def _gerettet_umziehen(umzug: list) -> None:
        """Sortieren und Rückgängig ändern Pfade: für gerettete Bilder merken, wohin Original und Kopie gewandert
        sind. Sonst galten sie danach als nicht gerettet, und „Retten“ legte eine zweite Kopie an."""
        if not umzug:
            return
        try:
            paare = _gerettet_paare()
            jetzt = datetime.now().isoformat(timespec="seconds")
            bekannt = {p for paar in paare.items() for p in paar}
            zeilen = [json.dumps({"op": "umzug", "von": alt, "nach": neu, "zeit": jetzt}, ensure_ascii=False)
                      for _id, alt, neu in umzug if alt in bekannt]
            if zeilen:
                with open(daten_ordner() / "protokolle" / "gerettet-umzug.jsonl", "a", encoding="utf-8") as f:
                    f.write("\n".join(zeilen) + "\n")
        except OSError:
            log.exception("Neue Pfade geretteter Bilder nicht gemerkt")

    def _schon_gerettet() -> dict[str, str]:
        """Original -> Rettungskopie aus früheren „Retten“-Läufen, solange die Kopie noch da ist."""
        return {quelle: ziel for quelle, ziel in _gerettet_paare().items() if sortieren.vorhanden(ziel)}

    def _gerettet_paare() -> dict[str, str]:
        """Original -> Rettungskopie nach den Protokollen, mit den Pfaden nach späterem Sortieren."""
        schritte = []
        for datei in sorted((daten_ordner() / "protokolle").glob("gerettet-*.jsonl")):
            try:
                zeilen = sortieren.protokoll_zeilen(datei.read_text("utf-8", errors="replace"))
            except OSError:
                continue
            for zeile in zeilen:
                try:
                    schritte.append(json.loads(zeile))
                except ValueError:  # beim Abschalten nur halb geschrieben: die übrigen Zeilen gelten trotzdem
                    pass
        # nach der Zeit: ein Umzug gilt nur für das, was davor gerettet wurde
        erg, quelle_von = {}, {}
        for e in sorted(schritte, key=lambda e: e.get("zeit") or ""):
            if e.get("op") == "kopie":
                erg[e["quelle"]] = e["ziel"]
                quelle_von[e["ziel"]] = e["quelle"]
            elif e.get("op") == "umzug" and e["von"] in erg:
                kopie = erg[e["nach"]] = erg.pop(e["von"])
                quelle_von[kopie] = e["nach"]
            elif e.get("op") == "umzug" and e["von"] in quelle_von:
                quelle = quelle_von[e["nach"]] = quelle_von.pop(e["von"])
                erg[quelle] = e["nach"]
        return erg

    @app.post("/api/dateipruefung/retten")
    def pruefung_retten(daten: dict = Body(...)):
        """Lesbaren Teil als neue Datei neben dem Original speichern. Das Original bleibt unverändert."""
        ids = _auffaellig(daten.get("ids", []))
        if not ids:
            raise HTTPException(400, "Keine kaputten Dateien gewählt.")
        if not z.retten_lock.acquire(blocking=False):  # Doppelklick: sonst zwei Kopien
            raise HTTPException(409, "Es wird gerade schon gerettet.")
        # Sortieren, Aussortieren und Rückgängig dürfen die Dateien solange nicht verschieben: die Kopie bliebe sonst
        # am alten Platz liegen, und „Retten“ fände sie später nicht mehr
        if not z.aussortieren_lock.acquire(blocking=False):
            z.retten_lock.release()
            raise HTTPException(409, z.dateien_sperre() or "Bitte kurz warten.")
        try:
            _nicht_beim_sortieren()
            with z.dateien_lauf("Lesbares wird gerettet …"):
                return _retten(ids)
        finally:
            z.aussortieren_lock.release()
            z.retten_lock.release()

    def _retten(ids: list[int]) -> dict:
        protokolle_ordner = daten_ordner() / "protokolle"
        protokolle_ordner.mkdir(parents=True, exist_ok=True)
        prot = protokolle_ordner / f"gerettet-{datetime.now():%Y%m%d-%H%M%S-%f}.jsonl"
        gerettet, fehler = [], []
        eintrag = vorhaben = None
        fertig = False
        try:
            vorhaben = sortieren.Vorhaben(prot)
            pfade = _pfade_von(ids)
            schon = _schon_gerettet()
            with open(prot, "a", encoding="utf-8") as f:
                for i in ids:
                    if z.beenden.is_set():  # Fenster zu: aktuelle Datei ist fertig, der Rest später
                        break
                    if i not in pfade:
                        continue
                    if pfade[i] in schon:
                        fehler.append(f"{Path(pfade[i]).name}: schon gerettet als {Path(schon[pfade[i]]).name}")
                        continue
                    try:
                        r = dateipruefung.retten(Path(pfade[i]),
                                                 lambda ziel: vorhaben.setzen(op="gerettet", ziel=str(ziel)))
                    except FileNotFoundError:
                        fehler.append(f"{Path(pfade[i]).name}: Datei nicht mehr vorhanden")
                        continue
                    except Exception as ex:
                        fehler.append(f"{Path(pfade[i]).name}: {sortieren.fehler_text(ex, Path(pfade[i]))}")
                        continue
                    # "kopie": Rückgängig löscht die neue Datei wieder (solange das Original noch da ist)
                    try:
                        f.write(json.dumps({"op": "kopie", "quelle": pfade[i], "ziel": r["ziel"],
                                            "stand": sortieren._stand(Path(r["ziel"])),
                                            "original_stand": sortieren._stand(Path(pfade[i])),
                                            "zeit": datetime.now().isoformat(timespec="seconds")},
                                           ensure_ascii=False) + "\n")
                        f.flush()
                    except OSError as ex:  # Platte voll: ohne Eintrag ließe sich die Kopie nicht zurücknehmen
                        Path(r["ziel"]).unlink(missing_ok=True)
                        fehler.insert(0, f"Protokoll nicht schreibbar, angehalten ({ex})")
                        break
                    gerettet.append(dict(r, id=i))
                    if eintrag is None:  # gleich eintragen: auch ein abgebrochener Lauf lässt sich zurücknehmen
                        with z.db.verbindung() as v:
                            eintrag = v.execute("INSERT INTO protokolle (datei, zeit, beschreibung) VALUES (?,?,?)",
                                                (str(prot), datetime.now().isoformat(timespec="seconds"),
                                                 "Kaputte Bilder gerettet (Kopien), abgebrochen")).lastrowid
                        z.dateien_lauf_stand["protokoll_id"] = eintrag
            if gerettet:
                with z.db.verbindung() as v:
                    v.execute("UPDATE protokolle SET beschreibung=? WHERE id=?",
                              (f"Kaputte Bilder gerettet (Kopien), {_dateien(len(gerettet))}", eintrag))
            fertig = True
        finally:
            if not gerettet:
                try:
                    prot.unlink(missing_ok=True)
                except OSError:
                    pass
            if vorhaben and (fertig or not gerettet):
                vorhaben.fertig()
            elif vorhaben:  # Kopie da, aber nicht unter „Bisherige Läufe“ (Index gesperrt): beim nächsten Start nachholen
                vorhaben.schliessen()
        return {"gerettet": gerettet, "fehler": fehler[:100], "fehler_anzahl": len(fehler)}

    @app.post("/api/dateipruefung/in-ordnung")
    def pruefung_in_ordnung(daten: dict = Body(...)):
        """Fehlalarm: Datei nicht mehr melden, bis sie sich ändert."""
        ids = _auffaellig(daten.get("ids", []))
        n = dateipruefung.als_ok_markieren(z.db, ids)
        _dubletten_ohne_warnung(set(ids))
        return {"geaendert": n}

    def _dubletten_ohne_warnung(ids: set[int]) -> None:
        """„Ist in Ordnung“: im Dublettenergebnis galten die Bilder sonst bis zur nächsten Suche weiter als beschädigt,
        und der Vorschlag sortierte sie deshalb aus."""
        dubletten_auffrischen()
        if not z.dubletten_ergebnis or z.dubletten.status["laeuft"]:
            return
        geaendert = False
        for g in z.dubletten_ergebnis["gruppen"]:
            if not any(b.get("beschaedigt") and b["id"] in ids for b in g["bilder"]):
                continue
            neu = dubletten.gruppe_bauen(z.db, [b["id"] for b in g["bilder"]], g["art"])
            if neu is not None:
                groesse = {b["id"]: b["groesse"] for b in g["bilder"]}
                for b in neu["bilder"]:  # die von der Suche: daran erkennt das Bereinigen seitdem veränderte Dateien
                    b["groesse"] = groesse[b["id"]]
                g.update(neu)
                geaendert = True
        if geaendert:
            dubletten_merken()

    # ------------------------------------------------------------ Oberfläche

    @app.exception_handler(Exception)
    async def fehler(_req, ex):
        log.exception("Fehler")
        return JSONResponse({"detail": fehler_text(ex)}, status_code=500)

    _abstuerze_nachholen()
    app.mount("/", StaticFiles(directory=STATIC, html=True), name="static")
    return app
