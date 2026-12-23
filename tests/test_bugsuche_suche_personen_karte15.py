"""Bugsuche 2026-12-24 (Runde 7): Suche, Personen, Kategorien, Karte."""
import numpy as np
import pytest

from imgsortsearch import orte, personen
from imgsortsearch.datenbank import normalisiere
from imgsortsearch.klassifizierung import regel_trifft
from imgsortsearch.modelle import GESICHT_KENNUNG
from test_bugsuche_suche_personen_karte9 import bild, client  # noqa: F401


@pytest.fixture(scope="module")
def liste():
    return orte.Ortsliste()


@pytest.mark.parametrize("lat, lon, stadt, suche", [
    (-33.9249, 18.4241, "Kapstadt", ["Kapstadt", "Cape Town"]),
    (31.6300, -8.0000, "Marrakesch", ["Marrakesch", "Marrakech"]),
    (35.3300, 25.1400, "Heraklion", ["Heraklion", "Kreta"]),
    (10.8200, 106.6300, "Ho-Chi-Minh-Stadt", ["Saigon"]),
    (59.4370, 24.7536, "Tallinn", ["Tallinn"]),
    (45.8000, 24.1500, "Sibiu", ["Hermannstadt"])])
def test_staedte_unter_deutschem_namen(liste, lat, lon, stadt, suche):
    o = liste.ort(lat, lon)
    assert o["stadt"] == stadt
    assert all(normalisiere(s) in normalisiere(o["such"]) for s in suche)


def test_burj_khalifa_liegt_in_dubai(liste):
    assert liste.ort(25.1972, 55.2744)["stadt"] == "Dubai"


def test_deutsche_namen_stehen_in_der_liste():
    """Ein Tippfehler im Schlüssel bliebe sonst still ohne Wirkung."""
    import gzip
    with gzip.open(orte.ORTE_ORDNER / "orte.tsv.gz", "rt", encoding="utf-8") as f:
        bekannt = {tuple(z.split("\t")[2:4]) for z in f}
    assert not {*orte.ORT_NAMEN, *orte.ORT_SUCHE, *orte.KEINE_STADT} - bekannt


# ------------------------------------------------------------------ Gesichter nach dem Neuanalysieren

def _vek(k):
    v = np.zeros(512, dtype=np.float32)
    v[k] = 1
    return v


def _speichern(z, bild_id, gesichter):
    """gesichter: [(x, Vektor)] in einem 100 x 100 großen Bild."""
    with z.db.schreib_lock:
        z.indexer._gesichter_speichern(bild_id, [dict(x=x, y=10, w=20, h=20, score=0.9, qualitaet=0.9, vektor=v)
                                                 for x, v in gesichter], 100, 100, GESICHT_KENNUNG)
    return [r["id"] for r in z.db.abfrage("SELECT id FROM gesichter WHERE bild_id=? ORDER BY id", (bild_id,))]


def _namen(z, bild_id):
    return [r["name"] for r in z.db.abfrage(
        "SELECT p.name FROM gesichter g LEFT JOIN personen p ON p.id=g.person_id WHERE g.bild_id=? ORDER BY g.id", (bild_id,))]


def test_name_wandert_mit_dem_gesicht(client):  # noqa: F811
    """Bild gespiegelt: Anna und Ben haben die Plätze getauscht. Früher bekam jeder den Namen des anderen, und weil
    von Hand bestätigt, für immer."""
    z = client.app.state.z
    b = 1
    bild(z.db, b)
    links, rechts = _speichern(z, b, [(10, _vek(0)), (70, _vek(1))])
    personen.zuweisen(z.db, [links], name="Anna")
    personen.zuweisen(z.db, [rechts], name="Ben")
    _speichern(z, b, [(10, _vek(1)), (70, _vek(0))])
    assert _namen(z, b) == ["Ben", "Anna"]


def test_fremdes_gesicht_erbt_keinen_namen(client):  # noqa: F811
    """Datei durch ein anderes Foto ersetzt: an derselben Stelle steht jetzt jemand anderes."""
    z = client.app.state.z
    b = 1
    bild(z.db, b)
    personen.zuweisen(z.db, _speichern(z, b, [(10, _vek(2))]), name="Clara")
    _speichern(z, b, [(10, _vek(3))])
    assert _namen(z, b) == [None]


def test_kein_gesicht_bleibt_nach_dem_beschneiden(client):  # noqa: F811
    z = client.app.state.z
    b = 1
    bild(z.db, b)
    personen.kein_gesicht(z.db, _speichern(z, b, [(10, _vek(4))]))
    _speichern(z, b, [(60, _vek(4))])
    assert z.db.eins("SELECT ignoriert FROM gesichter WHERE bild_id=?", (b,))["ignoriert"] == 1


def test_anderes_modell_zaehlt_nur_die_stelle():
    alt = [dict(id=1, x=0.1, y=0.1, w=0.2, h=0.2, modell="alt", vektor=_vek(0).astype(np.float16).tobytes())]
    assert personen.uebernahme_finden(alt, [(0.1, 0.1, 0.2, 0.2)], [_vek(1)]) == alt


# ------------------------------------------------------------------ Regeln

def test_regel_mit_kamera_wie_in_der_oberflaeche():
    z = {"hersteller": "Apple", "modell": "iPhone 15 Pro", "kamera": "iPhone15Pro"}
    assert regel_trifft({"kamera_enthaelt": ["iPhone15"]}, z)
    assert regel_trifft({"kamera_enthaelt": "apple"}, z)
    assert not regel_trifft({"kamera_enthaelt": ["Canon"]}, z)


@pytest.mark.parametrize("begriff", ["Projekte/2023", "Projekte\\2023", ["projekte/2023"]])
def test_regel_mit_ordner_und_schraegstrich(begriff):
    assert regel_trifft({"pfad_enthaelt": begriff}, {"pfad": "C:\\Bilder\\Projekte\\2023\\a.jpg"})
    assert regel_trifft({"pfad_enthaelt": begriff}, {"pfad": "/bilder/Projekte/2023/a.jpg"})
    assert not regel_trifft({"pfad_enthaelt": begriff}, {"pfad": "C:\\Bilder\\Projekte\\2024\\a.jpg"})
