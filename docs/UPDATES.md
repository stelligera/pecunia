# About and updates

This document describes the About dialog facts, how Pecunia finds and verifies a new version, how a verified
package reaches the user, and what a release must publish. It is written for developers and reviewers. The routes
are in [API.md](API.md); the screens are in [DESIGN.md](DESIGN.md); the threats are in
[SECURITY-MODEL.md](SECURITY-MODEL.md).

## Principles

- Pecunia contacts the network only for an update check the user asked for, or for the once-a-day automatic check
  the user enabled. Automatic checks are off by default. No other feature uses the network.
- An update check sends no financial data, profile name, version or machine identifier. The only requests are
  anonymous `GET` requests to GitHub for the public release list, the release manifest and its signature.
- A new version is shown only after its signed manifest has been verified. A package is offered only after its
  size and SHA-256 match that manifest.
- Pecunia never replaces its own files. A portable copy hands the verified ZIP to the browser download; an installed
  copy starts the verified Inno Setup installer after Pecunia has stopped normally. Profiles and backups in the data
  folder are never touched by an update.

## Configuration

`pecunia/project.py` defines the fixed project identity and trust configuration:

| Constant | Value | When `None` |
| --- | --- | --- |
| `REPOSITORY` | `stelligera/pecunia` (https://github.com/stelligera/pecunia) | Update checks report `update.not_configured` and never contact the network |
| `UPDATE_PUBLIC_KEY` | Configured definitive ECDSA P-256 public key: `key-id`, `public-x` and `public-y` (64 lowercase hexadecimal characters each) | As above |
| `WEBSITE_URL` | `https://stelligera.eu/` | Always configured; fixed HTTPS destination |
| `DONATION_URL` | `https://paypal.me/flavioragnotti` | The About dialog has no donation button |

Update checks need both a valid repository and public key. The build pins the configured public key with
identifier `09c28c794c0fb32bf4a9bfe9c4d86f6270c844ea79ec2bad890fcad7164e6aa8`; neither value is supplied by
the browser, an environment variable or a release. Manual checks use the fixed repository. Automatic
checks remain off by default; configuration does not enable them or reset an existing explicit preference.
Successful checks still require the qualified verifier and a release authenticated by this key; configuring it
does not qualify or publish a release. The donation link opens in a new browsing context only when the user chooses it;
Pecunia never contacts the donation service. The fixed project website likewise opens only on explicit activation, with no opener or referrer.
Repository, key and donation values are validated where used; an invalid value counts as
not configured.

## Distribution

One build serves both distributions. The packaging step adds `pecunia-distribution.json` next to `Pecunia.exe`:

```json
{"format":"pecunia-distribution","format_version":1,"distribution":"portable","platform":"windows-x64"}
```

`distribution.metadata_bytes("portable")` and `distribution.metadata_bytes("installed")` produce the exact bytes
(UTF-8, one trailing LF). `distribution.detect` reports:

| Result | When |
| --- | --- |
| `development` | Running from source (not a PyInstaller build) |
| `portable` or `installed` | A packaged copy whose label has exactly the keys and values above |
| `unknown` | A packaged copy with no label, an invalid label, a label over 1 KiB or a reparse point |

The About dialog shows "Portable" only for `portable`. Only `portable` and `installed` copies download a package. An
`installed` label is trusted only through `distribution.installation_scope`, which reads the `InstallLocation` of
`Software\Microsoft\Windows\CurrentVersion\Uninstall\<AppId>_is1` under `HKCU` and under `HKLM` (64-bit registry
view):

| Scope | When |
| --- | --- |
| `current-user` | Only the `HKCU` entry names exactly the program folder |
| `all-users` | Only the `HKLM` entry names exactly the program folder, and that folder lies inside Program Files (`FOLDERID_ProgramFiles`, not an environment variable) |
| none | No entry, both entries, an unreadable or invalid entry, or an all-users folder elsewhere |

The status of an installed copy carries the scope as `installation`. Only `current-user` is handed to an installer.
An `all-users` installation is refused with `update.installation_shared` before anything is downloaded, and the
updates dialog explains how to update it by hand; any other result is refused with `update.installation_unverified`.

An installation for all users is not updated by Pecunia because its Setup runs as administrator: the installer
would be elevated from a file in the user's own writable data folder, verified only by an unelevated process, and
an administrator's consent is not proof that the file is authentic. The administrator downloads the installer from
the official release page instead. A protected hand-over (for example a verifier that runs elevated on a copy in a
folder that standard users cannot write) would be a new trust boundary and is left to the maintainer's decision.

## Release publication

A release that Pecunia can offer is a GitHub release that is neither a draft nor a prerelease, with a tag
`vMAJOR.MINOR.PATCH` (no leading zeros) and these four required update assets, each exactly once:

| Asset | Content |
| --- | --- |
| `Pecunia-<version>-windows-x64-portable.zip` | The portable package |
| `Pecunia-<version>-windows-x64-setup.exe` | The Inno Setup installer |
| `release-manifest.json` | The manifest below |
| `release-manifest.json.issig` | The ISSigTool signature of the manifest |

The SQLCipher source companion `pecunia-sqlcipher3-0.6.5+pecunia.1.zip` is a supplementary release attachment,
outside the two-package update manifest. Other assets are ignored by update checks. The release body is shown as
plain text (control and bidirectional formatting characters removed, at most 20,000 characters); write it in English.

The repository uses GitHub's immutable releases. Once a release is published, its assets and its tag can no longer
be added, replaced, moved or deleted, while its title, notes and prerelease flag can still be edited. Publish from a
draft that already holds every asset, and check the draft before publishing it. A published release cannot be
corrected in place: marking it as a prerelease stops Pecunia from offering it, because prereleases are ignored, and
any correction is a new release with a higher version. A deleted immutable release's tag can never be reused.

The manifest is produced by `releases.manifest_bytes(version, packages)` and must have this exact shape:

```json
{
 "format": "pecunia-release-manifest",
 "format_version": 1,
 "version": "1.2.0",
 "platform": "windows-x64",
 "packages": [
  {"distribution": "portable", "file_name": "Pecunia-1.2.0-windows-x64-portable.zip", "size": 123, "sha256": "<64 hex>"},
  {"distribution": "installed", "file_name": "Pecunia-1.2.0-windows-x64-setup.exe", "size": 456, "sha256": "<64 hex>"}
 ]
}
```

Unknown keys, duplicate keys, a version or platform that does not match the tag, a missing or repeated
distribution, a file name other than the exact one, a size of zero or over 512 MiB and uppercase hashes are refused
(`update.manifest_invalid`).

## Signing key

The release-signing key is an ISSigTool key pair owned by the maintainer. The private key never enters the
repository, a build, a log or a test; tests use stand-ins and synthetic public values only. The procedure, run by the
maintainer on a trusted computer with the qualified ISSigTool:

1. Disconnect from the network and choose a new folder outside the repository on private, encrypted offline
   storage. Check ISSigTool against `releases.ISSIGTOOL_SHA256` and `ISSIGTOOL_SIZE`. Generate the private key
   personally with `ISSigTool --key-file=<private key file> generate-private-key`; keep it offline with an
   independent protected backup. Do not send it to an assistant, include it in a handoff, or store it in a build.
2. Export the public key with `ISSigTool --key-file=<private key file> export-public-key <public key file>`.
   Use absolute output paths in the chosen external folder. Generating and exporting the pair does not configure
   Pecunia or activate update checks. Only the public file may return to the project for a later authorised step.
3. In a separately authorised configuration change, copy `key-id`, `public-x` and `public-y` from the public key
   file into `project.UPDATE_PUBLIC_KEY`.
4. For each release, sign the manifest with `ISSigTool --key-file=<private key file> sign release-manifest.json`,
   which writes `release-manifest.json.issig`, and check it with
   `ISSigTool --key-file=<public key file> verify release-manifest.json` before publication.

Qualified behaviour of ISSigTool 6.7.3, observed with synthetic keys:

- `generate-private-key` refuses to overwrite an existing key file (exit 2).
- `sign` on a file that already has a valid signature leaves it unchanged ("signature unchanged", exit 0).
- The signature binds the file name, size and SHA-256 and the key identifier. A renamed, altered or extended file,
  another key, an edited signature field, a missing or empty signature file and a missing file all exit 1. A
  malformed key file, a key identifier that does not match its coordinates, a missing key file or a missing
  `--key-file` exit 2. Sign the manifest under its published name, `release-manifest.json`.
- `--key-file` takes precedence over the `ISSIGTOOL_KEY_FILE` environment variable, so Pecunia's verification
  cannot be redirected through that variable.
- The public key file Pecunia writes for verification is byte-identical to the one `export-public-key` writes.

A valid signature proves authenticity, not freshness. A server can suppress newer releases or replay an older
signed release that is still newer than the running version. There is no independent freshness authority.

Replacing the key needs a release signed with the old key that carries the new public key; there is no other
rotation path.

## Authenticode

`Pecunia.exe` and the installer are not Authenticode-signed. Windows may show an unknown-publisher or reputation
warning. Do not disable Windows protections.

Authenticode and the ISSigTool release-manifest signature serve different purposes. The latter remains required
for updates and does not provide an Authenticode certificate, Windows publisher identity or SmartScreen
reputation. A configured public key alone does not establish that a release manifest has been signed or that its
packages are qualified.

## Trust boundaries

| Input | Check |
| --- | --- |
| Hosts | `https` only, no port, no user information, no fragment. Requests go only to `api.github.com` and `github.com`; asset redirects are followed at most 3 times and only to `release-assets.githubusercontent.com` or `objects.githubusercontent.com`. Every other redirect is refused before it is contacted |
| Responses | Status `200` only; no content encoding; declared and actual sizes within limits (release list 1 MiB, manifest 16 KiB, signature 4 KiB, package 512 MiB); 10 s per connection step, 30 s for the whole check, including signature verification. `403` or `429` with rate-limit headers becomes `update.rate_limited` |
| Release list | Strict JSON (no duplicate keys, no byte-order mark, no `NaN`); at most 30 entries; each asset name, size, state `uploaded` and `browser_download_url` must match the constructed URL exactly; a GitHub `digest`, when present, must match the manifest |
| Manifest | Verified by the bundled ISSigTool before it is parsed. Only exit code `0` authorises; any other code, a timeout or a missing tool refuses (`update.signature_invalid`, `update.verifier_unavailable`) |
| ISSigTool | `releases.ISSIGTOOL_SHA256` and `ISSIGTOOL_SIZE` pin the exact executable; a different file is never run. It is started with an absolute path, a list of arguments and no shell, on private copies in `<data>/updates/verify-<hex>/` that are removed afterwards |
| Package | Downloaded into memory; size and SHA-256 must match the manifest (`update.package_invalid`) |
| Browser | Sends only `automatic`, `offer_id` and `consent`. It never sends a URL, a path or a version |

A body read that completes after the check deadline is refused, including the final empty read.

The verified installer is written to `<data>/updates/install-<hex>/` (a private folder) and is checked again
immediately before it starts. At start-up Pecunia removes its own `verify-*` and `install-*` folders; any other
entry is left untouched.

## Check, download and installation

```mermaid
sequenceDiagram
  accTitle: Update check and hand-over
  accDescr: The browser asks the engine to check. The engine reads the release list, downloads and verifies the signed manifest, and returns the offer. After the user's choice, the engine downloads the package and verifies its hash. A portable copy delivers the ZIP to the browser download. An installed copy, after explicit consent, stops normally and then starts the verified installer.
  participant B as Browser
  participant E as Engine
  participant W as Network worker
  participant G as GitHub
  B->>E: check
  E->>W: bounded metadata requests
  W->>G: release list, manifest, signature
  W-->>E: raw bytes, then collected
  E->>E: ISSigTool verify (exit 0 only)
  E-->>B: offer (version, notes, changelog link)
  B->>E: download offer_id
  E->>W: bounded package request
  W->>G: package
  W-->>E: raw bytes, then collected
  E->>E: size and SHA-256
  alt portable
    B->>E: deliver offer_id
    E-->>B: verified ZIP (browser download)
  else installed
    B->>E: install offer_id, consent
    E->>E: write installer, ordinary stop
    E->>E: start installer /CURRENTUSER /NORESTART
  end
```

- Only one check runs at a time. Concurrent callers receive its pending status immediately; they do not wait for
  the check in an HTTP thread. The dialog polls that status until completion. Closing the dialog does not cancel
  the check or start another one when it is reopened.
- The automatic check runs after the interface has loaded a profile, at most once per calendar day. The day is
  claimed in `preferences.json` before the request, so a reload, a second tab or a failure never repeats it that
  day. It fails silently; a new version produces one discreet notice.
- The already fetched release list supplies `published_at` for the chosen release. A valid native UTC timestamp
  is returned with the verified offer for display only; missing or invalid metadata becomes `null` without
  failing the check. It requires no additional network request and is outside the signed manifest. The date
  has no part in authenticity, freshness, release selection, download or installation. Selection still follows
  the stable version tag, and the same manifest, signature and package checks authorise every action.
- The installer is started only by `app.main`, after `app.run` has closed the server, closed the session and
  released the instance lock without a failure. If the installer cannot start, or no longer matches the manifest,
  Pecunia shows the error code in a message box (or prints it when it has a console) and exits with status 1.

## Inno Setup contract

The `license.txt` included with the qualified Inno Setup 6.7.4 permits use for any purpose, including commercial
applications, and permits alteration and redistribution subject to its conditions. It contains no purchase,
commercial-licence or donation-payment requirement. Pecunia's personal, free and open-source distribution with
optional voluntary donations falls within that permission; there is no need to classify those donations as
non-commercial to rely on this text. This conclusion applies to the actual qualified licence, not to assumed
terms of a later toolchain version or separate components.

Retain the existing copyright notices and website addresses in binary redistributions; source redistributions
must also keep the licence conditions unchanged. Do not misrepresent the origin, and plainly identify modified
Inno Setup versions. An acknowledgement in product documentation is appreciated but not required by that text.
The licence provides no warranty. Pecunia's GPL-3.0-or-later obligations and other third-party notices remain
independent. Recheck the included licence when replacing the qualified toolchain or changing the distribution
model; do not alter its legal text or notices.

[`scripts/pecunia.iss`](../scripts/pecunia.iss) is the installer script (Inno Setup 6.7.4). It keeps these
properties, on which the installed update path depends:

- `AppId={{5E0C4D6B-8F1A-4B57-9C3E-2A7D1F6B9E40}` (the double brace is Inno Setup's escape). It must never change:
  `distribution.INNO_APP_ID` reads the uninstall entry under this identifier.
- Two installation modes with Inno Setup's own choice: `PrivilegesRequired=lowest`,
  `PrivilegesRequiredOverridesAllowed=dialog`, `UsePreviousPrivileges=yes`. "Only for me" is the default: no
  elevation, program in `{autopf}\Pecunia` (`%LOCALAPPDATA%\Programs\Pecunia`), uninstall entry under `HKCU`. "For
  all users" (or `/ALLUSERS`) elevates Setup and Uninstall only: program in the 64-bit Program Files, uninstall
  entry under `HKLM`, shortcuts for all users. The script refuses an all-users folder outside Program Files or
  Program Files itself, and any program folder that is a link, a junction, a network path or lies below one.
- An upgrade keeps the mode and folder of the existing installation. Setup refuses a new installation in one mode
  while the same account has one in the other mode (an elevated Setup sees the administrator's own `HKCU`): a
  change of mode means uninstalling first. Pecunia itself always runs unelevated, and every account keeps its own
  data folder. The last page offers to start Pecunia only when Setup is not elevated.
- `SetupIconFile` is `web/assets/pecunia.ico`, the Pecunia icon, for Setup and Uninstall; `Pecunia.exe` embeds the
  same icon, used by the shortcuts and by `UninstallDisplayIcon`.
- The `[Files]` section installs exactly the files of the portable ZIP plus `pecunia-distribution.json` with the
  `installed` label next to `Pecunia.exe`.
- Pecunia is never closed by Setup. While it runs, Pecunia holds the named mutex `distribution.PROGRAM_MUTEX` in
  its session and as `Global\...`, visible from every Windows session and account. Its access list grants
  Authenticated Users `SYNCHRONIZE` only, the right an existence check needs, rather than the null access list of
  Inno Setup's example. The script names both in `AppMutex`, so Setup and Uninstall ask the user to exit every copy
  and do not continue while one runs. `CloseApplications=no` and `RestartApplications=no`: Restart Manager neither
  closes nor restarts it. Pecunia releases the mutex when `app.run` returns, before it starts an installer.
- The reverse direction uses `distribution.SETUP_MUTEX`, held by Setup from `PrepareToInstall` until the files are
  in place, and by Uninstall from `InitializeUninstall` to its end. Pecunia creates its own mutex first and then
  stops at once, before touching its data folder, if the setup mutex exists or cannot be opened. Setup creates the
  setup mutex first and then looks for running copies again. Either side therefore sees the other, so no copy
  starts while files are replaced or data are removed.
- No silent installation: Pecunia starts the installer with `/CURRENTUSER /NORESTART` only (never `/DIR`), and the
  user completes the wizard (Italian or English). No reboot, file association, service, automatic start or
  telemetry.
- Setup never touches the data folder (`%LOCALAPPDATA%\Pecunia`). The script refuses a program folder that is the
  data folder, lies inside it or contains it, whether chosen in the wizard, given with `/DIR` or reused from a
  previous installation.
- Uninstall keeps the data folder unless the user asks otherwise. Inno Setup's own confirmation cannot hold a
  checkbox and is skipped only by a silent uninstall, so the choice comes right after it (`usAppMutexCheck`), before
  the check for running copies and before anything is removed. An interactive, unelevated uninstall of an
  installation only for the current user, whose data folder exists and is confirmed, shows one window: the real
  folder path, the unticked box "Also delete Pecunia's personal data", the warning, then **Uninstall** and
  **Cancel**. Cancel is the default button: Cancel, Esc, Enter and the close box stop Uninstall with nothing
  removed. Clicking Uninstall with the box ticked is the consent; there is no second confirmation, and the answer is
  kept only in memory for that run. The folder is deleted only after the program files are gone, and only if, at
  that moment, it is still Windows' local application data folder of this account, equal to `%LOCALAPPDATA%`
  (which Pecunia reads), with no link or junction in it or above it, `Pecunia.exe` has been removed and no copy of
  Pecunia is running. `DelTree` then removes it once, without entering links. A successful deletion adds no message
  of its own: Inno Setup's final message follows. A deletion that is refused or only partial is reported once (kept
  and why, or partly deleted with the path). Nothing is retried or scheduled. A silent uninstall never deletes data.
  An elevated or all-users uninstall offers no choice and never deletes data: it cannot know which account asked,
  and says that each account keeps its own folder. The window, the checks and the removal are in
  [`scripts/pecunia-data.iss`](../scripts/pecunia-data.iss) and at the end of `scripts/pecunia.iss`.
- A Start menu shortcut and the uninstaller are always created; a desktop shortcut only on request (unchecked).
- No `[InstallDelete]`: an upgrade overwrites the files it installs and never deletes a folder generically. A file
  that a newer version no longer ships stays in the program folder until uninstallation, which removes only the
  files Setup recorded.

### Network process

The main process owns discovery, signed-manifest validation, the pinned verifier, package hashes, offers,
consent and the installer launcher. Only transport runs in a child, through the existing HTTPS/redirect policy.
One network process may run at a time. It is collected before its slot or output can be reused.

On Windows the child is assigned at creation with PROC_THREAD_ATTRIBUTE_JOB_LIST to a dedicated Job Object
with JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE. No handle is inherited. The main program, verifier, browser and installer
are never placed in that job. Losing the parent closes the job's last handle and kills its network child.
The parent also confirms zero active job members before releasing handles after cancellation or normal completion.
This contains availability failures; it is not a security sandbox against code with the same account rights.

The private worker entry point is dispatched before financial imports, instance locks or browser initialisation.
Source execution uses the qualified base interpreter with isolated imports. A frozen copy starts the same onedir
executable in its fixed worker mode, never as a generic Python interpreter. No console is allocated. The child
receives only necessary Windows temporary/system environment and frozen bootloader bookkeeping, not application
credentials, proxy settings or Python import overrides. Unsupported containment fails the update; there is no
synchronous fallback. Non-Windows update transport is disabled until equivalent containment is qualified.

Each request uses an exclusive network-<hex> folder under updates. The parent writes request.json (at most 4096
bytes): exact fields job (32 lowercase hex), url, accept, limit, redirects and expected_size. The worker writes
payload.raw exclusively, streaming at most the approved limit, and result.json (at most 4096 bytes): exact fields
job and error (null or a permitted transport error). No pickle or executable deserialisation is used. Names are
fixed, never received from the network. The parent collects the child, validates exit code, result shape and
correlation, then reads only a plain, single-link, bounded payload. These unauthenticated bytes still undergo
all existing parent-side signature/manifest/hash checks. Raw scratch never becomes a deliverable or an installer.
The child streams to disk; the parent materialises one bounded result in memory. The 512 MiB limit is not a
measured capacity. Startup removes owned network folders just as it removes owned verifier/installer folders.

The parent owns a monotonic 30 s deadline from check admission, across all metadata requests and signature
verification. The verifier has at most its existing 20 s cap, further shortened to the remaining check budget.
No result or offer is accepted after the deadline. The parent stops and collects a blocked child on timeout,
cancel or application stop. Controlled qualification uses a 2 s collection margin, not extra time to accept results;
this is not a universal scheduling guarantee during a kernel/hardware failure. A package download has no new
30 s total deadline. Its explicit cancellation is terminal only after the network child and job are collected.
No restart is admitted during collection. Application stop performs this cancellation before joining HTTP
threads; it never interrupts financial requests or releases their locks early.

### Packaging

One PyInstaller build is packaged once for both distributions by [`scripts/package.py`](../scripts/package.py):

```powershell
& <python> -I -B scripts/package.py --bundle <dist>/Pecunia --iscc <Inno Setup 6.7.4>/ISCC.exe --output <new folder>
```

The output folder must not exist. The script writes the portable ZIP (one top folder `Pecunia`, with the `portable`
label), compiles the installer with the version from `pecunia/version.py` and the `installed` label from a private
staging folder, checks that the bundle did not change while it was packaged, and writes the unsigned
`release-manifest.json` and a `packaging-manifest.json` that lists every bundled file with its SHA-256. It refuses
a bundle that already has a label or that contains a link or reparse point. Before it writes anything, it also
refuses a bundle whose native files (executables and libraries, recognised by name or by their PE header) are not
exactly the qualified list `NATIVE_FILES`, and one whose interpreter, C runtime, OpenSSL, sqlcipher3 or ISSigTool
files lack the SHA-256 recorded in `scripts/dev-environment.json` and `pecunia/releases.py`. Signing the manifest,
Authenticode signing and publication are separate maintainer steps.

## Preferences

`preferences.json` keeps the theme and language. Two more keys are written only once the user has changed the
automatic-check preference or an automatic check has run:

| Key | Value |
| --- | --- |
| `update_check_automatic` | `true` or `false`; absent means `false` |
| `update_check_last_date` | ISO date of the last automatic attempt, or `null` |

An invalid stored value reads as off. A file that never used these keys keeps its exact bytes.

## Licence texts

`GET /api/public/licences` returns Pecunia's licence and the third-party notices from the fixed list in
`pecunia/notices.py`, read from the local installation. Nothing is downloaded; a notice that is not present is
omitted.

## Status

- The repository, donation link and definitive public signing key are configured. Automatic update checks are
  off by default. The private key remains offline with the maintainer; neither the application nor its tests
  read it. Missing or invalid build configuration still reports `update.not_configured` without network access.
- The real ISSigTool was qualified with synthetic keys (see Signing key) and `releases.IssigVerifier` accepted only
  a valid signature. The repository's automated tests do not run it, because the executable is not stored in the
  repository: they use a recorded stand-in.
- Package qualification applies only to the tested artefacts and recorded scenarios. Wizard cancellation,
  interrupted installation, recovery, shared upgrades and physical accessibility are not fully qualified for the
  distributed packages. See [KNOWN-LIMITATIONS.md](KNOWN-LIMITATIONS.md).
- The portable update path was exercised end to end only in test builds with a synthetic key and a simulated GitHub
  service. Apart from the 1.0.0 to 1.1.0 update below, the public update path is not qualified end to end. The
  product's own checks refused an altered manifest, another key, an altered package and an `installed` label without
  Setup's uninstall entry.
- Neither the installer nor `Pecunia.exe` carries an Authenticode signature.
- Release 1.1.0 was published on 2026-12-21 as an immutable GitHub release (tag `v1.1.0`). Before publication the
  automated suites passed on the release source; the private update path (test builds with a synthetic key and a
  local channel) passed its automated checks and the interface path from 1.0.0, including the installer hand-over
  and a cancelled wizard; the genuine 1.0.0 installer was updated with the exact 1.1.0 installer and the installed
  packages passed the manual checks. After publication the maintainer verified the manifest signature and the five
  published assets, and updated a genuine 1.0.0 to 1.1.0 through **Check for updates**. This qualifies that update
  only, not every configuration or later release.
