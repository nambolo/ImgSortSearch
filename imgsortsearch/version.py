"""Laufende Programmversion für die Anzeige unten rechts.

update.bat holt den Programmcode per git. Angezeigt wird daher der Commit (kurzer Hash wie in der
Update-Ausgabe) mit Datum. Ohne git-Programm wird der Hash direkt aus dem .git-Ordner gelesen,
ohne .git-Ordner (ZIP-Download) bleibt nur die Versionsnummer.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from functools import lru_cache
from pathlib import Path

from . import __version__

WURZEL = Path(__file__).resolve().parent.parent


def _git_programm() -> str | None:
    portabel = WURZEL / "umgebung" / "git" / "cmd" / "git.exe"  # von update.ps1 nachgeladenes MinGit
    return shutil.which("git") or (str(portabel) if portabel.exists() else None)


def _ueber_git(git: str) -> tuple[str, str] | None:
    try:
        # --git-dir: ist .git beschädigt, suchte git sonst in den Ordnern darüber und nannte den Stand eines fremden Projekts
        r = subprocess.run([git, f"--git-dir={WURZEL / '.git'}", "-C", str(WURZEL), "-c", f"safe.directory={WURZEL.as_posix()}",
                            "log", "-1", "--format=%h|%cd", "--date=format:%d.%m.%Y %H:%M"],
                           capture_output=True, text=True, errors="replace", timeout=5,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0 or "|" not in r.stdout:
        return None
    hash_, datum = r.stdout.strip().split("|", 1)
    return hash_, datum


def _ueber_dateien(git_ordner: Path) -> str | None:
    """Commit-Hash ohne git-Programm: HEAD folgen (lose Referenz oder packed-refs)."""
    try:
        kopf = (git_ordner / "HEAD").read_text().strip()
        if not kopf.startswith("ref:"):
            return kopf[:7] or None
        ref = kopf[4:].strip()
        datei = git_ordner / ref
        if datei.exists():
            return datei.read_text().strip()[:7] or None
        packed = git_ordner / "packed-refs"
        if packed.exists():
            for zeile in packed.read_text().splitlines():
                teile = zeile.split()
                if len(teile) == 2 and teile[1] == ref:
                    return teile[0][:7]
    except OSError:
        pass
    return None


@lru_cache(maxsize=1)
def programm_version() -> dict:
    """{'version', 'commit', 'datum', 'text'}; einmal beim ersten Aufruf ermittelt (Stand beim Programmstart)."""
    commit = datum = None
    if (WURZEL / ".git").exists() and not os.environ.get("IMGSORTSEARCH_OHNE_GIT"):
        git = _git_programm()
        ergebnis = _ueber_git(git) if git else None
        if ergebnis:
            commit, datum = ergebnis
        else:
            commit = _ueber_dateien(WURZEL / ".git")
    teile = [f"v{__version__}"]
    if commit:
        teile.append(commit)
    if datum:
        teile.append(f"vom {datum}")
    return {"version": __version__, "commit": commit, "datum": datum, "text": " · ".join(teile)}
