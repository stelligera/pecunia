# AGENTS.md

Permanent working rules for automated coding assistants and for anyone changing this repository. They apply to
every task. A task's own instructions may narrow its scope; they never relax the safety rules below.

Pecunia is a local, offline personal-finance application: a Python engine with SQLite/SQLCipher storage and a
native HTML, CSS and JavaScript interface served on loopback. Start with [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md);
[docs/DOCUMENTATION.md](docs/DOCUMENTATION.md) says where each contract is documented.

## Before changing anything

- Inspect the working tree (`git status`), the current commit and the smallest relevant code, tests and documents.
  The repository is the source of truth for implemented behaviour; earlier reports are not.
- Preserve existing uncommitted changes and untracked files. Never delete, move or overwrite material you did not
  create for the task.
- Identify the objective, the affected components, the risks and the checks you will run. Make one cohesive change
  at a time, within the requested scope.
- Resolve ordinary technical and editorial issues within the authorised scope. Stop the affected work for a
  substantial data risk, unauthorised contract change or protection change.
- If the request conflicts with a documented contract, or a decision belongs to the maintainer, stop and ask
  rather than inventing a rule.
- Where the maintainer has supplied private working instructions for an authorised activity, follow them alongside
  these rules; they never relax them. Never commit or publish private working records, and resolve conflicting
  instructions with the maintainer before proceeding.

```mermaid
flowchart LR
  accTitle: Course of a task
  accDescr: Inspect the repository, define scope and checks, make one cohesive change, run proportionate tests, then report. A conflict with a contract or a risk to data stops the work until the maintainer decides.
  I["Inspect tree, code, tests, docs"] --> S["Define scope, risks, checks"]
  S --> C["One cohesive change"]
  C --> T["Proportionate tests"]
  T --> R["Short truthful report"]
  S -. "contract conflict or data risk" .-> Q["Stop and ask the maintainer"]
  T -. "failure" .-> D["Classify and fix the cause"] --> T
```

## Engineering

- **Primitive first.** Prefer, in order: native features of technologies already in use (SQLite transactions and
  crash recovery, SQLCipher, browser `Intl`, native CSS and HTML elements); the language's standard library;
  maintained libraries only with justification and approval; minimal project code last. Never re-implement a
  guarantee SQLite or SQLCipher already provides.
- **Senior rigour, junior-readable code.** Handle edge cases, validation, money, atomicity and errors with care,
  using explicit names, focused functions, straightforward control flow and few layers. Comment the reasons for
  non-obvious choices and invariants. No class hierarchies, ORMs, frameworks or indirection without a demonstrated
  need.
- **Names and comments.** Use descriptive English internal names. Write comments and docstrings in natural
  British English for a junior developer. Explain non-obvious constraints, risks and reasons; keep existing
  comments that already do this. Remove obsolete, redundant and decorative comments. Preserve functional
  directives, tool markers and legal notices. `pecunia/schema.sql` contains no comments: keep significant
  explanations in the authoritative database or financial document.
- **One responsibility per file.** Split or merge files only for a clear gain in readability, testing or
  maintenance; never for line counts or style alone.
- **No speculative work.** No unrequested features, refactoring, audits or fixes for problems that have not been
  shown. Do not replace working code without an identifiable benefit.
- **Dependencies.** No new package, version upgrade or network access without the maintainer's explicit approval.
- **Errors.** Stable error codes; no secrets, paths or personal data in messages or logs; no `except: pass` or
  silent fallbacks.
- **Text files** use LF line endings; write them explicitly with LF. The only exceptions are the licence texts
  whose exact bytes `.gitattributes` preserves.

## Financial integrity and data

- Amounts are integers in minor units, parsed exactly (`Decimal`, `BigInt`). One immutable currency per profile; no
  implicit default currency and no conversion.
- Every write is one SQLite transaction through `storage.write`, with the expected revision. Preserve foreign keys,
  checks, triggers and the engine invariants (reciprocal transfers, matching signs, singletons, name keys).
- Import, deletion and restore require explicit consent; never suppress a legitimate movement as a duplicate.
- The schema version and `PRAGMA user_version` are `1`. Change the schema only when it is necessary, designed,
  explicitly authorised and qualified, and protect the supported public formats. Opening must never modify an
  incompatible or invalid database: refuse it unchanged. Add no readers or migrations for unsupported development
  formats.
- Never delete SQLite journal files or anything SQLite may need for recovery. The maintainer may explicitly
  authorise the removal of an entire retired synthetic test environment, including its SQLite sidecar files,
  after reviewing the exact directory path. This exception applies only when the environment is out of use,
  contains no real data, and holds no indispensable evidence. Stop if any of these conditions is uncertain.
  This exception does not authorise deleting individual sidecar files, changing permissions or weakening
  application protections.

## Security, confidentiality and profiles

- The server binds only to loopback and keeps its Host, Origin, token, session, CSP and allowlist checks. Treat every
  file, header, identifier and body as untrusted; use parameterised SQL and safe DOM construction.
- Protected profiles stay encrypted at rest, including in temporary copies and backups. Never write a decrypted
  copy.
- Each profile is isolated. Destructive actions need explicit user consent and must not touch other profiles.
- Backups must preserve all financial relationships and the encryption of protected profiles. A restore creates a
  new profile and never overwrites an existing one; it changes nothing when verification fails.
- No telemetry, remote assets or transmission of financial data. Update checks follow the fixed-repository and
  consent rules in [docs/UPDATES.md](docs/UPDATES.md).

## Interface and accessibility

- Keep the approved interface behaviour and appearance. The engine owns financial calculations; the interface never
  recomputes them or updates figures optimistically.
- Italian and English catalogues change together. Keys are semantic; never translate displayed text back to keys or
  translate user data. Languages are registered only in `web/locales/languages.json`.
- WCAG 2.2 AA is the target: correct `lang`, accessible names, `role="alert"` and `role="status"`, keyboard access,
  focus management and alternatives to dragging.

## Data used in work and tests

- Use synthetic data and new temporary folders for every test and experiment. Never read, change or delete real
  profiles, bank documents or personal backups, and never print or transmit credentials or account data.
- Never commit databases, bank files, backups, logs, virtual environments, caches or private evidence. Keep
  operational registers and historical artefacts outside the published tree; declared development dependencies
  remain documented and reproducible.

## Tests

- Choose tests proportionate to the change: focused tests while working; integrity, rollback, crash and round-trip
  tests for money, storage, encryption, backup, restore, sessions or deletion; full suites only as a release gate or
  when explicitly requested. See [docs/TESTING.md](docs/TESTING.md).
- Never weaken an assertion, add skips, sleeps, longer timeouts or retries to obtain a pass, or hide a failure.
  Classify failures (product defect, obsolete fixture, test tool, timing, environment) before acting.
- A test tool that is demonstrably wrong may be fixed; say so in the report.
- Use descriptive, behaviour-based English test names, independent of development history or internal campaigns.
  Public gates must not depend on private registers or historical evidence.
- Preserve original logs and source fingerprints. Distinguish retained evidence, newly confirmed results, invalidated
  evidence and checks still required; changed prerequisites do not inherit an automatic pass.
- Report exactly what ran, passed, failed, was skipped or was not run, and why.

## Git and publication

- Never stage, commit, push, merge, rebase, reset, clean, stash, tag, rewrite history or publish without explicit
  authorisation for that specific operation.
- When a commit is authorised, inspect the exact staged files first and write a short English message. Add no
  automated-assistant attribution or promotional signature; preserve genuine authorship and required legal notices.
- Git operations that need remote authentication (fetch, pull, push, ls-remote, clone of a private remote) are run
  manually by the maintainer. Agents never run them and never ask for passphrases, credentials or private keys; they
  work from the local refs and say what the maintainer has to run.
- Authorised local staging and commits need no prior fetch, and a handoff export needs no connection to the remote.
  Alignment with the remote is checked, by the maintainer's fetch, before commits are published. An unavailable
  remote is no reason to stop purely local work. The local checks of branch, baseline, working copy and staging
  remain mandatory in every case.

## Changing workstation (project handoff)

The maintainer works in one working copy at a time. Private material moves only through `scripts/handoff.py`,
directly or through its interactive front ends `scripts/export-handoff.ps1` and `scripts/import-handoff.ps1`; the
procedure, format and limits are in [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md#project-handoff). Every step can be
run by the maintainer alone; whoever runs it, human or automated, follows the same steps and stops at the same
confirmations.

- **Leaving a working copy.** Update the register, report and checkpoint; check the local Git state and define a
  consolidated baseline. Stage and commit only with authorisation; never run fetch, pull or push. Once the working
  copy is clean at the committed baseline, export and report the archive and its SHA-256. The maintainer pushes,
  checks that the push succeeded and copies the archive privately to the next workstation.
- **Arriving at a working copy.** The maintainer checks the tree is clean and runs `git pull --ff-only`. Check the
  archive's SHA-256 against the digest received from the source and its commit with `status`, preview the
  `import`, show the conflicts and apply only the plan the maintainer approves. Take stock of the environment with
  `dev.ps1 check` without reinstalling anything, then report the state and the first unfinished step. Start no new
  activity.
- Never present carried logs, hashes or dates as checks run on the receiving workstation.

## Documentation

- Update the authoritative document in the same change as the behaviour it describes, following
  [docs/DOCUMENTATION.md](docs/DOCUMENTATION.md). Do not create new documents without a clear need.
- Preserve copyright and third-party notices. Do not change licences or add licence headers without the
  maintainer's decision.

## Reporting

End each task with one short report: files changed; behaviour observed versus proposed; risks; checks actually run
with results and those not run with the reason; data, compatibility and version implications; open issues; any Git,
network, dependency or data operation performed. "Ready" means only that the assigned scope and its checks passed,
with limits stated.
