"""Suche und Detailansicht: schnelle Klicks nacheinander, Treffer in verborgener Ansicht, kurzer Indexlauf, Metadaten-Fenster
beim Speichern geschlossen. Geprüft am Quelltext; bedient wird die Oberfläche mit Playwright außerhalb der Tests."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

JS = (Path(__file__).parent.parent / "imgsortsearch" / "static" / "app.js").read_text(encoding="utf-8")


def _funktion(name: str) -> str:
    return re.search(rf"^(?:async )?function {name}\(.*?^}}", JS, re.S | re.M).group(0)


def test_kategorien_werden_nacheinander_gesetzt():
    for name in ("kategorieSetzen", "zusatzSetzen", "zusatzAutomatisch"):
        assert 'await handNacheinander(() => api("/api/bilder/' in _funktion(name), name


def test_nachladen_ueberschreibt_keine_neuere_handaenderung():
    f = _funktion("bilderNachladen")
    assert f.index("hand = handNr") < f.index("await api(") < f.index("h.nr > hand") < f.index("handMerken(")


def test_neue_treffer_in_verborgener_ansicht_fangen_oben_an():
    assert "S.nachOben = true" in _funktion("neueTreffer")
    assert re.search(r"S\.nachOben\) \{ S\.nachOben = false; nachOben\(\)", _funktion("zeige"))


def test_kurzer_indexlauf_zwischen_zwei_abfragen_wird_bemerkt():
    f = _funktion("status")
    assert f.index("i.start !== S.indexStart) S.indexLief = true") < f.index("if (S.indexLief && !i.laeuft)")


def test_metadaten_fenster_beim_speichern_geschlossen():
    zweig = re.search(r"if \(M\.id !== id\) \{.*?return;", JS[JS.index('$("#meta-speichern").onclick'):], re.S).group(0)
    assert "ladeFilter()" in zweig and "bilderNachladen([id])" in zweig


@pytest.mark.skipif(not shutil.which("node"), reason="node fehlt")
def test_hersteller_steht_nicht_doppelt():
    faelle = [("Canon", "Canon EOS 80D"), ("NIKON CORPORATION", "NIKON D750"), ("Apple", "iPhone 13"), ("Sony", ""), ("", "")]
    code = _funktion("kameraText") + f"\nconsole.log({json.dumps(faelle)}.map(([hersteller, modell]) => kameraText({{ hersteller, modell }})).join('|'))"
    aus = subprocess.run(["node", "-e", code], capture_output=True, text=True, encoding="utf-8", check=True).stdout.strip()
    assert aus == "Canon EOS 80D|NIKON D750|Apple iPhone 13|Sony|unbekannt"
