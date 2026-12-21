# Architecture

This document explains how Pecunia is built: its components, the boundaries between them, how a request travels
from the browser to the database, and why the main technical choices were made. It is written for developers who
need to change or review the code.

Related documents: [DATABASE.md](DATABASE.md) (schema and transactions), [API.md](API.md) (HTTP contracts),
[SECURITY-MODEL.md](SECURITY-MODEL.md) (trust boundaries), [DESIGN.md](DESIGN.md) (interface) and
[DEVELOPMENT.md](DEVELOPMENT.md) (environment and commands).

## System overview

Pecunia is a local personal-finance application. One Python process serves one data folder. It listens only on
the loopback address `127.0.0.1` and serves a web interface to the browser of the same computer. Financial data
stays local. Optional update checks contact fixed GitHub hosts; their responses require verification (see
[UPDATES.md](UPDATES.md)).

- **Engine** (`pecunia/`, Python): profiles, storage, accounting rules, imports, exports, backups, sessions and the
  local HTTP server.
- **Interface** (`web/`, HTML, CSS and native JavaScript modules): screens, dialogs, localisation and exact amount
  input. The browser never computes balances or financial rules; it shows what the engine returns.
- **Profiles**: each profile is one SQLite database file, encrypted with SQLCipher when the profile has a password,
  plus a small public JSON file and an optional avatar image.

```mermaid
flowchart LR
  accTitle: Pecunia components
  accDescr: The browser talks over loopback HTTP to the Python engine. The engine's HTTP boundary passes requests to one session manager, which calls the accounting, import, export and backup modules. These write each profile database through the storage module.
  Browser["Browser: web/ ES modules"] -- "HTTP on 127.0.0.1" --> API["pecunia/api.py: HTTP boundary"]
  App["pecunia/app.py: runtime lifecycle"] --> API
  API --> Session["pecunia/session.py: SessionManager"]
  Session --> Domain["ledger, plans, settings, reports, state"]
  Session --> Files["file_imports, file_backups, exports, backup"]
  Session --> Profiles["pecunia/profiles.py: profiles and instance lock"]
  Domain --> Storage["pecunia/storage.py: validation and transactions"]
  Files --> Storage
  Profiles --> Storage
  Storage --> DB[("Profile database: SQLite or SQLCipher")]
```

The diagram shows dependencies, not every call. Requests always enter through `api.py`, are admitted by the
session manager and reach the database only through `storage.py`.

## Components

### Engine modules

| Module | Responsibility |
| --- | --- |
| `app.py` | Command-line entry point and runtime lifecycle: instance lock, loopback server, launch link, shutdown |
| `api.py` | HTTP boundary: route allowlist, Host/Origin and token checks, body schemas, limits, JSON mapping, static files |
| `session.py` | `SessionManager`: the only owner of the open profile connection; serialises every engine operation |
| `state.py` | One read snapshot of everything the interface shows for the open profile |
| `profiles.py` | Data folder layout, instance lock, profile creation, opening, metadata, protection, deletion, residue cleanup |
| `storage.py` | Database creation, opening, validation, crash recovery, `write` transactions, encryption changes |
| `private_folder.py` | Windows access-list check of the data folders |
| `ledger.py` | Movements, transfers, deletions, balances, movement lists, import batches |
| `plans.py` | Planned movements, confirmation and matching |
| `settings.py` | Products, groups, categories, rules, import models and their preview |
| `reports.py` | Annual flows, savings goals and category reports |
| `import_inspect.py`, `import_mapping.py`, `import_preview.py`, `import_commit.py` | CSV/XLSX import pipeline |
| `file_imports.py` | Session-owned uploaded bank file, previews and import-model JSON exchange |
| `exports.py` | XLSX export and read-only native-print snapshots of chosen movements |
| `backup.py` | Backup archive creation, inspection, restore, automatic backups and retention |
| `file_backups.py` | Upload and download of backup archives through private temporary files |
| `avatar.py` | Structural check of avatar PNG files |
| `languages.py` | Reads the language registry shared with the interface |
| `_validation.py` | Small input checks shared by accounting modules (ids, dates, revisions, amounts) |
| `version.py` | Product version (`APP_VERSION`) |
| `project.py` | Fixed project identity: official repository, release-signing public key, website and donation link |
| `distribution.py` | Portable, installed, development or unknown copy, from the packaging label; the installation scope from the uninstall entry; the named mutexes shared with Setup and Uninstall |
| `releases.py` | Release discovery on GitHub, strict transport, signed manifest, ISSigTool verification |
| `updates.py` | Update checks, verified downloads, portable delivery and the installer hand-over |
| `update_network.py` | One supervised network child and the bounded private transfer protocol |
| `update_process_windows.py` | Creation-time Windows Job Object containment and process collection |
| `notices.py` | Local licence texts for the About dialog |
| `schema.sql` | The only source of the database schema |

### Interface modules

The interface is a set of native ES modules loaded by `web/index.html` through `/app.js`. Each module has one area
of responsibility; [DESIGN.md](DESIGN.md) describes them in detail.

| Module | Responsibility |
| --- | --- |
| `app.js` | Composes the modules, starts once, renders state and coordinates navigation |
| `api.js` | Launch-code admission, HTTP transport, instance and session authority, outcome handling |
| `state.js` | Authoritative snapshot, revision and stale-response guards |
| `profiles.js` | Access, profile lifecycle, preferences, avatars, presence and activity |
| `dashboard.js`, `transactions.js`, `plans.js`, `settings.js`, `imports.js`, `exports.js`, `backups.js` | One functional area each |
| `about.js` | About dialog, licence texts and the update dialog |
| `ui.js` | Shared dialogs, controls, focus, exact amount parsing and formatting |
| `layout.js` | Sidebar preference and accessible controls; roomy-viewport state and sticky geometry of the Dashboard controls and Movements actions and header |
| `tables.js` | Shared native sorting, column sizing and auto-fit controls; each functional area supplies domain keys and displayed values |
| `theme.js`, `i18n.js` | Theme preference; language registry, catalogues and `Intl` conventions |

Shared modules never import functional areas, and the import graph stays acyclic. `tests/test_frontend.cjs`
checks this.

## Data folder

The data folder is chosen by the operating system convention, never by the user:

| Platform | Folder |
| --- | --- |
| Windows | `%LOCALAPPDATA%\Pecunia` |
| macOS | `~/Library/Application Support/Pecunia` |
| Other systems | `$XDG_DATA_HOME/pecunia`, or `~/.local/share/pecunia` |

Only Windows 11 is qualified (see [KNOWN-LIMITATIONS.md](KNOWN-LIMITATIONS.md)). The option `--data-dir` exists for
tests and must not point at personal data.

```text
<data>/instance.lock           operating-system lock held while an instance runs; never deleted
<data>/instance.json           private descriptor of the running instance (port and instance token)
<data>/preferences.json        global theme, language, sidebar and automatic update-check preference
<data>/profiles/<id>.db        profile database (encrypted with a password, plain without one)
<data>/profiles/<id>.json      public metadata: name, currency, creation time, avatar flag
<data>/profiles/<id>.png       optional public avatar
<data>/staging/                private temporary files; never authoritative
<data>/backups/<id>/           default folder of automatic backups
<data>/updates/                private verification and installer folders of the update service; never authoritative
```

`<id>` is 32 lowercase hexadecimal characters generated by the engine. A new data folder is created private to the
current user; an existing one is used only if its access list is private (see [SECURITY-MODEL.md](SECURITY-MODEL.md)).

## Runtime lifecycle

`python -m pecunia.app` runs `app.run`. The order matters: resources are acquired in sequence and released in the
reverse order, and the instance lock is always released last.

```mermaid
stateDiagram-v2
  accTitle: Runtime lifecycle
  accDescr: The runtime takes the instance lock, removes its own leftovers, binds the loopback server, publishes the instance descriptor and opens the browser. It then serves requests until a stop is requested, closes the server, revokes credentials, closes the session, removes its descriptor and releases the lock.
  [*] --> Locked: acquire instance lock
  Locked --> Cleaned: remove own residues
  Cleaned --> Listening: bind 127.0.0.1 on a free port
  Listening --> Published: write instance.json
  Published --> Serving: open browser with one-use launch code
  Serving --> Stopping: exit request, signal or browser absent 10 minutes
  Stopping --> NetworkStopped: collect update network child
  NetworkStopped --> Closed: close server, revoke token, close session
  Closed --> [*]: remove instance.json, release lock
```

- **Before the lock.** `app.main` first holds the program mutex (in its session and globally), then stops with
  `setup.running` if our Setup or Uninstall is running, before touching the data folder. A packaged build has no
  console: a startup failure is shown in one Windows message box.
- **Single instance.** The lock is byte 0 of `instance.lock`, held through the operating system
  (`msvcrt.locking` on Windows, `fcntl.flock` elsewhere). The system releases it when the process ends, even after a
  crash. A second launch on the same folder does not start another engine: it reads `instance.json`, asks the
  running instance for a launch code over loopback and opens the browser on it.
- **Serving.** A `ThreadingHTTPServer` handles each connection in its own thread. The main loop wakes at least once a
  second to check timers: browser presence and the inactivity lock of protected profiles.
- **Stopping.** The interface's exit command, `SIGINT`, `SIGTERM`, `SIGBREAK` or 10 minutes without any browser
  contact set the same stop event. The update service first stops admitting network work and collects its network child. Running financial requests finish; then the token is revoked, the session closed, the
  descriptor removed and the lock released. If closing the database cannot be confirmed, the descriptor and lock are
  not released explicitly: the process reports an error and exits with code 1 rather than pretending it closed
  cleanly. The operating system then frees the lock with the process.

## Request path

Every request follows the same path. The browser cannot choose code to run: each route maps to one fixed engine
function.

```mermaid
sequenceDiagram
  accTitle: Path of one write request
  accDescr: The browser sends a POST with the instance token and session reference. The HTTP boundary checks host, origin, token, size and body schema, then calls the session manager. The manager takes the engine lock, checks the session and runs the operation through storage.write, which commits one transaction. The browser then rereads the state.
  participant B as Browser
  participant H as api.py
  participant M as SessionManager
  participant S as storage.write
  B->>H: POST /api/... (token, session, JSON body)
  H->>H: Host, Origin, token, size, exact body schema
  H->>M: fixed operation for this route
  M->>M: engine lock, session valid and not expired
  M->>S: operation(connection, expected_revision)
  S->>S: BEGIN IMMEDIATE, revision check, write, invariants, COMMIT
  S-->>M: new revision
  M-->>H: result and session facts
  H-->>B: 200 JSON or error code
  B->>H: GET /api/state (authoritative reread)
```

- `api.py` holds a small mutex for transport credentials and browser presence only. It never holds it during an
  engine call or socket I/O.
- `SessionManager` holds one non-reentrant engine lock for every entry. At most one profile connection is open; it
  is owned by the manager and never handed to a request handler.
- Every write carries the `expected_revision` the user saw. A different current revision refuses the write with
  `data.conflict` (optimistic concurrency, see [DATABASE.md](DATABASE.md)).
- After a confirmed write the interface rereads `GET /api/state`. It never updates balances optimistically.

## Sessions

- Opening or creating a profile closes the previous session first and returns a new random session reference.
  Only one profile is open at a time.
- A protected profile locks after a configurable period without user activity: 5 to 240 whole minutes, 15 by
  default. The engine's monotonic clock decides; the interface only warns before the deadline.
- Plain profiles do not expire.
- Presence messages keep the instance alive but are not user activity, so they never extend a protected session.

Details of tokens, expiry and revocation are in [SECURITY-MODEL.md](SECURITY-MODEL.md).

## Single operational interface

One running instance has exactly one operational interface: one browser page, whatever the tab, window, browser or
browser profile. The engine decides, not the pages:

- At start each page claims the interface with `POST /api/public/interface`. The engine answers at most one claim
  at a time with an identifier in a response header and then keeps that response open without a body. The open
  connection is the hold. The check and the assignment happen under the transport mutex, so simultaneous claims
  have exactly one winner.
- The identifier lives only in that page's memory and accompanies every request. While a page holds the interface,
  the engine refuses every other request except the claim, the bootstrap and the launch code
  (`interface.required`). A duplicated tab copies `sessionStorage`, never the identifier.
- The hold ends when its connection closes: the page closes it when it is unloaded (reload, navigation, tab
  closed), the browser's network process when the browser exits or crashes, the engine when the instance stops. A
  claim also treats a holder connection that the browser has already closed as ended. No timer, heartbeat or
  copyable value decides who holds the interface, so a frozen or minimised page keeps it and a crash leaves no
  permanent refusal.
- A refused page shows "Pecunia is already open" with **Try again**. Each press is one claim; nothing is taken from
  the holder and nothing is retried automatically.
- The interface is not authentication. Token, session, profile passwords, encryption and profile isolation are
  checked exactly as before and independently of it.

Clients that are not a browser page (the second launch asking for a launch code, test clients) are admitted on the
token alone while no page holds the interface. The rule belongs to the engine's HTTP boundary, not to the browser,
so it applies unchanged to a future desktop window (planned for 1.2.0): that window will be one more page that
claims the interface, and an open browser tab and the window will exclude each other.

## Project structure

```text
pecunia/        engine package (see "Engine modules")
web/            interface: index.html, css/ (style sheets), ES modules, assets/, fonts/, locales/
tests/          unittest modules, Node and Playwright tests, synthetic fixtures, gui_preview/ helpers
scripts/        dev.ps1 (checks and test runners), environment.ps1, check_repository.py, pins and manifest
licenses/       third-party licence texts and attribution notices
docs/           this documentation
```

## Architectural decisions

Pecunia follows a "primitive first" rule: use the native features of technologies already in use before adding
code or dependencies. The main decisions and their reasons:

| Decision | Reason | Alternatives not chosen |
| --- | --- | --- |
| One SQLite database per profile | Isolation between profiles; a profile is one file that can be backed up, restored or deleted | One shared database with a profile column |
| SQLCipher 4 for encryption | Whole-file encryption with its own key derivation, page authentication and a single driver for plain and encrypted files | Application-level encryption, key stores, encrypted ZIP files |
| Rollback journal (`journal_mode=DELETE`) with `synchronous=FULL` | SQLite's own atomic commit and crash recovery; one file per profile plus a transient journal | WAL (extra files to back up and recover), application journals |
| Schema rules in SQL (`STRICT`, `CHECK`, composite deferred foreign keys, triggers) | Invalid data cannot be stored even by a faulty caller | Checks only in Python |
| Optimistic revision per profile | Detects stale screens without locks held across requests | Server-side locks, per-row versions |
| One operational interface, held by an open HTTP connection | The engine decides atomically; closing, reloading or a crash ends the hold through the connection itself | Cross-tab messages and timeouts, heartbeats, Web Locks alone (browser-local), a second authentication |
| Python standard library HTTP server on loopback | No web framework to audit or update; one process, one port | Web frameworks, desktop shells such as Electron |
| Native browser features (`fetch`, `Intl`, `BigInt`, `<dialog>`, CSS) | Exact money handling and localisation without libraries | Front-end frameworks, number libraries |
| `openpyxl` (with `defusedxml`) to read XLSX, `XlsxWriter` to write XLSX | Mature parsers and writers; the hardened XML parser is required | Custom XLSX readers or writers |
| Backups as standard ZIP files with the original database bytes | Encryption is preserved; any ZIP tool can list the content | Encrypted ZIP, custom container formats |

Mechanisms deliberately excluded: write-ahead logging, application journals, backup generations or catalogues,
server-side preview caches used as authority, general undo or edit history, ORMs, web frameworks, system services or
schedulers, telemetry, remote assets and self-replacing updates (see [UPDATES.md](UPDATES.md)).

## Versions

- **Product version**: `APP_VERSION` in `pecunia/version.py`, following Semantic Versioning. It is shown in the
  sidebar footer and is not stored in profiles, preferences or backups.
- **Schema version**: `PRAGMA user_version` is `1`. The schema changes only when a change is necessary, designed,
  authorised and qualified, and such a change protects the supported public formats. A database with a different
  schema is refused without being changed; unsupported development formats have no migrations.
- **File formats** (backup manifest, import-model JSON, preferences, profile JSON) each carry their own
  `format_version`, currently `1`.

These versions are independent: changing one never changes another.

## Portability

The engine code is portable: paths use `pathlib`, the lock has a POSIX branch and the data folder follows each
platform's convention. Only Windows 11 with CPython 3.14.10 is qualified within the recorded scope. Known portability gaps, such as directory
`fsync` and rename semantics on POSIX systems, are listed in [KNOWN-LIMITATIONS.md](KNOWN-LIMITATIONS.md).
