"""Bugsuche 2026-12-24 (Runde 9): Suche, Personen, Kategorien, Karte."""
import pytest

from imgsortsearch import orte
from test_bugsuche_suche_personen_karte9 import bild, client, gesicht, ids  # noqa: F401


# ------------------------------------------------------------------ Orte

@pytest.fixture(scope="module")
def liste():
    return orte.Ortsliste()


@pytest.mark.parametrize("lat, lon, stadt", [
    (50.8870, 7.0560, "Köln"),           # Porz, in der Liste eine eigene Großstadt
    (51.4000, 6.7119, "Duisburg"),       # Rheinhausen
    (45.4900, 12.2420, "Venedig"),       # Mestre
    (35.5494, 139.7798, "Tokio"),        # Flughafen Haneda, stand unter Kawasaki
    (33.9850, -118.4695, "Los Angeles"),  # Venice Beach, stand unter Santa Monica
    (25.0800, 55.1400, "Dubai"),         # Marina
    (13.6900, 100.7501, "Bangkok"),      # Flughafen
    (51.5780, -0.3320, "London"),        # Harrow
    (41.0400, 28.7000, "Istanbul"),
    # eigene Städte daneben bleiben es
    (34.0100, -118.4960, "Santa Monica"), (35.5300, 139.7020, "Kawasaki"), (50.8160, 7.1590, "Troisdorf")])
def test_weitere_stadtteile_zaehlen_zu_ihrer_stadt(liste, lat, lon, stadt):
    assert liste.ort(lat, lon)["stadt"] == stadt


def test_gleichnamiger_ort_weit_weg_ist_kein_stadtteil(liste):
    """Sutton in Cambridgeshire heißt nur wie der Londoner Stadtteil."""
    o = liste.ort(52.388, 0.1187)
    assert o["name"] == "Sutton" and o["stadt"] != "London"


# ------------------------------------------------------------------ Suche mit Füllwörtern

@pytest.mark.parametrize("frage", ["Strand auf Kreta", "Kreta", "Fotos von Kreta", "der Strand"])
def test_fuellwoerter_muessen_nicht_im_text_stehen(client, zustand, frage):  # noqa: F811
    bild(zustand.db, 1, pfad="/Fotos/Kreta/Strand_1.jpg")
    bild(zustand.db, 2, pfad="/Rechnungen/2.jpg")
    assert ids(client, q=frage, art="text") == {1}


def test_nur_fuellwort_wird_gesucht(client, zustand):  # noqa: F811
    bild(zustand.db, 1, pfad="/Zur Sonne/1.jpg")
    bild(zustand.db, 2, pfad="/b/2.jpg")
    assert ids(client, q="zur", art="text") == {1}


@pytest.mark.parametrize("frage, erwartet", [
    ("die", {1}),                       # so weit getippt: Dieter
    ("Dieter von Kreta", {1}), ("Bild von Ursula", {3}), ("Ursula von der Leyen", {3}), ("Leyen", {3})])
def test_fuellwoerter_neben_namen(client, zustand, frage, erwartet):  # noqa: F811
    for i, (name, ordner) in enumerate((("Dieter", "Kreta"), ("Dieter", "Rom"), ("Ursula von der Leyen", "Bild")), 1):
        bild(zustand.db, i, pfad=f"/{ordner}/{i}.jpg")
        gesicht(zustand.db, i, name)
    treffer = ids(client, q=frage, art="text")
    assert treffer >= {1, 2} if frage == "die" else treffer == erwartet


@pytest.mark.parametrize("frage, erwartet", [
    ("Fotos von Anna", {1}), ("alle Bilder mit Anna", {1}), ("Bilder aus Rom", {2}), ("Fotos", {3}), ("Bilder von", set())])
def test_fotos_von(client, zustand, frage, erwartet):  # noqa: F811
    for i, ordner in enumerate(("a", "Rom", "Fotos"), 1):
        bild(zustand.db, i, pfad=f"/{ordner}/{i}.jpg")
    gesicht(zustand.db, 1, "Anna")
    assert ids(client, q=frage, art="text") == erwartet
