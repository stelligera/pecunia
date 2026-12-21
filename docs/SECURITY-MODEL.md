# Security model

This document explains what Pecunia protects, against whom, and how: the trust boundaries, the local HTTP defences,
profile encryption, passwords, sessions and the handling of untrusted files. It also states what Pecunia does not
protect. It is written for developers and reviewers. How to report a vulnerability is in
[SECURITY.md](../SECURITY.md).

## Assets and trust boundaries

Pecunia protects the financial data of each profile, the passwords of protected profiles, and the instance token
that lets the browser use the engine.

```mermaid
flowchart LR
  accTitle: Trust boundaries
  accDescr: The user's account, the Pecunia process and the private data folder are trusted. Other web pages in the same browser, other accounts on the computer and the network are untrusted. Bank files and backup archives are untrusted input. A stolen disk is untrusted and only sees encrypted protected profiles.
  subgraph Trusted["Trusted: current user account"]
    UI["Pecunia tab"]
    Engine["Pecunia engine"]
    Folder[("Private data folder")]
  end
  Sites["Other web pages"] -. "blocked: Host, Origin, token, CSP" .-> Engine
  Users["Other local accounts"] -. "blocked: folder access list" .-> Folder
  Net["Network"] -. "no listener: loopback only" .-> Engine
  Files["Bank files and backup archives"] -- "validated as untrusted" --> Engine
  Disk["Stolen disk or copied file"] -. "sees encrypted protected profiles" .-> Folder
  UI -- "token and session" --> Engine
  Engine --> Folder
```

| Actor | Trust | Defence |
| --- | --- | --- |
| The user and processes of the same account | Trusted | None possible: they can read the process memory and the data folder |
| Other web pages open in the browser | Untrusted | Loopback binding, Host and Origin checks, instance token, CSP |
| Other accounts on the same computer | Untrusted | Private data folder; the token never leaves it |
| The network | Untrusted | The server listens only on `127.0.0.1`; only update checks go out, to fixed GitHub hosts, and their answers are verified |
| Someone with a copy of the disk or a profile file | Untrusted | SQLCipher encryption of protected profiles |
| Bank files, backup archives, import-model files | Untrusted input | Limits, strict parsing, validation before use |
| Administrators and the operating system | Outside the model | Cannot be defended against by an application |

## Local server

- The server binds only to `127.0.0.1` on a port chosen by the system. It never listens on other interfaces.
- `Host` must be `127.0.0.1:<port>` exactly, which defeats DNS rebinding. A `POST` must carry the same-origin
  `Origin`, which defeats cross-site requests.
- Every API route except the handshake needs the instance token. The token is 64 hexadecimal characters from
  `secrets.token_hex(32)`, compared with `hmac.compare_digest`, and revoked when the instance stops.
- The browser receives the token only through a one-use launch code passed in the URL fragment, which is never sent
  in requests, logs or referrers. Codes expire after 60 seconds.
- The Content Security Policy allows only the application's own scripts, styles, fonts and images, no inline
  scripts, no frames and no form targets. Other headers disable MIME sniffing, referrers, caching and cross-origin
  embedding.
- Routes, methods, media types, body sizes and body fields are closed allowlists (see [API.md](API.md)).
- Errors return stable codes only: no exception text, path, SQL or personal data.
- The interface builds the DOM with `textContent` and element APIs; it never inserts HTML built from data.

## Data folder

- `instance.json` holds the port and the instance token, so the data folder must be private. A new folder is
  created with mode `0o700`. An existing folder is used only if its owner is the current user, SYSTEM or
  Administrators and its access list grants rights only to those and to OWNER RIGHTS. Anything not understood is
  refused; Pecunia never repairs permissions.
- On Windows the owner and access list are read as SDDL through documented Win32 calls; elsewhere owner and mode
  bits are checked (not qualified).
- Profile files are opened only by their engine-generated identifiers. Symbolic links and reparse points are
  refused where a profile, staging or backup file is expected, and hard links where a profile file is expected.

## Installed program

- The installed program runs with the user's normal rights in both installation modes; Setup never starts it
  elevated. Every Windows account has its own data folder; an installation for all users shares only the program
  files, which lie inside Program Files where standard users cannot change them.
- Running copies and a running Setup or Uninstall see each other through named mutexes, also across Windows
  sessions (`Global\` names). Pecunia's mutexes grant Authenticated Users only `SYNCHRONIZE`, enough to check that
  they exist; they authorise nothing and do not replace the instance lock. A setup mutex that exists but cannot be
  opened counts as present, so Pecunia does not start.
- Only an installation for the current user, recognised by its own `HKCU` uninstall entry naming exactly its
  folder, is handed to a verified installer, which runs unelevated. An installation for all users is never
  handed over: the installer would run elevated from a folder the user can write (see
  [UPDATES.md](UPDATES.md#distribution)).
- Uninstall deletes a data folder only when its unelevated, interactive user ticks the unticked box and clicks
  Uninstall in the same window (Cancel is the default; the answer is never stored), and only that account's own
  `%LOCALAPPDATA%\Pecunia`, after the program files are gone, never through a link or junction and never while a
  copy of Pecunia runs. An elevated uninstall cannot know whose data folder would be meant and deletes none.

## Profile encryption

A profile may be protected by a password. Protection is the user's choice at creation, or later; it cannot be
removed.

- A protected profile is a SQLCipher 4 database. Pecunia uses SQLCipher's default settings: key derivation from the
  password, encryption of every page and an HMAC per page. It does not store, hash or log the password; the key is
  given to SQLCipher with `PRAGMA key` on each connection.
- A wrong password, a damaged page and a modified page are all detected by SQLCipher; Pecunia then reports
  `profile.credentials` or `profile.damaged` and writes nothing.
- Protecting a profile and changing its password write a new encrypted copy, validate it and replace the original
  in one step; no plain copy is ever written and temporary data stays in memory (see [DATABASE.md](DATABASE.md)).
- Crash recovery of a protected profile uses an encrypted copy.

What encryption does **not** cover:

- an **unprotected** profile is an ordinary SQLite file that anyone with access to it can read;
- the public profile file (`<id>.json`: name, currency, creation time) and the avatar are not encrypted, because
  they are shown before the profile is opened;
- XLSX exports are not encrypted;
- Native print documents and files saved through the system print dialog are not encrypted. The user chooses
  the destination. Pecunia prepares the document in memory, removes its DOM after printing or cancellation,
  and creates no financial scratch file. Browser memory, print spooling and system-generated files remain
  outside the application's encryption boundary;
- a backup keeps the database as it is: encrypted for a protected profile, plain for an unprotected one;
- data in memory while the profile is open, and anything the browser or the operating system caches, swaps or
  captures.

There is no password recovery. A forgotten password means the encrypted data cannot be read.

## Passwords

A password must contain 8 to 64 characters after Unicode NFC normalisation. It may not contain white space, control
or format characters (except the zero-width joiners used in some scripts), lone surrogates or emoji (ASCII digits,
`#` and `*` are allowed). These rules keep a password typeable and identical across keyboards and systems. The
engine applies the same rule at creation and at opening. The interface shows an informative strength indicator;
it is not a requirement. Pecunia does not generate passwords.

When the user chooses a new password, the interface can show a printable **recovery sheet** with the profile name
and, only if the user ticks the option, the password. It exists only in the open dialog and in what the user
prints; Pecunia does not store it. Anyone who reads a sheet that includes the password can open the profile.

## Sessions

- A session reference is 64 random hexadecimal characters. Only one profile session exists at a time; opening
  another profile closes the previous one.
- A protected profile locks after a period without user activity (5 to 240 minutes, 15 by default). The engine's
  monotonic clock decides; the interface warns 60 seconds before. After a lock the session reference is useless
  and the password is needed again.
- Presence messages and timers never count as user activity.
- Closing the tab ends nothing by itself; when no browser contacts the engine for 10 minutes the instance stops and
  closes the profile.
- The browser keeps the token and session reference in `sessionStorage` only, never in `localStorage`, cookies or
  URLs.
- Only one page operates the instance at a time (see [ARCHITECTURE.md](ARCHITECTURE.md#single-operational-interface)).
  Its identifier exists only in that page's memory, so a duplicated tab, which copies `sessionStorage`, cannot act.
  A second page can neither take the interface nor end the first page's session. This exclusivity is not an
  authentication factor: token, session, password and encryption checks are unchanged and do not depend on it.

## Untrusted files

| Input | Protections |
| --- | --- |
| CSV | Size, row, column and cell limits; strict encodings; no formula evaluation |
| XLSX | ZIP structure checked before parsing: entry count, sizes, compression ratio, encryption; `defusedxml` parser; cached values only, no formulas, macros or external links |
| Backup archive | Exact entry list, manifest schema, sizes and SHA-256 checked; the database is validated in staging before it becomes a profile |
| Import-model JSON | Size limit, exact format and fields; contains no financial data |
| Avatar PNG | Size limit and structural PNG check |

Exported XLSX files write every text as text, so a value starting with `=` never becomes a formula.

## Privacy

Pecunia makes no network requests except an update check: one the user starts from the profile menu, or the
once-a-day automatic check the user enabled (off by default). An update check is an anonymous `GET` to GitHub for the
public release list, the release manifest and its signature; it sends no financial data, profile data, running version or
machine identifier. Downloaded releases are untrusted until the signed manifest and the package hash have been
verified ([UPDATES.md](UPDATES.md)). Pecunia has no telemetry, analytics, remote fonts or remote scripts. Fonts,
icons and licence texts are bundled. The engine does not write logs of financial data.

Normal network metadata remains visible: the client IP address, destination and timing. GitHub also sees the
HTTP paths and headers, including the requested release tag when an asset is fetched. HTTPS protects the contents
in transit; it does not hide this metadata from the endpoint.

## Update network lifetime

Only the transport of updates runs in a supervised child. The main process retains financial authority,
credentials, signature verification, package integrity checks and consent. The Windows Job Object belongs only
to the network worker, is assigned before its initial thread runs and is not inherited. Timeout, cancellation
and shutdown collect the worker before accepting output. A closed IPC schema, generation check, exclusive raw
scratch and size/type/identity checks refuse incomplete or stale results. See [UPDATES.md](UPDATES.md).
This is availability containment, not a sandbox: another process with the same account rights remains trusted.

## Residual risks

- Malware or another program running under the same account can read open data, the token and the data folder.
- Unprotected profiles, exports and backups of unprotected profiles are readable by anyone who obtains the file.
- The browser may keep data in memory, in crash dumps or in its own caches; `Cache-Control: no-store` reduces but
  cannot rule this out.
- Only Windows is qualified. The POSIX permission check and file system behaviour are not qualified.
- A program of another account can take the global mutex names first: Pecunia then refuses to start, or Setup
  waits. This denies service but never grants access.
