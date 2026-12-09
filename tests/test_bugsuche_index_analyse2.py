"""Bugsuche 2026-12-09: Einordnen-Regeln, Arbeitszeit, Kamera-Suche, Texterkennung, Textvektoren, Bilder-Ordner."""
import threading
import time

import numpy as np
import pytest
from fastapi.testclient import TestClient

from conftest import mache_bild
from imgsortsearch import klassifizierung, modelle
from imgsortsearch.server import Zustand, erstelle_app


def warte(c, max_s=30):
    for _ in range(max_s * 20):
        s = c.get("/api/status").json()
        if not s["index"]["laeuft"]:
            return s
        time.sleep(0.05)
    raise AssertionError("läuft noch")


@pytest.fixture
def c(zustand):
    return TestClient(erstelle_app(zustand), headers={"X-ImgSortSearch": "1"}, raise_server_exceptions=False)


def _gruende(zustand, name):
    return zustand.db.eins("SELECT gruende FROM bilder WHERE pfad LIKE ?", (f"%{name}",))[0] or ""


def test_regel_mit_umlaut_trifft(c, zustand):
    """Der Suchtext ist vereinfacht ("muller"): eine Regel "beschreibung_enthaelt: Müller" traf nie."""
    zustand.e.aktualisieren({"ocr": {"modus": "alle"}})  # Ersatz-Texterkennung liest "Rechnung Nr 4711 Müller"
    c.post("/api/index/start")
    warte(c)
    zustand.e.aktualisieren({"regeln": [{"name": "Rechnung Müller", "beschreibung_enthaelt": ["Müller"],
                                         "kategorie": "Arbeit", "gewicht": 1}]})
    c.post("/api/einordnen")
    assert "Rechnung Müller" in _gruende(zustand, "b.jpg")


def test_regel_mit_einzelnem_begriff_statt_liste():
    """"kamera_enthaelt": "iPhone" (ohne Liste) wurde Buchstabe für Buchstabe geprüft und traf fast alles."""
    samsung = {"hersteller": "Samsung", "modell": "SM-A546B"}
    assert not klassifizierung.regel_trifft({"kamera_enthaelt": "iPhone"}, samsung)
    assert klassifizierung.regel_trifft({"kamera_enthaelt": "samsung"}, samsung)
    assert klassifizierung.regel_trifft({"pfad_enthaelt": "Büro"}, {"pfad": r"D:\Fotos\BÜRO\a.jpg"})


def test_arbeitszeit_ohne_fuehrende_null_bricht_lauf_nicht_ab(c, zustand):
    """"von": "8:00" (Konfigurationsdatei) ließ time.fromisoformat scheitern: Indexlauf endete mit Fehler."""
    zustand.e.aktualisieren({"arbeitszeit": {"von": "8:00", "bis": "17:30"}})
    c.post("/api/index/start")
    s = warte(c)
    assert s["index"]["phase"] == "fertig", s["index"]
    assert "Arbeitszeit 12.03. 10:15" in _gruende(zustand, "a.jpg")
    # ganz unbrauchbar: Arbeitszeit zählt nicht, der Rest wird trotzdem eingeordnet
    zustand.e.aktualisieren({"arbeitszeit": {"von": "acht", "bis": "17:30"}})
    c.post("/api/einordnen")
    assert "Inhalt" in _gruende(zustand, "a.jpg") and "Arbeitszeit" not in _gruende(zustand, "a.jpg")


def test_suche_nach_hersteller_und_modell(c, zustand, heim):
    """Im Suchtext stand nur der Kurzname der Kamera ("SMA546B"): "Samsung" oder "SM-A546B" fanden nichts."""
    mache_bild(heim / "backup" / "e.jpg", "ELE-L29", "2024:05:01 12:00:00")
    c.post("/api/index/start")
    warte(c)
    with zustand.db.verbindung() as v:
        v.execute("UPDATE bilder SET hersteller='HUAWEI' WHERE pfad LIKE '%e.jpg'")
    zustand.db.suchtext_aktualisieren_viele([r["id"] for r in zustand.db.abfrage("SELECT id FROM bilder")])
    namen = lambda q: {b["name"] for b in c.get("/api/bilder", params={"q": q, "art": "text"}).json()["bilder"]}  # noqa
    assert namen("huawei") == {"e.jpg"}
    assert namen("SM-A546B") == {"a.jpg"}


def test_suchtext_aelterer_indexe_wird_aufgefrischt(c, zustand):
    c.post("/api/index/start")
    warte(c)
    with zustand.db.verbindung() as v:  # Stand vor diesem Fix
        v.execute("UPDATE bilder SET suchtext='alt'")
        v.execute("UPDATE meta SET wert='2' WHERE schluessel='suchtext_stand'")
    assert zustand.db.suchtext_auffrischen() == 5
    assert "sm-a546b" in zustand.db.eins("SELECT suchtext FROM bilder WHERE pfad LIKE '%a.jpg'")[0]


class KaputteOCR:
    def __init__(self, scheitert_bei=None):
        self.scheitert_bei = scheitert_bei  # None: immer

    def lesen(self, img):
        r, g, b = img.getpixel((0, 0))
        if self.scheitert_bei is None or b > 150:
            raise RuntimeError("Texterkennung kaputt")
        return "Rechnung"


def _mehr_bilder(heim, n=8):
    for i in range(n):
        mache_bild(heim / "backup" / f"x{i}.png", farbe=(230, 30, 30))


def test_texterkennung_kaputt_bilder_bleiben_offen(c, zustand, heim):
    """Lief die Texterkennung gar nicht, galten trotzdem alle Bilder als gelesen (ohne Text) und kamen nie
    wieder dran. Jetzt wird sie wie die Gesichtserkennung nach 5 Fehlern in Folge ausgesetzt."""
    _mehr_bilder(heim)
    zustand.m._ocr = KaputteOCR()
    zustand.m._geladen_mit["ocr"] = None
    c.post("/api/index/start")
    s = warte(c)
    assert s["index"]["phase"] == "fertig"
    assert any("Texterkennung für den Rest dieses Laufs ausgesetzt" in f for f in s["index"]["fehler"])
    # keines gilt als gelesen: die 5 gescheiterten nicht (Modell kaputt), die übrigen wurden nicht versucht
    assert zustand.db.eins("SELECT COUNT(*) FROM bilder WHERE schritt_ocr=1")[0] == 0
    assert zustand.db.eins("SELECT COUNT(*) FROM bilder WHERE schritt_clip=0")[0] == 0  # Rest lief normal

    # Texterkennung geht wieder: beim nächsten Lauf werden die Bilder gelesen
    from conftest import FakeOCR
    zustand.m._ocr = FakeOCR()
    c.post("/api/index/start")
    warte(c)
    assert zustand.db.eins("SELECT COUNT(*) FROM bilder WHERE schritt_ocr=0")[0] == 0
    assert zustand.db.eins("SELECT ocr_text FROM bilder WHERE pfad LIKE '%x0.png'")[0].startswith("Rechnung")


def test_texterkennung_scheitert_an_einzelnen_bildern(c, zustand, heim):
    """Einzelne Bilder, an denen die Texterkennung scheitert, gelten als erledigt (sonst jeden Lauf neu)."""
    _mehr_bilder(heim)
    zustand.e.aktualisieren({"ocr": {"modus": "alle"}})
    zustand.m._ocr = KaputteOCR(scheitert_bei="blau")  # c.jpg und d.jpg
    c.post("/api/index/start")
    s = warte(c)
    assert s["index"]["phase"] == "fertig"
    assert zustand.db.eins("SELECT COUNT(*) FROM bilder WHERE schritt_ocr=0")[0] == 0
    assert zustand.db.eins("SELECT ocr_text FROM bilder WHERE pfad LIKE '%c.jpg'")[0] is None
    assert zustand.db.eins("SELECT ocr_text FROM bilder WHERE pfad LIKE '%a.jpg'")[0] == "Rechnung"


def test_textvektoren_zwischenspeicher_begrenzt():
    """Der Zwischenspeicher des Bildmodells wuchs mit jedem Satz jeder ausführlichen Beschreibung."""
    m = object.__new__(modelle.ClipModell)
    from collections import OrderedDict
    m._text_cache, m._text_cache_lock = OrderedDict(), threading.Lock()
    m._rechen_lock = threading.RLock()
    m.geraet = "cpu"
    gerechnet = []

    def _texte(texte):
        gerechnet.extend(texte)
        return np.stack([np.full(4, len(t), dtype=np.float32) for t in texte])
    m._texte = _texte
    m.TEXT_CACHE_MAX = 10
    for i in range(50):
        m.texte([f"Satz {i}", "Hund"])
    assert len(m._text_cache) <= 10
    assert gerechnet.count("Hund") == 1  # häufig gebrauchte bleiben
    v = m.texte([f"neu {i}" for i in range(25)] + ["Hund"])  # mehr auf einmal als Platz: trotzdem vollständig
    assert v.shape == (26, 4) and v[-1][0] == 4


def test_verschachtelte_bilder_ordner_einmal_einlesen(c, zustand, heim):
    """D:\\Fotos und D:\\Fotos\\2023 als Bilder-Ordner: jede Datei wurde doppelt eingelesen und gezählt."""
    mache_bild(heim / "backup" / "2023" / "x.jpg")
    q = zustand.e["quellen"][0]
    zustand.e.aktualisieren({"quellen": [q, str(heim / "backup" / "2023")]})
    gelesen = []
    from imgsortsearch import metadata
    alt = metadata.lies_metadaten

    def zaehlen(pfade, **kw):
        gelesen.extend(pfade)
        return alt(pfade, **kw)
    metadata.lies_metadaten = zaehlen
    try:
        c.post("/api/index/start")
        warte(c)
    finally:
        metadata.lies_metadaten = alt
    assert len(gelesen) == 6 == len(set(gelesen))
    assert zustand.db.eins("SELECT COUNT(*) FROM bilder")[0] == 6
