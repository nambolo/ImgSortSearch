# ImgSortSearch - Programm aktualisieren (holt den neuesten Stand von GitHub)
# Nutzt ein vorhandenes git oder laedt ein portables git (MinGit) nach "umgebung\git".
# Die Ordner "umgebung" (Python, Pakete) und "daten" (Index, Einstellungen, Modelle)
# werden nicht angefasst. Danach werden neue oder geaenderte Pakete nachinstalliert.
param(
    [switch]$OhnePakete      # nur den Programmcode aktualisieren
)
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$Root     = Split-Path -Parent $MyInvocation.MyCommand.Path
$Umg      = Join-Path $Root "umgebung"
$RepoUrl  = "https://github.com/nambolo/ImgSortSearch.git"
$Branch   = "main"
$MinGitVersion = "2.54.0"
# Ordner auf einer externen Platte (exFAT/FAT32) oder von einem anderen Windows-Benutzer angelegt: git verweigert
# dann jeden Befehl ("detected dubious ownership"), und das Update meldete faelschlich "Internet?". Diesem
# Programmordner vertrauen wir; die Einstellung gilt nur fuer die git-Aufrufe dieses Skripts.
$env:GIT_CONFIG_COUNT   = "1"
$env:GIT_CONFIG_KEY_0   = "safe.directory"
$env:GIT_CONFIG_VALUE_0 = "*"

function Schritt($text) { Write-Host ""; Write-Host "==> $text" -ForegroundColor Cyan }
# Ausgabe eines Befehls immer als Text ("" statt $null, wenn er nichts ausgibt).
# Achtung PowerShell 5.1: [string](& befehl) ohne Ausgabe ergibt $null, nicht "".
function Text($ausgabe) { return (@($ausgabe) -join "`n").Trim() }
# Fenster offen halten, bis die Ausgabe gelesen ist. Vorher alle Tasten verwerfen, die waehrend des
# Updates gedrueckt wurden (z. B. Enter zum "Aufwecken"), sonst schliesst sich das Fenster sofort.
# Exitcode 0 = ok, 2 = Fehler. update.bat haelt bei jedem anderen Code selbst an (Skript gar nicht gelaufen).
function Ende($code) {
    Write-Host ""
    try { $Host.UI.RawUI.FlushInputBuffer() } catch { }
    Start-Sleep -Milliseconds 500
    try { $Host.UI.RawUI.FlushInputBuffer() } catch { }
    if ($code) { Write-Host "Update NICHT abgeschlossen, siehe Meldung oben." -ForegroundColor Red }
    Read-Host "Fertig. Zum Schliessen Enter druecken" | Out-Null
    exit $code
}

# Programmordner auf den neuesten Stand von GitHub setzen
function StandHolen {
    if (-not (Test-Path (Join-Path $Root ".git"))) {
        # Ordner stammt aus dem ZIP-Download: einmalig in ein git-Verzeichnis verwandeln
        Write-Host "Ordner ist noch nicht mit GitHub verbunden, richte das einmalig ein."
        & $git init -q
        if ($LASTEXITCODE -ne 0) { throw "git init fehlgeschlagen" }
    }
    # auch wenn ein frueheres Update zwischen "init" und "remote add" abgebrochen wurde
    if (@(& $git remote) -notcontains "origin") { & $git remote add origin $RepoUrl }
    # Rest eines abgebrochenen Updates (Fenster geschlossen, Stromausfall): mit dieser Sperrdatei verweigert
    # git jede Aenderung, und jedes weitere Update scheiterte. Laeuft gerade ein anderes git, bleibt sie.
    if (-not (Get-Process git -ErrorAction SilentlyContinue)) {
        foreach ($name in "index.lock", "HEAD.lock", "config.lock", "shallow.lock") {
            $sperre = Join-Path (Join-Path $Root ".git") $name
            if (Test-Path $sperre) { Remove-Item $sperre -Force }
        }
    }
    & $git config core.autocrlf false     # Dateien genau so wie auf GitHub (.bat mit Windows-Zeilenenden)
    & $git remote set-url origin $RepoUrl
    $vorher = Text (& $git rev-parse --verify -q HEAD)   # leer, wenn frisch eingerichtet
    & $git fetch -q origin $Branch
    if ($LASTEXITCODE -ne 0) { throw "Download von GitHub fehlgeschlagen (Internet?)" }
    $neu = Text (& $git rev-parse FETCH_HEAD)
    if (-not $neu) { throw "GitHub hat keinen Stand geliefert" }
    # Nach einem Stromausfall koennen Programmdateien nur noch aus Nullen bestehen, bei gleicher Groesse und Zeit. git
    # haelt sie dann fuer unveraendert, und kein Update ersetzte sie je. Ohne die gemerkten Zeiten vergleicht es den Inhalt.
    if ($vorher) {
        $index = Join-Path (Join-Path $Root ".git") "index"
        if (Test-Path $index) { Remove-Item $index -Force }
        & $git read-tree HEAD
    }
    $cache = Join-Path $Root "imgsortsearch\__pycache__"   # legt Python beim Start neu an
    if (Test-Path $cache) { Remove-Item $cache -Recurse -Force -ErrorAction SilentlyContinue }
    $sauber = -not (Text (& $git status --porcelain --untracked-files=no))
    if ($LASTEXITCODE -ne 0) { $sauber = $false }   # nicht pruefbar: lieber neu setzen
    if ($vorher -eq $neu -and $sauber) {
        Write-Host "Schon auf dem neuesten Stand:" -ForegroundColor Green
        & $git log -1 --format="  %h  %cd  %s" --date=format:"%d.%m.%Y %H:%M"
    } else {
        # Programmdateien auf den GitHub-Stand setzen (wie git pull, aber ohne Konflikte).
        # "umgebung" und "daten" stehen in .gitignore und bleiben unberuehrt.
        & $git reset -q --hard FETCH_HEAD
        if ($LASTEXITCODE -ne 0) { throw "Aktualisieren fehlgeschlagen" }
        & $git branch -M $Branch
        & $git branch -q --set-upstream-to "origin/$Branch" $Branch
        Write-Host "Aktualisiert auf:" -ForegroundColor Green
        & $git log -1 --format="  %h  %cd  %s" --date=format:"%d.%m.%Y %H:%M"
    }
}

Write-Host "ImgSortSearch-Update (Skriptstand 2026-12-23)" -ForegroundColor DarkGray
try {
    # Laeuft das Programm noch? Dann koennen Dateien nicht sauber ersetzt werden.
    $py = Join-Path $Umg "venv\Scripts"
    $laeuft = @(Get-Process python, pythonw -ErrorAction SilentlyContinue | Where-Object { $_.Path -and $_.Path.StartsWith($py, [StringComparison]::OrdinalIgnoreCase) })
    if ($laeuft.Count) {
        # Nicht waehrend eines Indexlaufs Programmdateien austauschen: lieber abbrechen
        Write-Warning "ImgSortSearch laeuft noch (z. B. ein Indexlauf). Update wird nicht ausgefuehrt."
        Write-Host "Bitte das Programm schliessen, wenn es fertig ist, und update.bat dann erneut starten."
        Write-Host "Laeuft es im Browser: dort unten rechts auf 'Programm beenden' klicken (Tab schliessen genuegt nicht)."
        Ende 0
    }

    Schritt "1/3  git suchen"
    $git = $null
    $sys = Get-Command git.exe -ErrorAction SilentlyContinue
    if ($sys) { $git = $sys.Source }
    $portabel = Join-Path $Umg "git\cmd\git.exe"
    if (-not $git -and (Test-Path $portabel)) { $git = $portabel }
    if (-not $git) {
        Write-Host "Kein git gefunden. Lade portables git (MinGit $MinGitVersion) nach umgebung\git ..."
        New-Item -ItemType Directory -Force -Path $Umg | Out-Null
        $zip = Join-Path $Umg "mingit.zip"
        $url = "https://github.com/git-for-windows/git/releases/download/v$MinGitVersion.windows.1/MinGit-$MinGitVersion-64-bit.zip"
        Invoke-WebRequest -Uri $url -OutFile $zip -UseBasicParsing
        # erst daneben entpacken: wird das Fenster mittendrin geschlossen, bliebe sonst ein halbes git liegen,
        # das jedes weitere Update scheitern laesst
        $neuGit = Join-Path $Umg "git-neu"
        if (Test-Path $neuGit) { Remove-Item $neuGit -Recurse -Force }
        Expand-Archive -Path $zip -DestinationPath $neuGit -Force
        $altGit = Join-Path $Umg "git"
        if (Test-Path $altGit) { Remove-Item $altGit -Recurse -Force }
        Move-Item $neuGit $altGit
        Remove-Item $zip
        $git = $portabel
    }
    Write-Host "git: $git"

    Schritt "2/3  Neuesten Stand holen"
    Push-Location $Root
    try {
        $gitOrdner = Join-Path $Root ".git"
        # Immer genau diesen Ordner nehmen: ist .git beschaedigt, suchte git sonst in den Ordnern darueber weiter und
        # setzte dort womoeglich ein fremdes Projekt zurueck
        $env:GIT_DIR = $gitOrdner
        $env:GIT_WORK_TREE = $Root
        $verbunden = Test-Path $gitOrdner
        try { StandHolen }
        catch {
            # .git beschaedigt (Stromausfall, Platte zu frueh abgezogen)? Dann scheiterte jedes weitere Update. Ist
            # GitHub erreichbar, liegt es daran: beiseitelegen und neu verbinden. Sonst ist es das Internet.
            $grund = $_
            if (-not $verbunden) { throw }
            & $git ls-remote -q $RepoUrl "refs/heads/$Branch" | Out-Null
            if ($LASTEXITCODE -ne 0) { throw $grund }
            Write-Host "Das hat nicht geklappt ($grund). Verbinde den Ordner neu mit GitHub ..." -ForegroundColor Yellow
            $defekt = Join-Path $Root (".git-defekt-" + (Get-Date -Format "yyyyMMdd-HHmmss"))
            Move-Item -LiteralPath $gitOrdner -Destination $defekt
            try { StandHolen }
            catch {   # daran lag es nicht: alles wieder wie vorher
                if (Test-Path $gitOrdner) { Remove-Item $gitOrdner -Recurse -Force }
                Move-Item -LiteralPath $defekt -Destination $gitOrdner
                throw
            }
        }
    } finally { Pop-Location }

    Schritt "3/3  Pakete nachziehen"
    $pyExe = Join-Path $Umg "venv\Scripts\python.exe"
    if ($OhnePakete) {
        Write-Host "Uebersprungen."
    } elseif (-not (Test-Path $pyExe)) {
        Write-Host "Noch nicht installiert. Bitte jetzt install.bat ausfuehren."
    } else {
        # install.ps1 ist wiederholbar: Vorhandenes bleibt, nur Neues/Geaendertes wird geladen
        $merker = Join-Path $Umg "beschleunigung.txt"
        $wunsch = Join-Path $Umg "beschleunigung-wunsch.txt"
        $args2 = @("-OhneModelle")
        # leer oder unlesbar (Stromausfall): neu erkennen, sonst lehnt install.ps1 jeden weiteren Aufruf ab
        $gueltig = "auto", "nvidia", "directml", "cpu"
        $w = if (Test-Path $wunsch) { Text (Get-Content $wunsch -Raw) } else { "" }
        if ($gueltig -contains $w) { $args2 += @("-Beschleunigung", $w) }
        elseif (Test-Path $merker) {
            $b = Text (Get-Content $merker -Raw)
            # aeltere Installation: "nvidia" kam fast immer aus der automatischen Erkennung. Neu erkennen,
            # damit Laptops mit kleiner NVIDIA-Karte und Prozessorgrafik auf DirectML wechseln.
            if ($b -eq "nvidia") { $b = "auto" }
            if ($gueltig -contains $b) { $args2 += @("-Beschleunigung", $b) }
        }
        & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $Root "install.ps1") @args2
        if ($LASTEXITCODE -ne 0) { throw "Pakete konnten nicht aktualisiert werden" }
    }
    Write-Host ""
    Write-Host "Update abgeschlossen. Starten mit start.bat." -ForegroundColor Green
    Ende 0
} catch {
    Write-Host ""
    Write-Host "FEHLER: $_" -ForegroundColor Red
    Write-Host ("  in update.ps1, Zeile {0}: {1}" -f $_.InvocationInfo.ScriptLineNumber, "$($_.InvocationInfo.Line)".Trim()) -ForegroundColor DarkGray
    Write-Host "  PowerShell $($PSVersionTable.PSVersion), git: $git" -ForegroundColor DarkGray
    Ende 2
}
