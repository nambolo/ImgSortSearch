"""Bugsuche Oberfläche 14: Dubletten, Kaputte Dateien, Sortieren, Rückgängig (Runde 3)."""
from datetime import datetime
from pathlib import Path

import pytest

from imgsortsearch import sortieren as S


@pytest.mark.parametrize("roh, erwartet", [
    ("CON", "CON_"), ("nul", "nul_"), ("Aux.alt", "Aux_.alt"), ("COM1", "COM1_"),
    ("Console", "Console"), ("COM10", "COM10"), ("Arbeit", "Arbeit"),
])
def test_unter_windows_reservierte_namen(roh, erwartet):
    """Ordner „CON“ oder Datei „NUL.jpg“ lassen sich unter Windows nicht anlegen."""
    assert S._sauber(roh) == erwartet


def test_reservierter_name_im_zielpfad():
    a = S.Auftrag(Path("/q/IMG.jpg"), "Aux", datetime(2024, 5, 1, 10, 0), "", [], [])
    ziel = S.ziel_relativ(a, {"modus": "kopieren", "ordner": "{kategorie}", "umbenennen": True, "name": "nul"})
    assert ziel == Path("Aux_") / "nul_.jpg"
