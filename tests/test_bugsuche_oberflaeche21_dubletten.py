"""Bugsuche Oberfläche 21: Dubletten, Kaputte Dateien, Sortieren (Runde 9)."""
import pytest

from tests.test_bugsuche_oberflaeche20_dubletten import APP_JS, _suchen, client  # noqa: F401  (Fixture)


def _grund(c, fuer):
    return c.get(f"/api/dateien-sperre?fuer={fuer}").json()["grund"]


ALLE = ("sortieren", "rueckgaengig", "dubletten", "kaputt")


def test_sperre_frei_und_unbekannt(client):  # noqa: F811
    assert [_grund(client, f) for f in ALLE] == [""] * 4
    assert client.get("/api/dateien-sperre?fuer=quatsch").status_code == 400


@pytest.mark.parametrize("was, wort, gesperrt", [
    ("pruefung", "Prüfung", ALLE),
    ("dubletten", "Dublettensuche", ("sortieren", "rueckgaengig", "dubletten")),
    ("indexer", "Index", ("sortieren", "rueckgaengig")),
])
def test_sperre_nennt_den_grund_vor_der_rueckfrage(client, zustand, was, wort, gesperrt):  # noqa: F811
    """Während einer Dateiprüfung fragte die Oberfläche erst nach, und der Server lehnte danach ab."""
    status = getattr(zustand, was).status
    status["laeuft"] = True
    try:
        for f in ALLE:
            assert (wort in _grund(client, f)) == (f in gesperrt), f
    finally:
        status["laeuft"] = False


def test_sperre_beim_sortieren_und_aussortieren(client, zustand):  # noqa: F811
    zustand.sortier_status["laeuft"] = True
    try:
        assert all("Sortieren läuft" in _grund(client, f) for f in ALLE)
    finally:
        zustand.sortier_status["laeuft"] = False
    with zustand.aussortieren_lock:
        assert all("aussortiert" in _grund(client, f) for f in ALLE)


def test_vorschau_kennt_den_stand_der_laeufe(client, heim):  # noqa: F811
    """In einem zweiten Fenster blieb die Vorschau nach dem Aussortieren stehen, als gälte sie noch."""
    g = _suchen(client)
    v = client.post("/api/sortieren/vorschau", json={"einstellungen": {"modus": "kopieren", "ziel": str(heim / "aus")}}).json()
    assert v["zaehler"]["ok"] and v["laeufe"] == client.get("/api/status").json()["laeufe"]
    weg = [b["id"] for b in g["bilder"] if b["id"] != g["behalten"]]
    client.post("/api/dubletten/bereinigen", json={"gruppen": [{"nr": g["nr"], "behalten": [g["behalten"]], "weg": weg}]})
    assert v["laeufe"] != client.get("/api/status").json()["laeufe"]


def test_oberflaeche_fragt_vor_jeder_rueckfrage(client):  # noqa: F811
    for fuer, rueckfrage in (("sortieren", 'frage("Wirklich ausführen?"'), ("dubletten", "Gruppen bereinigen?"),
                             ("kaputt", "aussortieren?`"), ("rueckgaengig", 'frage("Lauf rückgängig machen?"')):
        assert APP_JS.index(f'dateienGesperrt("{fuer}")') < APP_JS.index(rueckfrage), fuer
