"""Statusanzeige: Zählen über den schmalen Index, nur neu nach Änderungen (Leerlauf ohne CPU-Last)."""
from imgsortsearch.datenbank import Datenbank


def _bild(v, pfad, kat=None, zusatz="", clip=1, lang=None):
    v.execute("INSERT INTO bilder (pfad, kategorie_auto, zusatz, schritt_clip, beschreibung_lang) VALUES (?,?,?,?,?)",
              (pfad, kat, zusatz, clip, lang))


def test_zahlen_stimmen_und_werden_nach_aenderung_neu_gezaehlt(tmp_path):
    db = Datenbank(tmp_path / "i.sqlite")
    with db.verbindung() as v:
        _bild(v, "a", "Arbeit", ",Natur,")
        _bild(v, "b", "Privat", ",Natur,Familie,", lang="Ein Hund")
        _bild(v, "c", None, "", clip=0)
    z = db.zahlen(["Natur", "Familie"])
    assert z["kategorien"] == {"Arbeit": 1, "Privat": 1, "Unklar": 1, "Natur": 2, "Familie": 1}
    assert (z["gesamt"], z["offen"], z["offen_lang"], z["lang_fertig"]) == (3, 1, 2, 1)
    assert db.zahlen(["Natur", "Familie"]) is z  # nichts geändert: Zwischenergebnis, kein neues Zählen
    with db.verbindung() as v:
        v.execute("UPDATE bilder SET kategorie_manuell='Arbeit' WHERE pfad='b'")
    assert db.zahlen(["Natur", "Familie"], drosseln=True) is z  # Indexlauf: kurz das alte Ergebnis
    z = db.zahlen(["Natur", "Familie"])
    assert z["kategorien"]["Arbeit"] == 2 and "Privat" not in z["kategorien"]
    assert db.zahlen(["Natur"])["kategorien"] == {"Arbeit": 2, "Unklar": 1, "Natur": 2}  # andere Zusatzkategorien
