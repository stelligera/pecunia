<#
.SYNOPSIS
  Check the Pecunia Python interpreter and, on request, create .venv.

.DESCRIPTION
  -Python must name a CPython 3.14.10 x64 base interpreter explicitly; the script never
  searches for one. The interpreter must not itself be a virtual environment.

  Without -CreateVenv the script only reads. With -CreateVenv it runs the standard
  "python -m venv --without-pip" into .venv if that folder does not exist yet.
  It never installs packages, never uses the network, never deletes anything and
  never changes PATH or other global settings. pip, if wanted, is added afterwards
  with the offline "ensurepip" command documented in docs/DEVELOPMENT.md.

  The venv check fails unless the venv base interpreter is inside .local and
  every import path is inside the repository root. The base check also fails if the loaded
  VCRUNTIME140.dll differs from the original CPython runtime in the manifest.

  The package check is fail-closed. Every line of scripts/requirements-runtime.txt is
  either blank, a comment or exactly "name==version --hash=sha256:<64 hex>"; anything else
  or a duplicate name is reported with file and line. The SQLCipher wheel is the single
  manifest dependency with "package": "sqlcipher3". Its native extension must be the only
  .pyd in the venv package folder, under its exact name.

  Exit code 0 when every check passes, 1 otherwise.

.EXAMPLE
  powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\environment.ps1 -Python C:\path\to\python.exe
  powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\environment.ps1 -Python C:\path\to\python.exe -CreateVenv
#>
param(
    [Parameter(Mandatory = $true)][string]$Python,
    [switch]$CreateVenv
)

$ErrorActionPreference = 'Stop'
$RepoRoot = Split-Path -Parent $PSScriptRoot
$ManifestPath = Join-Path $PSScriptRoot 'dev-environment.json'
$Manifest = Get-Content -LiteralPath $ManifestPath -Raw | ConvertFrom-Json
$ExpectedVersion = $Manifest.python.version
$Venv = Join-Path $RepoRoot '.venv'
$VenvPython = Join-Path $Venv 'Scripts\python.exe'
$RequirementsPath = Join-Path $RepoRoot 'scripts/requirements-runtime.txt'
# The one native module of the pinned sqlcipher3 wheel for CPython 3.14 on Windows x64.
$ExtensionName = '_sqlite3.cp314-win_amd64.pyd'
$script:Failed = $false
$CreatedVenv = $false

function Write-Result([bool]$Ok, [string]$Name, [string]$Detail) {
    if ($Ok) { $label = 'PASS' } else { $label = 'FAIL'; $script:Failed = $true }
    Write-Host ('{0}  {1}: {2}' -f $label, $Name, $Detail)
}

# Read-only probe, passed on stdin so that no quoting reaches the command line.
$Probe = @'
import ctypes, importlib.util, importlib.metadata, hashlib, json, platform, re, struct, sys
from pathlib import Path
runtime_root = Path(getattr(sys, "_base_executable", sys.executable)).parent
runtime_names = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))["python"]["runtime_files"]
runtime_hashes = {name: hashlib.sha256((runtime_root / name).read_bytes()).hexdigest() if (runtime_root / name).is_file() else None for name in runtime_names}
# A list, not a dict: two installed distributions with the same normalized (PEP 503) name must stay visible.
packages = [[re.sub(r"[-_.]+", "-", d.metadata["Name"]).lower(), d.version] for d in importlib.metadata.distributions()]
# Every .pyd under the package folder is listed; only the exact expected file is hashed (never "the first one").
extension_dir = Path(sys.prefix) / "Lib" / "site-packages" / "sqlcipher3"
extension = extension_dir / sys.argv[2]
extension_files = sorted(p.relative_to(extension_dir).as_posix() for p in extension_dir.rglob("*.pyd")) if extension_dir.is_dir() else []
from ctypes import wintypes
kernel32 = ctypes.WinDLL("kernel32")
kernel32.GetModuleHandleW.restype = wintypes.HMODULE
kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
kernel32.GetModuleFileNameW.argtypes = [wintypes.HMODULE, wintypes.LPWSTR, wintypes.DWORD]
crt_handle = kernel32.GetModuleHandleW("vcruntime140.dll")
crt_buffer = ctypes.create_unicode_buffer(1024)
crt_path = crt_buffer.value if crt_handle and kernel32.GetModuleFileNameW(crt_handle, crt_buffer, 1024) else None
print(json.dumps({
    "crt": crt_path,
    "runtime_hashes": runtime_hashes,
    "packages": packages,
    "extension_files": extension_files,
    "extension_sha256": hashlib.sha256(extension.read_bytes()).hexdigest() if extension.is_file() else None,
    "version": platform.python_version(),
    "implementation": platform.python_implementation(),
    "bits": struct.calcsize("P") * 8,
    "executable": sys.executable,
    "base_executable": getattr(sys, "_base_executable", sys.executable),
    "in_venv": sys.prefix != sys.base_prefix,
    "path": sys.path,
    "site_packages": [p for p in sys.path if "site-packages" in p.lower()],
    "pip": importlib.util.find_spec("pip") is not None,
    "sqlcipher3": importlib.util.find_spec("sqlcipher3") is not None,
}))
'@

function Get-PythonInfo([string]$Exe) {
    $output = $Probe | & $Exe -I -B - $ManifestPath $ExtensionName
    if ($LASTEXITCODE -ne 0) { return $null }
    return ($output -join "`n") | ConvertFrom-Json
}

# PEP 503 name normalisation: case-insensitive, and runs of '-', '_' and '.' are equivalent.
function ConvertTo-PackageKey([string]$Name) {
    return ($Name -replace '[-_.]+', '-').ToLowerInvariant()
}

# Reads the pins of the offline install. A line that is not blank, a comment or an exact pin is an error, never
# skipped: an ignored line would silently drop a package from the expected set. Returns name -> version.
function Read-RequirementPins([string]$Path) {
    $pins = @{}
    $number = 0
    foreach ($line in Get-Content -LiteralPath $Path -Encoding UTF8) {
        $number++
        if ($line -match '^\s*(#.*)?\z') { continue }
        if ($line -cnotmatch '^([A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?)==([A-Za-z0-9.+!_-]+) --hash=sha256:[0-9a-f]{64}\z') {
            Write-Result $false 'requirements line' ('{0}:{1}: expected "name==version --hash=sha256:<64 hex>"' -f $Path, $number)
            continue
        }
        $key = ConvertTo-PackageKey $Matches[1]
        if ($pins.ContainsKey($key)) {
            Write-Result $false 'requirements line' ('{0}:{1}: duplicate requirement {2}' -f $Path, $number, $key)
            continue
        }
        $pins[$key] = $Matches[2]
    }
    return $pins
}

# The expected native extension digest, from the single manifest dependency marked "package": "sqlcipher3".
# Returns $null after a FAIL when that entry is missing, duplicated or malformed; there is no positional fallback.
function Get-SqlcipherExtensionDigest {
    $entries = @($Manifest.dependencies | Where-Object { $_.package -ceq 'sqlcipher3' })
    if ($entries.Count -ne 1) {
        Write-Result $false 'manifest sqlcipher3 entry' ('{0}: expected one dependency with "package": "sqlcipher3", found {1}' -f $ManifestPath, $entries.Count)
        return $null
    }
    $digest = $entries[0].wheel.native_extension_sha256
    if (-not ($digest -is [string] -and $digest -cmatch '^[0-9a-f]{64}\z')) {
        Write-Result $false 'manifest sqlcipher3 entry' ('{0}: wheel.native_extension_sha256 is not 64 lowercase hex digits' -f $ManifestPath)
        return $null
    }
    return $digest
}

function Test-Interpreter($Info, [string]$Name) {
    if ($null -eq $Info) { Write-Result $false $Name 'interpreter did not run'; return $false }
    $ok = ($Info.implementation -eq 'CPython') -and ($Info.version -eq $ExpectedVersion) -and ($Info.bits -eq 64)
    Write-Result $ok $Name ('{0} {1}, {2}-bit, {3}' -f $Info.implementation, $Info.version, $Info.bits, $Info.executable)
    return $ok
}

# 1. Base interpreter.
if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) {
    Write-Result $false 'base interpreter' ('file not found: ' + $Python)
    exit 1
}
$base = Get-PythonInfo $Python
if (-not (Test-Interpreter $base 'base interpreter')) { exit 1 }
if ($base.in_venv) {
    Write-Result $false 'base interpreter' 'is a virtual environment; pass the base CPython instead'
    exit 1
}
# Require the original private runtime, not merely a sufficiently new CRT.
$ExpectedBase = [IO.Path]::GetFullPath((Join-Path $RepoRoot $Manifest.python.location))
Write-Result ([IO.Path]::GetFullPath($base.executable) -eq $ExpectedBase) 'base path' $base.executable
foreach ($entry in $Manifest.python.runtime_files.PSObject.Properties) {
    $file = Join-Path (Split-Path $ExpectedBase -Parent) $entry.Name
    $ok = $base.runtime_hashes.PSObject.Properties[$entry.Name].Value -eq $entry.Value
    Write-Result $ok ('original runtime ' + $entry.Name) $file
}
$ExpectedCrt = Join-Path (Split-Path $ExpectedBase -Parent) 'vcruntime140.dll'
$crtVersion = if ($base.crt) { [Diagnostics.FileVersionInfo]::GetVersionInfo($base.crt).FileVersion } else { '' }
Write-Result ($base.crt -eq $ExpectedCrt -and $crtVersion -eq $Manifest.python.c_runtime.version) 'base loaded C runtime' ('{0}, {1}' -f $base.crt, $crtVersion)
if ($script:Failed) { exit 1 }

# 2. Optional creation of .venv (standard library only, no pip).
if ($CreateVenv) {
    if (Test-Path -LiteralPath $Venv) {
        Write-Host ('INFO  .venv already exists; left unchanged: ' + $Venv)
    } else {
        & $Python -I -B -m venv --without-pip $Venv
        Write-Result ($LASTEXITCODE -eq 0) 'venv creation' ('python -m venv --without-pip ' + $Venv)
        if ($LASTEXITCODE -ne 0) { exit 1 }
        $CreatedVenv = $true
    }
}

# 3. Existing .venv, if any.
if (Test-Path -LiteralPath $VenvPython -PathType Leaf) {
    $info = Get-PythonInfo $VenvPython
    if (Test-Interpreter $info '.venv interpreter') {
        Write-Result ([bool]$info.in_venv) '.venv isolation' ('prefix differs from base: ' + $info.in_venv)
        $venvPrefix = [System.IO.Path]::GetFullPath($Venv).TrimEnd('\') + '\'
        $foreign = @($info.site_packages | Where-Object { -not $_.StartsWith($venvPrefix, [System.StringComparison]::OrdinalIgnoreCase) })
        Write-Result ($foreign.Count -eq 0) '.venv site-packages' ('only inside .venv; foreign entries: ' + $foreign.Count)
        # Keep the base interpreter and every import path inside the repository root for an isolated environment.
        $localPrefix = [System.IO.Path]::GetFullPath((Join-Path $RepoRoot '.local')).TrimEnd('\') + '\'
        Write-Result ($info.base_executable.StartsWith($localPrefix, [System.StringComparison]::OrdinalIgnoreCase)) '.venv base inside .local' $info.base_executable
        $newPrefix = [System.IO.Path]::GetFullPath($RepoRoot).TrimEnd('\') + '\'
        $outside = @($info.path | Where-Object { $_ -and -not $_.StartsWith($newPrefix, [System.StringComparison]::OrdinalIgnoreCase) })
        Write-Result ($outside.Count -eq 0) '.venv import paths inside the repository root' ('entries outside the repository root: ' + $outside.Count)
        Write-Result ($info.base_executable -eq $ExpectedBase) '.venv exact base' $info.base_executable
        Write-Result ($info.crt -eq $ExpectedCrt) '.venv loaded C runtime' $info.crt
        if (-not $CreatedVenv) {
            # Expected set: the requirement pins plus pip, whose version comes from the manifest only.
            $ExpectedPackages = Read-RequirementPins $RequirementsPath
            if ($ExpectedPackages.ContainsKey('pip')) {
                Write-Result $false 'requirements pip' ('{0}: pip is pinned by the manifest, not by the requirements' -f $RequirementsPath)
            }
            $ExpectedPackages['pip'] = $Manifest.virtual_environment.pip.version
            $ActualPackages = @{}
            $duplicates = @()
            foreach ($pair in @($info.packages)) {
                if ($ActualPackages.ContainsKey($pair[0])) { $duplicates += $pair[0] }
                $ActualPackages[$pair[0]] = $pair[1]
            }
            # Exact set: every name, expected or installed, must have the same version on both sides.
            $differences = @()
            foreach ($name in (@($ExpectedPackages.Keys) + @($ActualPackages.Keys) | Sort-Object -Unique)) {
                $expected = if ($ExpectedPackages.ContainsKey($name)) { $ExpectedPackages[$name] } else { '(not pinned)' }
                $actual = if ($ActualPackages.ContainsKey($name)) { $ActualPackages[$name] } else { '(not installed)' }
                if ($expected -cne $actual) { $differences += ('{0}: expected {1}, installed {2}' -f $name, $expected, $actual) }
            }
            if ($duplicates.Count -gt 0) { $differences += ('duplicate distributions: ' + ($duplicates -join ', ')) }
            $installed = ($ActualPackages.Keys | Sort-Object | ForEach-Object { '{0}=={1}' -f $_, $ActualPackages[$_] }) -join ', '
            if ($differences.Count -eq 0) {
                Write-Result $true '.venv pinned packages only' $installed
            } else {
                Write-Result $false '.venv pinned packages only' ($differences -join '; ')
            }
            $extensionFiles = @($info.extension_files)
            Write-Result (($extensionFiles.Count -eq 1) -and ($extensionFiles[0] -ceq $ExtensionName)) '.venv native extension file' ('expected only {0}; found: {1}' -f $ExtensionName, ($extensionFiles -join ', '))
            $ExpectedExtension = Get-SqlcipherExtensionDigest
            Write-Result (($null -ne $ExpectedExtension) -and ($info.extension_sha256 -ceq $ExpectedExtension)) '.venv native extension hash' $info.extension_sha256
        } else {
            Write-Host 'INFO  New empty venv: install offline pins, then rerun verification without -CreateVenv.'
        }
        Write-Host ('INFO  pip importable: {0}; sqlcipher3 importable: {1}' -f $info.pip, $info.sqlcipher3)
    }
} elseif (Test-Path -LiteralPath $Venv) {
    Write-Result $false '.venv' 'folder exists without Scripts\python.exe; inspect it manually'
} else {
    Write-Host 'INFO  .venv not created; rerun with -CreateVenv to create it'
}

if ($script:Failed) { exit 1 }
exit 0
