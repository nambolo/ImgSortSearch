"""Bugsuche Oberfläche Suche 5 (2026-12-23): Bildadressen ändern sich mit der Datei, gedrehte Bilder, „Ähnliche“."""
import shutil

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from conftest import mache_bild
from imgsortsearch.indexer import vorschau_erzeugen, vorschau_pfad
from imgsortsearch.server import erstelle_app


def _bild(zustand, pfad, **werte):
    st = pfad.stat()
    werte = {"pfad": str(pfad), "groesse": st.st_size, "mtime": st.st_mtime, "schritt_clip": 1, **werte}
    with zustand.db.verbindung() as v:
        return v.execute(f"INSERT INTO bilder ({','.join(werte)}) VALUES ({','.join('?' * len(werte))})",
                         tuple(werte.values())).lastrowid


def _client(zustand):
    return TestClient(erstelle_app(zustand), headers={"X-ImgSortSearch": "1"}, raise_server_exceptions=False)


def test_bildadresse_aendert_sich_mit_datei_und_analyse(zustand, tmp_path):
    nr = _bild(zustand, mache_bild(tmp_path / "a.jpg"))
    c = _client(zustand)
    stand = lambda: (c.get("/api/bilder").json()["bilder"][0]["stand"], c.get(f"/api/bild/{nr}").json()["stand"])  # noqa: E731
    erster = stand()
    assert erster[0] == erster[1] and stand() == erster
    gesehen = {erster[0]}
    for aenderung in ("mtime=mtime+5", "groesse=groesse+1", "schritt_clip=0"):
        with zustand.db.verbindung() as v:
            v.execute(f"UPDATE bilder SET {aenderung} WHERE id=?", (nr,))
        liste, detail = stand()
        assert liste == detail and liste not in gesehen
        gesehen.add(liste)


def test_aehnlich_nur_mit_bildvektor(zustand, tmp_path):
    ohne = _bild(zustand, mache_bild(tmp_path / "ohne.jpg"))
    mit = _bild(zustand, mache_bild(tmp_path / "mit.jpg"), clip=np.ones(4, dtype=np.float32).tobytes())
    c = _client(zustand)
    assert c.get(f"/api/bild/{ohne}").json()["aehnlich_moeglich"] is False
    assert c.get(f"/api/bild/{mit}").json()["aehnlich_moeglich"] is True


@pytest.mark.skipif(not shutil.which("exiftool"), reason="exiftool fehlt")
def test_ausrichtung_geaendert_erneuert_vorschau(zustand, tmp_path):
    p = tmp_path / "quer.jpg"
    im = Image.new("RGB", (320, 240), (200, 30, 30))
    im.paste((20, 20, 220), (0, 0, 80, 240))
    im.save(p, quality=95)
    nr = _bild(zustand, p)
    vorschau_erzeugen(nr, im)
    c = _client(zustand)

    def setzen(feld, wert):
        r = c.post(f"/api/bild/{nr}/metadaten", json={"aenderungen": [{"schluessel": feld, "wert": wert}]})
        assert r.status_code == 200 and r.json()["gespeichert"], r.text
        return zustand.db.eins("SELECT schritt_clip FROM bilder WHERE id=?", (nr,))["schritt_clip"]

    vorher = vorschau_pfad(nr).read_bytes()
    assert setzen("XMP-dc:Title", "Titel") == 1  # andere Felder: nichts neu analysieren
    assert vorschau_pfad(nr).read_bytes() == vorher
    assert setzen("IFD0:Orientation", "Rotate 90 CW") == 0
    with Image.open(vorschau_pfad(nr)) as v:
        assert v.size == (240, 320)
