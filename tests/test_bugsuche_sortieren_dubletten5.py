"""Bugsuche Backend 10: Läufe in falscher Reihenfolge zurück, Reste von exiftool, Papierkorb, Dateiprüfung."""
import io
import os
import struct
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from imgsortsearch import dateipruefung, dubletten, metabearbeiten, papierkorb, sortieren
from imgsortsearch.server import erstelle_app
from tests.conftest import mache_bild
from tests.test_bugsuche_sortieren_dubletten4 import _a, _exif, _lauf, _zurueck, braucht_exiftool

def _client(zustand):
    c = TestClient(erstelle_app(zustand))
    c.headers["x-imgsortsearch"] = "1"
    return c


ROT, BLAU = (200, 0, 0), (0, 0, 200)


# ---------------------------------------------------------------- Rückgängig

def _zwei_laeufe(tmp_path):
    """Zweiter Lauf: Bild 1 zieht weiter, Bild 2 zieht unter demselben Namen an seinen Platz."""
    a = mache_bild(tmp_path / "a" / "x.jpg", farbe=ROT)
    b = mache_bild(tmp_path / "b" / "x.jpg", farbe=BLAU)
    z, s = tmp_path / "z", {"modus": "verschieben", "ziel": str(tmp_path / "z"), "tags": "keine"}
    eins = _lauf(tmp_path, [_a(a, "Arbeit"), _a(b, "Privat")], **s)
    zwei = _lauf(tmp_path, [_a(z / "Arbeit" / "x.jpg", "Unklar"), _a(z / "Privat" / "x.jpg", "Arbeit")], **s)
    return a, b, eins, zwei


def test_frueher_lauf_zuerst_zurueck_vertauscht_keine_bilder(tmp_path):
    inhalt = {n: mache_bild(tmp_path / f"{n}.jpg", farbe=f).read_bytes() for n, f in (("a", ROT), ("b", BLAU))}
    a, b, eins, zwei = _zwei_laeufe(tmp_path)
    r = sortieren.rueckgaengig(Path(eins["protokoll"]), echt=True, spaetere=[Path(zwei["protokoll"])])
    assert r["anzahl"] == 0 and not a.exists() and not b.exists()
    assert r["spaeter"] == {Path(zwei["protokoll"]): 2}
    _zurueck(zwei)
    assert _zurueck(eins)["anzahl"] == 2
    assert a.read_bytes() == inhalt["a"] and b.read_bytes() == inhalt["b"]


def test_frueher_lauf_zuerst_zurueck_ueber_die_oberflaeche(zustand, tmp_path):
    a, b, eins, zwei = _zwei_laeufe(tmp_path)
    with zustand.db.verbindung() as v:
        i1, i2 = (v.execute("INSERT INTO protokolle (datei, zeit, beschreibung) VALUES (?,?,?)",
                            (e["protokoll"], "2026-12-23T10:00:00", "verschoben")).lastrowid for e in (eins, zwei))
    c = _client(zustand)
    r = c.post(f"/api/protokolle/{i1}/rueckgaengig?echt=true").json()
    assert "zuerst den späteren Lauf" in r["probleme"][0]
    assert c.post(f"/api/protokolle/{i2}/rueckgaengig?echt=true").json()["anzahl"] == 2
    assert c.post(f"/api/protokolle/{i1}/rueckgaengig?echt=true").json()["anzahl"] == 2
    assert a.exists() and b.exists()
    # zweites Fenster mit alter Liste
    r = c.post(f"/api/protokolle/{i1}/rueckgaengig?echt=true")
    assert r.status_code == 400 and "schon rückgängig" in r.json()["detail"]


@braucht_exiftool
@pytest.mark.parametrize("modus", ["nur_taggen", "verschieben"])
def test_beide_laeufe_mit_tags_in_falscher_reihenfolge(tmp_path, modus):
    """Der frühere Lauf zog das umbenannte Bild unter dem späteren weg: dessen Tags ließen sich nie mehr entfernen."""
    p, q = mache_bild(tmp_path / "a" / "x.jpg"), mache_bild(tmp_path / "a" / "y.jpg", farbe=BLAU)
    vorher = {x.name: x.read_bytes() for x in p.parent.iterdir()}
    s = {"modus": modus, "ziel": str(tmp_path / "z"), "umbenennen": True, "name": "neu_{original}"}
    eins = _lauf(tmp_path, [_a(p), _a(q)], **s)
    neu = (p.parent if modus == "nur_taggen" else tmp_path / "z" / "Arbeit") / "neu_x.jpg"
    zwei = _lauf(tmp_path, [_a(neu, "Privat")], modus="nur_taggen")
    r = sortieren.rueckgaengig(Path(eins["protokoll"]), echt=True, spaetere=[Path(zwei["protokoll"])])
    assert r["spaeter"] and neu.exists() and q.exists()  # y.jpg ist unabhängig davon zurück
    _zurueck(zwei)
    _zurueck(eins)
    assert {x.name: x.read_bytes() for x in p.parent.iterdir()} == vorher


def test_nur_verschobenes_bild_kommt_mit_spaeterer_bearbeitung_zurueck(tmp_path):
    p = mache_bild(tmp_path / "a" / "x.jpg")
    eins = _lauf(tmp_path, [_a(p)], modus="verschieben", ziel=str(tmp_path / "z"), tags="keine")
    zwei = _lauf(tmp_path, [_a(tmp_path / "z" / "Arbeit" / "x.jpg", "Privat")], tags="sidecar")
    r = sortieren.rueckgaengig(Path(eins["protokoll"]), echt=True, spaetere=[Path(zwei["protokoll"])])
    assert r["anzahl"] == 1 and p.exists()


@braucht_exiftool
@pytest.mark.parametrize("altes_protokoll", [False, True])
def test_lauf_ohne_wirkung_nimmt_spaetere_bearbeitung_nicht_zurueck(tmp_path, altes_protokoll):
    """Lauf 1 lässt die fremde Beschreibung in x.jpg stehen, Lauf 2 legt x.jpg_original an. Rückgängig von Lauf 1
    setzte diese Sicherung ein, samt Verlust der späteren Bearbeitung."""
    p, q = mache_bild(tmp_path / "x.jpg"), mache_bild(tmp_path / "y.jpg", farbe=BLAU)
    _exif("-overwrite_original", *[f"-{f}=Fremd" for f in sortieren.BESCHREIBUNG_FELDER], p)
    eins = _lauf(tmp_path, [_a(p, beschreibung="Neu"), _a(q, beschreibung="Neu")], schlagwoerter=False)
    assert eins["zaehler"]["unveraendert"] == eins["zaehler"]["ok"] == 1
    prot = Path(eins["protokoll"])
    if altes_protokoll:
        prot.write_text("".join(z.replace(', "mit_ende": true', "") + "\n" for z in prot.read_text("utf-8").splitlines()
                                if "einbetten_ende" not in z), "utf-8")
    _lauf(tmp_path, [_a(p)])
    _exif("-overwrite_original", "-Artist=Von Hand", p)
    stand = p.read_bytes()
    assert _zurueck(eins)["anzahl"] == 1  # nur y.jpg
    assert p.read_bytes() == stand


@braucht_exiftool
def test_halb_geschriebenes_bild_wird_sofort_zurueckgesetzt(tmp_path, monkeypatch):
    p, q = mache_bild(tmp_path / "x.jpg"), mache_bild(tmp_path / "y.jpg", farbe=BLAU)
    vorher = p.read_bytes()
    echt = sortieren._einbetten

    def halb(datei, *a, **k):
        echt(datei, *a, **k)
        if datei == p:
            raise RuntimeError("exiftool reagiert nicht")
        return True

    monkeypatch.setattr(sortieren, "_einbetten", halb)
    erg = _lauf(tmp_path, [_a(p), _a(q)])
    assert erg["zaehler"]["fehler"] == erg["zaehler"]["ok"] == 1
    assert p.read_bytes() == vorher and not Path(f"{p}_original").exists()


@pytest.mark.parametrize("wie", ["zeit", "ohne"])
def test_papierkorb_richtige_datei_und_nur_einmal_gelesen(tmp_path, monkeypatch, wie):
    from tests.test_dubletten import _info_datei
    korb, ziel = tmp_path / "korb", tmp_path / "f" / "a.jpg"
    korb.mkdir()
    jetzt = 1_790_000_000
    for name, sek in (("A", jetzt), ("B", jetzt + 86400)):  # einen Tag später noch eine Datei dieses Namens gelöscht
        _info_datei(korb / f"$I{name}.jpg", str(ziel), (sek + 11644473600) * 10_000_000)
        (korb / f"$R{name}.jpg").write_bytes(name.encode())
    gelesen = []
    echt = papierkorb.lies_info
    monkeypatch.setattr(papierkorb, "lies_info", lambda p: gelesen.append(p) or echt(p))
    merker = {}
    zeit = jetzt - 5 if wie == "zeit" else None
    assert papierkorb.herausholen(ziel, [korb], zeit=zeit, merker=merker)
    assert ziel.read_bytes() == (b"A" if wie == "zeit" else b"B")
    ziel.unlink()
    assert papierkorb.herausholen(ziel, [korb], zeit=zeit, merker=merker) == (wie == "ohne")
    assert len(gelesen) == 2


# ---------------------------------------------------------------- Sortieren

@braucht_exiftool
@pytest.mark.parametrize("mit_editor", [False, True])
def test_rest_von_abgebrochenem_exiftool(tmp_path, mit_editor):
    p = mache_bild(tmp_path / "x.jpg")
    rest = tmp_path / "x.jpg_exiftool_tmp"
    rest.write_bytes(b"halb")
    if mit_editor:
        exif = sortieren._Exiftool()
        try:
            erg = metabearbeiten.schreiben(p, [{"schluessel": "IFD0:Artist", "wert": "Ich"}], tmp_path / "prot", 1, exif)
        finally:
            exif.schliessen()
        assert erg["protokoll"]
    else:
        assert _lauf(tmp_path, [_a(p)])["zaehler"]["ok"] == 1
    assert not rest.exists()


def test_kopie_zurueckgenommen_und_platz_neu_belegt(tmp_path):
    """Am Platz der zurückgenommenen Kopie liegt ein anderes Bild: das Original galt weiter als schon kopiert."""
    a = mache_bild(tmp_path / "a" / "x.jpg", farbe=ROT)
    b = mache_bild(tmp_path / "b" / "x.jpg", farbe=BLAU)
    k = {"modus": "kopieren", "ziel": str(tmp_path / "z"), "tags": "keine"}
    _zurueck(_lauf(tmp_path, [_a(a)], **k))
    _lauf(tmp_path, [_a(b)], **dict(k, modus="verschieben"))
    assert _lauf(tmp_path, [_a(a)], **k)["zaehler"]["ok"] == 1
    assert (tmp_path / "z" / "Arbeit" / "x_2.jpg").read_bytes() == a.read_bytes()


def test_keine_leere_xmp_datei(tmp_path):
    a = mache_bild(tmp_path / "a" / "x.jpg")
    erg = _lauf(tmp_path, [_a(a)], modus="kopieren", ziel=str(tmp_path / "z"), tags="sidecar", schlagwoerter=False)
    assert erg["zaehler"]["ok"] == 1 and not list((tmp_path / "z").rglob("*.xmp"))


def test_lauf_ohne_aenderung_hinterlaesst_nichts(tmp_path):
    a = mache_bild(tmp_path / "x.jpg")
    s = {"modus": "nur_taggen", "tags": "sidecar"}
    assert _lauf(tmp_path, [_a(a)], **s)["protokoll"]
    _lauf(tmp_path, [_a(a)], **s)  # exiftool schreibt unsere XMP-Datei einmal in seine Form um
    vorher = sorted((tmp_path / "protokolle").iterdir())
    noch = _lauf(tmp_path, [_a(a)], **s)
    assert noch["protokoll"] is None and noch["zaehler"]["unveraendert"] == 1
    assert sorted((tmp_path / "protokolle").iterdir()) == vorher


def test_lauf_ohne_aenderung_nicht_unter_bisherige_laeufe(zustand, tmp_path):
    from tests.test_bugsuche_oberflaeche8 import sortieren as sortiere
    c = _client(zustand)
    p = mache_bild(tmp_path / "z" / "Unklar" / "k.jpg")
    with zustand.db.verbindung() as v:
        v.execute("INSERT INTO bilder (pfad, groesse, mtime) VALUES (?,?,?)", (str(p), p.stat().st_size, p.stat().st_mtime))
    s = dict(modus="kopieren", umbenennen=False, ziel=str(tmp_path / "z"), ordner="{kategorie}", tags="keine")
    sortiere(c, zustand, **s)
    assert c.get("/api/protokolle").json()["protokolle"] == []


def test_datenbank_kurz_gesperrt_bricht_lauf_nicht_ab(tmp_path):
    bilder = [mache_bild(tmp_path / "a" / f"{i}.jpg", farbe=(i, 0, 0)) for i in range(60)]
    gemeldet, versuche = [], []

    def melden(teil):
        versuche.append(len(teil))
        if len(versuche) == 1:
            raise RuntimeError("database is locked")
        gemeldet.extend(teil)

    erg = sortieren.ausfuehren([_a(p) for p in bilder], {"modus": "verschieben", "ziel": str(tmp_path / "z"),
                                                       "tags": "keine", "ordner": "{kategorie}"},
                               tmp_path / "protokolle", echt=True, pfade_melden=melden)
    assert erg["zaehler"]["ok"] == 60 and len(gemeldet) == 60


# ---------------------------------------------------------------- Dubletten

def test_dubletten_mit_abgezogener_platte_bleiben_in_der_liste(zustand, tmp_path, monkeypatch):
    bilder = [mache_bild(tmp_path / "q" / f"{i}.jpg") for i in range(2)]
    ids = []
    with zustand.db.verbindung() as v:
        for p in bilder:
            ids.append(v.execute("INSERT INTO bilder (pfad, groesse, mtime) VALUES (?,?,?)",
                                 (str(p), p.stat().st_size, p.stat().st_mtime)).lastrowid)
    g = dict(dubletten.gruppe_bauen(zustand.db, ids, "exakt"), nr=1)
    datei = tmp_path / "erg.json"
    dubletten.ergebnis_speichern(datei, {"gruppen": [g]})
    for p in bilder:
        p.unlink()
    assert dubletten.ergebnis_laden(datei, zustand.db)["gruppen"] == []  # wirklich gelöscht
    monkeypatch.setattr(dubletten, "_laufwerk_da", lambda p: False)
    assert len(dubletten.ergebnis_laden(datei, zustand.db)["gruppen"]) == 1


@braucht_exiftool
def test_gleich_lange_metadaten_sind_keine_exakte_dublette(zustand, tmp_path):
    """Größe und Zeit bleiben beim Bearbeiten oft gleich: die alte Prüfsumme galt weiter."""
    c = _client(zustand)
    p = mache_bild(tmp_path / "q" / "a.jpg")
    _exif("-overwrite_original", "-P", "-IFD0:Artist=Anna", p)
    k = p.with_name("b.jpg")
    k.write_bytes(p.read_bytes())
    os.utime(k, ns=(p.stat().st_atime_ns, p.stat().st_mtime_ns))
    with zustand.db.verbindung() as v:
        ids = [v.execute("INSERT INTO bilder (pfad, groesse, mtime) VALUES (?,?,?)",
                         (str(x), x.stat().st_size, x.stat().st_mtime)).lastrowid for x in (p, k)]
    suche = dubletten.Suche(zustand.db, lambda i: tmp_path / "keine.jpg")

    def arten():
        return [g["art"] for g in suche.ausfuehren()["gruppen"] if {b["id"] for b in g["bilder"]} & set(ids)]

    assert arten() == ["exakt"]
    vorher = p.stat()
    r = c.post(f"/api/bild/{ids[0]}/metadaten", json={"aenderungen": [{"schluessel": "IFD0:Artist", "wert": "Otto"}]})
    assert r.json()["gespeichert"], r.text
    assert (p.stat().st_size, int(p.stat().st_mtime)) == (vorher.st_size, int(vorher.st_mtime))
    assert "exakt" not in arten()


def test_nichts_aussortiert_hinterlaesst_keine_ordner(zustand, tmp_path, monkeypatch):
    p = mache_bild(tmp_path / "q" / "a.jpg")
    with zustand.db.verbindung() as v:
        i = v.execute("INSERT INTO bilder (pfad, groesse, mtime) VALUES (?,?,?)", (str(p), 1, 1)).lastrowid

    def gesperrt(*_):
        raise PermissionError("in Benutzung")

    monkeypatch.setattr(dubletten, "_verschieben", gesperrt)
    erg = dubletten.bereinigen(zustand.db, [i], set(), "quarantaene", tmp_path / "quar", tmp_path / "protokolle")
    assert erg["protokoll"] is None and p.exists() and not (tmp_path / "quar").exists()


# ---------------------------------------------------------------- Kaputte Dateien

def _jpeg_je_kanal_ein_scan(d: bytes) -> bytes:
    """Aus drei Graustufen-JPEGs gleicher Tabellen ein Farb-JPEG mit drei Scans bauen (wie jpegtran -scans)."""
    teile, pos = [], 2
    while d[pos + 1] != 0xDA:
        n = int.from_bytes(d[pos + 2:pos + 4], "big")
        teile.append((d[pos + 1], d[pos + 4:pos + 2 + n]))
        pos += 2 + n
    daten = d[pos + 2 + int.from_bytes(d[pos + 2:pos + 4], "big"):-2]
    aus = b"\xff\xd8"
    for m, t in teile:
        if m == 0xC0:
            t = t[:5] + b"\x03" + b"".join(bytes([k]) + t[7:9] for k in (1, 2, 3))
        aus += bytes([0xFF, m]) + (len(t) + 2).to_bytes(2, "big") + t
    for k in (1, 2, 3):
        aus += b"\xff\xda\x00\x08\x01" + bytes([k]) + b"\x00\x00\x3f\x00" + daten
    return aus + b"\xff\xd9"


def test_jpeg_mit_einem_scan_je_farbkanal_ist_heil():
    puffer = io.BytesIO()
    Image.fromarray(np.random.default_rng(1).integers(0, 255, (96, 128), "uint8")).save(puffer, "JPEG")
    d = _jpeg_je_kanal_ein_scan(puffer.getvalue())
    Image.open(io.BytesIO(d)).load()
    assert dateipruefung._gruendlich(d)["befund"] == "ok"
    # überzähliger Marker nach dem letzten Scan bleibt ein Fehler
    assert dateipruefung._gruendlich(d[:-2] + b"\xff\xc4" + b"\x55" * 50 + b"\xff\xd9")["befund"] != "ok"


def test_gerettete_vorschau_behaelt_drehung_und_datum(tmp_path):
    def jpeg(groesse, **k):
        b = io.BytesIO()
        Image.new("RGB", groesse, ROT).save(b, "JPEG", **k)
        return b.getvalue()

    exif = Image.Exif()
    exif[0x0112], exif[0x010F] = 6, "Kamera"
    exif.get_ifd(0x8769)[0x9003] = "2024:03:01 10:00:00"
    d = jpeg((400, 300), exif=exif)
    klein = jpeg((80, 60))
    d = d[:2] + b"\xff\xe2" + struct.pack(">H", len(klein) + 6) + b"VOR\0" + klein + d[2:]
    p = tmp_path / "x.jpg"
    p.write_bytes(d[:d.index(b"\xff\xda", 2 + len(klein) + 20)])  # keine Bilddaten mehr
    r = dateipruefung.retten(p)
    assert r["art"] == "vorschau"
    with Image.open(r["ziel"]) as img:
        assert img.size == (80, 60) and img.getexif()[0x0112] == 6
        assert img.getexif().get_ifd(0x8769)[0x9003] == "2024:03:01 10:00:00"


def test_pruefung_und_verschieben_nicht_gleichzeitig(zustand):
    c = _client(zustand)
    with zustand.db.verbindung() as v:
        v.execute("INSERT INTO bilder (pfad) VALUES ('/x.jpg')")
        pid = v.execute("INSERT INTO protokolle (datei, zeit, beschreibung) VALUES ('p','2026-01-01T00:00:00','x')").lastrowid
    zustand.pruefung.status["laeuft"] = True
    for pfad, daten in (("/api/sortieren/ausfuehren", {}), (f"/api/protokolle/{pid}/rueckgaengig?echt=true", None),
                        ("/api/dubletten/bereinigen", {"gruppen": []})):
        r = c.post(pfad, json=daten)
        assert r.status_code == 409 and "kaputte Dateien" in r.json()["detail"]
    zustand.pruefung.status["laeuft"] = False
    zustand.sortier_status["laeuft"] = True
    assert c.post("/api/dateipruefung/starten", json={}).status_code == 409
