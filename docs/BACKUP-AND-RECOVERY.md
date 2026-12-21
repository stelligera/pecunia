# Backup and recovery

This document explains how Pecunia protects data against loss: the backup file format, manual and automatic
backups, retention, restore, and recovery after a crash. It is written for developers and reviewers; the
user-facing steps are in [USER-GUIDE.md](USER-GUIDE.md).

## Overview

```mermaid
flowchart LR
  accTitle: Backup and restore paths
  accDescr: A manual backup is created in the private staging folder, verified and downloaded through the browser. An automatic backup is created when a due profile is opened, verified and written to a local folder, then old copies are rotated. A restore inspects an archive, then creates a new profile from it after full validation.
  P[("Open profile")] -- "manual" --> S["Archive in staging/, verified"] --> D["Browser download"]
  P -- "automatic, when due" --> A["Archive verified, published in local folder"] --> R["Retention of own copies"]
  F["Archive chosen by the user"] --> I["Inspect: structure and hashes"] --> N["Restore: validate, new profile"]
```

## Backup archive

A backup is a standard ZIP file with the extension `.pecunia`, named
`backup_<name>_YYYYMMDD_HHMMSS.pecunia` (the profile name reduced to lowercase ASCII letters, digits and
underscores, local time). It contains:

| Entry | Content |
| --- | --- |
| `<id>.db` | The exact bytes of the profile database. Encrypted databases are stored without compression; plain ones are compressed |
| `manifest.json` | Format description, below |
| `avatar.png` | Optional profile avatar |

```json
{
  "format": "pecunia-backup",
  "format_version": 1,
  "name": "Household",
  "currency_code": "EUR",
  "protected": true,
  "created_at": "2026-01-31T18:00:00Z",
  "database_file": "0123456789abcdef0123456789abcdef.db",
  "database_size": 245760,
  "database_sha256": "<64 hexadecimal characters>",
  "avatar": false
}
```

- The database is copied byte for byte inside a read transaction, so the copy is a consistent committed state. A
  protected profile stays encrypted in the archive and needs its password to be restored. A plain profile's backup
  is readable by anyone who has the file.
- The archive itself is not encrypted or signed. The SHA-256 and CRC values detect accidental damage, not deliberate
  forgery; restore therefore validates the database fully.
- Every archive is reopened and verified (entries, sizes, CRC, SHA-256) before it is offered or published.

## Manual backup

From the backup settings, the user downloads a backup of the open profile. The engine builds the archive in a
private temporary file in `staging/`, verifies it, streams it to the browser and removes it. Where the browser saves
the file is the user's choice.

## Automatic backup

Automatic backups are off by default. The user enables them per profile and chooses:

- a frequency: daily, weekly (default) or monthly;
- the number of copies to keep: 1 to 30, 3 by default;
- a destination folder, or the default `backups/<id>/` inside the data folder.

```mermaid
sequenceDiagram
  accTitle: Automatic backup when a profile opens
  accDescr: When the user opens a profile, the engine reports whether a backup is due. If it is, the interface asks the engine to run it. The engine checks the destination, writes a temporary archive, verifies it, publishes it, records it, and then deletes the oldest of its own recorded copies beyond the chosen number.
  participant U as Interface
  participant E as Engine
  participant F as Destination folder
  U->>E: open profile
  E-->>U: session and backup_due
  U->>E: POST /api/backups/auto/run
  E->>F: check: ordinary local NTFS folder
  E->>F: temporary archive, verify, publish with final name
  E->>E: record copy (name, size, SHA-256) and outcome
  E->>F: delete oldest recorded copies beyond the limit
  E-->>U: completed, with warnings if any
```

- **When.** There is no scheduler or background service. A backup runs only while a profile is open, when the
  interface asks after opening it and the period since the last successful automatic backup has elapsed.
- **Destination.** The folder must be an ordinary folder on an NTFS volume of this computer: network drives, other
  file systems, links and reparse points are refused, and so is any folder inside the data folder other than the
  default one. Only fixed local disks are qualified; the check also accepts removable NTFS drives, which are not
  qualified. FAT32 and exFAT are refused for automatic backups. Cloud-synchronised folders are unsupported and
  cannot always be detected. These automatic-destination restrictions do not apply to manual browser downloads. A path too
  long for the system is refused when the settings are saved. Automatic backups are available only on Windows.
- **Recording.** Each verified copy is recorded in the profile (`auto_backup_copies`) with its folder, name, size
  and SHA-256. The outcome and time of the last attempt and success are stored. None of this changes the profile's
  data revision.
- **Retention.** After a successful backup, Pecunia deletes the oldest copies beyond the chosen number, but only
  copies it recorded itself and only if each file still has the recorded size and hash. Files it did not create,
  or that changed, are never deleted. Changing the destination folder forgets the record of the old folder; its
  copies stay on disk and are no longer managed.
- **Failures.** A failed backup leaves the profile unchanged and is shown to the user with its code. A file whose
  publication cannot be confirmed is kept, never deleted.

## Restore

Restoring always creates a **new** profile. It never overwrites or merges into an existing profile.

```mermaid
stateDiagram-v2
  accTitle: Restore of a backup
  accDescr: The user chooses an archive, which is uploaded and inspected without a password. The user then confirms a name and, for a protected backup, the password. The engine validates the database in staging and publishes a new profile. Any failure leaves existing profiles unchanged.
  [*] --> Inspected: upload and inspect archive
  Inspected --> Validating: confirm name and password
  Validating --> Published: database valid, data digest equal
  Validating --> Refused: wrong password, damaged or incompatible
  Inspected --> Refused: archive not valid
  Published --> [*]
  Refused --> [*]
```

1. **Inspect.** The archive is uploaded into a private temporary file and checked without a password and without
   extracting anything: exact entry list, manifest of at most 16 KiB with exact keys and types, database bytes
   against the declared size, CRC and SHA-256, the database header against `protected`, and the avatar. The
   interface shows the name, currency, protection and date, and a free name to suggest.
2. **Restore.** The user confirms a name (it must be free) and, for a protected backup, the password. The engine
   extracts the database into `staging/`, checks its hash again and validates it fully (see
   [DATABASE.md](DATABASE.md)): a wrong password is `backup.password`.
3. **Prepare.** A copy of the validated database receives, in one transaction, the reset of the automatic backup
   settings (off, default values, empty copy record). A digest of all financial data must still equal the
   original's.
4. **Publish.** The avatar, the public profile file and the database are published under a new profile id.

Upload limit is 8 GiB and the database inside may be up to 16 GiB; these are safety limits, not tested capacities.
If a step fails, the temporary files are removed and no existing profile changes. An error after the database was
published does not remove the new profile.

## Crash recovery

Pecunia relies on SQLite's rollback journal for atomic writes (see [DATABASE.md](DATABASE.md)):

- an interrupted write leaves a journal that SQLite rolls back the next time the profile is opened; Pecunia first
  proves on a private copy that the result is valid;
- protecting a profile and changing a password replace the database in one atomic rename, so the old or the new
  file is complete;
- files in `staging/` are never authoritative; leftovers of an interrupted operation are removed at the next start.
  This includes a prepared backup download and a received backup upload: a plain profile's copy in them is not
  encrypted, so after a crash or power loss it stays in the private `staging/` folder, readable only by the user's
  account, until Pecunia starts again. Removal deletes the file through the file system; it does not overwrite the
  data on the storage device.

Pecunia never deletes a journal or another file that SQLite may need for recovery.

## Recommendations for users

- Keep automatic backups enabled and copy backups regularly to another disk; a backup in the same data folder does
  not survive a disk failure.
- Protect profiles with a password if backups may be stored where others can read them.
- Try a restore from time to time: it creates a separate profile, which can be deleted afterwards.
