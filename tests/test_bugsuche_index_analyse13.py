"""Bugsuche Einlesen/Indexlauf/Analyse, Runde 13: Programmende mitten im Indexlauf, GIF mit Kommentar."""
import shutil
import sqlite3
import subprocess
from contextlib import contextmanager
from pathlib import Path

import pytest
from PIL import Image

from imgsortsearch import indexer, metadata, modelle
from imgsortsearch.datenbank import Datenbank, normalisiere
from conftest import mache_bild

mit_exiftool = pytest.mark.skipif(not shutil.which("exiftool"), reason="exiftool fehlt")


def _lauf(z):
    assert z.indexer.starten()
    z.indexer._thread.join(60)
    assert z.indexer.status["phase"] == "fertig", z.indexer.status


class Ausfuehrlich:
    geraet_name = "Test"

    def beschreiben(self, bilder):
        return [("Ein langer Satz.", "A long sentence.", ["Ein langer Satz."]) for _ in bilder]


@pytest.fixture
def nach_jedem_speichern(zustand, monkeypatch):
    """Sieht nach jedem Speichern über eine eigene Verbindung nach, ob ein Programmende genau jetzt etwas unauffindbar
    ließe: alles, was beim Bild steht, muss auch im Suchtext stehen. Liefert die Verstöße."""
    verstoesse, pruefungen = set(), []
    alt = Datenbank.verbindung

    @contextmanager
    def neu(self):
        with alt(self) as v:
            yield v
        con = sqlite3.connect(self.datei, timeout=30)
        try:
            for pfad, text, *felder in con.execute(
                    "SELECT pfad, suchtext, pfad, ocr_text, beschreibung, beschreibung_lang, tags FROM bilder").fetchall():
                for name, wert in zip(("pfad", "ocr_text", "beschreibung", "beschreibung_lang", "tags"), felder):
                    if normalisiere(wert or "") not in (text or ""):
                        verstoesse.add((Path(pfad).name, name))
            pruefungen.append(1)
        finally:
            con.close()

    monkeypatch.setattr(Datenbank, "verbindung", neu)
    yield verstoesse
    assert pruefungen


def test_programmende_im_lauf_laesst_nichts_unauffindbar(zustand, monkeypatch, nach_jedem_speichern):
    # erst ohne Texterkennung und Beschreibung: danach ändern sich die Themen nicht mehr, die den Suchtext sonst auffrischten
    zustand.e.aktualisieren({"ocr": {"modus": "aus"}, "beschreibung": {"aktiv": False}})
    _lauf(zustand)
    monkeypatch.setattr(modelle, "ausfuehrlich_vorhanden", lambda modell: True)
    monkeypatch.setattr(indexer.Modelle, "ausfuehrlich", lambda self: Ausfuehrlich())
    monkeypatch.setattr(indexer.Modelle, "beschreiber", lambda self, b=zustand.m._beschreiber: b)
    zustand.e.aktualisieren({"ocr": {"modus": "alle"}, "beschreibung": {"aktiv": True, "ausfuehrlich": {"aktiv": True}}})
    q = Path(zustand.e["quellen"][0])
    (q / "Urlaub").mkdir()
    (q / "a.jpg").rename(q / "Urlaub" / "a.jpg")  # verschoben
    _lauf(zustand)
    assert not nach_jedem_speichern
    r = zustand.db.eins("SELECT * FROM bilder WHERE pfad=?", (str(q / "Urlaub" / "a.jpg"),))
    assert r["ocr_text"] and r["beschreibung"] and r["beschreibung_lang"]
    assert "rechnung nr 4711 muller" in r["suchtext"] and "ein langer satz" in r["suchtext"]


def test_geaenderte_themen_und_suchtext_zusammen(zustand, nach_jedem_speichern):
    _lauf(zustand)
    zustand.e.aktualisieren({"themen": [{"name": "Tafel", "prompt": "whiteboard", "kategorie": "Arbeit"},
                                        {"name": "Meer", "prompt": "strand", "kategorie": "Privat"}]})
    indexer.alle_neu_einordnen(zustand.db, zustand.e, zustand.m)
    assert not nach_jedem_speichern
    assert "tafel" in zustand.db.eins("SELECT suchtext FROM bilder WHERE pfad LIKE '%a.jpg'")["suchtext"]


def test_schon_veralteter_suchtext_wird_einmal_nachgeholt(zustand):
    _lauf(zustand)
    zustand.db.meta_setzen("suchtext_stand", "5")
    with zustand.db.verbindung() as v:
        v.execute("UPDATE bilder SET suchtext='alt'")
    assert zustand.db.suchtext_auffrischen() == 5
    assert zustand.db.eins("SELECT COUNT(*) FROM bilder WHERE suchtext='alt'")[0] == 0


@mit_exiftool
def test_gif_mit_kommentar(tmp_path):
    gif, jpg = tmp_path / "x.gif", mache_bild(tmp_path / "y.jpg", "X", "2020:01:02 03:04:05")
    Image.new("RGB", (40, 30), "red").save(gif, comment=b"Created with GIMP")
    subprocess.run(["exiftool", "-q", "-overwrite_original", "-XMP:DateTimeOriginal=2011:02:03 04:05:06",
                    "-XMP:Subject=Urlaub", str(gif)], check=True)
    g, j = metadata.lies_metadaten([gif, jpg])  # Reihenfolge bleibt
    assert (g.pfad, str(g.datum), g.schlagwoerter) == (gif, "2011-02-03 04:05:06", ["Urlaub"])
    assert (j.pfad, str(j.datum)) == (jpg, "2020-01-02 03:04:05")
