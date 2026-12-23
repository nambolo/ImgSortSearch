"""Suche: veraltete Antworten überschreiben keine eben von Hand gesetzte Kategorie, und die Suche per Foto hält den
Inhalt des Fotos fest. Geprüft am Quelltext; bedient wird die Oberfläche mit Playwright außerhalb der Tests."""
from __future__ import annotations

import re
from pathlib import Path

JS = (Path(__file__).parent.parent / "imgsortsearch" / "static" / "app.js").read_text(encoding="utf-8")


def _funktion(name: str) -> str:
    return re.search(rf"^(?:async )?function {name}\(.*?^}}", JS, re.S | re.M).group(0)


def test_antwort_einer_suche_uebernimmt_handaenderungen_von_unterwegs():
    for name, zeigen in (("suchen", "S.bilder = r.bilder"), ("fotoSuche", "zeigeTreffer(r.gesamt")):
        f = _funktion(name)
        # Stand beim Absenden festhalten, nachtragen bevor die Treffer gezeigt werden
        assert f.index("hand = handNr") < f.index("await api(") < f.index("handNachtragen(r.bilder, hand)") < f.index(zeigen)


def test_handaenderungen_werden_gemerkt():
    for name in ("kategorieSetzen", "zusatzSetzen", "bilderNachladen"):
        f = _funktion(name)
        assert re.search(r"await (handNacheinander\(\(\) => )?api\(", f).start() < f.index("handMerken("), name


def test_fotosuche_schickt_den_gemerkten_inhalt():
    f = _funktion("fotoSuche")
    assert f.index("arrayBuffer()") < f.index("anfrage.datei = new File(") < f.index('fd.append("datei", anfrage.datei)')
