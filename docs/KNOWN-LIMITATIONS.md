# Known limitations

This page lists what Pecunia does not do, what has not been verified and the known open issues. Read it before you
rely on Pecunia for real financial data. Technical details are linked where they exist.

## Qualification scope

Qualification is limited to Windows 11 x64 within the scope below and in [TESTING.md](TESTING.md). The portable
distribution has passed functional checks. Manual acceptance of the installer is recorded, but that outcome does not
establish individual installation modes or failure scenarios. These results do not qualify other platforms, or
packages whose contents have changed.

```mermaid
flowchart TB
  accTitle: What has been verified
  accDescr: Verified within the recorded scope: Windows 11 with NTFS, CPython 3.14.10, Chromium-based browsers, Italian and English, the measured data volumes, and a manual check of protected-profile suspend and resume. Not verified: macOS and Linux, other browsers, other file systems for automatic backups, physical power loss and outstanding installer scenarios.
  subgraph Verified["Verified within scope"]
    V1["Windows 11, NTFS"]
    V2["CPython 3.14.10"]
    V3["Chromium and Microsoft Edge"]
    V4["Italian and English"]
    V5["Up to 50,025 transactions in an unprotected profile, 10,000 in a protected one"]
    V6["Protected-profile suspend and resume: manual check"]
  end
  subgraph NotVerified["Not verified"]
    N1["macOS, Linux"]
    N2["Firefox, Safari, other screen readers"]
    N3["Removable, network or cloud backup folders"]
    N4["Physical power loss"]
    N5["Outstanding installer recovery, cancellation and physical accessibility checks"]
  end
```

## Platforms

- Only **Windows 11** on **NTFS** with **CPython 3.14.10** is qualified within the recorded scope. The code is
  kept portable; other Windows versions, macOS and Linux remain unqualified. Known gaps there: replacing files with a rename behaves
  differently, and the folder is not flushed to disk after a rename.
- The interface has been tested in **Chromium** and **Microsoft Edge**. Other browsers have not been tested.
- The `sqlcipher3` driver is a build made for Pecunia and is not available from the Python Package Index.

## Data volumes and performance

- Measured on one computer: profiles with **50,025 transactions** (unprotected) and **10,000 transactions**
  (protected) work end to end, including import, filtering, export and backup. Larger profiles are not measured;
  there are no guaranteed response times.
- One import can add up to **49,999 rows** (the limit of 50,000 rows per file includes the header row).
- The backup upload limit (8 GiB) and the database size limit for restores (16 GiB) are safety limits, not tested
  capacities.
- Totals must stay below about 90 thousand billion units of the currency (2^53 - 1 cents); beyond that Pecunia
  refuses the operation rather than show an inexact figure.
- Pecunia does not compact or optimise databases automatically (`VACUUM`, `PRAGMA optimize`).

## Security and privacy

- Only **protected** profiles are encrypted. An unprotected profile, its backups and every **Excel export** can be
  read by anyone who obtains the file.
- The profile name, currency, creation time and avatar are stored unencrypted so that the profile can be listed
  before it is opened.
- There is **no password recovery** and protection cannot be removed from a profile.
- Pecunia trusts the user's own account. Another program running under the same account can read or alter the data
  folder; Pecunia detects many changes but cannot prevent them. See [SECURITY-MODEL.md](SECURITY-MODEL.md).
- **The release public key is configured; automatic checks remain off by default.** Manual checks, or an
  existing explicit opt-in, can query the fixed official repository. Configuring the key does not establish a
  qualified public release or a working public update path. Automated tests use disabled or synthetic channels
  without contacting the real GitHub service; ISSigTool was qualified separately with synthetic keys. See
  [UPDATES.md](UPDATES.md).
- Update network-process containment is implemented only for Windows. Other platforms fail the update safely
  without using an uninterruptible fallback; their financial application remains independently usable.
- **Installer qualification is limited.** Manual acceptance of the installer is recorded, but wizard
  cancellation, interrupted upgrades, recovery, shared upgrades and physical accessibility are not established for
  the distributed packages. The installer and `Pecunia.exe` are not Authenticode-signed; Windows may warn or block
  them. Do not disable Windows protections. The signed release manifest serves a separate purpose; see
  [UPDATES.md](UPDATES.md#authenticode).
- **An installation for all users does not update itself.** Pecunia shows the new version and explains that the
  installer must be downloaded from the official release page and run with administrator permission. Uninstalling
  it, or any uninstall with administrator rights, never deletes personal data: each account deletes its own
  `%LOCALAPPDATA%\Pecunia`, if it wishes, by hand.
- A copy of Pecunia in another Windows session is recognised through a global named mutex. A program of another
  account that took the same name first could stop Pecunia from starting (it then reports `setup.running`) or make
  Setup wait; unsupported pre-release builds create only the session mutex and do not wait for Setup.
- Setup refuses a new installation in one mode while the same account already has one in the other mode; changing
  mode means uninstalling first. Upgrades in the existing mode are not affected. An elevated Setup sees only the
  administrator's own per-user installation, so another user's personal installation can coexist with one for all
  users; each is then recognised by its own folder.
- Data removal at uninstall is a normal deletion, not a secure erase, and removes only `%LOCALAPPDATA%\Pecunia`.
  Backups saved elsewhere are kept.
- An upgrade never deletes program files generically: a file that a newer version no longer ships stays in the
  program folder until Pecunia is uninstalled.
- An update check needs GitHub to be reachable. Behind a proxy that requires configuration, or when GitHub limits
  anonymous requests, the check reports that it could not complete; Pecunia does not read system proxy settings.

## Reliability

- Writes rely on SQLite's rollback journal with full synchronisation. Interrupting the process has been tested;
  **physical power loss** has not, and durability after a power cut depends on the operating system and the disk.
- Stopping Pecunia with operating-system signals other than `SIGBREAK` has not been verified end to end.
- Manual checks of brief and longer suspension with a protected profile passed on Windows 11, including session
  expiry, saved data, reopening the profile and normal exit. They do not qualify physical power loss and give no
  guarantee against arbitrary operating-system or disk faults.

## Features not provided

- No synchronisation between computers, no multi-user access and no mobile version.
- No bank reconciliation, split transactions or value dates. A refund is recorded as ordinary income.
- No archiving of profiles and no backup covering several profiles at once.
- No currency conversion and no mixed currencies in a profile; the currency cannot be changed.
- No CSV export; export is to Excel (XLSX) only.
- Unlinking transfers works on one transfer at a time.
- A new category must be saved before a rule that uses it.
- Automatic backups run only when a profile is opened and a backup is due. There is no background scheduler, and
  each profile has its own backups.
- No general undo or history of changes; deletions and imports show a preview instead.
- The title of the browser's file chooser follows the browser or system language, not Pecunia's.

## Import and export

- Import reads CSV and XLSX only, up to 15 MiB, 50,000 rows, 200 columns and 1,000 characters per cell. Formulas
  are not evaluated: only the values saved in the workbook are read.
- CSV files must be UTF-8; other files are read as Windows-1252 with a warning.
- Text dates are read only in numeric form or with Italian or English month names in the forms listed in
  [FINANCIAL-ENGINE.md](FINANCIAL-ENGINE.md#models). Other languages, weekday names, two-digit years and dates with
  a time are not read.
- Separate income and negative expense columns work for the current import only. They cannot be saved as an import
  template or exchanged in a template file, because Pecunia 1.0.0 could not read a profile or a file holding them;
  choose this way of reading amounts again at each import.
- Duplicate detection compares product, date, amount and description. Two different bank transactions with the same
  values are shown as possible duplicates and need your decision.
- An export is refused as a whole if a text cannot be written exactly in Excel. Excel desktop 16.0 has been checked
  to open exports faithfully.

## Backups

- Automatic backup folders must be on an NTFS volume of the computer. Network drives and other file systems are
  refused. The code accepts removable NTFS drives, but they are not qualified. Cloud-synchronised folders are unsupported
  and cannot always be detected. FAT32 and exFAT are refused for automatic backups. These restrictions do not
  describe manual browser downloads.
- Automatic backups are available only on Windows.
- A backup file is not encrypted or signed as a whole: protection depends on the profile's own encryption.

## Accessibility

The interface targets WCAG 2.2 level AA and has passed an internal evaluation on Windows with Chromium and Edge in
Italian and English. It is not certified. Not verified: English pronunciation of mixed-language text by screen
readers, the announcement of some table columns, password generation by password managers, touch-only use, and
other platforms and screen readers. See [ACCESSIBILITY.md](ACCESSIBILITY.md).

## Open issues

- **Intermittent loopback network errors.** During automated browser tests on Windows, Chromium has occasionally
  reported `ERR_NO_BUFFER_SPACE` for requests to Pecunia's local server. The cause is unknown. The test tools now
  use a browser configuration that avoided it in testing, which does not prove that it cannot happen in an
  ordinary browser. Its cause remains unresolved. If a page or an image fails to load, reload the page.
- **Oversized requests.** When a request is larger than the limit of its route, Pecunia refuses it without reading
  it. On Windows the browser may then report a lost connection instead of the refusal, and Pecunia shows that the
  outcome is uncertain, although nothing was written. The interface checks file sizes before sending, so this is
  rare in normal use.
