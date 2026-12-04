#Requires -Version 7.4
[CmdletBinding()]
param(
    [Parameter(Mandatory)]
    [string]$TesseractLibrary,
    [Parameter(Mandatory)]
    [string]$Tessdata,
    [string]$Roster,
    [string]$Assets,
    [string]$SpikeTemplate,
    [string]$Python,
    [int]$Adapter = 0,
    [int]$Display = 0,
    [int]$CaptureFps = 60,
    [int]$RelayPort = 8765
)

$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '../..')).Path
if (!$Roster) { $Roster = Join-Path $repo 'roster.local.json' }
if (!$Assets) { $Assets = Join-Path $repo 'work/Spectra-Frontend-VAL26/public/assets' }
if (!$SpikeTemplate) { $SpikeTemplate = Join-Path $repo 'work/Live-Valorant-Overlay/app/templates/spike_templates/cropped_spike.png' }
if (!$Python) { $Python = Join-Path $repo '.venv/Scripts/python.exe' }

$reader = Join-Path $repo 'reader/live_broadcast_reader.py'
$relay = Join-Path $repo 'reader/reader_relay.py'
$readerArgs = @(
    $reader, '--desktop', $Display, '--adapter', $Adapter, '--capture-fps', $CaptureFps,
    '--assets', (Resolve-Path -LiteralPath $Assets).Path,
    '--spike-template', (Resolve-Path -LiteralPath $SpikeTemplate).Path,
    '--tesseract-library', (Resolve-Path -LiteralPath $TesseractLibrary).Path,
    '--tessdata', (Resolve-Path -LiteralPath $Tessdata).Path,
    '--layout', 'purdue', '--round-wins', '--health-bars', '--kill-names'
)
$relayArgs = @(
    $relay, '--port', $RelayPort, '--stop-on-eof',
    '--roster', (Resolve-Path -LiteralPath $Roster).Path
)

$previousUtf8 = $env:PYTHONUTF8
$env:PYTHONUTF8 = '1'
try {
    & $Python @readerArgs | & $Python @relayArgs
} finally {
    $env:PYTHONUTF8 = $previousUtf8
}
