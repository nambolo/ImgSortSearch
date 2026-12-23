"""Fehlersuche Runde 9: Start, Einstellungsdatei, Datenbank, Umzug des Programmordners, Schnittstelle."""
from __future__ import annotations

import json
import os
import shutil
import socket
import sqlite3
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import mache_bild
from imgsortsearch import app
from imgsortsearch.einstellungen import STANDARD, Einstellungen

WURZEL = Path(__file__).resolve().parent.parent
KOPF = {"x-imgsortsearch": "1"}


def _client(z):
    from imgsortsearch.server import erstelle_app
    return TestClient(erstelle_app(z), headers=KOPF)


# ---------------------------------------------------------------- Einstellungen

@pytest.mark.parametrize("falsch", [
    {"ocr": "x"}, {"ocr": None}, {"quellen": None}, {"quellen": "C:\\x"}, {"schwelle": None}, {"schwelle": "abc"},
    {"themen": None}, {"themen": ["x"]}, {"kategorien": [{}]}, {"kategorien": None}, {"port": "abc"},
    {"beschreibung": {"ausfuehrlich": None}}, {"arbeitszeit": {"wochentage": None}}, {"karte": {"online": "ja"}},
])
def test_unpassende_einstellung_wird_abgelehnt(zustand, falsch):
    """Vorher gespeichert: danach scheiterte jede Anfrage, auch nach einem Neustart."""
    c = _client(zustand)
    vorher = json.dumps(zustand.e.werte)
    assert c.post("/api/einstellungen", json=falsch).status_code == 400
    assert json.dumps(zustand.e.werte) == vorher and json.dumps(Einstellungen().werte) == vorher
    assert c.get("/api/status").status_code == c.get("/api/filter").status_code == 200


def test_unendlich_wird_abgelehnt(zustand):
    c = _client(zustand)
    r = c.post("/api/einstellungen", content='{"schwelle": 1e999}', headers={"content-type": "application/json"})
    assert r.status_code == 400 and c.get("/api/einstellungen").status_code == 200


@pytest.mark.parametrize("inhalt", ["[1]", "5", "null", "\0\0\0", ""])
def test_defekte_datei_nimmt_vorherigen_stand(heim, inhalt):
    e = Einstellungen()
    e.aktualisieren({"quellen": ["/a"]})
    e.aktualisieren({"schwelle": 2.0})
    e.datei.write_text(inhalt)
    neu = Einstellungen()
    assert neu["quellen"] == ["/a"]
    assert e.datei.with_name("einstellungen.json.defekt").read_text() == inhalt
    assert Einstellungen()["quellen"] == ["/a"]  # gleich wieder gespeichert


def test_defekte_datei_ohne_sicherung(heim):
    (heim / "daten").mkdir()
    (heim / "daten" / "einstellungen.json").write_text("[1]")
    assert Einstellungen().werte == STANDARD


def test_datei_mit_unpassenden_werten_startet_trotzdem(heim):
    (heim / "daten").mkdir()
    (heim / "daten" / "einstellungen.json").write_text(json.dumps(
        {"ocr": None, "port": "x", "quellen": ["/a", None], "schwelle": 2, "eigenes": 1}))
    e = Einstellungen()
    assert e["ocr"] == STANDARD["ocr"] and e["port"] == 8765 and e["quellen"] == ["/a"]
    assert e["schwelle"] == 2 and e["eigenes"] == 1


def test_speichern_scheitert_dann_gilt_der_alte_stand(heim, monkeypatch):
    e = Einstellungen()

    def voll(*_a):
        raise OSError(28, "Kein Platz")
    monkeypatch.setattr(os, "fsync", voll)
    with pytest.raises(OSError):
        e.aktualisieren({"schwelle": 9.0})
    assert e["schwelle"] == STANDARD["schwelle"]


def test_speichern_wartet_auf_gesperrte_datei(heim, monkeypatch):
    e = Einstellungen()
    echt, versuche = Path.replace, []

    def gesperrt(self, ziel):
        versuche.append(1)
        if len(versuche) < 3:
            raise PermissionError(13, "in Benutzung")
        return echt(self, ziel)
    monkeypatch.setattr(Path, "replace", gesperrt)
    e.aktualisieren({"schwelle": 9.0})
    assert Einstellungen()["schwelle"] == 9.0


# ---------------------------------------------------------------- Programmordner verschoben

@pytest.mark.parametrize("vor_dieser_version", [True, False])
def test_umzug_rueckgaengig_und_quarantaene(zustand, heim, monkeypatch, vor_dieser_version):
    """Dubletten aussortiert, Programmordner verschoben: Rückgängig fand sein Protokoll nicht mehr."""
    from imgsortsearch.server import Zustand
    quelle = heim / "backup"
    shutil.copy2(quelle / "a.jpg", quelle / "a_kopie.jpg")
    c = _client(zustand)
    c.post("/api/index/start")
    zustand.indexer._thread.join(60)
    zustand.dubletten_ergebnis, zustand.dubletten_geladen = zustand.dubletten.ausfuehren(), True
    d = c.get("/api/dubletten?gruppen=true").json()
    g = next(g for g in d["ergebnis"]["gruppen"] if g["art"] == "gleich" or len(g["bilder"]) == 2)
    ids = {b["name"]: b["id"] for b in g["bilder"]}
    # die Oberfläche schickt den angezeigten Standardordner mit
    r = c.post("/api/dubletten/bereinigen", json={"ziel": "quarantaene", "quarantaene": d["quarantaene"], "gruppen": [
        {"nr": g["nr"], "behalten": [ids["a.jpg"]], "weg": [ids["a_kopie.jpg"]]}]})
    assert r.status_code == 200 and not (quelle / "a_kopie.jpg").exists()
    assert zustand.e["dubletten"]["quarantaene"] == ""  # Standardordner nicht mit vollem Pfad merken
    alt = heim / "daten"
    if vor_dieser_version:
        zustand.e.aktualisieren({"dubletten": {"quarantaene": str(alt / "dubletten-quarantaene")}})
        with zustand.db.verbindung() as v:
            v.execute("DELETE FROM meta WHERE schluessel='daten_ordner'")
    zustand.db._con().execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    neu = heim / "Neuer Ordner" / "daten"
    neu.parent.mkdir()
    alt.rename(neu)
    monkeypatch.setenv("IMGSORTSEARCH_HOME", str(neu))
    z = Zustand()
    c = _client(z)
    assert Path(c.get("/api/dubletten").json()["quarantaene"]) == neu / "dubletten-quarantaene"
    p = c.get("/api/protokolle").json()["protokolle"][0]
    r = c.post(f"/api/protokolle/{p['id']}/rueckgaengig?echt=true")
    assert r.status_code == 200 and r.json()["anzahl"] == 1 and not r.json()["fehlgeschlagen"]
    assert (quelle / "a_kopie.jpg").exists() and not alt.exists()


def test_ohne_umzug_bleibt_alles(zustand, heim):
    from imgsortsearch import umzug
    prot = heim / "daten" / "protokolle" / "x.jsonl"
    prot.parent.mkdir(parents=True, exist_ok=True)
    prot.write_text('{"op": "kopie", "quelle": "/a", "ziel": "/b"}\n{halb', "utf-8")
    with zustand.db.verbindung() as v:
        v.execute("INSERT INTO protokolle (datei) VALUES (?)", (str(prot),))
    vorher = prot.stat().st_mtime_ns
    assert umzug.nachfuehren(zustand.db, zustand.e, heim / "daten") is False
    assert prot.stat().st_mtime_ns == vorher


def test_umschreiben_nur_ganze_ordnernamen():
    from imgsortsearch.umzug import _umschreiben
    assert _umschreiben("/p/daten/x.jpg", ["/p/daten"], "/q/daten") == "/q/daten/x.jpg"
    assert _umschreiben("/p/daten2/x.jpg", ["/p/daten"], "/q/daten") == "/p/daten2/x.jpg"


# ---------------------------------------------------------------- Datenbank

def test_zuruecksetzen_gibt_platz_frei(zustand, heim):
    db = zustand.db
    with db.verbindung() as v:
        v.executemany("INSERT INTO bilder (pfad, clip) VALUES (?,?)",
                      [(f"/x/{i}", os.urandom(1024)) for i in range(3000)])
    db.zuruecksetzen()
    assert sum(p.stat().st_size for p in (heim / "daten").glob("index.sqlite*")) < 1_000_000


def test_zuruecksetzen_auch_wenn_vacuum_scheitert(zustand, heim, monkeypatch):
    """Platte voll: der Index war schon leer, die alten Vorschaubilder blieben aber liegen."""
    c = _client(zustand)
    c.post("/api/index/start")
    zustand.indexer._thread.join(60)
    assert list((heim / "daten" / "vorschau").rglob("*.jpg"))
    con = zustand.db._con()

    class Voll:
        def __getattr__(self, n):
            return getattr(con, n)

        def execute(self, sql, *a):
            if sql == "VACUUM":
                raise sqlite3.OperationalError("database or disk is full")
            return con.execute(sql, *a)
    monkeypatch.setattr(zustand.db, "_con", lambda: Voll())
    zustand.db.zuruecksetzen()
    assert zustand.db.eins("SELECT COUNT(*) FROM bilder")[0] == 0


def test_kein_indexlauf_waehrend_des_zuruecksetzens(zustand, monkeypatch):
    c = _client(zustand)
    mitten, weiter, gestartet = threading.Event(), threading.Event(), []
    echt = zustand.db.zuruecksetzen

    def langsam(merken=None):
        mitten.set()
        weiter.wait(10)
        return echt(merken)
    monkeypatch.setattr(zustand.db, "zuruecksetzen", langsam)
    t = threading.Thread(target=lambda: c.post("/api/index/zuruecksetzen", json={"bestaetigt": True}))
    t.start()
    assert mitten.wait(10)
    t2 = threading.Thread(target=lambda: gestartet.append(zustand.indexer.starten()))
    t2.start()
    t2.join(0.5)
    assert not gestartet and not zustand.indexer.status["laeuft"]
    weiter.set()
    t.join(10)
    t2.join(10)
    assert gestartet == [True]
    zustand.indexer._thread.join(60)
    assert zustand.db.eins("SELECT COUNT(*) FROM bilder")[0] == 5


def test_neues_gesicht_zeigt_keinen_alten_ausschnitt(zustand, heim):
    alt = heim / "daten" / "gesichter" / "1.jpg"
    mache_bild(alt)
    _client(zustand).post("/api/index/start")
    zustand.indexer._thread.join(60)
    assert zustand.db.eins("SELECT 1 FROM gesichter WHERE id=1") and not alt.exists()


# ---------------------------------------------------------------- Schnittstelle

def test_fremde_seiten_abgewiesen(zustand):
    c = _client(zustand)
    for herkunft, code in (("cross-site", 403), ("same-site", 403), ("same-origin", 200), ("none", 200)):
        assert c.get("/api/status", headers={"sec-fetch-site": herkunft}).status_code == code
    assert c.get("/", headers={"sec-fetch-site": "cross-site"}).headers["x-frame-options"] == "DENY"


# ---------------------------------------------------------------- Start

def test_port_ausweichen(monkeypatch):
    echt = socket.socket.bind

    def reserviert(self, adresse):  # Windows: Hyper-V hat den ganzen Block belegt
        if adresse[1]:
            raise PermissionError(13, "reserviert")
        return echt(self, adresse)
    monkeypatch.setattr(socket.socket, "bind", reserviert)
    assert app._freier_port(8765) > 0


@pytest.mark.parametrize("wunsch", [0, 99999, -1, 65535])
def test_unmoeglicher_port(wunsch):
    assert 0 < app._freier_port(wunsch) < 65536


def test_log_waechst_nicht_ohne_ende(tmp_path):
    log = tmp_path / "imgsortsearch.log"
    log.write_text("x" * 100)
    app._log_begrenzen(log, 1000)
    assert log.exists()
    app._log_begrenzen(log, 50)
    assert not log.exists() and (tmp_path / "imgsortsearch.alt.log").stat().st_size == 100


@pytest.mark.parametrize("fehler, hinweis", [
    (ModuleNotFoundError("No module named 'uvicorn'"), "install.bat"),
    (PermissionError(13, "Zugriff verweigert"), "Schreibrechte"),
    (sqlite3.DatabaseError("database disk image is malformed"), "index.sqlite"),
    (sqlite3.OperationalError("database is locked"), "imgsortsearch.log"),
])
def test_startfehler_nennt_abhilfe(monkeypatch, tmp_path, fehler, hinweis):
    # Datenordner lässt sich nicht anlegen (unter einer Datei): die Meldung muss trotzdem kommen
    (tmp_path / "datei").write_text("")
    monkeypatch.setenv("IMGSORTSEARCH_HOME", str(tmp_path / "datei" / "daten"))
    gemeldet = []
    monkeypatch.setattr(app, "fehler_melden", gemeldet.append)

    def main():
        raise fehler
    monkeypatch.setattr(app, "main", main)
    assert app.starten() == 1
    assert hinweis in gemeldet[0]


def test_zweiter_start_ohne_proxy(monkeypatch, zustand, heim):
    """Mit eingestelltem Proxy ging die Anfrage an den eigenen Rechner sonst an den Proxy."""
    import http.server

    class S(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"fenster": true}')

        def log_message(self, *a):
            pass
    s = http.server.HTTPServer(("127.0.0.1", 0), S)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
    monkeypatch.delenv("no_proxy", raising=False)
    monkeypatch.delenv("NO_PROXY", raising=False)
    app._instanz_merken(s.server_port)
    try:
        assert app._vorhandenes_zeigen(0) is True
    finally:
        s.shutdown()


# ---------------------------------------------------------------- Skripte (Textprüfung)

def test_start_bat():
    roh = (WURZEL / "start.bat").read_bytes()
    assert roh.count(b"\n") == roh.count(b"\r\n") and roh.isascii()
    text = roh.decode()
    assert text.index('set "PYTHONHOME="') < text.index("-c pass") < text.index('start ""')


def test_update_nimmt_nur_den_eigenen_ordner():
    text = (WURZEL / "update.ps1").read_text("utf-8")
    assert text.index("$env:GIT_DIR = $gitOrdner") < text.index("try { StandHolen }")
