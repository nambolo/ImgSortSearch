"""Nächtliche Bugsuche: Indexierung und Analyse (Abbruch, Laufwerk weg, wiederkehrende Fehler)."""
import shutil

from conftest import FakeGesichter


def _lauf(z):
    z.indexer.starten()
    z.indexer._thread.join(30)
    return z.indexer.status


def _zeilen(z):
    return {r["pfad"].rsplit("/", 1)[-1].rsplit("\\", 1)[-1]: dict(r) for r in z.db.abfrage("SELECT * FROM bilder")}


def test_laufwerk_weg_waehrend_analyse_markiert_bilder_nicht_dauerhaft_kaputt(zustand, heim):
    """Wird die Backup-Platte mitten in der Analyse abgezogen, sind die Bilder nicht kaputt.
    Nach dem Wiederanstecken müssen sie ganz normal analysiert werden."""
    z = zustand
    z.indexer.dateien_einlesen()
    q = heim / "backup"
    shutil.move(q, heim / "weg")
    z.indexer.analysieren()
    shutil.move(heim / "weg", q)
    s = _lauf(z)
    assert s["phase"] == "fertig", s
    zeilen = _zeilen(z)
    assert all(r["fehler"] is None for r in zeilen.values()), {k: r["fehler"] for k, r in zeilen.items()}
    assert all(r["schritt_clip"] == 1 for r in zeilen.values())


def test_ausfuehrlich_laufwerk_weg_wird_spaeter_nachgeholt(zustand, heim, monkeypatch):
    from imgsortsearch import indexer as ix, modelle

    class Lang:
        geraet_name = "CPU"

        def beschreiben(self, bilder):
            return [("Lang", "Long", ["Lang"]) for _ in bilder]

    z = zustand
    s = _lauf(z)
    assert s["phase"] == "fertig"
    monkeypatch.setattr(modelle, "ausfuehrlich_vorhanden", lambda m: True)
    monkeypatch.setattr(ix.Modelle, "ausfuehrlich", lambda self: Lang())
    z.e.aktualisieren({"beschreibung": {"ausfuehrlich": {"aktiv": True}}})
    q = heim / "backup"
    shutil.move(q, heim / "weg")
    z.indexer.ausfuehrlich_beschreiben()
    shutil.move(heim / "weg", q)
    assert z.indexer.offen_lang() == 5
    z.indexer.ausfuehrlich_beschreiben()
    assert z.indexer.offen_lang() == 0


class _GesichterMitFehler(FakeGesichter):
    def __init__(self):
        self.aufrufe = {}

    def finde(self, img, max_kante=1600):
        r, g, b = img.getpixel((0, 0))
        key = "gruen" if g > 150 else "rot" if r > 150 else "blau"
        self.aufrufe[key] = self.aufrufe.get(key, 0) + 1
        if g > 150:  # grünes Bild: Gesichtserkennung stürzt bei diesem Bild immer ab
            raise ValueError("kaputte Bildgröße")
        return super().finde(img, max_kante)


def test_gesichtsfehler_bei_einem_bild_wird_nicht_endlos_wiederholt(zustand):
    z = zustand
    g = z.m._gesichter = _GesichterMitFehler()
    _lauf(z)
    _lauf(z)
    gruen = g.aufrufe["gruen"]
    assert gruen == 1, f"grünes Bild {gruen}x analysiert"
    assert z.db.eins("SELECT COUNT(*) n FROM bilder WHERE schritt_gesichter=0")["n"] == 0


class _BeschreiberKaputt:
    def __init__(self):
        self.aufrufe = 0

    def beschreiben(self, bilder):
        self.aufrufe += 1
        raise RuntimeError("Modell defekt")


def test_kaputter_beschreiber_laedt_nicht_alle_bilder_immer_wieder(zustand, monkeypatch):
    from imgsortsearch import modelle
    geladen = []
    echt = modelle.bild_laden
    monkeypatch.setattr(modelle, "bild_laden", lambda p, max_kante=None: geladen.append(p) or echt(p, max_kante))
    z = zustand
    z.e.aktualisieren({"beschreibung": {"aktiv": True}, "clip": {"stapel": 1}})
    b = z.m._beschreiber = _BeschreiberKaputt()
    s = _lauf(z)
    assert s["phase"] == "fertig"
    assert b.aufrufe <= 3, b.aufrufe
    assert len(geladen) <= 5 + 3, len(geladen)  # nicht noch dreimal alle Bilder für einen Schritt laden
    assert any("Beschreibung" in f for f in s["fehler"])


class _GesichterKaputt:
    def __init__(self):
        self.aufrufe = 0

    def finde(self, img, max_kante=1600):
        self.aufrufe += 1
        raise RuntimeError("DirectML: Gerät entfernt")


def test_gesichtsmodell_ganz_kaputt_bilder_bleiben_offen(zustand):
    """Scheitert das Modell bei jedem Bild, liegt es nicht an den Bildern: offen lassen für den nächsten
    Lauf (z. B. nach Treiber-Update), aber im selben Lauf nicht wieder und wieder versuchen."""
    z = zustand
    g = z.m._gesichter = _GesichterKaputt()
    s = _lauf(z)
    assert s["phase"] == "fertig"
    assert g.aufrufe == 5
    assert z.db.eins("SELECT COUNT(*) n FROM bilder WHERE schritt_gesichter=0")["n"] == 5
    assert any("ausgesetzt" in f for f in s["fehler"])
    # nächster Lauf mit funktionierendem Modell holt alles nach
    z.m._gesichter = FakeGesichter()
    _lauf(z)
    assert z.db.eins("SELECT COUNT(*) n FROM bilder WHERE schritt_gesichter=0")["n"] == 0
    assert z.db.eins("SELECT COUNT(*) n FROM gesichter")["n"] == 2


def test_einzelner_beschreibungsfehler_im_stapel_haelt_andere_nicht_auf(zustand):
    class EinBildKaputt:
        def beschreiben(self, bilder):
            if any(b.getpixel((0, 0))[1] > 150 for b in bilder):
                raise ValueError("seltsames Bild")
            return [("Ein Bild", "A picture") for _ in bilder]

    z = zustand
    z.e.aktualisieren({"beschreibung": {"aktiv": True}})
    z.m._beschreiber = EinBildKaputt()
    _lauf(z)
    zeilen = _zeilen(z)
    assert zeilen["a.jpg"]["beschreibung"] == "Ein Bild"
    assert zeilen["b.jpg"]["beschreibung"] is None
    assert all(r["schritt_beschreibung"] == 1 for r in zeilen.values())


def test_unlesbarer_unterordner_wird_nicht_aus_dem_index_entfernt(zustand, heim, monkeypatch):
    """Lässt sich ein Unterordner beim nächsten Lauf nicht lesen (Netzlaufwerk hakt, Rechte), dürfen
    seine Bilder nicht ausgetragen werden: sonst sind Personen-Namen und Kategorien von Hand weg."""
    import os
    from conftest import mache_bild
    z = zustand
    unter = heim / "backup" / "urlaub"
    mache_bild(unter / "u1.jpg", "iPhone 13", "2024:03:20 11:00:00", farbe=(20, 20, 220))
    _lauf(z)
    with z.db.verbindung() as v:
        v.execute("UPDATE bilder SET kategorie_manuell='Privat' WHERE pfad LIKE '%u1.jpg'")
    echt = os.scandir

    def scandir(pfad):
        if str(pfad) == str(unter):
            raise PermissionError("Zugriff verweigert")
        return echt(pfad)
    monkeypatch.setattr(os, "scandir", scandir)
    s = _lauf(z)
    zeilen = _zeilen(z)
    assert "u1.jpg" in zeilen and zeilen["u1.jpg"]["kategorie_manuell"] == "Privat"
    assert any("nicht lesen" in f for f in s["fehler"])
    # wieder lesbar und dann wirklich gelöscht: jetzt austragen
    monkeypatch.setattr(os, "scandir", echt)
    (unter / "u1.jpg").unlink()
    _lauf(z)
    assert "u1.jpg" not in _zeilen(z)


def test_abgezogene_platte_wird_nicht_bild_fuer_bild_geoeffnet(zustand, heim, monkeypatch):
    """Ist die Quelle beim Start nicht erreichbar, bleiben ihre Bilder im Index. Sie dürfen dann nicht
    einzeln geöffnet werden (bild_laden versucht bei fehlender Datei noch exiftool) und nicht mehrfach."""
    from imgsortsearch import modelle
    z = zustand
    z.indexer.dateien_einlesen()  # Metadaten da, Analyse noch offen
    shutil.move(heim / "backup", heim / "weg")
    geladen = []
    monkeypatch.setattr(modelle, "bild_laden", lambda p, max_kante=None: geladen.append(p))
    s = _lauf(z)
    assert s["phase"] == "fertig"
    assert geladen == []
    assert len(_zeilen(z)) == 5 and all(r["fehler"] is None for r in _zeilen(z).values())
    assert any("nicht gefunden" in f for f in s["fehler"])


def test_vorschau_nicht_speicherbar_markiert_bild_nicht_als_kaputt(zustand, monkeypatch):
    """Ist die Platte mit dem Programmordner voll, ist das Bild selbst trotzdem lesbar."""
    import errno
    from imgsortsearch import indexer as ix

    def voll(bild_id, img):
        raise OSError(errno.ENOSPC, "No space left on device")
    monkeypatch.setattr(ix, "vorschau_erzeugen", voll)
    s = _lauf(zustand)
    zeilen = _zeilen(zustand)
    assert all(r["fehler"] is None and r["schritt_clip"] == 1 for r in zeilen.values()), s["fehler"]
