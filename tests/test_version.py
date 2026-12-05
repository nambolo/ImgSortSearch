"""Versionsanzeige unten rechts: Commit-Hash und Datum aus git, Rückfall ohne git."""
import subprocess

from fastapi.testclient import TestClient

from imgsortsearch import __version__, version
from imgsortsearch.server import erstelle_app


def test_version_aus_git():
    version.programm_version.cache_clear()
    v = version.programm_version()
    erwartet = subprocess.run(["git", "-C", str(version.WURZEL), "log", "-1", "--format=%h"],
                              capture_output=True, text=True).stdout.strip()
    assert v["commit"] == erwartet
    assert v["datum"] and v["text"].startswith(f"v{__version__} · {erwartet} · vom ")


def test_version_ohne_git_programm(monkeypatch):
    version.programm_version.cache_clear()
    monkeypatch.setattr(version, "_git_programm", lambda: None)
    v = version.programm_version()
    erwartet = subprocess.run(["git", "-C", str(version.WURZEL), "rev-parse", "--short=7", "HEAD"],
                              capture_output=True, text=True).stdout.strip()
    assert v["commit"] == erwartet and v["datum"] is None
    version.programm_version.cache_clear()


def test_version_ohne_git_ordner(monkeypatch, tmp_path):
    version.programm_version.cache_clear()
    monkeypatch.setattr(version, "WURZEL", tmp_path)
    assert version.programm_version()["text"] == f"v{__version__}"
    version.programm_version.cache_clear()


def test_version_endpunkt(zustand):
    with TestClient(erstelle_app(zustand)) as c:
        v = c.get("/api/version").json()
    assert v["version"] == __version__ and "text" in v


def test_fenster_auf_kleinem_bildschirm_maximiert():
    from imgsortsearch import app

    class Bildschirm:
        def __init__(self, w, h):
            self.width, self.height = w, h

    class Webview:
        def __init__(self, w, h):
            self.screens = [Bildschirm(w, h)]

    assert app._bildschirm_zu_klein(Webview(1366, 768)) is True
    assert app._bildschirm_zu_klein(Webview(2560, 1440)) is False
    assert app._bildschirm_zu_klein(object()) is False  # ohne Angabe: normale Größe
