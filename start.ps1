# AutoApply: set up (first run) and start, on Windows.
#   .\start.ps1               set up what's missing, start the app and open it in your browser
#   .\start.ps1 -Port 8080    use another port
#   .\start.ps1 -NoBrowser    don't open a browser tab
# Or double-click start.bat.
param([int]$Port = 8000, [switch]$NoBrowser)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
$Url = "http://localhost:$Port"
function Say($msg) { Write-Host $msg -ForegroundColor Cyan }
function Warn($msg) { Write-Host "! $msg" -ForegroundColor Yellow }
function Fail($msg) { Write-Host "x $msg" -ForegroundColor Red; exit 1 }
function Works($exe, [string[]]$pre) {
    try { & $exe @pre -c "import sys; sys.exit(sys.version_info < (3, 10))" 2>$null | Out-Null; return $LASTEXITCODE -eq 0 }
    catch { return $false }
}

# 1. Python 3.10+ (the "py" launcher first: "python" may be the Microsoft Store placeholder)
$Py = $null; $PyArgs = @()
foreach ($c in @(@("py", "-3"), @("python"), @("python3"))) {
    $exe = $c[0]; $pre = @($c | Select-Object -Skip 1)
    if ((Get-Command $exe -ErrorAction SilentlyContinue) -and (Works $exe $pre)) { $Py = $exe; $PyArgs = $pre; break }
}
if (-not $Py) { Fail "Python 3.10 or newer is needed: https://www.python.org/downloads/ (tick 'Add python.exe to PATH')." }

# 2. Virtual environment with the dependencies (reinstalled when requirements.txt changes)
$VPy = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $VPy) -or -not (Works $VPy @())) {
    Say "Creating a virtual environment in .venv ..."
    if (Test-Path .venv) { Remove-Item .venv -Recurse -Force }
    & $Py @PyArgs -m venv .venv
    if ($LASTEXITCODE -ne 0) { Fail "Could not create .venv." }
}
$ReqHash = (Get-FileHash requirements.txt -Algorithm SHA256).Hash
$Stamp = ".venv\.requirements"
if (-not (Test-Path $Stamp) -or (Get-Content $Stamp -Raw).Trim() -ne $ReqHash) {
    Say "Installing dependencies ..."
    & $VPy -m pip install --upgrade pip --quiet
    & $VPy -m pip install -r requirements.txt --quiet
    if ($LASTEXITCODE -ne 0) { Fail "Installing dependencies failed (see above)." }
    Set-Content $Stamp $ReqHash
}

# 3. Gemini API key in .env
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
function HasKey { return [bool](Select-String -Path .env -Pattern '^GOOGLE_AI_KEY=.+' -Quiet) }
if (-not (HasKey)) {
    Say "AutoApply needs a Gemini API key (free): https://aistudio.google.com/apikey"
    $key = (Read-Host "Paste your key (or press Enter to skip for now)").Trim()
    if ($key) {
        $text = Get-Content .env -Raw
        if ($text -match '(?m)^GOOGLE_AI_KEY=') { $text = $text -replace '(?m)^GOOGLE_AI_KEY=.*$', "GOOGLE_AI_KEY=$key" }
        else { $text = $text.TrimEnd() + "`nGOOGLE_AI_KEY=$key`n" }
        [IO.File]::WriteAllText((Join-Path $PSScriptRoot ".env"), $text)
    }
    if (-not (HasKey)) { Warn "No GOOGLE_AI_KEY in .env yet: search, scoring, tailoring and filling won't work until you add it." }
}

# 4. A browser for applying: Google Chrome, or Playwright's Chromium
$ChromePaths = @("$env:ProgramFiles\Google\Chrome\Application\chrome.exe",
                 "${env:ProgramFiles(x86)}\Google\Chrome\Application\chrome.exe",
                 "$env:LOCALAPPDATA\Google\Chrome\Application\chrome.exe")
$HasChrome = @($ChromePaths | Where-Object { $_ -and (Test-Path $_) }).Count -gt 0
if (-not $HasChrome -and -not (Test-Path .venv\.chromium)) {
    Say "Google Chrome not found: installing Playwright's Chromium instead ..."
    & $VPy -m playwright install chromium
    if ($LASTEXITCODE -eq 0) { New-Item .venv\.chromium -ItemType File | Out-Null }
    else { Warn "Could not install Chromium. Install Google Chrome to use Apply." }
}

# 5. Tectonic, the LaTeX compiler for tailored PDFs
$HasTectonic = (Get-Command tectonic -ErrorAction SilentlyContinue) -or (Test-Path .tools\tectonic.exe) -or
               (Test-Path "$env:LOCALAPPDATA\Programs\tectonic\tectonic.exe")
if (-not $HasTectonic -and -not (Test-Path .tools\.skip)) {
    $answer = Read-Host "Install Tectonic (LaTeX compiler, ~30 MB) into .tools\ for CV PDFs? [Y/n]"
    New-Item .tools -ItemType Directory -Force | Out-Null
    if ($answer -notmatch '^[Nn]') {
        Push-Location .tools
        try {
            [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
            Invoke-Expression ((New-Object Net.WebClient).DownloadString("https://drop-ps1.fullyjustified.net"))
        } catch { Warn "Tectonic install failed: $_. See https://tectonic-typesetting.github.io/en-US/install.html" }
        Pop-Location
    } else {
        New-Item .tools\.skip -ItemType File -Force | Out-Null
        Warn "Skipped Tectonic: tailored CVs can't be compiled to PDF. Delete .tools\.skip to be asked again."
    }
}

# 6. Start
Say "Starting AutoApply at $Url  (Ctrl+C to stop)"
if (-not $NoBrowser) {
    Start-Job -ScriptBlock { param($u) Start-Sleep 2; Start-Process $u } -ArgumentList $Url | Out-Null
}
& $VPy -m uvicorn app.main:app --host 127.0.0.1 --port $Port
