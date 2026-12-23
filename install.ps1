# ImgSortSearch - portable Installation
# Installiert Python, alle Pakete, exiftool und die KI-Modelle ausschliesslich
# in den Ordner, in dem dieses Skript liegt. Nichts wird systemweit installiert.
# Deinstallieren = Ordner loeschen.
param(
    # auto: Grafikkarte erkennen. nvidia: CUDA. directml: AMD Radeon / Intel-Grafik. cpu: ohne Grafikkarte.
    [ValidateSet("auto", "nvidia", "directml", "cpu")]
    [string]$Beschleunigung = "auto",
    [switch]$NurCpu,          # wie -Beschleunigung cpu
    [switch]$OhneModelle,     # Modelle erst beim ersten Start laden
    [switch]$NurExiftool      # nur exiftool (neu) laden, alles andere bleibt, wie es ist
)
if ($NurCpu) { $Beschleunigung = "cpu" }
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"   # macht Invoke-WebRequest deutlich schneller
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$Root   = Split-Path -Parent $MyInvocation.MyCommand.Path
$Umg    = Join-Path $Root "umgebung"
$Daten  = Join-Path $Root "daten"
$UvDir  = Join-Path $Umg "uv"
$Venv   = Join-Path $Umg "venv"
$Py     = Join-Path $Venv "Scripts\python.exe"

# Alle Zwischenspeicher und Downloads bleiben im Ordner
$env:UV_CACHE_DIR           = Join-Path $Umg "cache\uv"
$env:UV_PYTHON_INSTALL_DIR  = Join-Path $Umg "python"
$env:UV_PYTHON_PREFERENCE   = "only-managed"
$env:UV_NO_CONFIG           = "1"
$env:UV_LINK_MODE           = "copy"
$env:UV_PYTHON_BIN_DIR      = Join-Path $Umg "python\bin"   # keine python.exe-Verknuepfungen im Benutzerprofil
$env:UV_NO_MODIFY_PATH      = "1"
$env:IMGSORTSEARCH_HOME     = $Daten
$env:HF_HOME                = Join-Path $Daten "modelle\hf"
$env:TORCH_HOME             = Join-Path $Daten "modelle\torch"
$env:PIP_CACHE_DIR          = Join-Path $Umg "cache\pip"
$env:PYTHONNOUSERSITE       = "1"
# Von anderen Programmen gesetzt, liessen sie unser Python nicht oder mit fremden Paketen starten
Remove-Item Env:PYTHONHOME, Env:PYTHONPATH -ErrorAction SilentlyContinue
if ($Root -match '[\[\]]') {   # PowerShell liest eckige Klammern in Pfaden als Platzhalter
    throw "Der Ordnername enthaelt eckige Klammern: $Root. Bitte den Ordner umbenennen und erneut starten."
}

function Schritt($text) { Write-Host ""; Write-Host "==> $text" -ForegroundColor Cyan }
# Eigene Kennung: SourceForge liefert "Browsern" (alles mit "Mozilla", auch der PowerShell-Standard)
# eine Warteseite statt der Datei
$UA = "ImgSortSearch-Installer/1.0"
function Laden($url, $ziel) {
    for ($i = 1; $i -le 3; $i++) {
        try { Invoke-WebRequest -Uri $url -OutFile $ziel -UseBasicParsing -UserAgent $UA; return }
        catch { if ($i -eq 3) { throw }; Start-Sleep -Seconds (3 * $i) }
    }
}
function IstZip($datei) {
    if (-not (Test-Path $datei) -or (Get-Item $datei).Length -lt 1000) { return $false }
    $fs = [IO.File]::OpenRead($datei)
    try { return ($fs.ReadByte() -eq 0x50 -and $fs.ReadByte() -eq 0x4B) } finally { $fs.Close() }
}
function ExiftoolLaeuft($exDir) {
    $exe = Join-Path $exDir "exiftool.exe"
    if (-not (Test-Path $exe)) { return $false }
    try { return ("$(& $exe -ver)".Trim() -match '^\d+\.\d+') } catch { return $false }
}
function ExiftoolLaden($exDir) {
    # exiftool.org hat nur die neueste Version; SourceForge ist der offizielle Spiegel (mit allen Versionen)
    $quellen = @(
        @{ ver = "https://exiftool.org/ver.txt"; zip = "https://exiftool.org/exiftool-{0}_64.zip" },
        @{ ver = "https://downloads.sourceforge.net/project/exiftool/ver.txt"; zip = "https://downloads.sourceforge.net/project/exiftool/exiftool-{0}_64.zip" }
    )
    $zip = Join-Path $Umg "exiftool.zip"
    $tmp = Join-Path $Umg "exiftool-tmp"
    $versionen = @()
    $fehler = @()
    foreach ($q in $quellen) {
        try {
            $c = (Invoke-WebRequest -Uri $q.ver -UseBasicParsing -UserAgent $UA).Content
            if ($c -is [byte[]]) { $c = [Text.Encoding]::ASCII.GetString($c) }   # Spiegel liefern ver.txt als Binaerdatei
            $versionen += ([string]$c).Trim()
        } catch { $fehler += "$($q.ver): $($_.Exception.Message)" }
    }
    $versionen = @($versionen | Where-Object { $_ -match '^\d+\.\d+$' } | Select-Object -Unique)
    $geladen = $null
    foreach ($ver in $versionen) {
        foreach ($q in $quellen) {
            $url = $q.zip -f $ver
            try {
                if (Test-Path $zip) { Remove-Item $zip -Force }
                Laden $url $zip
                if (IstZip $zip) { $geladen = $ver; break }
                $fehler += "$($url): keine ZIP-Datei erhalten"
            } catch { $fehler += "$($url): $($_.Exception.Message)" }
        }
        if ($geladen) { break }
    }
    if (-not $geladen) { throw ("kein Download hat geklappt: " + ($fehler -join " | ")) }
    if (Test-Path $tmp) { Remove-Item $tmp -Recurse -Force }
    Expand-Archive -Path $zip -DestinationPath $tmp -Force
    $exe = Get-ChildItem $tmp -Recurse -Filter "exiftool*.exe" | Select-Object -First 1
    if (-not $exe) { throw "exiftool.exe nicht im Archiv gefunden" }
    # Das bisherige exiftool erst wegwerfen, wenn das neue laeuft
    $alt = Join-Path $Umg "exiftool-alt"
    if (Test-Path $alt) { Remove-Item $alt -Recurse -Force }
    if (Test-Path $exDir) { Move-Item $exDir $alt }
    try {
        Move-Item $exe.Directory.FullName $exDir
        $neu = Join-Path $exDir $exe.Name
        if ($exe.Name -ne "exiftool.exe") { Rename-Item -LiteralPath $neu -NewName "exiftool.exe" }
        if (-not (ExiftoolLaeuft $exDir)) { throw "das geladene exiftool startet nicht" }
    } catch {
        if (Test-Path $exDir) { Remove-Item $exDir -Recurse -Force }
        if (Test-Path $alt) { Move-Item $alt $exDir }
        throw
    }
    Remove-Item $zip, $tmp, $alt -Recurse -Force -ErrorAction SilentlyContinue
    return $geladen
}

function PythonLaeuft {
    try { return ("$(& $Py -c 'print(1)')".Trim() -eq "1") } catch { return $false }
}
# Programmordner verschoben oder umbenannt? In der Umgebung steht der volle Pfad zu Python (pyvenv.cfg), danach
# startet nichts mehr. Pfad anpassen; hilft das nicht, die Umgebung loeschen (sie wird gleich neu angelegt).
function UmgebungReparieren {
    if (-not (Test-Path $Py) -or (PythonLaeuft)) { return }
    Write-Host "Der Programmordner wurde verschoben oder umbenannt. Passe die Python-Umgebung an ..."
    $cfg = Join-Path $Venv "pyvenv.cfg"
    $basis = Get-ChildItem (Join-Path $Umg "python") -Directory -Filter "cpython-3.12.*" |
        Where-Object { Test-Path (Join-Path $_.FullName "python.exe") } | Select-Object -Last 1
    if ($basis -and (Test-Path $cfg)) {
        $zeilen = @([IO.File]::ReadAllLines($cfg) | ForEach-Object {
            if ($_ -match '^\s*home\s*=') { "home = " + $basis.FullName } else { $_ } })
        [IO.File]::WriteAllLines($cfg, [string[]]$zeilen)   # ohne BOM, sonst liest Python die erste Zeile nicht
    }
    if (-not (PythonLaeuft)) {
        Write-Host "Das hat nicht gereicht, die Umgebung wird neu angelegt (Pakete werden erneut geladen)."
        # auch Python selbst neu holen, falls es beschaedigt ist
        & $uv python install 3.12 --no-bin --no-registry --reinstall
        Pruefe "Python-Installation"
        Remove-Item $Py -Force
    }
}

function Pruefe($was) { if ($LASTEXITCODE -ne 0) { throw "$was fehlgeschlagen (Fehlercode $LASTEXITCODE)" } }

# Laeuft das Programm noch? Dann sind Pakete (torch-DLLs) und exiftool in Benutzung und wuerden nur halb
# ersetzt. Geprueft werden nur Prozesse aus diesem Ordner (Python der Umgebung, exiftool des Programms).
$belegt = @(Get-Process python, pythonw, exiftool -ErrorAction SilentlyContinue | Where-Object {
    $_.Path -and $_.Path.StartsWith($Umg + "\", [StringComparison]::OrdinalIgnoreCase) })
if ($belegt.Count) {
    Write-Warning "ImgSortSearch laeuft noch. Installation wird nicht ausgefuehrt, damit nichts halb ersetzt wird."
    Write-Host "Bitte das Programm schliessen (ggf. einen laufenden Indexlauf abwarten) und dann erneut starten."
    exit 1
}

New-Item -ItemType Directory -Force -Path $Umg, $Daten, $UvDir | Out-Null

if ($NurExiftool) {
    Schritt "exiftool laden"
    $v = ExiftoolLaden (Join-Path $Umg "exiftool")
    Write-Host "exiftool $v installiert. Fertig." -ForegroundColor Green
    exit 0
}

# Feste Versionen, damit die Installation in einem Jahr noch genauso funktioniert
$UvVersion          = "0.13.10"
$TorchDirectml      = "torch-directml==0.2.5.dev240914"   # braucht genau torch 2.4.1 / torchvision 0.19.1
$OnnxDirectml       = "onnxruntime-directml==1.20.1"      # Gesichtserkennung auf der Grafikkarte (AMD/Intel)

Schritt "1/6  uv (Paketverwaltung) laden"
$uv = Join-Path $UvDir "uv.exe"
$uvOk = $false
# "try": eine nur halb geschriebene uv.exe (Abbruch, Stromausfall) laesst sich nicht starten und braeche sonst jede
# weitere Installation ab, statt neu geladen zu werden
if (Test-Path $uv) { try { $uvOk = ((& $uv --version) -match [regex]::Escape($UvVersion)) } catch { } }
if (-not $uvOk) {
    $zip = Join-Path $Umg "uv.zip"
    Laden "https://github.com/astral-sh/uv/releases/download/$UvVersion/uv-x86_64-pc-windows-msvc.zip" $zip
    Expand-Archive -Path $zip -DestinationPath $UvDir -Force
    Remove-Item $zip
}
& $uv --version
Pruefe "uv"

Schritt "2/6  Python 3.12 in den Ordner installieren"
# --no-bin/--no-registry: nichts im Benutzerprofil oder in der Windows-Registry eintragen
& $uv python install 3.12 --no-bin --no-registry
Pruefe "Python-Installation"
UmgebungReparieren
if (-not (Test-Path $Py)) { & $uv venv $Venv --python 3.12 --clear; Pruefe "Anlegen der Umgebung" }

# Wurde eine fruehere Installation mittendrin abgebrochen, sind Pakete nur halb da; uv haelt sie fuer installiert
$halb = @(& $Py -I (Join-Path $Root "imgsortsearch\paketpruefung.py") | Where-Object { $_ })
if ($halb.Count) { Write-Host ("Unvollstaendige Pakete, werden neu installiert: " + ($halb -join ", ")) -ForegroundColor Yellow }

Schritt "3/6  Grafikkarte erkennen und PyTorch installieren"
$karten = @()
$nvidiaMB = 0
try {
    $vc = @(Get-CimInstance Win32_VideoController)
    $karten = @($vc | ForEach-Object { $_.Name })
    # AdapterRAM ist ein 32-Bit-Wert (Karten ab 4 GB melden oft 4 GB oder weniger): reicht, um kleine Karten zu erkennen
    $nv = $vc | Where-Object { $_.Name -match "NVIDIA" } | Select-Object -First 1
    if ($nv -and $nv.AdapterRAM) { $nvidiaMB = [math]::Round([double]$nv.AdapterRAM / 1MB) }
} catch { }
if ($karten.Count) { Write-Host ("Gefundene Grafik: " + ($karten -join ", ")) }
# Gewuenschte Variante merken: update.bat erkennt bei "auto" neu (z. B. nach Umbau oder neuer Regel)
$wunschDatei = Join-Path $Umg "beschleunigung-wunsch.txt"
$merkerAlt = Join-Path $Umg "beschleunigung.txt"
if (-not (Test-Path $wunschDatei) -and $Beschleunigung -eq "nvidia" -and (Test-Path $merkerAlt) -and
        "$(Get-Content $merkerAlt -Raw)".Trim() -eq "nvidia") {
    # aeltere update.bat reicht die erkannte Variante weiter: einmal neu erkennen lassen
    $Beschleunigung = "auto"
}
Set-Content -Path $wunschDatei -Value $Beschleunigung -Encoding ASCII
if ($Beschleunigung -eq "auto") {
    $andere = @($karten | Where-Object { $_ -notmatch "NVIDIA" -and $_ -match "AMD|Radeon|Intel|Arc|Iris|UHD|HD Graphics" })
    if ($karten -match "NVIDIA" -and $nvidiaMB -gt 0 -and $nvidiaMB -lt 3500 -and $andere.Count) {
        # Laptop mit kleiner NVIDIA-Karte (z. B. GeForce 940MX, 2 GB) und Prozessorgrafik: DirectML kann beide
        # nutzen. Kleine Modelle (Bildteil, Gesichter) rechnen auf der NVIDIA, grosse auf der Prozessorgrafik
        # mit dem gemeinsamen Arbeitsspeicher. Mit CUDA blieben die grossen Modelle beim Prozessor.
        Write-Host "NVIDIA mit $nvidiaMB MB Grafikspeicher und Prozessorgrafik gefunden: nutze DirectML fuer beide."
        $Beschleunigung = "directml"
    }
    elseif ($karten -match "NVIDIA") { $Beschleunigung = "nvidia" }
    elseif ($karten -match "AMD|Radeon|Intel|Arc|Iris|UHD") { $Beschleunigung = "directml" }
    else { $Beschleunigung = "cpu" }
}
$constraints = Join-Path $Umg "constraints.txt"
$torchAlt = Join-Path $Umg "torch-alt.txt"   # vorhanden: diese NVIDIA-Karte braucht PyTorch 2.5.1
# Wurde vorher mit einer anderen Grafikkarten-Variante installiert, PyTorch austauschen
# (sonst bleibt z. B. die DirectML-Version liegen, weil "torch" schon vorhanden ist)
$merker = Join-Path $Umg "beschleunigung.txt"
$vorher = if (Test-Path $merker) { "$(Get-Content $merker -Raw)".Trim() } else { "" }
if ($vorher -and $vorher -ne $Beschleunigung) {
    Write-Host "Vorher installiert: $vorher, jetzt: $Beschleunigung. Tausche PyTorch aus."
    & $uv pip uninstall --python $Py torch torchvision torch-directml onnxruntime-directml
    Remove-Item $torchAlt -ErrorAction SilentlyContinue
}
switch ($Beschleunigung) {
    "nvidia" {
        Write-Host "NVIDIA: installiere PyTorch mit CUDA (grosser Download, ca. 2,5 GB)."
        if (Test-Path $torchAlt) {   # aeltere Karte: neuere PyTorch-Versionen rechnen darauf nicht
            & $uv pip install --python $Py "torch==2.5.1" "torchvision==0.20.1" --index-url https://download.pytorch.org/whl/cu121
        } else {
            & $uv pip install --python $Py torch torchvision --index-url https://download.pytorch.org/whl/cu126
        }
    }
    "directml" {
        Write-Host "AMD/Intel: installiere PyTorch mit DirectML (nutzt bei Laptops auch den gemeinsamen Grafikspeicher)."
        # torch-directml braucht genau torch 2.4.1; dazu passende Versionen der anderen Pakete
        & $uv pip install --python $Py $TorchDirectml
    }
    default {
        Write-Host "Installiere die CPU-Version."
        & $uv pip install --python $Py torch torchvision --index-url https://download.pytorch.org/whl/cpu
    }
}
Pruefe "PyTorch-Installation"
if ($Beschleunigung -eq "nvidia") {
    # Rechnet CUDA wirklich? Aeltere Karten (Maxwell/Pascal, z. B. GeForce 940MX) unterstuetzen nicht jede
    # PyTorch-Version. Dann PyTorch 2.5.1 nehmen, das sie sicher kann (und das beim naechsten Update behalten).
    $probe = Join-Path $Umg "cuda-probe.py"
    Set-Content -Path $probe -Encoding ASCII -Value @(
        "import torch",
        "try:",
        "    ok = torch.cuda.is_available() and float((torch.ones(4, device='cuda') * 2).sum().item()) == 8.0",
        "except Exception:",
        "    ok = False",
        "print(int(bool(ok)))")
    $cudaOk = & $Py $probe
    if ("$cudaOk".Trim() -ne "1" -and -not (Test-Path $torchAlt)) {
        Write-Host "CUDA rechnet mit dieser PyTorch-Version nicht auf der Karte, nehme PyTorch 2.5.1 (CUDA 12.1)." -ForegroundColor Yellow
        & $uv pip install --python $Py "torch==2.5.1" "torchvision==0.20.1" --index-url https://download.pytorch.org/whl/cu121
        Pruefe "PyTorch-Installation (aeltere Version)"
        Set-Content -Path $torchAlt -Value "2.5.1" -Encoding ASCII
        $cudaOk = & $Py $probe
    }
    if ("$cudaOk".Trim() -ne "1") {
        Write-Host "Die NVIDIA-Karte ist fuer PyTorch nicht nutzbar (meist zu alter Treiber: von nvidia.com aktualisieren). Das Programm rechnet dann auf dem Prozessor." -ForegroundColor Yellow
    }
    Remove-Item $probe -ErrorAction SilentlyContinue
}
Set-Content -Path $merker -Value $Beschleunigung -Encoding ASCII
# Die installierte torch-Version festhalten, damit spaetere Pakete sie nicht austauschen
$tvText = & $Py -c "import torch, torchvision; print(torch.__version__.split('+')[0], torchvision.__version__.split('+')[0])"
if ($LASTEXITCODE -ne 0 -or -not $tvText) {
    throw "PyTorch laesst sich nicht starten. Meist fehlt die 'Microsoft Visual C++ Redistributable' (x64) von microsoft.com. Danach install.bat erneut starten."
}
$tv = ([string]$tvText).Trim().Split(" ")
$zeilen = @("torch==$($tv[0])", "torchvision==$($tv[1])")
if ($Beschleunigung -eq "directml" -or ($Beschleunigung -eq "nvidia" -and (Test-Path $torchAlt))) {
    $zeilen += @("open_clip_torch<4", "transformers<4.50")   # passen zu den aelteren torch-Versionen
}
Set-Content -Path $constraints -Value $zeilen -Encoding ASCII

Schritt "4/6  Programmpakete installieren"
$torchIndex = @()
if ($Beschleunigung -eq "nvidia") { $torchIndex = @("--extra-index-url", "https://download.pytorch.org/whl/cu126", "--index-strategy", "unsafe-best-match") }
$onnx = @()
if ($Beschleunigung -eq "directml") {
    # onnxruntime-directml ersetzt onnxruntime (gleicher Modulname, beide zusammen vertragen sich nicht).
    # Die "never"-Bedingung streicht onnxruntime aus allen Abhaengigkeiten (z. B. von rapidocr).
    $override = Join-Path $Umg "override.txt"
    Set-Content -Path $override -Value 'onnxruntime ; sys_platform == "never"' -Encoding ASCII
    # Abfrage ueber Python statt "uv pip show ... 2>`$null": Umleiten von stderr bricht unter PowerShell 5.1 mit "Stop" ab
    $hatOnnx = & $Py -c "import importlib.metadata as m; print(int(any((d.metadata['Name'] or '').lower() == 'onnxruntime' for d in m.distributions())))"
    if ("$hatOnnx".Trim() -eq "1") {
        Write-Host "Tausche onnxruntime gegen onnxruntime-directml (Gesichter auf der Grafikkarte)."
        & $uv pip uninstall --python $Py onnxruntime onnxruntime-directml
    }
    $onnx = @($OnnxDirectml, "--override", $override)
}
& $uv pip install --python $Py -r (Join-Path $Root "requirements.txt") -c $constraints @torchIndex @onnx
Pruefe "Paketinstallation"

# Download-Zwischenspeicher leeren: die Pakete sind in die Umgebung kopiert (UV_LINK_MODE=copy),
# im Zwischenspeicher laegen sie sonst ein zweites Mal (mehrere GB). Bei einem Update werden nur
# neue oder geaenderte Pakete erneut geladen.
# Achtung PowerShell 5.1: "2>$null" bei einem Programm, das auf stderr schreibt (uv meldet dort
# "Clearing cache at ..."), bricht mit "Stop" ab. Daher hier "Continue" und den Fehlercode pruefen.
$eap = $ErrorActionPreference
$ErrorActionPreference = "Continue"
try {
    & $uv cache clean --quiet 2>&1 | Out-Null
    $uvCode = $LASTEXITCODE
    $pipCache = Join-Path $Umg "cache\pip"
    if (Test-Path $pipCache) { Remove-Item -Recurse -Force $pipCache -ErrorAction SilentlyContinue }
    if ($uvCode -eq 0) { Write-Host "Download-Zwischenspeicher geleert." }
    else { Write-Host "Download-Zwischenspeicher nicht ganz geleert (uv-Fehlercode $uvCode). Das Programm laeuft trotzdem." -ForegroundColor DarkGray }
} catch {
    Write-Host "Download-Zwischenspeicher nicht ganz geleert ($_). Das Programm laeuft trotzdem." -ForegroundColor DarkGray
} finally {
    $ErrorActionPreference = $eap
}

Schritt "5/6  exiftool laden"
$exDir = Join-Path $Umg "exiftool"
if (-not (ExiftoolLaeuft $exDir)) {   # fehlt oder ist unvollstaendig
    try {
        $ver = ExiftoolLaden $exDir
        Write-Host "exiftool $ver installiert."
    } catch {
        Write-Warning "exiftool konnte nicht geladen werden ($_). Das Programm laeuft trotzdem, nur ohne RAW-Vorschau und eingebettete Tags. Spaeter nachladen mit: exiftool-nachladen.bat"
    }
}

# Gewaehlte Beschleunigung als Voreinstellung merken (in der Oberflaeche aenderbar)
$einst = Join-Path $Daten "einstellungen.json"
# Fehlt sie, gibt es aber den vorigen Stand, holt das Programm ihn beim Start zurueck: nicht mit einer leeren verdecken
if (-not (Test-Path $einst) -and -not (Test-Path "$einst.sicherung")) {
    Set-Content -Path $einst -Value ('{"beschleunigung": "' + $(if ($Beschleunigung -eq "cpu") { "cpu" } else { "auto" }) + '"}') -Encoding ASCII
}

Schritt "6/6  KI-Modelle laden (einmalig, einige GB)"
if ($OhneModelle) {
    Write-Host "Uebersprungen. Die Modelle werden beim ersten Indexlauf geladen."
} else {
    $env:PATH = "$exDir;$env:PATH"
    Push-Location $Root
    & $Py -m imgsortsearch.vorbereiten
    $ok = $LASTEXITCODE
    Pop-Location
    if ($ok -ne 0) { Write-Warning "Nicht alle Modelle konnten geladen werden. Beim Start wird es erneut versucht." }
}

Write-Host ""
Write-Host "Beschleunigung: $Beschleunigung" -ForegroundColor Green
Write-Host "Fertig! Starten mit  start.bat  (Doppelklick)." -ForegroundColor Green
