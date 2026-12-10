# Contributing to Pecunia

Thank you for your interest in Pecunia. This guide explains how to propose a change and what a change must include
to be accepted. Pecunia handles personal financial data, so correctness and safety come before speed.

## Before you start

- Read [README.md](README.md), [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) and the document that owns the area you
  want to change (see [docs/DOCUMENTATION.md](docs/DOCUMENTATION.md)).
- The working rules in [AGENTS.md](AGENTS.md) apply to every contributor, human or automated.
- Use the project issue tracker for problems and proposals, and pull requests for changes. Agree the scope of
  substantial changes before implementation.
- Report security problems privately, as described in [SECURITY.md](SECURITY.md), never in a public issue.

## Course of a contribution

```mermaid
flowchart LR
  accTitle: Course of a contribution
  accDescr: Describe the problem or proposal first. After agreement, prepare the environment, make one focused change with its tests and documentation, run the relevant checks, and submit it with a short report. Review may ask for changes before the change is accepted.
  P["Describe the problem or proposal"] --> A{"Agreed scope?"}
  A -- no --> P
  A -- yes --> E["Prepare the environment"]
  E --> C["One focused change, with tests and documentation"]
  C --> T["Run the relevant checks"]
  T --> S["Submit with a short report"]
  S --> R{"Review"}
  R -- "changes requested" --> C
  R -- accepted --> M["Merged by the maintainer"]
```

1. **Describe first.** Explain the problem, how to reproduce it with synthetic data, or the behaviour you propose.
   Large or behaviour-changing proposals need agreement before work starts.
2. **Prepare the environment** as described in [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md).
3. **Make one focused change.** Do not mix unrelated fixes, refactoring or formatting.
4. **Add or update tests** that show the change works and that fail without it. See
   [docs/TESTING.md](docs/TESTING.md).
5. **Update the documentation** that describes the changed behaviour, and both language catalogues for any text in
   the interface.
6. **Run the checks** relevant to the change, at least `.\scripts\dev.ps1 check`.
7. **Submit** with a short report: what changed, why, which checks ran and their results, and any known limits.

## What a change must respect

- **Exact money.** Integer minor units, exact parsing, no floating point for amounts.
- **Data safety.** Every write in one transaction; no change that could alter or lose data silently; explicit consent
  for destructive actions.
- **Security.** Keep the loopback-only server, its token, session, Host, Origin and content-security checks, and
  encryption of protected profiles.
- **Privacy.** No telemetry, remote assets or transmission of financial data. Update requests follow the fixed-host
  and consent rules in [docs/UPDATES.md](docs/UPDATES.md).
- **Primitive first.** Prefer native features of the existing stack and the standard library; new dependencies need
  the maintainer's approval.
- **Readable code.** Clear names, focused functions, comments that explain why.
- **Accessibility.** Labels, keyboard access, focus management and both languages; see
  [docs/ACCESSIBILITY.md](docs/ACCESSIBILITY.md).
- **Line endings.** LF for first-party text files, except the qualified legal inputs specified in `.gitattributes`.
  Preserve existing third-party licence bytes.

## Test data

Use only synthetic data. Never attach real bank statements, profiles, backups, passwords or account numbers to an
issue, a test or a change, even partially masked.

## Licence

Pecunia is licensed under the GNU General Public License, version 3 or later. By submitting a contribution you agree
that it is distributed under the same licence. Keep existing copyright and third-party notices intact.
