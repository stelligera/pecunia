# Development

This guide explains how to prepare a development environment for Pecunia, run the application from source, use the
project commands and follow the code conventions. It is written for developers working on the repository. Testing
is described in [TESTING.md](TESTING.md); the system design in [ARCHITECTURE.md](ARCHITECTURE.md).

## Workstation setup

This section prepares a Windows computer for Pecunia development, including one that has just been installed or
formatted. It can be followed without help. Only one development computer is active at a time; private material
moves between computers with the [project handoff](#project-handoff), never by copying folders.

Pecunia is qualified on **Windows 11, x64** only; other Windows versions, Linux and macOS remain unqualified. Nothing
below needs administrator rights except the installers of the system software in the first table, and nothing changes
the system `PATH` beyond what those installers do.

The authoritative versions and digests are in [`scripts/dev-environment.json`](../scripts/dev-environment.json),
[`scripts/requirements-runtime.txt`](../scripts/requirements-runtime.txt),
[`scripts/requirements-build.txt`](../scripts/requirements-build.txt), [`package.json`](../package.json) and
[`package-lock.json`](../package-lock.json). The tables below say where each item comes from; when they and those
files disagree, the files win.

### Software to install by hand

Install these system-wide, with their official installers, before anything else.

| Software | Version | Architecture | Official source | Needed for |
| --- | --- | --- | --- | --- |
| Windows 11 | Current updates | x64 | Microsoft | Everything |
| Git for Windows | Any current 2.x (2.56.1 in use) | 64-bit | <https://git-scm.com/downloads/win> | Cloning and every Git operation; includes OpenSSH and Git Bash |
| Node.js, with npm | 26.x (26.13.0 recorded, 26.14.0 also in use; npm 12.2.3) | x64 Windows Installer (`.msi`) | <https://nodejs.org/en/download> | `dev.ps1 check` and browser tests; the engine does not use it |
| Windows PowerShell | 5.1, built into Windows | x64 | Included with Windows | Project commands |
| PowerShell 7 (optional) | 7.x (7.7.0 in use) | x64 | <https://learn.microsoft.com/powershell/scripting/install/install-powershell-on-windows> | Runs the same project commands |

In the Git installer, choose **Checkout as-is, commit as-is** for line endings (`core.autocrlf=false`). Source files
are pinned to LF by `.gitattributes`. The four project/font/icon licence inputs have explicit per-file line endings
matching their qualified bytes (CRLF for LICENSE, LF for the three third-party texts). Keeping autocrlf off also
prevents unintended conversion of unlisted packaging inputs.

Do not install a system Python, Visual Studio, Inno Setup in `Program Files`, global pip or npm packages, or test
browsers: everything else lives inside the project, as follows.

### Tools kept inside the project

These are placed in ignored folders of the repository (`.local/`, `.venv/`, `node_modules/`), verified against the
recorded digests and never shared between computers. Only the first three rows are needed to run and develop
Pecunia; the others serve the interface tests or the Windows distribution.

| Tool | Version | Location | Source | Verified with |
| --- | --- | --- | --- | --- |
| CPython | 3.14.10, x64 | `.local/python-3.14.10/` | NuGet package `python` 3.14.10, file `python.3.14.10.nupkg`: <https://www.nuget.org/packages/python/3.14.10> | Size and SHA-256 in `dev-environment.json` (`python.artifact`); runtime files checked by `scripts/environment.ps1` |
| Virtual environment | Created on each computer | `.venv/` | The local CPython above | `scripts/environment.ps1` |
| Runtime wheels | `sqlcipher3` 0.6.5+pecunia.1 (SQLCipher 4.20.0 community, SQLite 3.54.1, static OpenSSL 3.5.10); `openpyxl` 3.1.5, `et_xmlfile` 2.0.0, `defusedxml` 0.7.1 (XLSX reading); `xlsxwriter` 3.3.4 (XLSX export) | A kit folder, for example `.local/wheels/` | `sqlcipher3`: kept separately (below). The others: PyPI, at the `source` URLs in `dev-environment.json` | Hashes in `requirements-runtime.txt`, enforced by `pip --require-hashes` |
| Playwright | 1.65.2 | `node_modules/` | npm registry, through `npm ci` | `package-lock.json` integrity |
| Chromium Headless Shell | 159.0.8154.6 (Playwright revision `chromium_headless_shell-1255`) | `.local/gui-tooling-1.65.2/ms-playwright` | Playwright's download, through `npx playwright install` | The revision folder name |
| PyInstaller and its build dependencies | 6.22.3 (with `altgraph`, `packaging`, `pefile`, `pyinstaller-hooks-contrib`, `pywin32-ctypes`, `setuptools`) | A separate build environment in a new build folder under `.local/tools/packaging/`, using the offline build wheels in `.local/wheels/build/` | PyPI | Hashes in `requirements-build.txt` |
| Inno Setup, portable | 6.7.4 | For example `.local/tools/innosetup-6.7.4` | `innosetup-6.7.4.exe` from <https://github.com/jrsoftware/issrc/releases/tag/is-6_7_4> | 10,604,576 bytes, SHA-256 `a549929319f9120716677c685535ca4671e4b937b5fdc87e2585f32d8eb30e8c`; Authenticode signer Pyrsys B.V.; resulting `ISCC.exe` SHA-256 `f02fa0e5f237b47d7ed1edae9b991866ec94fe02af61eb6a73e94f92fe8e0604` |
| ISSigTool | 6.7.3 | `.local/tools/issigtool-6.7.3/` holds `ISSigTool.exe` and `license.txt` | `ISSigTool.exe` from <https://github.com/jrsoftware/issrc/releases/tag/is-6_7_3>; `license.txt` from the same tag of the repository | `ISSigTool.exe` 919,184 bytes, SHA-256 `aea490d45665a88c0c832d25647d21c1b87962efedb25668caec05678e0fd7c6` (`releases.ISSIGTOOL_SHA256`); `license.txt` SHA-256 `2e5346868c2a18434489824e11d65c3031620f792fefc415d05f19cd441abf5c` |

Pins and digests establish integrity, not external authenticity; the qualification limits are listed in
`dev-environment.json` (`not_qualified`).

### Material kept separately

Some things are neither in Git nor in a handoff archive, and some cannot be downloaded again. Keep them on private
storage, such as an encrypted removable drive, and check their SHA-256 before use.

- **The `sqlcipher3` wheel.** `sqlcipher3-0.6.5+pecunia.1-cp314-cp314-win_amd64.whl` (2,517,063 bytes, SHA-256 in
  `requirements-runtime.txt`) is built for this project and is not published on the Python Package Index. Without
  it no environment can be created. Keep a verified copy together with the material of the qualified build, which
  is needed to rebuild the wheel or to justify it and is not carried by a handoff archive: the exact SQLCipher,
  SQLite, OpenSSL and `sqlcipher3` sources; the project's patches; the build instructions with the tool versions
  used; and the provenance evidence (source and artefact hashes, build logs, licences and notices).
  For release, supply the wheel and `pecunia-sqlcipher3-0.6.5+pecunia.1.zip` as attachments, with their SHA-256
  values. The prepared companion contains the original inputs, required patches, standalone build instructions,
  tool versions, licence texts and provenance records. Its SHA-256 is
  `c7453b208db8b1edac3e42ccf40abffe3da04470688cd03378f513802e64439d`.
  Its documented source-equivalence, authenticity and reproducibility limits remain; the companion does not
  qualify final release packages. No wheel is published by this guide. A PyPI upload is not required.
- **Your SSH private key for GitHub**, protected by its passphrase. It never goes into the repository, a handoff
  archive or a log.
- **The release-signing private key.** It stays offline with the maintainer as described in
  [UPDATES.md](UPDATES.md). Only the confirmed public values are compiled into the application; the private key
  is never a development, build, test or handoff input.
- **Your own Pecunia data and backups** (`%LOCALAPPDATA%\Pecunia` and any backup folders). They are user data, not
  development material; never use them for development or tests.
- **The handoff archive in transit** and its SHA-256, until it has been imported on the other computer.

Copies of the downloads from the tables above can be kept too, to avoid downloading them again; check their digests
in the same way.

### Restoring a newly installed computer

1. Install Windows 11 updates and sign in with your ordinary account.
2. Install Git for Windows (with the line-ending choice above) and Node.js, and optionally PowerShell 7. In a new
   terminal, `git --version`, `node --version` and `npm --version` must answer.
3. Restore your SSH key into `%USERPROFILE%\.ssh`, then clone and check the commit you expect (the one last pushed):

   ```powershell
   git clone git@github.com:stelligera/pecunia.git C:\git\pecunia
   cd C:\git\pecunia
   git status --short --branch
   git log -1 --format='%H %s'
   ```

4. Prepare the kit: a folder holding `python.3.14.10.nupkg` and a `wheels` subfolder with the five runtime wheels
   (four downloaded from their PyPI `source` URLs, plus the separately kept `sqlcipher3` wheel).
5. Create the Python environment, as described just below.
6. For interface tests: run `npm ci`, then install the test browser into the project folder in the same terminal:

   ```powershell
   $env:PLAYWRIGHT_BROWSERS_PATH = Join-Path (Get-Location) '.local\gui-tooling-1.65.2\ms-playwright'
   npx playwright install chromium-headless-shell
   ```

   Set `PLAYWRIGHT_BROWSERS_PATH` in the current process only. Do not add `--disable-features` to browser launches:
   it would replace Playwright's own list.
7. For the Windows distribution only (maintainer): download the build wheels listed in `requirements-build.txt`
   from PyPI into their own folder, hash-checked (`pip download --require-hashes`), and create the build environment as
   in "Building the Windows distribution"; check the Authenticode signature (`Get-AuthenticodeSignature`)
   and SHA-256 of `innosetup-6.7.4.exe`, then install it portably, without an uninstaller or registry entries:
   `innosetup-6.7.4.exe /PORTABLE=1 /CURRENTUSER /DIR="<project folder>\.local\tools\innosetup-6.7.4"`. Download
   ISSigTool 6.7.3 and its licence into `.local/tools/issigtool-6.7.3/` and check both digests.
8. Import the latest handoff archive, as described in [Project handoff](#project-handoff).
9. Run the checks at the end of this section.

#### Creating the Python environment

Environments are created locally on each computer from verified files, without network access. Never copy a
virtual environment between computers.

```mermaid
flowchart TD
  accTitle: Preparing a development environment
  accDescr: Verify the kit files against the manifest, extract the original Python package, create the virtual environment without pip, install pip from the bundled copy, install the pinned wheels offline with hash checking, check dependencies, then run the project check.
  K["Offline kit: python.3.14.10.nupkg and five wheels"] --> V{"sizes and hashes match the manifest?"}
  V -- no --> X["Stop: do not use the kit"]
  V -- yes --> P["Extract Python into .local/python-3.14.10/"]
  P --> E["environment.ps1 -CreateVenv: .venv without pip"]
  E --> I["ensurepip, then pip install --no-index --require-hashes"]
  I --> C["pip check"]
  C --> D["scripts/dev.ps1 check"]
```

From the repository root, in PowerShell, with `$Kit` set to the folder holding the kit:

```powershell
$ErrorActionPreference = 'Stop'
$Kit = '<folder of the verified kit>'
$Pkg = Join-Path $Kit 'python.3.14.10.nupkg'
$Wheels = Join-Path $Kit 'wheels'
$Manifest = Get-Content scripts/dev-environment.json -Raw | ConvertFrom-Json
if ((Get-FileHash -LiteralPath $Pkg -Algorithm SHA256).Hash -ne $Manifest.python.artifact.sha256) { throw 'Python hash mismatch' }
foreach ($Dep in $Manifest.dependencies) {
  if ($Dep.wheel) {
    $File = Join-Path $Wheels $Dep.wheel.file
    if ((Get-Item -LiteralPath $File).Length -ne $Dep.wheel.bytes -or
        (Get-FileHash -LiteralPath $File -Algorithm SHA256).Hash -ne $Dep.wheel.sha256) { throw 'Wheel mismatch' }
  }
}
if ((Test-Path .local/python-3.14.10) -or (Test-Path .venv)) { throw 'An environment already exists: keep it' }
Add-Type -AssemblyName System.IO.Compression.FileSystem
[IO.Compression.ZipFile]::ExtractToDirectory($Pkg, (Join-Path (Get-Location) '.local\python-3.14.10'))
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/environment.ps1 -Python .\.local\python-3.14.10\tools\python.exe -CreateVenv
$env:PYTHONDONTWRITEBYTECODE = '1'
.\.venv\Scripts\python.exe -I -B -m ensurepip --default-pip
.\.venv\Scripts\python.exe -I -B -m pip install --isolated --no-index --no-deps --require-hashes --only-binary :all: --no-cache-dir --no-compile --find-links $Wheels -r scripts/requirements-runtime.txt
.\.venv\Scripts\python.exe -I -B -m pip check
.\scripts\dev.ps1 check
```

Check `$LASTEXITCODE` after each native command when running the steps by hand. `scripts/environment.ps1` verifies
the interpreter, its runtime files and C runtime, isolation of the import path, the installed packages and the
native extension hash; it never changes an existing virtual environment.

### Checking that the workstation is ready

| Check | Expected result |
| --- | --- |
| `.\scripts\dev.ps1 check` | Exit code 0. It runs `scripts/environment.ps1` (interpreter, C runtime, import isolation, installed packages, native extension hash) and the repository and interface checks |
| `.\.venv\Scripts\python.exe -I -B -m pip check` | `No broken requirements found.` |
| `.\.venv\Scripts\python.exe -B -E -s -W error::ResourceWarning -m unittest tests.test_profile_protection` | `OK`: encrypted profiles work with the installed SQLCipher |
| `npx playwright --version`, and the folder `.local\gui-tooling-1.65.2\ms-playwright\chromium_headless_shell-1255` | `Version 1.65.2`; the folder exists (interface tests only) |
| `Get-FileHash` of `ISCC.exe` and `ISSigTool.exe`; `Get-AuthenticodeSignature` of both | The SHA-256 values in the table above; status `Valid`, signer Pyrsys B.V. (distribution builds only) |
| `.\.venv\Scripts\python.exe -B scripts\handoff.py status` | The branch and commit you expect, a clean working copy and the private material selected |

These checks show that this computer is ready; they are not a release qualification. Logs, hashes and dates
carried by a handoff archive describe checks made on the computer that produced them, not on this one.

End-user distribution is separate from this contributor environment. The self-contained Windows `onedir` recipe
is described below. Distribution checks apply to the actual packaged artefacts and must not need development tools
on the end-user computer; changed packages need their own checks.

## Running Pecunia from source

```powershell
.\.venv\Scripts\python.exe -B -E -s -m pecunia.app
```

The engine takes the instance lock, starts the loopback server and opens the default browser. Stop it with the
exit command in the interface or, when started from a console, with Ctrl+C.

- `--data-dir <folder>` uses another data folder. Use it only with new, synthetic folders under `.local/`, never
  with personal data.
- `node tests/gui_preview_server.cjs plain it-IT` starts the same interface over a new private engine instance with
  synthetic data, in the given registered language (default: the registry default).

## Building the Windows distribution

[`scripts/pecunia.spec`](../scripts/pecunia.spec) is the single PyInstaller `onedir` recipe. Build on Windows x64
with the original CPython runtime and the exact application wheels above. Keep the qualified development `.venv`
unchanged: create a separate local build environment. The build tools, including PyInstaller 6.22.3, are pinned
with hashes in [`scripts/requirements-build.txt`](../scripts/requirements-build.txt). They are not dependencies
for running or developing Pecunia from source.

With `$Kit` naming the verified application wheel kit, use the local build wheels and the qualified ISSigTool
release files. Run from the repository root:

```powershell
# Choose a new private folder; do not overwrite an existing build or its evidence.
$Build = '.local/tools/packaging/' + [DateTime]::UtcNow.ToString('yyyyMMddTHHmmssZ')
$BuildWheels = (Resolve-Path '.local/wheels/build').Path
$IssigTool = (Resolve-Path '.local/tools/issigtool-6.7.3').Path
.\.local\python-3.14.10\tools\python.exe -I -B -m venv --without-pip "$Build/venv"
& "$Build/venv/Scripts/python.exe" -I -B -m ensurepip --default-pip
& "$Build/venv/Scripts/python.exe" -I -B -m pip install --isolated --no-index --no-deps --require-hashes --no-compile --no-cache-dir --find-links "$Kit/wheels" -r scripts/requirements-runtime.txt
& "$Build/venv/Scripts/python.exe" -I -B -m pip install --isolated --no-index --no-deps --require-hashes --no-compile --no-cache-dir --find-links $BuildWheels -r scripts/requirements-build.txt
& "$Build/venv/Scripts/python.exe" -I -B -m pip check
# The folder holding the qualified ISSigTool.exe 6.7.3 and its license.txt (see docs/UPDATES.md).
$env:PECUNIA_ISSIGTOOL_DIR = $IssigTool
& "$Build/venv/Scripts/python.exe" -I -B -m PyInstaller --distpath "$Build/dist" --workpath "$Build/work" scripts/pecunia.spec
```

Check each exit code. Call every tool by its explicit path, as above; the Windows `PATH` stays as it is. PyInstaller
bundles any DLL it finds in a `PATH` folder outside Windows, and a developer `PATH` often holds other runtimes: a
JDK, for example, brings its own `ucrtbase.dll` and `api-ms-win-crt-*.dll`. The recipe therefore reduces `PATH`,
for its own build process only, to the system folder and the Windows folder that Windows reports; nothing else needs
it, because Python's DLLs are found beside the modules that use them. `scripts/package.py` then refuses any bundle
whose native files differ from the qualified inventory (see "Packaging" in [UPDATES.md](UPDATES.md)), so a foreign
library can never reach a package. Change that inventory only together with the pinned interpreter or wheels.
The recipe preserves resources at their existing `__file__` paths and includes the runtime
package metadata and licence texts. It builds a windowed executable (`console=False`): no console window opens,
`sys.stdout` and `sys.stderr` are `None`, the stop goes through **Exit Pecunia** or the automatic stop without a
browser, and a startup failure appears in one Windows message box (`app._report_problem`). Child processes
(`whoami`, ISSigTool) start with `CREATE_NO_WINDOW`. The icon `web/assets/pecunia.ico` is a
build input only: it is not served by the engine nor copied into the bundle. The executable also carries Windows
version information from `pecunia/version.py`. No UPX and no custom runtime hooks. Review the analysis
warnings; the packaging step verifies the native files and the hashes recorded in `dev-environment.json`.
The same executable has a private network-worker entry point, dispatched before the financial runtime. It
uses file IPC in private update scratch and a dedicated Windows Job Object; do not invoke it as an ordinary
instance or add test transport overrides to the normal spec. Qualify actual timeout/cancel/stop and parent-death
behaviour in the windowed bundle, including absence of extra console windows.
Successful compilation alone does not qualify a bundle. This is a pinned rebuild procedure, not a claim of
byte-for-byte reproducibility.

Package the unlabelled `$Build/dist/Pecunia` folder with `scripts/package.py` and the official Inno Setup 6.7.4 compiler
(verify its Authenticode signature and ISSig signatures first); see "Packaging" in [UPDATES.md](UPDATES.md). The
portable ZIP and the installer then carry the same files and differ only in the distribution label. Verify a per-file SHA-256 manifest after extraction
and test that extracted executable with synthetic `--data-dir` folders, a different working directory and an
isolated process environment. Tests must cover plain and encrypted persistence, wrong passwords, backup/restore,
XLSX import/export, the interface in both languages and ordinary shutdown. Node and browser test tools must never
enter the distribution. The recipe signs nothing and publishes nothing; never run the installer in your own
Windows account to test it: use an isolated virtual machine or a dedicated test account.

Accepted release files kept locally go in `dist/<version>/` at the repository root, which Git ignores. It is never a
build or packaging output: do not pass it to PyInstaller's `--distpath` or `--workpath` or to `package.py --output`.
Copy accepted bytes there by hand and verify their SHA-256.

End users extract the entire folder and double-click `Pecunia.exe`; the normal default browser opens. Pecunia has
no window of its own; stop it through **Exit Pecunia**. Data stays in `%LOCALAPPDATA%\Pecunia`, independently of
the extracted folder. Essential English instructions are bundled as `_internal/READ-ME.txt`. The
executable is unsigned; do not disable Windows security protections to run it.

PyInstaller's documented bootloader exception permits distribution of the bundled application under its own
licence (see the [official licence](https://pyinstaller.org/en/stable/license.html)). Preserve Pecunia's
GPL-3.0-or-later licence and third-party notices. Before public redistribution, complete the corresponding source,
custom SQLCipher wheel build materials, native-runtime redistribution terms and provenance verification described
above. Internal executable tests do not establish public distribution readiness.

## Project commands

`scripts/dev.ps1` is the single entry point. It runs from the repository root and stops at the first failure.

| Command | What it runs |
| --- | --- |
| `.\scripts\dev.ps1 check` | Environment verification, `scripts/check_repository.py` (schema version, line endings, language registry), `node --check` of every interface module, the frontend and localisation contracts, theme and test-infrastructure tests |
| `.\scripts\dev.ps1 engine` | The explicit list of Python `unittest` modules, with `ResourceWarning` as an error |
| `.\scripts\dev.ps1 gui -GuiSeconds <approved-seconds>` | The explicit Node and Playwright selection, sequentially, with a caller-chosen useful wall-time budget and a separate cleanup window. Output goes to a new folder under `.local/tools/test-runs/gui/`. |

The lists are explicit on purpose: there is no test discovery. See [TESTING.md](TESTING.md) for when to run each.

## Project handoff

The maintainer works in one working copy at a time, on any Windows computer: only one copy is active, and the
private files left in another are not a second copy kept in step. Three kinds of material move differently:

| Material | How it moves |
| --- | --- |
| Code, tests, public documents, assets, scripts and these rules | Git: commits, then `push` and `pull --ff-only` run by the owner by hand |
| Private register, checkpoints, reports, selected text evidence, tool provenance notes | `scripts/handoff.py`: an archive the owner copies through a private channel |
| Python, wheels, virtual environments, Node, browsers, build tools, packages and builds | Not transferred: recreated on each computer as in [Workstation setup](#workstation-setup) |

`scripts/handoff.py` is a maintainer tool with no dependency beyond the standard library and Git. It is not part
of Pecunia and never enters a package. It runs only read-only Git commands (`rev-parse`, `symbolic-ref`, `status`,
`check-ignore`, `rev-list`), never contacts a remote and never runs a file it carries. Its only output is a new
archive, read-only reports, and, on an explicit apply, files under `.local/` (`.local/` is ignored by Git, so
nothing private is published). Every step can be run by the maintainer alone; an automated assistant asked to do it
follows the same steps and stops at the same confirmations.

**Interactive scripts.** `scripts/export-handoff.ps1` and `scripts/import-handoff.ps1` guide the two ends in
Windows PowerShell 5.1 or later. They only ask questions, show what `handoff.py` reports and pass the answers to it:
selection, validation, plans, conflict copies and writing stay in `handoff.py`. They never stage, commit, push,
pull, install or run tests, and they need the `.venv` of [Workstation setup](#workstation-setup). Exit code 0 means
done, 1 refused or failed, 2 cancelled with nothing written.

```powershell
# Leaving: asks for the source label and the checkpoint, shows "status", writes the archive after YES.
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\export-handoff.ps1
# Arriving, after pull --ff-only to the same commit: choose the archive (a file dialog without -Archive), check its
# SHA-256, decide the conflicts, approve the final plan with YES.
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\import-handoff.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\import-handoff.ps1 -Archive <archive>.zip -ExpectedSha256 <digest>
```

The import script refuses an archive without its `.sha256` file beside it, or whose bytes differ from it, and then
needs the digest received from the source through a trusted channel: given with `-ExpectedSha256`, or compared by
eye and confirmed with YES. Conflicts can be resolved all from the archive (`A`), all kept here (`L`) or one by one
(`I`); `Q`, or any other answer, cancels. The final plan is applied only after YES, and `handoff.py` refuses it if
the archive or a local file changed since the preview.

**Direct commands.** The same operations, run from the repository root:

```powershell
# Leaving, after the work is committed and the working copy is clean:
.\.venv\Scripts\python.exe -B scripts\handoff.py export --source home --checkpoint work/CHECKPOINT.md
# Anywhere, read only: repository state, what an export would take, and optionally one archive checked.
.\.venv\Scripts\python.exe -B scripts\handoff.py status --archive .local\transfer\<archive>.zip
# Arriving, after pull --ff-only to the same commit: preview, then apply exactly that plan.
.\.venv\Scripts\python.exe -B scripts\handoff.py import --archive .local\transfer\<archive>.zip
.\.venv\Scripts\python.exe -B scripts\handoff.py import --archive .local\transfer\<archive>.zip --apply <plan>
```

`import --plan-json` prints the same read-only preview as JSON (archive SHA-256, repository, checkpoint, source,
notes and the plan with its identifier); it cannot be combined with `--apply`. The import script relies on it.

**Export** needs a branch checked out and a clean working copy (no changed tracked file and no untracked file
outside the ignore rules); it needs no connection to the remote. The archive is tied to that exact commit. It
selects files with the private allowlist `.local/handoff-allowlist.txt`, writes a new archive
`.local/transfer/pecunia-handoff-<UTC time>-<commit>-<source>-<id>.zip` through a temporary file, verifies it and
only then gives it its final name; it never overwrites an archive. It also writes `<archive>.sha256` and prints the
SHA-256. A file that changes during the export, or a commit made meanwhile, makes the export fail. Unfinished work
is not exported: record it in the checkpoint and agree a separate procedure for the code with the owner.

**Allowlist.** One pattern per line, relative to `.local`, `/` between folders; `*` and `?` match within one folder
name and `**` is refused, so every pattern names a fixed depth and nothing is collected recursively. `!pattern`
leaves files out; `not-transferred: <text>` lines are copied to the manifest as notes on material that must be kept
separately (for example the project-built SQLCipher wheel). A file not matched by the allowlist stays where it is.
Whatever matches, only `.md`, `.txt`, `.json`, `.log`, `.py`, `.iss`, `.cjs` and `.ps1` files in UTF-8 travel, never
from folders such as `tools`, `.venv`, `node_modules`, `dist`, `build`, `staging`, `originals`, `profiles`,
`transfer`, `handoff-review` or `collaudo-e`, nor from a `work` folder below the top level (the top-level `.local/work/` holds
reviewed activity records and may travel; a deeper `work` folder is build scratch), never with a name containing
words such as key, secret, password, token, session, instance or preferences, and never above 2 MiB. Links,
junctions, hard links and obvious credential marks (private key blocks, known token formats, Pecunia instance
tokens) stop the export with the file named and the secret not printed. No scanner can prove the absence of secrets:
review the allowlist when a new kind of evidence appears and the list of files before handing an archive over.
`status` shows the selection, the skipped files and why.

**Manifest.** `handoff-manifest.json` in the archive, schema 1: `format` (`pecunia-handoff`), `schema`, a random
`archive_id`, `created_utc`, `source` (the label `home` or `work` given at export; it names the
working copy left, not a particular computer), `repository` (full commit and branch),
`checkpoint`, `toolchain` (the repository files that pin the environment, which remain the only source of
versions; nothing in an archive qualifies a machine), `not_transferred` and the sorted `files` with path, size and
SHA-256. It holds no user name, host name, absolute path, session URL, token or environment variable. The files are
under `files/` in the archive.

**Import** reads the whole archive and checks it before planning: ZIP structure, schema, members exactly as the
manifest lists them, real size and SHA-256 of every member, and the limits (2,000 files, 2 MiB per file, 64 MiB in
total and per archive, 1 MiB of manifest, checked while reading). It refuses encrypted or unknown compression,
folders, links and other non-ordinary records, absolute paths, `..`, backslashes, drives, UNC paths, alternate data
streams, reserved Windows names, empty segments, trailing dots or spaces, non-NFC names, duplicates and names that
collide on Windows. The working copy must be clean, on the archive's branch and at exactly its commit. Without
`--apply` it is a preview and writes nothing. Each carried file is:

- **add**: absent here; created through a temporary file in the same folder, linked to its name, never overwriting;
- **identical**: same bytes; nothing to do, so a repeated import changes nothing;
- **conflict**: different bytes here. Timestamps never decide. Each conflict needs `--keep PATH` (the local file
  stays; the archive's version is saved in `.local/transfer/review/<archive id>/incoming/` for a manual
  reconciliation) or `--replace PATH` (the local file is saved in `.../previous/`, then replaced atomically). A plan
  with an undecided conflict cannot be applied, so nothing is applied partially by default.

The preview prints a plan identifier, a digest of the archive, the commit and every action with both SHA-256 values.
`--apply <plan>` with the same options re-checks everything and applies only if the plan is still exactly the one
previewed: an archive or a local file changed since the preview is refused. Approving that identifier is approving
the whole plan at once. Files present only in this working copy are never deleted. Each file is applied on its own;
there is no multi-file transaction. If a write fails, the tool stops, lists the files applied and those not applied
and keeps every original and saved copy; preview again to continue, as applied files then show as identical.

**Threat model.** The checks protect against mistakes, damaged copies and an archive altered in transit or crafted
to escape `.local`; they do not protect against someone who already controls the Windows account or changes the
files while the tool runs. Every folder on the way is checked for links and junctions before writing, and again
immediately before a replacement. The SHA-256 proves integrity, not who made the archive: carry it on a private
medium or channel and compare the SHA-256 received through a trusted channel.

The continuation archives made before this tool (`pecunia-continuation-2026-12-09*.zip`, with `SHA256SUMS.txt` and
no manifest) are kept as history. `status` and `import` refuse them with that explanation; recover one by hand as
before: verify `SHA256SUMS.txt`, extract to a new folder, copy without overwriting. Logs, hashes and dates carried
in an archive describe checks made where the archive was produced, not checks made here.

## Repository layout

```text
pecunia/                 engine package; schema.sql is the only DDL
web/                     interface: index.html, css/ (style sheets), ES modules, assets/, fonts/, locales/
tests/                   test modules, helpers, synthetic fixtures and gui_preview/ helpers
scripts/                 dev.ps1, environment.ps1, check_repository.py, environment manifest and pins,
                         packaging and the private handoff tool
licenses/                third-party licences and attribution notices
docs/                    documentation
.local/                  ignored by Git: private runtime, wheels, tooling, evidence
.venv/                   ignored by Git: virtual environment
```

## Conventions

### Engineering rules

- **Primitive first.** Use native features of what is already in use (SQLite transactions, SQLCipher, the Python
  standard library, browser `Intl`, native CSS) before writing a mechanism or adding a dependency. Justify any
  exception.
- **Readable code with senior discipline.** Explicit names, focused functions, visible inputs and side effects, few
  layers. Explain non-obvious choices and invariants in comments; do not narrate obvious code.
- **One responsibility per module.** Split a file only when the split clearly helps reading, testing or
  maintenance.
- **No new dependencies** and no version upgrades without an explicit decision by the maintainer.

### Money, data and errors

- Amounts are integers in minor units (`*_minor`), parsed with `Decimal` in Python and `BigInt` in JavaScript.
- Every write goes through `storage.write` with an expected revision.
- Errors carry stable codes (for example `data.invalid`) and never expose paths, SQL or personal data. Never use
  `except: pass` or silent fallbacks.
- SQL is always parameterised. The only exception, `PRAGMA key`, escapes the password explicitly.

### Interface

- Change every locale catalogue together; keys are semantic (see [DESIGN.md](DESIGN.md)).
- Insert untrusted text with `textContent`; never build HTML from data.
- A new static file needs an entry in `STATIC_FILES` in `pecunia/api.py`.

### Files

- First-party text files use LF line endings on every system; `.gitattributes` and `.editorconfig` declare it and
  `scripts/check_repository.py` refuses CRLF in its checked sources. Preserve the explicit legal-input exceptions
  described in Workstation setup. In Python write text with `open(..., "w", encoding="utf-8",
  newline="\n")`.
- Never commit databases, profiles, bank files, backups, logs, virtual environments or `.local/` content.

### Names, comments and test independence

Follow [AGENTS.md](../AGENTS.md#engineering) for English internal names, British English comments and the specific
rule for `schema.sql`. Comments explain reasons and constraints; the documents in `docs/` own the contracts.
Use descriptive test names and keep public checks independent of private registers and historical evidence, as
described in [TESTING.md](TESTING.md).

## Versions

- `APP_VERSION` in `pecunia/version.py` follows Semantic Versioning and is shown in the interface footer.
- The database schema version (`PRAGMA user_version`) is `1` and changes only through a necessary, designed,
  authorised and qualified change; see [DATABASE.md](DATABASE.md).
- Each file format has its own `format_version`. A change to one version never implies a change to another.
