@echo off
rem ImgSortSearch aktualisieren: neuester Stand von GitHub, Daten und Modelle bleiben erhalten.
rem Alles in einer Zeile, weil das Update diese Datei selbst ersetzen kann.
rem update.ps1 wartet am Ende selbst auf Enter (Exitcode 0 oder 2). Jeder andere Code heisst: das Skript
rem ist gar nicht gelaufen oder abgestuerzt, dann haelt "pause" das Fenster offen.
cd /d "%~dp0" & powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0update.ps1" %* & (if errorlevel 3 pause) & (if not errorlevel 0 pause) & (if errorlevel 1 if not errorlevel 2 pause) & exit /b
