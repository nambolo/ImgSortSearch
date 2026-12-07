"""Bugsuche Oberfläche Teil 2: Dubletten nach Ordnern bereinigen."""
from pathlib import Path

from test_dubletten import dub, suchen, foto, warte, FarbClip  # noqa: F401  (Fixture)


def test_ordner_bereinigen_laesst_uebrige_kopien_sichtbar(dub, heim):
    """Nur die Kopie in einem gewählten Ordner aussortiert: liegen danach noch zwei Kopien in anderen
    Ordnern, bleibt die Gruppe im Ergebnis (sonst ließe sich Ordner für Ordner nicht weiter aufräumen)."""
    c, q = dub
    erg = suchen(c)["ergebnis"]
    g = next(g for g in erg["gruppen"] if len(g["bilder"]) >= 3)
    weg = next(b for b in g["bilder"] if b["behalten"])  # Ordner gewählt, in dem der Vorschlag liegt
    rest = [b["id"] for b in g["bilder"] if b["id"] != weg["id"]]
    r = c.post("/api/dubletten/bereinigen", json={"quarantaene": str(heim / "qu"), "gruppen": [
        {"nr": g["nr"], "behalten": rest, "weg": [weg["id"]], "teil": True}]})
    assert r.status_code == 200 and r.json()["erledigt"] == [weg["id"]], r.text
    neu = c.get("/api/dubletten?gruppen=true").json()["ergebnis"]["gruppen"]
    g2 = next((x for x in neu if x["nr"] == g["nr"]), None)
    assert g2 is not None and sorted(b["id"] for b in g2["bilder"]) == sorted(rest)
    # das vorgeschlagene Bild ist weg: die übrige Gruppe hat wieder genau einen Vorschlag zum Behalten
    assert sum(b["behalten"] for b in g2["bilder"]) == 1 and g2["behalten"] in rest


def test_gruppe_bewusst_behalten_verschwindet(dub, heim):
    """Ohne „teil“ (Gruppe von Hand bereinigt): was behalten wurde, ist entschieden, die Gruppe ist erledigt."""
    c, q = dub
    erg = suchen(c)["ergebnis"]
    g = next(g for g in erg["gruppen"] if len(g["bilder"]) >= 3)
    weg = next(b for b in g["bilder"] if not b["behalten"])
    rest = [b["id"] for b in g["bilder"] if b["id"] != weg["id"]]
    r = c.post("/api/dubletten/bereinigen", json={"quarantaene": str(heim / "qu"), "gruppen": [
        {"nr": g["nr"], "behalten": rest, "weg": [weg["id"]]}]})
    assert r.status_code == 200, r.text
    neu = c.get("/api/dubletten?gruppen=true").json()["ergebnis"]["gruppen"]
    assert all(x["nr"] != g["nr"] for x in neu)
