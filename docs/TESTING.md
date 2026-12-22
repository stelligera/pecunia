# Testing

This guide explains how Pecunia is tested: the kinds of tests, which ones to run for a given change, how to write
new tests and how to read a failure. It is written for developers. Environment preparation and the project
commands are in [DEVELOPMENT.md](DEVELOPMENT.md).

## Principles

- **Synthetic data only.** Every test creates its own temporary data folder and synthetic profiles. Tests never read,
  change or delete real profiles, bank files or backups.
- **Focused first.** Run the tests of the contract you changed while you work. The full suites are a release gate,
  not a diagnostic loop.
- **Truthful results.** Never hide a failure with skips, weaker assertions, longer timeouts, sleeps or silent
  retries. Report what ran, what passed, what failed and what was not run.
- **Fix the right thing.** A test tool that is demonstrably wrong may be fixed, and the fix stated. A product
  defect is fixed in the product, never by changing the oracle.

## Kinds of tests

```mermaid
flowchart TB
  accTitle: Test layers
  accDescr: The check command runs static and contract tests of the repository and interface. The engine suite runs Python unittest modules against the storage, accounting, file and HTTP layers. The GUI suite runs Node and Playwright tests that drive the real interface in Chromium against a real engine with synthetic data.
  subgraph Check["dev.ps1 check"]
    C1["Environment and pins"]
    C2["Repository rules, schema version, language registry"]
    C3["Module syntax, frontend contracts, catalogues"]
  end
  subgraph Engine["dev.ps1 engine"]
    E1["Storage, recovery, encryption"]
    E2["Accounting, reports, imports, exports"]
    E3["Backup, restore, sessions, HTTP"]
  end
  subgraph GUI["dev.ps1 gui"]
    G1["Interface flows in Chromium"]
    G2["Accessibility, notifications, typography"]
    G3["Engine contracts seen from the browser"]
  end
  Check --> Engine --> GUI
```

| Layer | Location | Runner |
| --- | --- | --- |
| Repository and frontend contracts | `scripts/check_repository.py`, `tests/test_frontend.cjs`, `tests/test_i18n.cjs`, `tests/test_theme.cjs`, `tests/test_gui_infrastructure.cjs` | `dev.ps1 check` |
| Engine | `tests/test_*.py` (one module per area, for example `test_storage.py`, `test_import_commit.py`, `test_http_files.py`) | `dev.ps1 engine` (Python `unittest`) |
| Browser | `tests/test_gui_*.cjs`, `tests/test_engine_*.cjs` | `dev.ps1 gui` (Node test runner with Playwright) |

Support files in `tests/`: `gui_test_support.cjs` (browser and engine helpers), `gui_preview_server.cjs`
(interface over a private synthetic engine), `gui_runtime_worker.py`, `gui_file_fixtures.py`, `frozen_clock.py` and
synthetic fixtures such as `password_rule_cases.json`. `tests/gui_preview/` holds the shared interface-test
runtime, contract, unit and scenario helpers; its `COVERAGE.md` maps current responsibilities to descriptive tests.

The browser worker explicitly disables updates when no synthetic update scenario is selected. Selected update
scenarios inject their own synthetic channel, transport and verifier. Neither case inherits the build's official
public channel, even when its definitive key is configured; second-instance workers follow the same rule.
Application-runtime tests likewise disable the channel in their child bootstraps and scoped in-process fixtures.
Configured-channel tests use their own synthetic transport and never request the real service.

## Choosing tests for a change

| Change | Run |
| --- | --- |
| Documentation only | No application tests; check links and consistency |
| Text, catalogue or style only | `dev.ps1 check` and the browser tests of the affected screens |
| Interface behaviour | `dev.ps1 check` and the affected `test_gui_*.cjs` files |
| One engine area | The affected `tests.test_*` modules and their consumers |
| About, update checks, release verification or the installer hand-over | `tests.test_updates`, `tests.test_update_network`, `tests.test_http_access`, `tests.test_http_profile_api`, `test_gui_about_updates.cjs`. No test contacts GitHub; releases, keys and the verifier are synthetic stand-ins. A new ISSigTool version needs its own qualification with synthetic keys (see [UPDATES.md](UPDATES.md)). `tests.test_updates` also checks the program and setup mutexes (both namespaces, access rights, refusal to start while Setup runs), the installation scope from synthetic uninstall entries, the refusal to hand over an installation for all users, the application icon, the installer script's fixed directives and the order and form of the uninstall data choice; `tests.test_app` checks the message box of a windowed startup failure. Packaged builds, the installer, its data choice window and data removal on synthetic folders and the update path between two builds are checked only outside the repository, and the installer only in an isolated Windows environment |
| Single operational interface (claim, hold, refusal, admission) | `tests.test_http_interface`, `tests.test_http_profile_api`, `test_gui_runtime.cjs` (simultaneous pages, duplicated tab, reloads under a slowed processor, frozen holder, another browser, browser crash, lock and profile change), plus the GUI files that check a refused second page |
| Project handoff tool (`scripts/handoff.py`) | `tests.test_handoff`: temporary Git repositories without remotes and synthetic private files only; it never reads or changes the real `.local` |
| Money, storage, import, encryption, backup, restore, sessions or deletion | Affected modules plus integrity, rollback, crash and round-trip tests; failure injection where the change touches a transaction or recovery boundary |
| Release candidate | `check`, the full `engine` and `gui` suites once on a stable tree, plus manual checks |

Run one Python module:

```powershell
.\.venv\Scripts\python.exe -B -E -s -W error::ResourceWarning -m unittest tests.test_balances -v
```

Run a bounded browser selection on Windows with the installed pinned browser (see [DEVELOPMENT.md](DEVELOPMENT.md)).
Choose the useful budget before running. For example, the three field-validation tests declare 30, 60 and 90 seconds;
195 seconds covers those budgets and 15 seconds of acquisition. The evidence folder must not already exist:

```powershell
.\.venv\Scripts\python.exe -B -E -s scripts/gui_supervisor.py --directory .local/tools/test-runs/field-validation --seconds 195 tests/test_gui_field_validation.cjs
```

Use `.local/tools/test-runs/` for temporary execution output. Keep evidence needed after review with its WORK record.

The network-process tests use real contained Windows children, local HTTP and synthetic resolver/protocol
fixtures. They check cancellation, generation/schema refusal, parent death during startup and active nested
jobs. Real 30 s deadlines, windowed bundle behaviour and manual installer tests require separate focused
qualification; short unit deadlines do not establish those results.

## Writing tests

- Create data with the public engine functions or HTTP routes, in a new temporary folder, and remove it at the end.
  Use `tempfile` and exclusive creation; never reuse a shared folder.
- Assert exact values: amounts in minor units, error codes, revisions, and the absence of writes after a refusal.
- For transactions, test the failure path as well as the success path: an exception inside the operation must leave
  the database and the revision unchanged.
- For crash and recovery behaviour, prefer real interruptions (a child process stopped during a write) to mocks,
  and state when a result comes from injection or simulation.
- Browser tests drive the real interface and engine. Wait for observable states, not for fixed delays.
- Add a regression test with every defect fix when practical.
- Keep test names and messages descriptive, in English and independent of internal campaigns or private files.
  Follow [AGENTS.md](../AGENTS.md#tests) for evidence handling. A new engine module is added to the explicit list in `scripts/dev.ps1`;
  a new browser test file likewise.

SQLCipher prints a line such as `hmac check failed for pgno=1` when a test tries a wrong password. It is expected
and contains no secret.

## Reading a failure

Classify each failure before acting:

| Class | Example | Action |
| --- | --- | --- |
| Product defect | Wrong balance, missing rollback | Fix the product, add a regression test |
| Obsolete fixture | Fixture built for an earlier schema | Recreate the synthetic fixture |
| Test tool defect | Helper waits for the wrong element | Fix the helper and state it |
| Timing race | Assertion before the interface settled | Wait for the right state; never add sleeps |
| Environment | Missing browser, wrong interpreter, network error on loopback | Fix the environment; record it |

On Windows, browser tests have shown intermittent `ERR_NO_BUFFER_SPACE` errors on loopback connections. The pinned
Playwright version launches Chromium with its own mitigation; this reduces the problem in tests but is not
evidence that it cannot occur in an ordinary browser. See [KNOWN-LIMITATIONS.md](KNOWN-LIMITATIONS.md).

Column sizing is covered by `tests/test_gui_table_resizing.cjs`; the existing CSS palette suite covers the import
preview numeric-width alternative. The sizing suite also checks the shared width budget with fixed-column
geometry, meaningful minima, independent controls, modal focus, essential values and clipped-value disclosure. Both use isolated synthetic
profiles and real browser input.

## Manual checks

Automated tests do not replace checks that need a person or real hardware:

- screen reader (Windows Narrator with Edge) in both languages;
- real browser zoom and Windows display scaling;
- physical printing of the recovery sheet;
- suspending and resuming the computer with a protected profile open;
- functional use on a second Windows 11 computer with the user distribution, without development tools.

[ACCESSIBILITY.md](ACCESSIBILITY.md) records which manual checks passed.

## Qualification scope

Counts below are of three different things: test **definitions** (modules and files in the runner lists), the
**cases** a runner collects from them, and the **outcome** of each executed case. A repetition of the same case, or
the same case in another language, theme or viewport inside one test, is one case, not several.

| Suite | Definitions | Cases collected (1.1.0 candidate) |
| --- | --- | --- |
| `dev.ps1 engine` | the explicit list of `tests.test_*` modules | **1,977** `unittest` cases |
| `dev.ps1 gui` | all **34 public `test_gui_*.cjs` files**, plus the listed presentation and infrastructure controls | **455** `node:test` cases |

`test_gui_field_validation.cjs` contributes three caption/description tests. Registration is not a pass result:
a qualification records, per case, the run that executed it and its outcome, and says when a result comes from a
targeted rerun of only the affected cases after a correction rather than from one complete run.
The focused native Node run of `test_gui_infrastructure.cjs` registers thirteen tests, including negative checks of
runner completeness, visual provenance and resource cleanup. Private administrative checks belong to neither suite.

The selection remains explicit. Infrastructure checks reject omitted GUI files, duplicate entries and nonexistent
paths; they do not discover files for execution. Visual provenance format 2 covers every web source, the test entry
point and the listed GUI fixtures/helpers. It is not a fingerprint of the complete financial engine. Earlier visual
approvals remain historical evidence but cannot approve this provenance format; do not regenerate or autoapprove them.
Independent per-file evidence remains usable within its recorded source scope.

Synthetic visits own their context and engine separately: cleanup attempts both, preserving the original failure
and any release errors. Suite cleanup attempts every remaining view and the browser, then records partial observations
in `results.json` and cleanup outcome in `cleanup.json`. A completed cleanup is not a test PASS. These records cover
handled failures, not forced process termination. The backup path-boundary test independently closes its visit and
removes only its own empty temporary directory, retaining primary and cleanup failures in a native `AggregateError`.

## Finite GUI execution and partial evidence

The official GUI command requires `-GuiSeconds` explicitly. A focused selection can use `scripts/gui_supervisor.py`
with `--seconds` and optional `--pattern`. The supervisor uses the existing creation-time Windows Job primitive:
the native Node worker and all browser/engine descendants belong to that Job before they can execute. No process
is selected for termination by name or by a later PID lookup. The supervisor needs Windows; it does not qualify
other platforms. It reuses the process-control implementation without changing any production launch path.

Native Node defaults individual tests to 120 seconds, matching the established ordinary long-case budget;
explicit test declarations retain their own limits, including longer cases. The caller's useful process budget
is separate. At its end, the supervisor requests native Node cancellation and grants 15 seconds for cleanup:
five seconds each for context, engine and browser. Finally it terminates only its owned Job if required and
confirms descendant collection, retaining the actual root exit code. The underlying Job collector has its own
two-second collection bound; the supervisor also allows two seconds to observe the root exit code.

A cleanup deadline means release is **unconfirmed**, not cancelled or successful. Other independent releases are
still attempted. Shared visits retain one release operation, so a later caller cannot start a conflicting close.
The browser and external Job provide escalation; `Promise.race` alone is never treated as resource collection.
Native page closure is tested to reject an already-started nonresponding evaluation. Test timeout by itself is
not proof that an evaluation, browser or engine has ended.

Motion checks use native Playwright polling within the same five-second state budget as existing expectations.
They name the relevant dialog, row or sticky controls and observe finite running DocumentTimeline effects only.
Unrelated infinite, paused and scroll-driven effects are not completion dependencies. Dedicated transition tests
still assert the motion itself. No animation is disabled to make a wait pass.

Each supervised run preserves source hashes, explicit selection, native TAP stdout, stderr, synchronous JSONL
events and a supervisor result outside the worker's memory. Completed cases, last observed progress, cancellation,
exit code and forced collection are separate facts. Results are PASS only after complete positive native results
and confirmed process collection. An empty selection is NOT-RUN (exit 3); failures and TIMEOUT/ABORTED exit 1.
Unobserved cases have no invented result. A partially written last JSONL record does not count as a completed case.
No guarantee covers loss of the disk, system crash or loss of the supervising process itself.

`results.json` and `cleanup.json` are attempted independently, retaining both write errors and earlier errors.
The external supervisor reports its state to stderr if its own result file cannot be written. The synthetic
supervisor fixture deliberately blocks or owns a child; it is not part of ordinary browser-case discovery.
`tests/gui_preview/supervisor_checks.cjs` explicitly runs the Windows containment checks in the GUI gate.

With a zero-match selection the installed Node runner can enter an after hook before an asynchronous before hook
finishes. Shared suite setup and the column-sizing suite therefore retain the acquisition promise and await it
during cleanup. A bounded diagnostic fixture retains the unsafe ordering as a negative control; it must not be
used as an application regression case. Empty selection never qualifies a feature.

A release qualification requires the full public suites on one stable candidate. Focused results and retained
evidence support only their recorded scope; exact schema or source-fingerprint changes require explicit
reconciliation. In particular, changing SQL definition text can make existing databases incompatible even
when executable SQL is unchanged; see [DATABASE.md](DATABASE.md). Do not combine repeated runs into additional
cases or attribute earlier results to changed sources.

The source has completed technical qualification on Windows 11 through reconciled automated evidence and a manual
protected-profile suspend-and-resume check. Original failed runs and focused corrections retain their separate
outcomes. Portable functional and browser checks and manual installer acceptance are recorded for the qualified
release packages; individual installer scenarios and the public update path remain outside the established scope,
and changed packages need their own checks. Measured data volumes and accepted limits are in
[KNOWN-LIMITATIONS.md](KNOWN-LIMITATIONS.md).
