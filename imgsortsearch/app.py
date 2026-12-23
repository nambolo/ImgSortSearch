"""Startet Server und Fenster. Ohne pywebview öffnet sich der Browser."""
from __future__ import annotations

import argparse
import errno
import json
import logging
import os
import shutil
import socket
import sqlite3
import sys
import threading
import time
import urllib.request
import webbrowser

from .datenbank import ist_beschaedigt
from .einstellungen import PROGRAMM_ORDNER, daten_ordner


def _freier_port(wunsch: int) -> int:
    # Zuletzt 0 (das System sucht einen freien aus): Windows reserviert z. B. für Hyper-V, WSL und Docker ganze
    # Blöcke von 100 Ports, dann sind womöglich alle 20 Nachbarn gesperrt
    wunsch = wunsch if 0 < wunsch < 65536 else 8765
    for port in [p for p in range(wunsch, wunsch + 20) if p < 65536] + [0]:
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
                return s.getsockname()[1]
            except OSError:
                continue
    raise RuntimeError("Kein freier Port gefunden")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="imgsortsearch")
    ap.add_argument("--browser", action="store_true", help="im Browser statt im eigenen Fenster öffnen")
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--ohne-fenster", action="store_true", help="nur den Server starten")
    args = ap.parse_args(argv)

    logdatei = daten_ordner() / "imgsortsearch.log"
    sperre = _instanz_sperren()
    if sperre is not None:  # nur wenn sonst niemand hineinschreibt
        _log_begrenzen(logdatei)
    handler: list[logging.Handler] = [logging.FileHandler(logdatei, encoding="utf-8")]
    if sys.stdout is None or sys.stderr is None:  # gestartet mit pythonw.exe (ohne Konsole)
        # print() und Tracebacks landen ebenfalls im Log; kein zweiter StreamHandler, sonst steht alles doppelt drin
        sys.stdout = sys.stderr = open(logdatei, "a", encoding="utf-8", buffering=1)
    else:
        handler.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        handlers=handler)
    if sperre is None:
        # start.bat doppelt geklickt (das Fenster braucht ein paar Sekunden): kein zweites Programm auf
        # demselben Index starten, sondern das laufende Fenster zeigen
        logging.getLogger(__name__).info("ImgSortSearch läuft schon, hole das vorhandene Fenster nach vorne")
        sperre = _zeigen_oder_uebernehmen()
        if sperre is None:
            return 0
    _instanz_merken(0)  # startet noch; in der Datei steht sonst der Port vom letzten Mal
    import uvicorn
    from .server import Zustand, erstelle_app

    zustand = Zustand()
    zustand.sicherung_starten()
    port = _freier_port(args.port or int(zustand.e.get("port", 8765)))
    app = erstelle_app(zustand)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", log_config=None))
    url = f"http://127.0.0.1:{port}/"
    from .version import programm_version
    stand = programm_version()
    logging.getLogger(__name__).info("ImgSortSearch %s", stand["text"])
    # Startadresse mit Programmstand: Ältere Fassungen schickten index.html ohne Cache-Control, das Fenster
    # (WebView2) hielt sie dann eine Weile für frisch und zeigte nach einem Update die alte Oberfläche.
    # Eine neue Adresse je Stand umgeht diesen Zwischenspeicher sicher.
    fenster_url = f"{url}?stand={stand['commit'] or stand['version']}"
    _instanz_merken(port)

    if args.ohne_fenster:
        print(f"ImgSortSearch läuft auf {url}")
        try:
            server.run()
        except KeyboardInterrupt:  # uvicorn reicht Strg+C weiter: trotzdem ordentlich beenden
            pass
        return _beenden(zustand, server, None)

    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    for _ in range(300):
        if server.started or not t.is_alive():
            break
        time.sleep(0.1)
    if not server.started:
        logging.getLogger(__name__).error("Server konnte nicht starten (Port %s)", port)
        _instanz_merken(FEHLER_OFFEN)
        fehler_melden(f"ImgSortSearch konnte nicht starten (Port {port}).\n\n"
                      f"Einzelheiten stehen in {logdatei}")
        return 1

    webview = None
    if not args.browser:
        try:
            import webview  # pywebview: eigenes Fenster (unter Windows mit Edge WebView2)
        except ImportError:
            webview = None
    if webview is not None and _nur_alter_internet_explorer():
        # Ohne Edge-WebView2 nimmt pywebview den alten Internet Explorer: die Oberfläche bliebe dort leer
        logging.getLogger(__name__).warning("Edge WebView2 fehlt, öffne den Browser. Abhilfe: 'WebView2 Runtime' "
                                            "von microsoft.com installieren.")
        webview = None
    if webview is not None:
        try:
            fenster = webview.create_window("ImgSortSearch", fenster_url, width=1440, height=900, min_size=(960, 640),
                                            background_color="#0f1115", maximized=_bildschirm_zu_klein(webview))
            zustand.fenster = fenster
            # Browserdaten (localStorage, Cache) im Datenordner statt im Benutzerprofil, und dauerhaft
            webview.start(private_mode=False, storage_path=str(daten_ordner() / "fenster"))
        except Exception:
            # z. B. fehlende WebView2-Laufzeit: dann eben im Browser
            logging.getLogger(__name__).exception("Eigenes Fenster nicht möglich, öffne den Browser")
            zustand.fenster = None
        else:
            return _beenden(zustand, server, t)

    zustand.im_browser = True
    webbrowser.open(fenster_url)
    print(f"ImgSortSearch läuft auf {url}  (Beenden mit Strg+C)")
    try:
        while t.is_alive() and not zustand.beenden.is_set():  # „Programm beenden“ in der Oberfläche
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    return _beenden(zustand, server, t)


def _log_begrenzen(logdatei, hoechstens: int = 10_000_000) -> None:
    """Das Log wuchs sonst mit jedem Lauf ohne Ende. Der vorige Teil bleibt als imgsortsearch.alt.log."""
    try:
        if logdatei.stat().st_size > hoechstens:
            os.replace(logdatei, logdatei.with_name("imgsortsearch.alt.log"))
    except OSError:
        pass


def _zeigen_oder_uebernehmen(warten: float = 75.0):
    """Zweiter Start: das laufende Fenster nach vorne holen (Ergebnis None). Wird das andere Programm gerade
    beendet (es macht noch die aktuelle Datei fertig), auf sein Ende warten und dann selbst starten
    (Ergebnis: die Sperre). Früher öffnete sich dann ein Browser mit einer Seite, die gleich darauf tot war."""
    ende = time.monotonic() + warten
    while True:
        if _vorhandenes_zeigen(0):
            return None
        sperre = _instanz_sperren()
        if sperre is not None:
            return sperre
        if _gemerkter_port() == FEHLER_OFFEN:  # sonst hieß es nach langem Warten, das Fenster öffne sich von selbst
            fehler_melden("ImgSortSearch konnte vorhin nicht starten, und die Meldung dazu ist noch offen (womöglich hinter "
                          "anderen Fenstern).\n\nBitte dort nachlesen, die Meldung schließen und dann erneut starten.")
            return None
        if time.monotonic() > ende:
            if _gemerkter_port() == 0:
                # z. B. Umbau eines großen Index nach einem Update: hier ja nicht zum Task-Manager raten
                logging.getLogger(__name__).warning("Das andere ImgSortSearch startet noch")
                fehler_melden("ImgSortSearch startet gerade noch. Nach einem Update kann das bei vielen Bildern einige "
                              "Minuten dauern.\n\nBitte warten, das Fenster öffnet sich von selbst.")
                return None
            logging.getLogger(__name__).warning("Laufendes ImgSortSearch antwortet nicht")
            fehler_melden("ImgSortSearch läuft schon, antwortet aber nicht.\n\nBitte im Task-Manager den Prozess "
                          "„pythonw.exe“ beenden oder den Rechner neu starten und dann erneut starten.")
            return None
        time.sleep(0.5)


def fehler_melden(text: str) -> None:
    """Fehler beim Start sichtbar machen: mit pythonw.exe gibt es keine Konsole, ein Doppelklick auf start.bat
    bliebe sonst ohne jede Reaktion."""
    if sys.platform != "win32":
        print(text, file=sys.stderr)
        return
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, "ImgSortSearch", 0x10 | 0x10000)  # Fehlersymbol, Vordergrund
    except Exception:
        logging.getLogger(__name__).exception("Meldung konnte nicht gezeigt werden")


def starten() -> int:
    """main() für start.bat: ein Absturz beim Start wird angezeigt, nicht nur ins Log geschrieben."""
    try:
        return main()
    except Exception as ex:
        logging.getLogger(__name__).exception("Start fehlgeschlagen")
        if _gemerkter_port() == 0:  # sonst gehört die Datei einem anderen, laufenden Programm
            _instanz_merken(FEHLER_OFFEN)
        fehler_melden(f"ImgSortSearch konnte nicht starten:\n{type(ex).__name__}: {ex}\n\n{_abhilfe(ex)}")
        return 1


def _abhilfe(ex: Exception) -> str:
    # ohne daten_ordner(): lässt der sich nicht anlegen, scheiterte sonst auch die Meldung darüber
    ordner = os.environ.get("IMGSORTSEARCH_HOME") or str(PROGRAMM_ORDNER / "daten")
    if isinstance(ex, ImportError):
        return "Ein Programmpaket fehlt. Bitte install.bat (oder update.bat) noch einmal ausführen."
    if isinstance(ex, (SyntaxError, UnicodeDecodeError)):  # nach einem Stromausfall z. B. eine Datei voller Nullen
        return "Programmdateien sind beschädigt. Bitte update.bat ausführen (Bilder, Index und Einstellungen bleiben erhalten)."
    if isinstance(ex, PermissionError):
        return (f"Im Datenordner {ordner} darf das Programm nicht schreiben. Bitte den Programmordner an einen Ort "
                "mit Schreibrechten legen (z. B. D:\\ImgSortSearch, nicht „Programme“) und install.bat ausführen.")
    if ist_beschaedigt(ex):
        return (f"Die Index-Datei ist beschädigt. Deine Bilder sind davon nicht betroffen.\n"
                "Bitte das Programm noch einmal starten, es stellt Personennamen und Kategorien dann aus der Sicherung "
                f"wieder her.\n\nHilft das nicht: im Ordner {ordner} alle Dateien, die mit „index.sqlite“ beginnen, in einen anderen Ordner "
                "verschieben (nicht löschen) und das Programm neu starten. Der Index muss dann neu erstellt werden.")
    if isinstance(ex, sqlite3.OperationalError):
        if "readonly" in str(ex) or "unable to open" in str(ex):
            return (f"Die Index-Datei lässt sich nicht beschreiben. Bitte prüfen, ob im Ordner {ordner} die Dateien, die mit "
                    "„index.sqlite“ beginnen, schreibgeschützt sind (Rechtsklick, Eigenschaften).")
        if "locked" in str(ex):
            return ("Ein anderes Programm benutzt gerade die Index-Datei (z. B. eine Datensicherung). Bitte kurz warten und "
                    f"das Programm dann neu starten. Einzelheiten stehen in {os.path.join(ordner, 'imgsortsearch.log')}")
        if "disk I/O" in str(ex) and not _platte_voll(ordner):
            return (f"Die Festplatte meldet einen Lese- oder Schreibfehler. Bitte prüfen, ob das Laufwerk mit dem Ordner {ordner} "
                    "richtig angeschlossen ist, und das Programm neu starten.")
    if (isinstance(ex, sqlite3.OperationalError) and ("full" in str(ex) or "disk I/O" in str(ex))) or getattr(ex, "errno", None) == errno.ENOSPC:
        return f"Die Festplatte ist voll. Bitte Platz schaffen (Ordner {ordner}) und das Programm neu starten."
    return f"Einzelheiten stehen in {os.path.join(ordner, 'imgsortsearch.log')}"


def _platte_voll(ordner: str) -> bool:
    """SQLite meldet eine volle Platte beim Öffnen des Index als Lese- oder Schreibfehler (-shm-Datei ohne Platz)."""
    try:
        return shutil.disk_usage(ordner).free < 10_000_000
    except OSError:
        return False


def _instanz_sperren():
    """Sperrdatei im Datenordner, solange das Programm läuft (das System gibt sie beim Beenden frei,
    auch nach einem Absturz). None: ein anderes ImgSortSearch hält sie schon."""
    f = open(daten_ordner() / "instanz.lock", "a+")
    try:
        if sys.platform == "win32":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    return f


FEHLER_OFFEN = -1  # statt des Ports: der Start ist gescheitert, die Meldung dazu steht noch auf dem Bildschirm


def _gemerkter_port() -> int | None:
    try:
        return json.loads((daten_ordner() / "instanz.json").read_text(encoding="utf-8"))["port"]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _instanz_merken(port: int) -> None:
    """Port für den zweiten Start; 0, solange das Programm noch startet."""
    try:
        (daten_ordner() / "instanz.json").write_text(json.dumps({"port": port}), encoding="utf-8")
    except OSError:
        pass


def _vorhandenes_zeigen(warten: float = 20.0) -> bool:
    """Das laufende Programm bitten, sein Fenster nach vorne zu holen; ohne eigenes Fenster den Browser öffnen.
    Wartet, falls das andere Programm gerade erst startet."""
    ende = time.monotonic() + warten
    while True:
        try:
            port = int(json.loads((daten_ordner() / "instanz.json").read_text(encoding="utf-8"))["port"])
            if port <= 0:
                raise ConnectionError("startet noch")
            url = f"http://127.0.0.1:{port}/"
            anfrage = urllib.request.Request(url + "api/fenster/vorholen", data=b"", method="POST",
                                             headers={"x-imgsortsearch": "1"})
            # ohne Proxy: unter Windows nimmt urllib den eingestellten Proxy sonst auch für den eigenen Rechner
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(anfrage, timeout=3) as r:
                if not json.loads(r.read() or b"{}").get("fenster"):
                    webbrowser.open(url)
            return True
        except Exception:
            if time.monotonic() > ende:
                return False
            time.sleep(0.5)


def _bildschirm_zu_klein(webview) -> bool:
    """Auf Laptops (z. B. 1366x768) ragte das 1440x900-Fenster unten unter die Taskleiste: dann maximiert öffnen."""
    try:
        b = webview.screens[0]
        return b.width < 1500 or b.height < 1000
    except Exception:
        return False


def _nur_alter_internet_explorer() -> bool:
    """True, wenn pywebview unter Windows mangels WebView2 auf MSHTML (Internet Explorer) ausweichen würde."""
    if sys.platform != "win32":
        return False
    try:
        from webview.platforms import winforms  # entscheidet beim Import, welche Engine es nimmt
        return getattr(winforms, "renderer", "") == "mshtml"
    except Exception:  # Prüfung nicht möglich: pywebview selbst entscheiden lassen
        return False


def _beenden(zustand, server, t, warten: float = 60.0) -> int:
    """Fenster zu: laufende Arbeiten anhalten. Sortieren und Aussortieren machen die aktuelle Datei noch fertig,
    sonst bräche das Programmende mitten im Kopieren oder Verschieben ab (halbe Zwischendatei im Ziel, oder ein
    Bild läge doppelt da, ohne dass Rückgängig davon weiß)."""
    zustand.beenden.set()
    zustand.indexer.stoppen()
    zustand.sortier_stop.set()
    zustand.dubletten_stop.set()
    zustand.pruef_stop.set()
    ende = time.monotonic() + warten
    while time.monotonic() < ende and (zustand.sortier_status.get("laeuft") or zustand.aussortieren_lock.locked()
                                       or zustand.retten_lock.locked()):
        time.sleep(0.1)
    zustand.indexer.stoppen()  # nach dem Sortieren startet womöglich ein Indexlauf (neues Modell): auch anhalten
    server.should_exit = True
    if t is not None:
        t.join(timeout=5)
    zustand.sicherung.bei_bedarf(zustand.db, sofort=True)
    return 0
