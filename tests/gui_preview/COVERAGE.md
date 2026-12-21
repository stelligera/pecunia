# Interface test coverage

This map helps contributors find the test for an interface contract. Browser tests use the real loopback
engine and newly created synthetic profiles. Presentation-only fixtures test rendering, never financial writes.
See [TESTING.md](../../docs/TESTING.md) for commands, evidence rules and qualification limits.

```mermaid
flowchart LR
  accTitle: Interface test boundaries
  accDescr: Unit tests check presentation and transport mapping. Browser workflows exercise the real loopback engine with synthetic profiles. Independent SQL and file oracles check saved effects. Manual checks cover physical devices and assistive technology.
  U["Unit tests: presentation and mapping"] --> B["Browser workflows: real loopback engine"]
  B --> O["Independent SQL and file oracles"]
  B --> M["Manual checks: devices and assistive technology"]
```

The diagram distinguishes what a fixture can prove from effects observed through the real engine.
Screenshots and optional pixel comparisons never approve themselves or replace behavioural assertions.

## Runtime and financial workflows

| Responsibility | Test file | Preserved checks |
| --- | --- | --- |
| Startup and profile lifecycle | [test_gui_runtime.cjs](../test_gui_runtime.cjs) | Launch admission, preferences, avatar persistence, restart, unavailable references, rejected settings and startup notice |
| Sessions and the single operational interface | [test_gui_session_refresh.cjs](../test_gui_session_refresh.cjs), [test_gui_runtime.cjs](../test_gui_runtime.cjs) | One session, passive reads versus activity, expiry, stale replies, explicit revocation, reload; one operational interface: simultaneous pages, duplicated tab, slowed reloads, frozen holder, another browser, crash, lock and profile change |
| Manual date entry | [test_gui_date_entry.cjs](../test_gui_date_entry.cjs), [test_gui_preview.cjs](../test_gui_preview.cjs) | Typing after a click in filters, actual, planned, plan confirmation and opening dates under it-IT and en-GB browsers; ISO days stored; leap, impossible, incomplete and out-of-range days refused with the field's range and no write; calendar button and in-picker keyboard selection; export refused while a date filter is invalid, empty filters accepted |
| Movement writes and totals | [test_gui_runtime.cjs](../test_gui_runtime.cjs) | Whole-filter totals, transfers, independent persisted sums, deletion effects and no duplicate submission |
| Transfer unlink and deletion | [test_gui_accounting.cjs](../test_gui_accounting.cjs) | Both retained sides, category restoration, mixed-selection refusal, deleted versus surviving rows, native numeric deltas, consent and cancellation |
| Opening balances | [test_gui_accounting.cjs](../test_gui_accounting.cjs), [test_gui_interaction_contracts.cjs](../test_gui_interaction_contracts.cjs) | Absent versus zero, previous/proposed values, explicit removal, semantic no-op, preview, Back, cancel and atomic save |
| Planned transactions | [test_gui_accounting.cjs](../test_gui_accounting.cjs), [test_gui_runtime.cjs](../test_gui_runtime.cjs) | Per-side planned dates, one actual date and amount, date boundaries, matching candidates, unmatch, double-counting warning and half-matched pair refusal |
| Stale and uncertain writes | [test_gui_accounting.cjs](../test_gui_accounting.cjs), [test_gui_runtime.cjs](../test_gui_runtime.cjs) | Real revision and civil-day refusal, lost replies, committed resend, failed reread, retained drafts, keyboard focus and no implicit retry |
| Settings consequences | [test_gui_accounting.cjs](../test_gui_accounting.cjs), [test_gui_settings_refinements.cjs](../test_gui_settings_refinements.cjs) | Category/rule removal, independent drafts, exact opening capture, explicit save and failed reorder attribution |
| Dashboard scope | [test_gui_interaction_contracts.cjs](../test_gui_interaction_contracts.cjs) | Configured group/product order, ungrouped scope, authoritative reports, stale/error guards, disappearance and profile boundary |
| Dashboard category navigation | [test_gui_runtime.cjs](../test_gui_runtime.cjs) | Accepted month/year, actual or scenario rows matching the linked report (pending plans only), SQL-oracle IDs and exact sums across all pages, category identities, group/ungrouped/product scopes, export, fiscal reset, keyboard/touch emulation, current membership, unavailable choices and profile teardown |

## Files and imports

| Responsibility | Test file | Preserved checks |
| --- | --- | --- |
| CSV and XLSX import | [test_gui_files.cjs](../test_gui_files.cjs) | Real file selection, exact header mapping, column letters from physical positions (empty A and C, Z, AA, AB), selected source-row identity, reimport, split amounts, no file read without a product, one header-error notification and independent persisted data |
| Import consent | [test_gui_files.cjs](../test_gui_files.cjs) | Possible/contended rows, missing currency, transfer links, differing planned matches, changed authority, cancellation and no duplicate write |
| Import models | [test_gui_files.cjs](../test_gui_files.cjs), [test_gui_validation_feedback.cjs](../test_gui_validation_feedback.cjs) | Exact headers, sheet/row reread, CSV separators, retained configuration, explicit model save, JSON round trip, collisions, superseded responses, Italian/English month-name dates read identically in either interface language, and separate negative expenses imported for the current import only with template saving disabled and explained |
| Imported categories | [test_gui_files.cjs](../test_gui_files.cjs) | Transient proposals, individual/group/rule precedence and creation only in the import transaction |
| Batch deletion and provenance | [test_gui_files.cjs](../test_gui_files.cjs), [test_gui_accounting.cjs](../test_gui_accounting.cjs) | Edited versus remaining rows, external counterparts, affected plans, second consent, genuine diagnostics and literal source metadata |
| Export | [test_gui_files.cjs](../test_gui_files.cjs) | Full filtered XLSX, file bytes, rejected delivery and no claim that an uncertain download changed data |
| Backup and restore | [test_gui_files.cjs](../test_gui_files.cjs) | Real plain/encrypted archives, source hash unchanged, independent restored SQL, new profile only, explicit choice/consent, wrong key and automatic backups disabled after restore |
| File failures and races | [test_gui_files.cjs](../test_gui_files.cjs) | Invalid files, stale slots, concurrent requests, a refused second launch, missing replies, late revoked responses, no partial write and no automatic retry |
| Automatic backup notices | [test_gui_auto_backup_notices.cjs](../test_gui_auto_backup_notices.cjs) | Confirmed versus uncertain outcomes, destination guidance, exact path limits, no changed files on refusal and contextual notices |
| Journal maintenance | [test_gui_journal_maintenance.cjs](../test_gui_journal_maintenance.cjs) | Explicit consent, native validation, reported outcomes and labelled response-only fault injection |

## Profiles, accessibility and presentation

| Responsibility | Test file | Preserved checks |
| --- | --- | --- |
| Field naming and descriptions | [test_gui_field_validation.cjs](../test_gui_field_validation.cjs) | Three tests cover stable opening-date and shared caption names, author-supplied names, description restoration, first-error focus and mapping-error cleanup; accessibility-tree observations do not establish spoken output |
| Password policy | [test_gui_profiles.cjs](../test_gui_profiles.cjs) | Independent engine/browser corpus, frozen Unicode ranges, NFC/code-point boundaries, order of reasons, informative strength and no unconfirmed transport |
| Profile access and exit | [test_gui_profiles.cjs](../test_gui_profiles.cjs) | Missing references, launch fragment removal before authentication, malformed codes, trusted activity, context-loss consent, independent drafts and one real shutdown |
| Recovery sheets | [test_gui_profiles.cjs](../test_gui_profiles.cjs), [test_gui_accessible_layout.cjs](../test_gui_accessible_layout.cjs) | Create/protect/password-change consumers, password opt-in, print-only sheet, named voluntary region, synchronous cleanup and late-close isolation |
| Profile layout and consequences | [test_gui_profile_and_recovery.cjs](../test_gui_profile_and_recovery.cjs) | Real product deletion, zero-balance use, opening consent, accessible errors, focus return, recovery layout, concurrent-change effects, empty states in both languages and the System language default |
| Avatar PNG | [test_gui_avatar_png.cjs](../test_gui_avatar_png.cjs) | Keyboard chooser, explicit square crop without upscaling, 512px output maximum, independent decoded pixels, EXIF orientation, metadata removal, limits and late-decode races |
| Avatar removal | [test_gui_avatar_remove.cjs](../test_gui_avatar_remove.cjs) | Creation/settings entry points, cancellation, real persistence, initials, URL release, closed-editor races, busy refusal and native revocation |
| Visual accessibility | [test_gui_visual_accessibility.cjs](../test_gui_visual_accessibility.cjs) | Pixel contrast, current-step shape, annual total at 1440px, untruncated filters, text spacing, keyboard focus and diagnostic failures |
| Control accessibility | [test_gui_controls_accessibility.cjs](../test_gui_controls_accessibility.cjs) | Target size/spacing, click alternatives to drag, named product menus, decorative logo, theme indicators and password/backup guidance |
| Large tables | [test_gui_large_tables_accessibility.cjs](../test_gui_large_tables_accessibility.cjs) | 50,000 presentation rows, exact selected/exported sets, cache invalidation, same-task search/action, product index changes, sorting and persistent tooltips |
| Column sizing | [test_gui_table_resizing.cjs](../test_gui_table_resizing.cjs) | Three resizable columns sharing a fixed budget (drag, keys, numeric, Fit, capped fit, viewport round trip) with fixed-column geometry, disjoint sort/divider/context controls, three-paragraph modal, full-filter fit, measured heading/content minima, compact balanced Actions, Edit hover on highlighted rows, deduction badge, equal default shares, actual-boundary dividers, centred actions/status, no reset controls, clipped-value disclosure, text spacing/forced colours, independent session widths, selection/totals, 50,000 rows, reload, XLSX physical positions and 320 px IT/EN themes |
| Adaptive sticky controls | [test_gui_sticky_controls.cjs](../test_gui_sticky_controls.cjs) | Natural page scrolling, action pinning and measured-fit real headers, horizontal-overflow fallback and return after sizing/viewport/zoom, forecast checkbox state and focus during compaction, stable card positions, resize/fit dialog, selection, pagination, filtering, date/export feedback, reduced motion, 320 px/short-window/200% CSS-zoom access and directly reviewable screenshots. A focused two-theme down/up regression checks top spacing and removes the outgoing decorative layer before it can obscure the forecast context |
| Native movement printing | [test_gui_printing.cjs](../test_gui_printing.cjs) | Complete all/filtered sets across pagination, independent export order, exact signed values and engine totals, Unicode/untrusted text, empty sets, invalid dates, native print invocation, temporary-document cleanup, delayed profile teardown, focus, IT/EN themes, compact action targets and preserved sticky spacing; in-memory multi-page print-compositor checks retain no financial document |
| Movements combined view | [test_gui_combined_view.cjs](../test_gui_combined_view.cjs) | Off by default, pending plans only (matched and expired excluded), every actual row across pages, summary count and income and net expense totals over the whole filtered result of actual and planned rows (planned income and transfers, one, many and no plans, any page), tax deductions actual-only, the same row hover and focus highlight in both themes, shared filters, deductions-only exclusion, stable date order and sorting, no state read or write when viewing, volatile state across views, Dashboard and reload, identifiers shared by a movement and a plan in edit, delete, bulk preview, export and print, planned transfer consent and whole-pair deletion from Movements and Dashboard |
| Table sorting | [test_gui_table_sorting.cjs](../test_gui_table_sorting.cjs) | Real header pointer/keyboard activation, complete signed/date/text orders and stable ties across pages, separate planned order, missing category semantics, identity selection, filtered XLSX membership/order, invalid-date export refusal, edits, debounced search, profile teardown and 320 px IT/EN light/dark focus |
| Compact and forced-colour layout | [test_gui_accessible_layout.cjs](../test_gui_accessible_layout.cjs) | Four-view navigation, 320px reflow, short modal scrolling, native controls, distinguishable charts, reachable actions and intrinsic badge widths |
| CSS and typography | [test_gui_css_palette.cjs](../test_gui_css_palette.cjs), [test_gui_typography.cjs](../test_gui_typography.cjs) | Actual colours, necessary borders, font fallback, logo, numeric geometry, column resize and pointer alternatives |
| Modal lifecycle | [test_gui_modal_transitions.cjs](../test_gui_modal_transitions.cjs) | Native backdrop/inertness, no rendered hidden parents, Back, shared focus return, retained drafts, reduced motion and immediate security teardown |
| Notifications | [test_gui_notifications.cjs](../test_gui_notifications.cjs) | Contextual errors replaced in place and removed with their context, lasting outcomes kept, persistent essential outcomes, no empty notice, individual dismissal, coexistence, live announcements, language metadata and authority boundaries |
| Editor boundaries | [test_gui_editor_boundaries.cjs](../test_gui_editor_boundaries.cjs) | Goals, rounded zero, Unicode names, conflicts, exact model headers, transfer edits, timestamps, crop pixels, cancellation and revocation |
| Interface workflows | [test_gui_preview.cjs](../test_gui_preview.cjs) | Profile geometry, avatar sizes, menus, calendar, form order, product exclusion, planned-row pointer/keyboard focus and CSS zoom |
| Language extension | [test_gui_language_extension.cjs](../test_gui_language_extension.cjs) | Two-file isolated extension, registered languages only, locale conventions, currency separators, exact amounts/dates, keypad injection, XLSX labels and language-independent import |
| About and updates | [test_gui_about_updates.cjs](../test_gui_about_updates.cjs) | Profile-menu order, About facts and identity-block order, served logo bytes, offline licences (full text, 640 px dialogs, 10 px gaps, chevrons, keyboard, plain hyphens, 320 px reflow), the configured donation link, synthetic update states (not configured, unreachable with Retry, current, available), plain-text notes, verified portable download, installer consent, manual-update guidance for an installation for all users (no download or hand-over), the automatic-check preference and its once-a-day notice, focus return and no remote request |

## Evidence boundaries

`test_gui_infrastructure.cjs` checks explicit runner completeness, web-source provenance and owned-resource cleanup
with isolated boundary failures. Negative cases include context/page acquisition, view/browser closure and backup
visit/close failures. No production browser or engine is started by those injections. Partial suite observations and
cleanup status are separate records; neither represents a completed suite PASS after a failure.

Component motion uses `motion.cjs` rather than document-wide animation promises. Modal tests cover a relevant
finite transition alongside perpetual, paused and scroll-driven effects, plus actual cancellation by page closure.
Infrastructure tests cover failed or pending cleanup and both evidence-write failure directions. Native supervisor
checks cover positive and empty selections, forced collection with partial evidence and an unrelated sentinel.
The supervisor also records the exact source inventory and selected filter before any browser or engine starts.

Visual provenance format 2 includes all web files and the executing test entry point, plus listed GUI prerequisites.
Historical visual approvals remain evidence of their original sources, not approvals of the new format or the full engine.

Unit tests in `test_frontend.cjs`, `test_i18n.cjs`, `test_theme.cjs` and `test_engine_*.cjs` check native
presentation, mapping and transport contracts. They do not prove a financial write. Browser workflows check
real operations with independent SQL or file oracles. Unexpected JavaScript, CSP and localisation failures
remain failures; an injected transport failure is accepted only for the specific intercepted request.

Actual movement dates use the engine's civil day. A browser-local day or mutable fixture revision never
authorises a write. Recovery sheets remain ephemeral. Restore always creates a new profile; removing
protection, recovering historical passwords and copying multiple profiles are not supported workflows.

Headless viewport, CSS zoom, protocol touch/keypad events and print emulation do not prove physical touch,
keyboard, printer or screen-reader behaviour. Those checks and the qualified scope belong in
[ACCESSIBILITY.md](../../docs/ACCESSIBILITY.md) and [KNOWN-LIMITATIONS.md](../../docs/KNOWN-LIMITATIONS.md).
