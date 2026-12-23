"""Suche und Detailansicht: „Weitere laden“ nach dem Einordnen von Hand, Nachbarbild statt Listenanfang, zweites Fenster,
* als Platzhalter. Oberfläche mit node an den echten Funktionen geprüft; bedient wird sie mit Playwright außerhalb der Tests."""
from __future__ import annotations

import json
import re
import shutil
import sqlite3
import subprocess
from pathlib import Path

import pytest

from imgsortsearch.indexer import text_suche_bedingung

JS = (Path(__file__).parent.parent / "imgsortsearch" / "static" / "app.js").read_text(encoding="utf-8")
ohne_node = pytest.mark.skipif(not shutil.which("node"), reason="node fehlt")


def _funktion(name: str) -> str:
    return re.search(rf"^(?:async )?function {name}\(.*?^}}", JS, re.S | re.M).group(0)


def _node(code: str):
    aus = subprocess.run(["node", "-e", code], capture_output=True, text=True, encoding="utf-8", check=True).stdout
    return json.loads(aus)


# Server und Liste mit 600 Bildern, die ersten 100 werden von Hand eingeordnet, danach wird bis zum Ende geladen
WEITER = """
const felder = {"#f-kategorie": {value: FILTER}, "#f-jahr": {value: ""}, "#q": {value: ""}};
const $ = (s) => felder[s] || (felder[s] = {value: ""});
const S = {bilder: [], gesamt: 0, gewaehlt: new Set(), fokus: null, modus: "raster"};
let suchNr = 0, frischOffen = false, mehrOffen = false, auffrischOffen = false, handNr = 0, umgeordnet = new Set();
const handSeit = new Map();
const tippAus = () => {}, fotoSucheBeenden = () => {}, zeichneErgebnis = () => {}, neueTreffer = () => {}, toast = (t) => { throw new Error(t); };
const suchParameter = (offset, limit) => JSON.stringify({offset, limit});
const server = Array.from({length: 600}, (_, id) => ({id, kategorie: "Unklar", manuell: false, zusatz: [], datum: null}));
const api = async (pfad) => {
  const {offset, limit} = JSON.parse(pfad.split("?")[1]);
  const treffer = FILTER ? server.filter((b) => b.kategorie === FILTER) : [...server].sort((a, b) => a.manuell - b.manuell || a.id - b.id);
  return {gesamt: treffer.length, bilder: treffer.slice(offset, offset + limit).map((b) => ({...b}))};
};
"""


@ohne_node
@pytest.mark.parametrize("filter_", ["Unklar", ""])  # aus dem Filter gefallen bzw. bei „Unsicherste zuerst“ nach hinten
def test_weitere_laden_ueberspringt_nach_einordnen_nichts(filter_):
    code = WEITER.replace("FILTER", json.dumps(filter_)) + "\n".join(
        [_funktion(n) for n in ("handNachtragen", "passtZumFilter", "suchen")]
        + [re.search(r"^function handMerken.*$", JS, re.M).group(0)]) + """
(async () => {
  await suchen();
  for (let i = 0; i < 100; i++) {
    for (const b of [server[i], S.bilder[i]]) Object.assign(b, {kategorie: "Arbeit", manuell: true});
    handMerken(i, {kategorie: "Arbeit", manuell: true});
  }
  let n = 0;
  while (S.bilder.length < S.gesamt && n++ < 10) await suchen(true);
  console.log(JSON.stringify([S.bilder.length, new Set(S.bilder.map((b) => b.id)).size, S.gesamt]));
})();"""
    assert _node(code) == [600, 600, 600]


@ohne_node
def test_herausgefallenes_bild_macht_dem_nachbarn_platz():
    code = "const S = {}; const l = (a) => a.map((id) => ({id}));\n" + _funktion("fokusNachbar") + """
const nach = (vorher, jetzt, fokus) => { S.bilder = l(jetzt); S.fokus = fokus; return fokusNachbar(l(vorher)); };
console.log(JSON.stringify([nach([1, 2, 3, 4], [1, 2, 4], 3), nach([1, 2, 3, 4], [1, 2], 4), nach([1, 2], [5, 6], 2),
  nach([1], [], 1), nach([], [7], null)]));"""
    assert _node(code) == [4, 2, 5, None, 7]


def test_aussortiert_im_zweiten_fenster_frischt_die_suche_auf():
    f = _funktion("status")
    assert f.index("s.gesamt !== S.gesamtStand) trefferAuffrischen()") < f.index("S.gesamtStand = s.gesamt") < f.index("S.indexLief = i.laeuft;")


@pytest.mark.parametrize("suche, treffer", [("IMG_01*", {1, 2}), ("*.png", {2}), ("img*7", {1}), ("IMG_01", {1, 2}),
                                            ("IMG-01*", set()), ("100%*", set())])
def test_stern_ist_platzhalter(suche, treffer):
    bed, par = text_suche_bedingung(suche)
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE bilder (id INTEGER, suchtext TEXT)")
    db.executemany("INSERT INTO bilder VALUES (?,?)", [(1, "img_017.jpg"), (2, "img_018.png"), (3, "urlaub.jpg")])
    assert {r[0] for r in db.execute(f"SELECT id FROM bilder WHERE {bed}", par)} == treffer
