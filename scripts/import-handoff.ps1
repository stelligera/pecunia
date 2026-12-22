#requires -Version 5.1
<#
.SYNOPSIS
  Check, preview and apply a handoff archive in this working copy, with every conflict decided explicitly.

.DESCRIPTION
  An interactive front end to "scripts/handoff.py import" for Windows PowerShell 5.1:

  1. Chooses the archive (a file dialog when -Archive is not given) and checks its SHA-256 against the .sha256
     file beside it and against the digest received from the source working copy, either typed by hand or given
     with -ExpectedSha256.
  2. Asks handoff.py for the read-only preview in JSON ("import --plan-json") and stops on any block it reports.
  3. Asks how to resolve conflicts: all from the archive, all kept here, or one by one. Kept files leave the
     archive's copy in .local/transfer/review/<archive id>/incoming/; replaced files are saved first in .../previous/.
  4. Shows the final plan and applies exactly that plan ("import --apply <plan>") only after YES.

  Validation, plans, conflict copies and writing are done by handoff.py, which also refuses the plan if anything
  changed since the preview. This script never deletes a file and never stages, commits, pushes, pulls, installs
  or runs tests.

  Exit codes: 0 applied, 1 refused or failed, 2 cancelled (nothing written).

.EXAMPLE
  powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\import-handoff.ps1

.EXAMPLE
  powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\import-handoff.ps1 -Archive .local\transfer\<archive>.zip -ExpectedSha256 <digest>
#>
[CmdletBinding()]
param(
    # The archive to import. Without it a file dialog opens.
    [string]$Archive,
    # The SHA-256 shown when the archive was exported, received through a trusted channel.
    [ValidatePattern('^[0-9a-fA-F]{64}$')]
    [string]$ExpectedSha256
)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Root '.venv\Scripts\python.exe'
$Handoff = Join-Path $PSScriptRoot 'handoff.py'

function Stop-Cancelled {
    Write-Host 'Cancelled. Nothing was imported.'
    exit 2
}

function Stop-Refused([string]$Reason) {
    Write-Host "Refused: $Reason Nothing was imported."
    exit 1
}

foreach ($File in @($Python, $Handoff)) {
    if (-not (Test-Path -LiteralPath $File -PathType Leaf)) { Stop-Refused "required file missing: $File (see docs/DEVELOPMENT.md)." }
}

if (-not $Archive) {
    Add-Type -AssemblyName System.Windows.Forms
    $Picker = New-Object System.Windows.Forms.OpenFileDialog
    try {
        $Picker.Title = 'Choose the Pecunia handoff archive'
        $Picker.Filter = 'Handoff archive (*.zip)|*.zip'
        $Picker.Multiselect = $false
        $Picker.CheckFileExists = $true
        $Transfer = Join-Path $Root '.local\transfer'
        $Picker.InitialDirectory = if (Test-Path -LiteralPath $Transfer -PathType Container) { $Transfer } else { $Root }
        if ($Picker.ShowDialog() -ne [System.Windows.Forms.DialogResult]::OK) { Stop-Cancelled }
        $Archive = $Picker.FileName
    } finally {
        $Picker.Dispose()
    }
}
if (-not (Test-Path -LiteralPath $Archive -PathType Leaf)) { Stop-Refused "no such archive: $Archive." }
$Archive = (Get-Item -LiteralPath $Archive).FullName
$Name = Split-Path -Leaf $Archive

# 1. Integrity. The .sha256 file travels with the archive, so it detects damage only; the digest received from
# the source working copy through a trusted channel is what ties the archive to its origin.
$SidecarPath = $Archive + '.sha256'
if (-not (Test-Path -LiteralPath $SidecarPath -PathType Leaf)) { Stop-Refused "the checksum file $Name.sha256 is missing beside the archive." }
$Record = (Get-Content -LiteralPath $SidecarPath -Raw -Encoding UTF8).TrimEnd([char[]]"`r`n")
$Recorded = [regex]::Match($Record, '^([0-9a-f]{64})  ([^\r\n]+)$')
if (-not $Recorded.Success) { Stop-Refused "$Name.sha256 is not one line '<sha256>  <archive name>'." }
if ($Recorded.Groups[2].Value -cne $Name) { Stop-Refused "$Name.sha256 names another file." }
# .NET directly rather than Get-FileHash: that cmdlet goes missing when Windows PowerShell inherits the module path
# of PowerShell 7 (for example when started from a pwsh terminal).
$Stream = [IO.File]::OpenRead($Archive)
try {
    $Hasher = [Security.Cryptography.SHA256]::Create()
    $Actual = (($Hasher.ComputeHash($Stream) | ForEach-Object { $_.ToString('x2') }) -join '')
    $Hasher.Dispose()
} finally {
    $Stream.Dispose()
}
if ($Actual -cne $Recorded.Groups[1].Value) { Stop-Refused "the archive's SHA-256 differs from $Name.sha256 (damaged copy?)." }
Write-Host "Archive: $Archive"
Write-Host "SHA-256: $Actual"
if ($ExpectedSha256) {
    if ($Actual -ne $ExpectedSha256.ToLowerInvariant()) { Stop-Refused 'the SHA-256 differs from the digest received from the source.' }
    Write-Host 'The SHA-256 matches the digest received from the source.'
} elseif ((Read-Host 'Compare it with the digest received from the source. Type YES if identical') -cne 'YES') {
    Stop-Cancelled
}

# 2. Preview. handoff.py prints the plan as JSON (ASCII only, so the console code page cannot alter it).
$ImportArguments = @('-B', '-E', '-s', '-X', 'utf8', $Handoff, 'import', "--archive=$Archive")
function Get-Preview([string[]]$Decisions) {
    $Output = & $Python @ImportArguments @Decisions --plan-json
    $Code = $LASTEXITCODE
    if (-not $Output) { Stop-Refused "handoff.py gave no preview (exit $Code); its reason is shown above." }
    $Preview = ($Output -join "`n") | ConvertFrom-Json
    if ($Preview.archive_sha256 -cne $Actual) { Stop-Refused 'the archive changed after its SHA-256 was checked.' }
    $Problems = @($Preview.plan.problems)
    if ($Code -ne 0 -or $Problems.Count -ne 0) {
        foreach ($Problem in $Problems) { Write-Host "  BLOCKED: $Problem" }
        Stop-Refused 'the preview reports blocks; resolve them and start again.'
    }
    if ($Preview.plan.digest -cnotmatch '^[0-9a-f]{16}$') { Stop-Refused 'the plan identifier is not valid.' }
    return $Preview
}

$Decisions = @()
$Preview = Get-Preview $Decisions
Write-Host "From: $($Preview.source), created $($Preview.created_utc), branch $($Preview.repository.branch), commit $($Preview.repository.commit)"
Write-Host "Checkpoint: $($Preview.checkpoint)"
foreach ($Note in @($Preview.not_transferred)) { Write-Host "Not transferred: $Note" }

# 3. Conflicts: different bytes on both sides. Timestamps never decide.
$Conflicts = @($Preview.plan.entries | Where-Object { $_.action -eq 'undecided' })
if ($Conflicts.Count -gt 0) {
    Write-Host ''
    Write-Host "$($Conflicts.Count) conflicts (SHA-256 here / in the archive):"
    foreach ($Entry in $Conflicts) {
        Write-Host "  $($Entry.path)"
        Write-Host "    here:    $($Entry.local)"
        Write-Host "    archive: $($Entry.incoming)"
    }
    Write-Host 'A = take every archive version (this copy is saved first)'
    Write-Host 'L = keep every local version (the archive copy is saved for review)'
    Write-Host 'I = decide one by one;  Q = cancel'
    $Choice = (Read-Host 'A, L, I or Q').Trim().ToUpperInvariant()
    if ($Choice -notin @('A', 'L', 'I')) { Stop-Cancelled }
    foreach ($Entry in $Conflicts) {
        $Action = $Choice
        if ($Choice -eq 'I') { $Action = (Read-Host "$($Entry.path): A = archive, L = local, Q = cancel").Trim().ToUpperInvariant() }
        switch ($Action) {
            'A' { $Decisions += "--replace=$($Entry.path)" }
            'L' { $Decisions += "--keep=$($Entry.path)" }
            default { Stop-Cancelled }
        }
    }
    $Preview = Get-Preview $Decisions
}

# 4. Final plan and explicit approval of exactly that plan.
$Entries = @($Preview.plan.entries)
if (@($Entries | Where-Object { $_.action -notin @('add', 'identical', 'replace', 'keep') }).Count -ne 0) {
    Stop-Refused 'the plan still holds an undecided or unknown action.'
}
Write-Host ''
Write-Host "Plan $($Preview.plan.digest) (nothing written yet):"
$Entries | Group-Object action | Sort-Object Name | ForEach-Object { Write-Host "  $($_.Name): $($_.Count)" }
foreach ($Entry in $Entries) {
    if ($Entry.action -ne 'identical') { Write-Host ("  {0,-8} {1}" -f $Entry.action, $Entry.path) }
}
Write-Host 'Nothing is deleted. Replaced files and kept archive versions are saved under .local/transfer/review/.'
if ((Read-Host "Type YES to apply plan $($Preview.plan.digest)") -cne 'YES') { Stop-Cancelled }

# handoff.py recomputes the plan and refuses it if the archive or any local file changed since the preview.
& $Python @ImportArguments @Decisions "--apply=$($Preview.plan.digest)"
if ($LASTEXITCODE -ne 0) {
    Write-Host "Import stopped (exit $LASTEXITCODE): see above. Originals and saved copies are kept; preview again to continue."
    exit 1
}
Write-Host 'Import applied. Check the environment with scripts\dev.ps1 check before starting work.'
exit 0
