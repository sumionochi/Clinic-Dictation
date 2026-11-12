# Sets up Clinic Dictation from source on Windows (PowerShell 5.1 or 7).
#
#   powershell -ExecutionPolicy Bypass -File scripts\setup.ps1          check, then install packages
#   powershell -ExecutionPolicy Bypass -File scripts\setup.ps1 -Cuda    also CUDA libraries for an NVIDIA GPU (~1.2 GB)
#   powershell -ExecutionPolicy Bypass -File scripts\setup.ps1 -Tools   also the HL7 FHIR validator (~150 MB)
#
# Speech models download on first use (see README, "Speech backends"). Missing system
# tools are listed with the winget command that installs them; this script installs
# none of them itself.
param([switch]$Cuda, [switch]$Tools)
$ErrorActionPreference = 'Stop'

$Root = Split-Path -Parent $PSScriptRoot
$ToolsDir = Join-Path $env:APPDATA 'clinic-dictation\tools'

function Test-Command($name) { [bool](Get-Command $name -ErrorAction SilentlyContinue) }

$missing = @()
if (-not (Test-Command 'uv')) { $missing += 'uv: winget install --id astral-sh.uv' }
if (-not (Test-Command 'node')) { $missing += 'node 22: winget install --id CoreyButler.NVMforWindows, then: nvm install 22.22.0; nvm use 22.22.0' }
if (-not (Test-Command 'ollama')) { $missing += 'ollama: winget install --id Ollama.Ollama' }
$gs = (Test-Command 'gswin64c') -or (Test-Path "$env:ProgramFiles\gs\gs*\bin\gswin64c.exe")
if (-not $gs) { $missing += 'Ghostscript: winget install --id ArtifexSoftware.GhostScript' }

$javaOk = $false
$javas = @()
if ($env:JAVA_HOME) { $javas += Join-Path $env:JAVA_HOME 'bin\java.exe' }
$javas += Get-ChildItem "$env:ProgramFiles\Eclipse Adoptium\*\bin\java.exe", "$env:ProgramFiles\Microsoft\*\bin\java.exe" -ErrorAction SilentlyContinue | ForEach-Object FullName
if (Test-Command 'java') { $javas += (Get-Command java).Source }
foreach ($j in $javas) {
  if (Test-Path $j) {
    $v = (& $j -version 2>&1 | Out-String)
    if ($v -match 'version "(\d+)' -and [int]$Matches[1] -ge 17) { $javaOk = $true; break }
  }
}
if (-not $javaOk) { $missing += 'Java 17+: winget install --id EclipseAdoptium.Temurin.21.JRE' }

if ($missing.Count) {
  Write-Host 'Missing prerequisites:'
  $missing | ForEach-Object { Write-Host "  - $_" }
  if (-not (Test-Command 'uv') -or -not (Test-Command 'node')) { throw 'uv and node are needed to continue.' }
  Write-Host 'Continuing with what is there; install the rest before recording or exporting.'
}

Write-Host '== Python engine =='
Push-Location (Join-Path $Root 'sidecar')
if ($Cuda) { uv sync --extra cuda } else { uv sync }
Pop-Location
Push-Location (Join-Path $Root 'eval'); uv sync; Pop-Location

Write-Host '== App =='
Push-Location (Join-Path $Root 'app'); npm ci; Pop-Location

if ($Tools) {
  Write-Host '== Export tools =='
  New-Item -ItemType Directory -Force -Path $ToolsDir | Out-Null
  $jar = Join-Path $ToolsDir 'validator_cli.jar'
  if (-not (Test-Path $jar)) {
    Invoke-WebRequest -Uri 'https://github.com/hapifhir/org.hl7.fhir.core/releases/download/7.0.3/validator_cli.jar' -OutFile $jar
  }
  if (-not (Test-Path (Join-Path $ToolsDir 'verapdf\verapdf.bat'))) {
    Write-Host "veraPDF: run the installer from https://verapdf.org/software/ into $ToolsDir\verapdf"
  }
}

Write-Host ''
Write-Host 'Done. Next:'
Write-Host '  ollama pull qwen3:8b    (first time only, ~5.2 GB; Ollama runs as a background service on Windows)'
Write-Host '  cd app; npm run dev'
