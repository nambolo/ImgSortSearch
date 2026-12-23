@echo off
rem ImgSortSearch starten
cd /d "%~dp0"
if errorlevel 1 (
  echo Von einem Netzwerkordner ohne Laufwerksbuchstaben laesst sich das Programm nicht starten.
  echo Bitte den Programmordner auf eine Festplatte dieses Rechners legen und install.bat ausfuehren.
  pause
  exit /b 1
)
if not exist "%~dp0umgebung\venv\Scripts\pythonw.exe" (
  echo Bitte zuerst install.bat ausfuehren.
  pause
  exit /b 1
)
set "IMGSORTSEARCH_HOME=%~dp0daten"
set "HF_HOME=%~dp0daten\modelle\hf"
set "TORCH_HOME=%~dp0daten\modelle\torch"
set "PYTHONNOUSERSITE=1"
rem Von anderen Programmen gesetzt, liessen sie unser Python nicht oder mit fremden Paketen starten
set "PYTHONHOME="
set "PYTHONPATH="
set "PATH=%~dp0umgebung\exiftool;%PATH%"
rem pythonw.exe zeigt Fehler nicht an: vorher pruefen, ob Python startet und das Programm sich laden laesst
"%~dp0umgebung\venv\Scripts\python.exe" -c pass >nul 2>nul
if errorlevel 1 (
  echo Python startet nicht. Wurde der Programmordner verschoben oder umbenannt
  echo oder die Installation abgebrochen? Bitte install.bat ausfuehren.
  pause
  exit /b 1
)
"%~dp0umgebung\venv\Scripts\python.exe" -c "import imgsortsearch.app" >nul 2>nul
if errorlevel 1 (
  echo Programmdateien oder Pakete sind beschaedigt oder fehlen, z. B. nach einem Stromausfall.
  echo Bitte update.bat ausfuehren. Bilder, Index und Einstellungen bleiben erhalten.
  pause
  exit /b 1
)
start "" "%~dp0umgebung\venv\Scripts\pythonw.exe" -m imgsortsearch %*
