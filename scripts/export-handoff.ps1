#requires -Version 5.1
<#
.SYNOPSIS
  Export the reviewed private material of this working copy into a new handoff archive.

.DESCRIPTION
  An interactive front end to "scripts/handoff.py export" for Windows PowerShell 5.1. It asks for the source label
  and the checkpoint, shows what the export would take ("handoff.py status": repository state, selected, skipped
  and blocked files), asks for confirmation and then runs the export. Selection, checks, the archive and its
  SHA-256 are produced by handoff.py; this script decides nothing about files.

  It never stages, commits, pushes, pulls, installs or runs tests. The working copy must already be committed and
  clean, and .venv must exist (see docs/DEVELOPMENT.md, "Workstation setup").

  Exit codes: 0 archive written, 1 refused or failed, 2 cancelled (nothing written).

.EXAMPLE
  powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\export-handoff.ps1

.EXAMPLE
  powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\export-handoff.ps1 -Source home -Checkpoint work/CHECKPOINT.md
#>
[CmdletBinding()]
param(
    # Label of the working copy you are leaving, recorded in the manifest (handoff.py accepts home or work).
    [ValidateSet('home', 'work')]
    [string]$Source,
    # The current checkpoint, as a path below .local with forward slashes.
    [string]$Checkpoint
)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Root '.venv\Scripts\python.exe'
$Handoff = Join-Path $PSScriptRoot 'handoff.py'
foreach ($File in @($Python, $Handoff)) {
    if (-not (Test-Path -LiteralPath $File -PathType Leaf)) {
        Write-Host "Required file missing: $File (see docs/DEVELOPMENT.md). Nothing was written."
        exit 1
    }
}
# -E -s: no environment variables or user site packages influence the tool; -X utf8: UTF-8 console output.
$PythonOptions = @('-B', '-E', '-s', '-X', 'utf8', $Handoff)

if (-not $Source) {
    # Read into another variable: assigning an invalid value to $Source would fail its ValidateSet with an error.
    $Answer = (Read-Host 'Label of the working copy you are leaving (home or work)').Trim().ToLowerInvariant()
    if ($Answer -notin @('home', 'work')) {
        Write-Host 'Cancelled: the label must be home or work. Nothing was written.'
        exit 2
    }
    $Source = $Answer
}
if (-not $Checkpoint) {
    # The default follows the private layout present here; any path below .local can be typed instead.
    $Default = 'project-handoff/CHECKPOINT.md'
    if (Test-Path -LiteralPath (Join-Path $Root '.local\work\CHECKPOINT.md') -PathType Leaf) {
        $Default = 'work/CHECKPOINT.md'
    }
    $Checkpoint = Read-Host "Checkpoint, relative to .local [$Default]"
    if ([string]::IsNullOrWhiteSpace($Checkpoint)) { $Checkpoint = $Default }
}
$Checkpoint = $Checkpoint.Trim().Replace('\', '/')

Write-Host ''
Write-Host 'What the export would take (read only):'
& $Python @PythonOptions status
if ($LASTEXITCODE -ne 0) {
    Write-Host "The status check failed (exit $LASTEXITCODE). Nothing was written."
    exit 1
}
Write-Host ''
Write-Host "Source: $Source; checkpoint: $Checkpoint"
if ((Read-Host 'Type YES to write the archive') -cne 'YES') {
    Write-Host 'Cancelled. Nothing was written.'
    exit 2
}

& $Python @PythonOptions export "--source=$Source" "--checkpoint=$Checkpoint"
if ($LASTEXITCODE -ne 0) {
    Write-Host "Export refused (exit $LASTEXITCODE): see the reason above. Nothing was written."
    exit 1
}
Write-Host ''
Write-Host 'Copy the ZIP and its .sha256 file through a private channel. Send the SHA-256 shown above separately,'
Write-Host 'through a channel you trust, so that it can be compared before the import.'
exit 0
