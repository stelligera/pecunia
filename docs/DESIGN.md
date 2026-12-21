# Interface design

This document describes Pecunia's browser interface: its screens and flows, visual system, components,
localisation and the rules that keep the interface consistent with the engine. It is written for developers who
change files in `web/`. Accessibility requirements are in [ACCESSIBILITY.md](ACCESSIBILITY.md); module
responsibilities are summarised in [ARCHITECTURE.md](ARCHITECTURE.md).

## Principles

- **The engine decides.** Balances, totals, classifications, projections, duplicates and validation of financial
  data come from the engine. The interface displays them, collects explicit choices and sends commands. After a
  confirmed write it rereads the state; it never updates figures optimistically.
- **Explicit consent.** Destructive or uncertain actions (deleting, importing possible duplicates, accepting
  differences, replacing a model) need a visible confirmation that names what will happen.
- **Native first.** HTML elements (`<dialog>`, `<input type="date">`, `<select>`), CSS and browser APIs (`Intl`,
  `BigInt`, `fetch`) are used before any custom mechanism. There is no framework, bundler or build step.
- **Separate layers.** Markup in `index.html`, visual rules in the style sheets of `css/`, behaviour in ES modules.
  Untrusted text is inserted with `textContent` or DOM APIs only.

## Screens and navigation

```mermaid
stateDiagram-v2
  accTitle: Access flow
  accDescr: At start the interface reads the profile list. With no profile it offers creation. With one unprotected profile it opens it. With one protected profile it asks for the password. With several profiles it shows the choice. An open profile shows the four main views. An inactivity lock returns to the password, and closing the application shows the stopped page.
  [*] --> Bootstrap
  Bootstrap --> Create: no profiles
  Bootstrap --> Opened: one unprotected profile
  Bootstrap --> Password: one protected profile
  Bootstrap --> Choose: several profiles
  Choose --> Password: protected profile chosen
  Choose --> Opened: unprotected profile chosen
  Create --> Opened
  Password --> Opened: correct password
  Opened --> Password: inactivity lock
  Opened --> Stopped: application closed
  Stopped --> [*]
```

An open profile shows four views, reached from the sidebar: Dashboard, Transactions, Import and Settings. Each
view has one internal name used three ways: the address fragment (`#dashboard`), the element id (`#view-dashboard`)
and the `data-view` value of its navigation button. The fragment is also remembered for the current browser tab, so
these names are part of the interface contract and do not change with the display language.
Only the four canonical English fragments are recognised. An unrecognised fragment falls back to Dashboard;
navigation replaces the current history entry and remembers the canonical route for session restoration.

In the lateral layout (above 800 CSS px), a separate button below the footer credits or information icon collapses
the sidebar to 64 CSS px. It sits 10 CSS px above the sidebar's bottom edge. Horizontally its centre keeps the same
distance from the sidebar's right edge in both widths: in the compact sidebar this is the centre line of the icon
column, so the button stays aligned with the navigation icons. Its transparent hover
changes only the icon colour to the existing green accent; the keyboard focus outline remains. Footer elements
stay in normal flex flow, so short sidebars scroll rather than overlapping credits, navigation or controls.
The main Grid column recovers the released space without changing the document's vertical scrolling. The
sidebar starts expanded. The global boolean `sidebar_collapsed` persists through the existing preference service,
including an application restart on a different loopback port. A missing or invalid saved value means expanded.
Only confirmed saves change the layout; a failed or uncertain save shows an alert and reconciles the stored
state without claiming success. Preference requests update only their supplied fields under the manager lock,
so changing the sidebar preserves theme, language and update-check preferences.

Collapsed navigation keeps its original controls, accessible names, transaction count and current-page state.
The count is visually hidden only in the collapsed layout and remains part of its button's accessible name.
A short underline marks the current icon without a left-side stripe or colour alone. In forced colours, which
remove the current item's background, the expanded sidebar underlines the current item's name in the same way.
Section labels appear in
native top-layer tooltips on hover and keyboard focus, remain hoverable, and dismiss with Escape. Their colours,
typography and padding share the existing password-help tooltip presentation; placement remains appropriate to
the sidebar. Information and licence opens the original footer as a native
popover, preserving version, copyright and the licence link. At 800 CSS px and below, the existing responsive
navigation and footer return, with no collapse control or change to the saved desktop preference. Focus moves
to the logo if a breakpoint hides its control. Returning to the lateral layout restores the desktop choice.
Column resizing is immediate: interpolating widths would repeatedly change table and sticky geometry. There is
no sidebar layout animation, including with reduced motion.

| View | Element | Content |
| --- | --- | --- |
| Dashboard | `#view-dashboard` | Balances by product and group, annual flows with actual and scenario, monthly charts, savings goals, category report, upcoming planned movements |
| Transactions | `#view-transactions` | Filtered and paginated movement list, editors for income, expense and transfers, selection, deletion preview, XLSX export |
| Import | `#view-import` | Upload, inspection, column mapping, preview with duplicate classes and suggestions, confirmation, import history |
| Settings | `#view-settings` | Profile (name, avatar, password, inactivity lock, backups, deletion), products and groups, categories, rules, import models, theme and language |

- The header shows the profile avatar and name with actions to switch or edit the profile, the year selector and the
  global balance. Theme and language are global preferences, available before a profile is unlocked.
- The profile menu lists, in order: Switch profile, Edit, a separator, Check for updates, About Pecunia and Exit
  Pecunia. Choosing an entry closes the menu; a dialog opened from it returns focus to the avatar.
- **About Pecunia** shows, in order: a centred vertical identity block with the original 64 px logo above four
  centred lines (name, the version from `APP_VERSION` with "Portable" only for a portable copy,
  "© 2026 Flactarus · stelligera.eu" (the fixed project website opens only on activation), then the local EU flag with "Made in
  EU"); a separator; the licence section (GNU GPLv3+ badge, the licence summary and buttons that open Pecunia's
  licence and the third-party notices as local plain text in medium child dialogs, 640 px at most); a separator; the support section, whose donation button appears only when
  `project.DONATION_URL` is configured; and the Close button. The facts come from the start-up data, so opening it
  calls no route. The identity has a 5 px logo-to-name gap; section headings, paragraphs, badges and actions are
  centred. The footer keeps Close on the right. Its localised heading remains accessible but is visually hidden;
  the close control remains visible.
  The third-party notices are native expandable entries 10 px apart, each with a decorative
  chevron that points right when closed and down when open; titles use a plain hyphen.
- **Check for updates** retains its context and heading, followed by the original 64 px logo on the left and
  "Pecunia" with the current and latest versions on the right, in a two-column grid: muted labels in the first
  column, values in ink at semibold weight in the second, so both rows read the same way and line up whatever their
  length, 8 px apart (one column below 600 px). Values come from the engine: a failed check
  shows "Non verificabile" in Italian ("Unable to verify" in English); a current check shows "Già aggiornata" ("Up to
  date") only after a valid answer that Pecunia is current, never for a failed, pending or unconfigured check, without
  inventing a latest version. A valid
  `published_at` adds its UTC calendar date in parentheses beside the version number, formatted with Pecunia's
  locale; the date keeps normal weight. Missing or invalid dates are omitted, never inferred from another value.
  The dialog checks at once and announces one state through `role="status"`: checking (the shared loading bar under
  the identity; the words appear once, in the latest-version line, and the headline is announced only), up to
  date (only after a valid answer), new version (version, release notes as plain text in English and a link to the
  full changelog) or unable to check (the cause, and Retry when a retry can help). A portable copy offers "Download
  update", which delivers the verified ZIP through the browser download with extraction instructions. An installed
  copy offers "Update Pecunia", which asks for explicit consent and then closes Pecunia through the ordinary exit;
  an installation for all users instead shows, in an information box, how to update it from the release page.
  A pending check may return immediately to another tab; the dialog polls its existing status without starting
  another check. Closing the dialog remains available and does not cancel the shared check. Explicit download
  cancellation completes only after its network work has stopped.
  The checkbox "Check for updates automatically" (off by default) is saved at once and does not depend on the
  profile. It closes the content, before the footer, 24 px (`--section-gap`) below the block above it; its
  explanation follows in the shared information box and describes the checkbox. Only the footer has a separator.
  Content groups are
  15 px apart, with 25 px between the version identity and changelog; changelog/action contents are 10 px apart.
  Release notes retain plain text and monospace,
  shrink for short notes and scroll after six lines.
  Changelog and retry actions fill the content width. The installation warning states that all tabs will close,
  profiles will be preserved and unconfirmed changes will be lost. Pending-draft confirmation remains unchanged.
  An automatic check found a new version shows one information notification per tab. See
  [UPDATES.md](UPDATES.md).
- The sidebar footer shows the product name and version (`APP_VERSION`).
- Planned movements live in the dashboard panel "Upcoming income and expenses"; they use the same editor as actual movements. Its
  table names the description column "Description", as the Movements table does.
- Dashboard summary cards share a wrapping flex row. Their intrinsic monetary width moves cards to another row
  before breaking an amount; the minimum is capped by the available width. At main widths up to 640 px each card
  has its own row. Compact cards use a wrapping label/amount row and a full-width caption, so an amount can take
  its own line. Product balance cards likewise wrap according to their monetary content; names and metadata wrap
  within the resulting card. The deduction summary wraps its amount independently of the caption and action.
  These three presentations keep the complete `money()` result. Only when necessary, optional line breaks after
  existing digit groups or currency spacing keep the sign prefix and decimal tail intact, without smaller text,
  ellipses or horizontal page scrolling. Financial tables retain local horizontal scrolling.
- Savings-goal headings wrap within the component's actual width. Language and parameter spans flow as ordinary
  text, including valid names of 80 characters without spaces. The status can wrap onto another line; icons,
  complete names, typography, carousel controls and transitions remain available.
- The "Include planned movements" row is always as tall as its forecast badge, so checking it moves nothing below;
  in a narrow window the badge may wrap to a line of its own. The notices about the forecast and about movements to
  classify concern the whole Dashboard: they come first below the controls, in that order and outside the pinned
  bar, spaced like the other blocks (`--section-gap`); a hidden notice leaves no space.
- The Import screen uses the same main area as the other screens: its panel is as wide as the content
  (`--content-max-width`) and uses the shared panel padding. Product and model share a row when two columns of at
  least 20rem fit, otherwise they stack; the destination note stays below the product and states the destination, the
  profile's currency (from the open profile, never a fixed value) and that the file's categories are kept: one line
  when the product's column is wide enough, each fact wrapping whole to the next line otherwise. When the file
  cannot decide an import setting left on "Automatic" (date order, separator, decimal separator, header row) or the
  sheet, the engine names it and the reason is shown under that control by the shared field validation, without
  the page's generic notice; another value of the control removes it. The same holds when a saved model with an
  automatic header row is applied, from the file or the model picker: a setting it cannot decide for this file is
  shown under that control, and only its headers not found are reported as missing columns. The automatic date
  format is labelled "Automatic" alone: the engine prefers no order (it takes day/month only when both orders give
  the same days). An unusable header row is reported in a box between
  the section's introduction and the sheet, header row and separator controls it concerns, never in the page's
  shared notice. The column-matching fields
  form a grid of as many 14rem columns as fit, in the document order Date, Income, Expenses, Description, Category,
  Amount, Notes, Currency, so a hidden field leaves no hole: Date, Description, Category, Amount, Notes, Currency
  with one signed column, Date, Income, Expenses, Description, Category, Notes, Currency with separate columns (the
  model editor keeps its own order); the fields of a row line up at the top, a reason under one control lengthens
  only that field; the sheet,
  header row and CSV separator group and the amount-format group use intrinsic Grid columns and show only the
  controls of the file's format. Each field shares caption, control and reason tracks with its row, so a multiline
  caption or error does not displace Read columns again from the control row. The action occupies its own group
  after the fields when there is insufficient width. DOM and keyboard order stay unchanged. The model name field
  grows to about 80 characters with its save button beside it. One field gap
  (16 px) separates the fields of every group. The file sample (on the import screen and in the model editor) is
  drawn like the Movements table: the same heading and cell padding tokens, row dividers, heading divider and width
  button, and the same resizing interaction (see the tables section). It keeps its fixed layout across the whole width, the file's own row and column
  order and its raw values, without sorting or paging. Its title sits above the box, the heading row stays pinned
  inside it, and the box shows the heading and at most seven whole rows: one line of text per row, so the height is
  computed from the padding tokens and `1lh`, and follows text enlargement; a shorter file gives a shorter box.
  The existing table resize observation also measures the horizontal scrollbar's actual block space from unscaled
  offset/client dimensions minus borders. Only these two source samples add that space to their maximum height.
  Overlay scrollbars add zero; no platform size is assumed. Coalesced frame updates skip hidden regions and
  unchanged values, then remeasure when the region becomes visible or the table changes. A
  column width the user sets is kept exactly, even when the columns together become narrower than the box: then an
  empty generated cell without a width ends each row and alone takes the space left, so the heading band and the
  row dividers still reach the box's edge (it is layout only, not a column, and absent from the accessibility
  tree); wider columns make the box scroll sideways. The
  smallest width, which the width dialog states, is the heading's own padding (the room of the width button and
  divider). The last column has no divider line on the table's edge, and its divider target is half as wide so it never
  covers the width button. Fit sizes a column to the widest text of its heading and sample rows (the sample is the
  part of the file that was read, never the whole file). A new sample starts again from the full width. The title and
  the box are one container: when a read finds no usable columns, the first read of a file as much as a reread, the
  heading row is empty and neither the title nor an empty box is shown. The review table keeps its seven-row height.
- The import review is a column of blocks (destination, counts, file warnings, row problems, the information note,
  the table with its toolbar, the footer) with `--section-gap` above each shown block and no bottom margins, so the
  distance between any two shown blocks is the token, whichever messages are present; the toolbar keeps its own
  short distance to the table it controls.
- In the import review, file warnings (encoding, separator, the missing currency column that asks for the consent
  below) and row problems are separate boxes. The row problem box (`danger`) states the engine's count of rows that
  will not be imported and the number of problems found (one row can have several, even two on the same field),
  then lists the source rows in ascending order, one item per reported problem: the field, with the label of its
  mapping control, and the reason for the engine's problem code (`ISSUE_PROBLEM_KEYS` in `imports.js`, one text per
  meaning). A field the interface does not know is called "values" and a code it does not know shows "check the
  field", never the raw code. Nothing is merged or inferred. A long list scrolls inside the box (at most 240 px or
  half the window) as a labelled region reachable with the keyboard. The preview count cards are spaced by `--panel-gap`, the
  review footer buttons by `--action-gap`.
- The consent that amounts without a currency are in the profile's currency is one checkbox in the review footer,
  beside Confirm import (above it when the row is too narrow; its text wraps), before the button in reading and
  keyboard order. It is shown only in the review step and only when the engine reports the missing currency column,
  and it is never ticked in advance. Leaving or invalidating the review (back to the file, a new file, a changed
  setting, a completed import) unticks it, so consent given for one review is never reused for another; a failed
  commit keeps the review and its consent as they are. The commit and the engine still refuse an import without it.
- The review table speaks the Movements table's language: the same heading and cell padding tokens and dividers,
  amounts right-aligned, and the shared column resizing of Description/original category, Product and Category
  (Save, Date, Type, Amount and Review are fixed). It has no sorting and keeps the file's order, its 50-row pages,
  its selection checkboxes and category lists (which follow their column's width) and its seven-row height. Its
  text wraps inside a column instead of being cut. Widths last for the session, as in Movements.
- Transaction deletion previews reuse the import-batch deletion table and aligned native balance and total deltas.
  Selection, surviving counterparts, affected plans and the unticked deletion consent retain their existing meaning.
  The named, focusable table scrolls with native keyboard controls. Sections are 20 px apart, with 25 px before
  the balance summary; expired affected plans show "Needs review" with the shared warning badge.
- The tables of these accounting dialogs (movements removed and counterparts kept by a movements or import
  deletion, and the two sides of a transfer being unlinked) share one presentation: the table heading height token,
  the compact sample cells and dividers, the description wrapping, amounts on the right and sideways scrolling inside
  their own focusable region. A kept or unlinked row's date is its row header. A table under a heading that already
  names it keeps its caption for assistive technologies only. Only the deletion list keeps its height limit (seven
  rows on wide screens) and sticky heading; no dialog table sorts, resizes or pages.
- "Unlink transfer" is a large dialog: the introduction, a table of both sides (date, description, product, the type
  each side becomes, amount), one sentence on the restored categories, the unchanged balances in an information box,
  then the consent and the footer. Its texts, consent and engine call are unchanged.
- The recovery sheet ends with the shared dialog footer: Back on the left closes the sheet by the same path as the
  close button and Escape (the password shown is cleared and the dialog or page it was opened from gets its focus
  back), Print on the right. Neither is printed.
- Category names in the Dashboard spending chart are native links to Transactions. Hover and keyboard focus
  underline them; collapsed categories are hidden from keyboard navigation. Activation focuses the category filter.
  The accepted report supplies the category identity, full calendar month or year and product group scope.
  Navigation clears other filters, pending search, pagination and bulk selection. It selects actual expenses,
  including future-dated entries within that period. The null category uses the uncategorised filter; a real
  category with the same displayed name remains distinct. Forecast charts retain their scenario amounts and
  their links check **Include planned transactions** in Transactions, so the destination lists the same pending
  plans, including for a category that contains forecasts alone; without the forecast the option is unchecked.
- Transactions offers **Include planned transactions** as the first check box of the table toolbar. Unchecked by
  default and volatile (kept across views and Reset filters, cleared at profile close or change), it merges the
  plans whose engine status is `pending` into the same table: newest day first, actual rows before plans on one day.
  Plan rows keep the actual columns, add the existing info status badge with the text Planned and a tooltip, have
  no bulk checkbox and use `data-plan-edit`/`data-plan-delete`, never the actual row attributes, because a plan and a
  movement can share an identifier. The summary above the table covers the whole filtered result: its count and its
  income and net expense totals add the listed plans by the actual-movement rules (`filteredTotals`), and the count
  states how many are planned; tax deductions stay actual-only. Balances, bulk actions, export and print remain
  actual-only. The note above the filters states this. Plan rows share the actual rows' hover and focus highlight.
- The Transactions product selector supports all products, a named group, ungrouped products and a single product.
  Product, group and category choices use native identities. Refresh uses current membership and names.
  An unavailable selection remains explicit and returns no rows until the user changes or resets it.
  Profile teardown clears the selection. Totals, export and bulk actions use the same filtered rows across all pages.
  The fiscal Dashboard action resets to all products and retains its full calendar period.
- Restoring a backup always creates a new profile; there is no replace or merge.
- Until the first start completes, a static start screen (`#startup-notice` in `index.html`) covers the page: the
  Pecunia logo with an indeterminate loading bar below it, centred in the window, without visible text. Its bilingual
  text ("Pecunia is starting.") is read by assistive technologies and shown when the style sheets are
  missing; the bar is hidden from them. It needs no script, catalogue or font and disappears when the interface
  shows a usable state, or when an already detected start failure shows its own message. There is no timer, minimum
  duration or automatic reload. Before the theme is known it uses the light palette; in forced colours the logo is
  a silhouette in the system text colour. When the start takes more than 15 seconds, a bilingual hint ("Starting is
  taking longer than expected. If the wait continues, try reloading the page.") appears below the bar, without
  motion and without moving the logo or the bar; a CSS animation delay reveals it, so normal starts never show it
  and nothing in the start changes. It is in both languages because no language is known reliably before the
  catalogues load. Before it is shown it is outside the accessibility tree, so the reload advice is offered once,
  only by the hint. Screen readers can read it once shown, but it is not announced (no script, no live region).
  Without style sheets it is shown at once, after the status. It is a
  usability aid, not a remedy for a start that does not complete.

## Visual system

| Element | Choice |
| --- | --- |
| Typefaces | Literata (titles, wordmark) and Inter (text, controls, tables, charts), local variable WOFF2 files, `font-display: swap` |
| Base sizes | Body 13 px, section 15 px, small 11.5 px, chart 11 px; page titles Literata 36 px (32 px on compact screens), dialog titles 24 px |
| Colour | Semantic custom properties in `css/foundation.css` (`--ink`, `--paper`, `--surface`, `--green`, `--red`, roles for controls, tables and notices); separate light and dark values |
| Themes | System, light, dark; `theme.js` applies the choice instantly through `data-theme`, finishing native colour transitions before the next paint |
| Icons | Remix Icon 4.6.0 SVG files served locally (Apache-2.0) |
| Logo | Two original Pecunia SVG files for light and dark themes, 38 by 38 CSS pixels, decorative (empty alternative text); the wordmark is "Pecunia" |
| Amounts | Tabular numerals; negative values carry a sign, not only colour |

Licences and checksums of fonts and icons are listed in [`licenses/README.md`](../licenses/README.md).

Layout adapts with CSS media queries from wide desktop screens to narrow windows of 320 CSS pixels, the narrowest
width that is qualified, and supports browser zoom up to 400 %. Below 320 CSS px no rule stops applying: the
compact layout continues and adapts as far as the content allows, without a minimum page width. One CSS grid, the
application shell, holds the sidebar column and the main area; the sidebar width is a single custom property
(240 CSS px, 205 above 800 and up to 1150). The main area is centred in the space beside the sidebar; its content
is at most `--content-max-width` wide, and it owns the page's side and end space (`--page-padding-*`). The page itself scrolls
vertically; the sidebar stays in view and scrolls on its own only when a short window cannot show all of it. At
800 CSS px and below the sidebar becomes the first row and scrolls away with the page. Locking hides the whole
shell. Under `forced-colors: active` the system palette is used; under
`prefers-reduced-motion: reduce` transitions are removed. Printing shows only the recovery sheet or the movement
print document (see [SECURITY-MODEL.md](SECURITY-MODEL.md)).

The visual rules are six plain CSS files in `web/css/`, linked by `index.html` in this order, which is also their
cascade order: a later sheet wins over an earlier one at equal specificity. There is no `@layer`, import or build
step.

| Sheet | Rules it holds |
| --- | --- |
| `foundation.css` | Local fonts, spacing and colour tokens, light and dark palettes, element defaults, document-wide states |
| `layout.css` | Application shell, sidebar, main area, page headers, sticky Dashboard and Movements regions, start screen, lock |
| `components.css` | Shared buttons, fields, date pickers, message boxes, toast, loading bars, tooltips, panels, the dialog shell and its transitions |
| `tables.css` | Data tables, sorting, column resizing, cell text, pagination and the table regions of each screen |
| `screens.css` | Rules of one screen or dialog only: Dashboard, Movements, Import, Settings, profiles, About and updates |
| `print.css` | Movement print document, recovery sheet and print media rules |

A rule goes in the sheet of the element it styles; a responsive or conditional rule stays in the same sheet as the
rule it changes. Moving a rule to another sheet can change which rule wins, so compare the computed styles of the
affected states before and after.

Conventions the sheets follow:

- **Conditions** use range syntax with inclusive bounds: `@media (width <= 800px)`, `(width >= 1500px)`,
  `(width > 1150px)` and, for the compact groups, `screen and (width <= 600px)`. Container queries use the same
  form, for example `@container products-panel (width <= 600px)`; `main` is the container named `page`.
- **Tokens.** One `:root` rule holds the scales shared by both themes (page and panel spacing, panel and control
  corners, action gaps, table cell padding, dialog spacing, type sizes, button and settings-section geometry); the
  responsive values of the spacing tokens follow it in one block, and [DESIGN-TOKENS.md](DESIGN-TOKENS.md) explains
  how to change them. A value becomes a token only when several rules share its meaning; a value used by one
  component stays in that component's rule. Fields, selects and ordinary buttons share one corner radius; action
  bars share one gap. On the Dashboard `--section-gap` separates blocks and `--panel-gap` the cards or panels inside
  one block, in either direction; between two blocks only one of them declares the vertical space, because adjacent
  margins collapse to the larger value and a second margin would override a smaller token. The pinned Dashboard and
  Movements bars share `--sticky-bar-padding-block`; the pinned positions below them are measured, not offset.
  Shared properties have one semantic name each, even when two of them hold the same number, so that a future
  appearance setting could change one property without moving another; no such setting exists yet. Every colour token has its light value in the light palette, and
  `:root[data-theme="dark"]` overrides the roles it designs. Literal colours remain only where they must not follow
  the theme: print output, and the avatar's default white initials and its dark camera overlay.
- **Where messages go.** A message sits as close as possible to what it is about, with the right accessible role:
  a field's error by the field, an error of related controls in their section, a dialog's error in the dialog, a
  page's error in the page, a truly global error in the global notice, and the confirmation of a completed operation
  in a notification when that suits it. Summaries and focus moves that lead to a message out of view remain allowed.
  A field's error is plain text right under its control, in the error colour, without a box, background or icon:
  the shared field validation (`showFieldValidation`) adds it as `role="alert"`, the control gets `aria-invalid` and
  is described by it (`aria-describedby`, keeping any description it already had), and it goes when the problem is
  corrected; it takes space only while it is shown. A nested label declares its caption with `data-field-caption`;
  shared validation temporarily names the control from that caption so the error stays a description. Existing
  `aria-label` and `aria-labelledby` names are preserved. Cleanup removes only the caption reference validation
  installed; import validation does not own a second naming policy. Native label click behaviour remains intact.
  An error of several related controls stays a message box in their
  section. On the import screen (and in the model editor's matching) a check shows every problem known before the
  engine reads the file at once: each missing required column (date, description, and the amount or, in the
  separate-column modes, at least one of income and expense) and any value outside a field's native constraint.
  Each is shown under its control through the native custom validity (the validity is read, so no browser bubble
  appears), the control keeps its caption as its name, and focus goes to the first marked control in document
  order. "Income or expense" is shown once, under Income, and describes both controls. A correction removes only the
  marks it concerns; changing the amount indication removes the amount marks; a new check, file or model starts
  clean. A problem only the engine finds (an import setting it cannot decide) comes from its answer, one per
  request, under that control, and is removed when the control gets another value. A problem shown under a control
  is never repeated in a toast. Income and Expenses both carry the red asterisk, explained by a note under the
  fields ("select at least one of the two columns") that both describe; neither is `aria-required`.
  Rereading retains each chosen header exactly. If a column is missing, ambiguous or unusable, its selection remains
  visible and the next check names it under the affected field. The check includes the other headers in a saved
  Description or Currency mapping. A valid exact match on a later read resolves the selection. Choosing another
  column replaces the whole mapping for that field, and choosing Not present explicitly clears Currency. A lost
  currency header blocks preview before the missing-currency confirmation can be offered. Shared columns already
  present in a saved model remain selected. Other fields cannot take a column already in use.
  On the import screen the unusable header row and the "reread the columns" messages sit in a box above the sheet,
  header row and separator controls, before the file sample, whichever button found them. The engine cannot tell a
  wrong sheet from a wrong row, so for an unusable header row the sheet (when the file has sheets) and the header
  row are both marked (`aria-invalid`, red border) and described by the box, until the next read; from the preview
  or save button focus moves to the control to correct. While the header row is unusable that cause is the only message: the
  required-column messages, which the missing columns would cause, wait until the columns are read. A failed reread
  empties the sample, which is then hidden with its title, and blocks preview and save until a valid read; the
  column choices the user made stay.
- **Message boxes and notifications.** A permanent message box (`.notice` with `info`, `success`, `warning` or
  `danger`) shows the icon of its type before its content, the same icons as the notifications, centred on the
  first line however many lines or paragraphs follow; the box padding is the only space around the content. The icon
  is generated by CSS, decorative and never announced: the words carry the meaning, and icon shape and colour only
  repeat it. Boxes keep their semantics (`role="alert"` for dynamic errors, `role="status"` or none for static
  text) and their place in the page; notifications (toasts) keep their position, duration, close button, live
  announcement and life cycle. The two share the type colours, the icon size and the icon gap. A box without a type
  (a selection bar, an empty state) has no icon.
- **Loading bars.** Every loading or progress indicator is the native `<progress>` element, drawn as a thin rounded
  bar (`--loader-*`). A determinate bar fills to its value; an indeterminate one moves a segment across the track,
  or shows it still in the middle when reduced motion is requested. In forced colours the bar uses the system
  colours (Canvas, Highlight, CanvasText border). Chromium and WebKit draw the value with
  `::-webkit-progress-value`, Firefox with `::-moz-progress-bar`; the indeterminate segment is a background of the
  element itself in all of them.
- **Theme changes.** Global palette changes do not interpolate foregrounds and surfaces: intermediate colours can lose text contrast. The shared theme renderer finishes native colour transitions synchronously only when the effective theme changes. Ordinary hover and focus transitions retain their CSS timing, as do dialog opacity and transform motion. Nonselected light-sidebar hover uses the existing green foreground over the track surface; the selected state keeps its green tint.
- **Native controls.** The native file button (`::file-selector-button`) keeps its light system appearance in both
  themes through `color-scheme: light` on the button alone; the field, the file name and the dialog follow the
  theme. In option pickers, hover and keyboard focus use the neutral `--picker-hover` surface and the selected
  option the green `--picker-selected` tint with its check mark, also under the pointer. In the light palette the
  selected role uses `--green-light`; the dark role keeps its own tint. Keyboard focus retains its native indicator
  and control outline. Secondary icon buttons in
  table headings use `--muted` and the icon-button hover surface; sort indicators keep the heading text colour.
- **Specificity.** A selector is as specific as the elements it must tell apart, not more; no attribute or ancestor
  is added only to win. `[hidden]`, the lock of the application shell and print isolation use `!important`, so no
  layout rule can show what they hide.
- **Order that matters** is stated in a comment where it is not obvious, for example the two `.icon-button` rules in
  `components.css`. `.ui-icon` gives every icon its default size in `foundation.css`, so a single class in a later
  sheet sizes a particular icon.

## Components

### Dialogs

All editors, confirmations and wizards are native `<dialog>` elements shown modally.

The actual and planned movement editor shares the common fields and keeps each domain's write path. In creation,
a left-aligned native Planned transaction checkbox follows the introduction when planning is available. The opener sets
the initial mode. Changing mode keeps compatible common input, clears inapplicable values and announces any
selection that must be made again. Editing fixes the mode to the selected record. The actual footer stays sticky
when it fits, while the planned footer retains its narrow stacked actions. A pending save owns its opening and
cannot close or replace a later draft.

The opening balance amount field has a calculator button beside its value. It opens a separate dialog
with the manual start date as an editable default, a reference date and the end-of-day balance. The calculated
opening balance remains visible while the calculation details and the effects start in separate collapsed
sections. Opening the effects enables acknowledgement for the current result. Editing either date or the
reference balance clears the result and acknowledgement. Cancelling returns to the manual draft and focuses the calculator button. A completed
save returns to Settings. Manual changes use the separate effects confirmation.

- A dialog may open a child dialog; the parent is hidden, not closed, and is restored when the child closes.
- Opening and closing use a 180 ms CSS transition, removed when the user prefers reduced motion. A hidden step
  disappears immediately.
- Focus moves into the dialog on opening and returns to the control that opened it, or to its replacement after a
  reread.
- Closing for security reasons (lock, session loss) is immediate and clears sensitive content before anything else.
- Every dialog has a title (`aria-labelledby`) and a close button with an accessible name. The button sits 16 px
  from the dialog's outer top and end edges, placed on the dialog itself, whatever the heading, padding, text length or
  scrolling; the heading keeps its end clear of it.
- The heading stays put while the body scrolls. Once content has scrolled under it, it casts a soft shade like the
  pinned Dashboard and Movements bars, a little stronger and longer (`--dialog-header-shade`), as a box shadow over
  the body that moves nothing; at the top
  or in a body that does not scroll there is none. One capturing, passive scroll listener in `ui.js` serves every
  dialog: it sets `data-scrolled` on the heading from the body's `scrollTop`, writing only on a change (no timer,
  observer or per-dialog listener); forced colours and short windows (where the whole dialog scrolls) show none.
- The category matching dialog lists its groups as compact rows (`--dialog-space-15` above and below, the group's
  lines 5 px apart); the transfer matching dialog reports no unique match as a warning box.

### Notifications

One floating notification area shows feedback:

| Type | Duration |
| --- | --- |
| Success | 4 seconds |
| Information | 5 seconds |
| Warning | 8 seconds |
| Error | Until dismissed |

- Hovering or focusing a timed notification pauses it; each has a close button, which shows a 24 px surface, slightly
  darker than its notification's own colour, under the pointer; the button's 36 px target is unchanged (no surface in
  forced colours). A pertinent error is not replaced
  by lower-priority feedback.
- A write that was confirmed but whose reread failed shows a warning that stays until dismissed.
- Inside a modal dialog the notification is placed after the scroll area so it never covers the dialog's buttons.
- Notifications are not stored; there is no history.
- Errors that need action stay next to the field or in the dialog (`role="alert"`), not only in a notification.
- Each message has one place, by what it concerns: one field, a plain text under that control (`aria-invalid`,
  `aria-describedby`, no box, icon or background); several related controls, a box in their section; a dialog,
  inside the dialog; the page, in the page; something truly global, the shared notice; a completed operation, a
  toast where suitable. A message is shown in one place only: a field's reason is not repeated in a section box or
  the shared notice.
- A contextual error describes the current state of its field, page section or dialog. Repeating the same error
  there replaces it in place; retrying, correcting or closing that context removes it, without leaving a copy in a
  separate notice.
- A message box or notification takes the type of the actual outcome, not of its dialog: success (green, success
  icon) for an operation that completed, information for something that needed no action or is in progress, warning
  for an outcome that needs attention or is uncertain, error for an operation that failed. Database maintenance:
  completed is a success box, not needed an information box, running an information box, rejected an error,
  unverified outcomes a warning. Automatic backup at access: completed without warnings is a success, disabled or not
  due an information, an unconfirmed or unrecorded outcome or warnings a warning, a failure an error.
- An uncertain outcome (the operation may already have taken effect), the outcome of an independent operation such
  as the automatic backup at access, and a warning are kept as separate notices, each with its own close button,
  when their region is cleared or reused, and stay until dismissed. Changing view also keeps the message shown in
  the page's shared region.
- Lasting error outcomes are listed by catalogue key in `lastingOutcomeKeys` (`web/ui.js`). A new error message
  whose operation may already have taken effect must be added there; any other error is contextual and is
  replaced or removed with its context.

### Forms and tables

- Movements places Print transactions between Export to Excel and New transaction, using the local
  `printer-line` icon. The action group wraps within its grid column when needed, preserving visible targets
  and the measured sticky clearance. The print chooser reuses all/filtered export scope and date validation;
  printing never reads just the rendered page or bulk selection. A temporary safe-DOM document prints on A4
  landscape with only the table, repeated column headings and complete text. All columns share the available
  width equally through native fixed table layout, including numeric columns; long values wrap. No application
  title, scope, notes, summary, caption or footer is printed. Explanations stay in the chooser. Native browser
  headers/footers remain controlled by its own settings, without application overrides.
  Only engine-supplied row amounts are formatted. Native `window.print()` owns delivery/cancellation;
  return, error or profile teardown removes the document. Print CSS stays separate from recovery-sheet printing.

- Movements keeps natural vertical page scrolling, including filters, totals, checkboxes and pagination. At
  widths of at least 1000 CSS px, usable heights of at least 800 CSS px and main widths of at least 650 CSS px,
  only Export and New transaction stick at the top. The real table header sticks immediately below their measured
  height when the table fits. A size observer releases both overflow ancestors on fit: even unused overflow:auto
  would otherwise capture document-relative sticky positioning. When the table exceeds its local width, the
  original local horizontal scrollport returns and the real header scrolls vertically with the rows. Table and
  container observations cover column sizing, font measurements and viewport changes without synchronising scroll.
  Pinned actions have 15 px above and below their buttons (`--sticky-bar-padding-block`); the measured bar height
  places the header immediately beneath them. Its outer visible header cells use the panel's 11 px top radius in ordinary flow and square
  corners while the header itself is pinned. The existing observer mechanism detects this separate threshold
  through the stable action anchor and restores the radius on return. No scroll ancestor is clipped; collapsed
  borders, column widths, dividers and the ordinary flow slot stay unchanged.
- Dashboard also keeps natural document scrolling. When the main area's content is at least 1130 CSS px wide (the
  room of a 1500 px window without zoom; a container query on `main`, so CSS zoom and a narrower main count) and
  the usable-height guard holds, Grid aligns the greeting with the summary/period/actions. The blocks below the
  controls stay in one block-flow container, so their spacing is the same pinned or not. IntersectionObserver detects when the controls actually
  pin, using a stable flow reference. Only then they compact and hide the include-planned checkbox and its forecast
  badge; the checkbox value, listeners, the forecast and the outlined summary cards remain intact. A focused
  checkbox with visible (keyboard) focus stays visible, with its badge, until focus leaves it; focus left by a mouse
  click is not shown, so the pinned bar hides both at once (`:focus-visible`, no script, focus never moved). Scrolling
  up restores its normal appearance and selected value. An inert layout reserve prevents card jumps during
  compaction. Opaque theme surfaces and a subtle bottom gradient separate pinned controls from content.
  Pinned Dashboard and Movements controls have 15 px of top space, independently of their action gap. The gradient
  uses existing green tones in the light theme and a weaker paper tint in the dark theme. Its pseudo-element exists only while pinned,
  so an outgoing decorative layer cannot cover ordinary-flow text after returning to the top.
- Native document scroll padding uses measured action/header heights to keep restored focus clear. Small or
  short layouts and high CSS zoom release pinning; controls occupying over 40% of usable height also release it.
  Padding and font transitions last 180 ms and respect reduced motion. No header or focus target is duplicated,
  no scroll listener or scroll synchronisation is used, and other screens retain their existing layouts.
- `layout.js` decides the roomy state (`main[data-roomy-viewport]`) from the viewport after any CSS zoom, with the
  thresholds above as named constants. The `@media` conditions of `css/layout.css` repeat 1000 x 800 for the viewport
  the browser reports, which also keeps the pinned layout out of the browser's own print; change both sides together.
  The Dashboard's width condition is the container query above; its document scroll padding is set on `html`,
  which no container query reaches, so `layout.js` sets that clearance to 0 whenever the controls are not pinned.
  The pinned Movements backdrop spans the view with `100cqi` of `main`.

- Every control has a visible label. Invalid fields get `aria-invalid` and a described error.
- Ordinary controls (labelled single-line fields and lists, primary and secondary buttons) share one minimum height,
  `--control-min-height`, so a field and the button beside it line up; it is a minimum, so text enlargement still
  grows them. Compact buttons (`.small`: toolbars, pagination, table and pinned-bar actions) keep their own smaller
  height. Ordinary filters have no fixed height cap; the deduction copy action uses the ordinary minimum beside
  its field, keeping its single-column arrangement below 600 px.
- Dates use native date inputs bounded to the engine's range (1900-01-01 to 2199-12-31; a plan confirmation ends
  today). A click in the field leaves the keyboard to it; only the calendar button (or the browser's own shortcut)
  opens the picker. The field order follows the browser or system language. An incomplete, impossible or
  out-of-range day gets `validation.date_invalid` with the field's own range; a date filter shows it when focus
  leaves the field and is not applied meanwhile. Export does not open until both date filters are valid or empty.
- Large tables scroll inside their own region; import previews have resizable columns.
- Every resizable table (Movements, planned movements, the import review, the import file sample and the model
  editor's sample) shares
  one interaction (`bindColumnResize` and `columnWidthDialog` in `tables.js`): the width button opens the width
  dialog (by mouse, touch or keyboard); the divider is dragged or moved with Left/Right and a double click fits the
  column; a single click or tap on the divider does nothing. The width button shows while the pointer is over its
  heading or a control of the heading has visible keyboard focus, in the muted colour, and takes the text colour
  under the pointer, with no surface behind it; focus given back to it by a dialog closed with the mouse does not
  keep it on screen. The dialog has the same title, column name, range (only a minimum when the table has no
  maximum), Cancel, Fit and Confirm everywhere. Fit and double click use the same measurement: the canvas text
  width with the text's computed font, spacing and capitals, plus the cell padding. What differs is only what the
  table owns: Movements and planned movements share a fixed budget between their adjustable columns and measure all
  filtered rows (the import review: all rows of the review); a source sample has independent columns, no maximum, and
  measures its own rows.
- In actual and planned tables only Description, Category and Product are resizable, where present. Date, Type,
  Amount, Status, Actions and bulk selection are fixed: they keep sorting but have no width control, only a
  decorative separator. The boundary between two resizable columns is a divider: a single click does nothing,
  dragging moves it, Left/Right moves it by 16 CSS px and double-click fits the column on its left. The trailing
  edge of the last resizable column (Product) is not draggable; double-click there fits Product. Double-click fits
  all filtered displayed content before pagination. A separate contextual width button, with the local Remix
  `arrow-right-up-box-line` icon, appears on heading hover or visible keyboard focus and stays visible on touch
  interfaces. Its 24 px target and the divider's 24 px target have separate space beside the heading and sort indicator.
  The divider line sits on the real cell boundary, not inside the preceding cell, and uses the table border colour
  in each theme. Its target straddles the boundary; the width button remains wholly inside its own heading.
- The contextual button opens the shared width modal. Two ordinary paragraphs give the column and
  task and the actual permitted range; then the current effective width, Cancel, Fit and
  Confirm. Fit uses local `expand-width-line` artwork and ignores an unconfirmed numeric edit. Native validation,
  modal focus and the existing delayed focus-return primitive govern all dismissal paths. Import samples use the
  same modal with their minimum and the safe-integer maximum, stated as a minimum only.
- Fixed columns take their required widths: Date, Amount, Type and Status fit their heading and all filtered values
  without truncation; Actions fits its widest rendered button group, with symmetric insets and both heading and
  button groups centred. Planned Actions uses smaller gaps and insets without reducing button targets; selection
  keeps its fixed width. Paired columns share the larger requirement: Date and Actions, then the wider Type and
  Amount pair in the actual table; Amount and Status have the same roomier symmetric padding in the planned table.
  Amount headings place the sort indicator before the label, so the label's right edge is the amounts' right edge.
  Planned Status centres its heading label and badges. These widths follow content, language, fonts and spacing but
  never a resize gesture. Measurements are cached by source array, language and rendered font/spacing; page-only
  renders do not scan all rows again. Explicit auto-fit measures strings with native canvas, without extra
  requests or off-page row DOM.
- The rest of the table region is one budget shared by the resizable columns, so the table always fills its region
  and never grows sideways because of a resize. Transactions starts with equal Description, Category and Product
  shares; its compact budget preserves that equality at the largest of their heading-and-control minima.
  Planned Description and Product retain their 40:25 shares, raised to their individual minima. Growing a column takes width from the next resizable column, then from
  the others nearest first, down to their minima; shrinking gives the width to the next column (to Category for
  Product). Dragging, keys, numeric entry and Fit share one range: from the column's minimum to the budget less the
  other columns' minima. Fit longer than that range is capped. Viewport, language or bulk-column changes are
  recomputed from the stored request: the least recently adjusted column absorbs them first, so space never
  accumulates. When even the minima do not fit, the table scrolls inside its own region at that fixed width.
- Descriptions keep at most two lines. Other ordinary text uses one line and ellipsis when needed; widening
  exposes more text. Only clipped rendered labels gain a keyboard/pointer disclosure, using the existing modal
  primitives to show the full original value. The fiscal deduction badge keeps its intrinsic width and wraps
  inside a narrow cell instead of clipping its amount. A neutral row action keeps a visible hover on a highlighted row.
- Each table retains widths independently through filters, ordering, pagination, refresh and view navigation.
  Profile/session teardown and reload clear them; no preference or financial data is written.
  There is no width-reset control or persistent width preference. A new profile session, page reload or
  application restart restores the defaults. The summary row retains only its established content and filters.
- The actual and planned tables use `tables.js` for single-column sorting through native header buttons. The
  active header carries `aria-sort` and a decorative local Remix Icon 4.6.0 `arrow-up-s-line` or
  `arrow-down-s-line`; native CSS masks retain the official geometry and inherit the application theme's ink.
  The button names the next action. Tab, Enter and Space use native button behaviour.
- Initial order stays the engine's: actual movements by date then ID descending, plans by date then ID ascending.
  Selecting a column starts ascending; activating it again reverses direction. Actual columns are date,
  description, category, product, type and signed amount. Planned columns are planned date, description, product,
  signed amount and status. Status sorts alphabetically by its localised engine-status label, not by a date or
  severity. Selection and action columns never sort.
- Sorting copies the complete filtered result before the actual table's 50-row pagination. The planned table
  keeps its existing unpaginated list. ISO days compare chronologically, amounts use exact minor units, and text
  uses `Intl.Collator` with the active locale. Equal keys retain the engine's date/ID order in both directions.
  Category names come first, uncategorised ordinary movements next, and non-applicable transfer categories last,
  in both directions; translated placeholders are not sort keys.
- Each table retains its sort through filters, page navigation and state rereads. Changing sort returns actual
  movements to page one and preserves selection by ID. Existing filter and reread selection-clearing rules still
  apply. Profile/session teardown clears both sorts; nothing is persisted. Sorting never changes totals, source
  snapshots or the export order specified in [FINANCIAL-ENGINE.md](FINANCIAL-ENGINE.md#export).

## Localisation

### Language registry

`web/locales/languages.json` is the only list of languages:

```json
{"default": "it-IT", "fallback": ["en-GB", "it-IT"],
 "languages": [{"code": "en-GB", "name": "English", "xlsx_date_format": "yyyy-mm-dd"},
               {"code": "it-IT", "name": "Italiano", "xlsx_date_format": "dd/mm/yyyy"}]}
```

- `code` is a canonical BCP 47 language-region tag. It names the catalogue `web/locales/<code>.json`, the
  document `lang` and the `Intl` locale. There are no short aliases.
- The interface and `pecunia/languages.py` (preference validation, static allowlist, XLSX export) read the same
  file.
- The language preference is `system` or a registered code. Without a saved choice, or when the saved value is not
  a registered code, the preference is `system`; the engine never rewrites the file to say so. `system` follows the
  browser's ordered languages: an exact tag, then a variant of the same language, otherwise the default. The language is resolved at start or
  on explicit selection, never while editors are open.
- A text missing in the shown language is taken from the `fallback` languages in order and marked with its own
  `lang`.
- A tag is accepted only if the browser's `Intl` really supports it for numbers, dates and plurals, with Latin
  digits, groups of three, single decimal and group separators and the Gregorian calendar. One unsupported entry
  makes the registry invalid and the start stops with an English emergency notice.

**Adding a compatible language needs exactly two JSON files:** an entry in `languages.json` and
`web/locales/<code>.json` with every key. Then run `scripts/dev.ps1 check` and restart Pecunia. No source, script
or test changes. A language is registered only with an approved translation.

### Keys

- Keys name a meaning, not a text: `area.subject.detail` in lowercase snake_case, for example
  `plans.status.pending`. No hashes, sentences or positional placeholders.
- All catalogues are peers: none is the source. They must have the same keys and the same named placeholders;
  plurals use `Intl.PluralRules` and `{count}`.
- A key built at run time (`'plans.status.' + status`) needs a declared, complete domain in
  `tests/test_frontend.cjs`.
- Engine and interface error codes are identities resolved explicitly to `errors.<code>`. An unknown code shows a
  generic message. A new error code needs its own key in every catalogue.
- Displayed text is never translated back to a key, and user data is never translated.

### Amounts and dates

- The interface language never changes the profile currency or the amounts.
- Amounts are shown, edited and parsed with the separators of the **money** format of the profile currency in the
  interface locale (`Intl.NumberFormat` with `style: "currency"`), which may differ from plain numbers.
- Dashboard totals can exceed the single-movement limit. They use the exact interface aggregate bound
  (absolute `2^53 - 1` minor units) defined in [FINANCIAL-ENGINE.md](FINANCIAL-ENGINE.md#money-and-dates), not a new
  graphical amount limit. The interface preserves every digit, sign and currency fraction in the formatted string;
  presentation checks must distinguish exact text from whether its full rendering fits and remains legible.
- `parseAmount` in `ui.js` validates the whole input first (one sign, optional currency, valid grouping, at most
  the currency's decimals) and converts it with `BigInt`. Another language's convention is refused, never guessed:
  `12.34` is refused in Italian and `12,34` in English.
- On an amount field the numeric keypad's decimal key types the locale's decimal separator; typed or pasted
  characters are never converted.
- Application-formatted dates use `Intl.DateTimeFormat` in UTC from civil `YYYY-MM-DD` values, so a day is never
  shifted by the time zone. Native date inputs may display their format according to the browser or system
  language; their values remain ISO dates. Changing the interface language does not control that native format.

## State, drafts and concurrency

```mermaid
flowchart LR
  accTitle: Read and write flow in the interface
  accDescr: The application module starts the admission, the profiles module opens one session, the state module reads the snapshot and the area modules render it. A user command carries the revision it was based on. After the engine confirms it, the state is reread.
  HTML["index.html"] --> App["app.js"]
  App --> Admission["api.js: one-use handshake"]
  Admission --> Profiles["profiles.js: one profile session"]
  Profiles --> State["state.js: engine snapshot"]
  State --> Views["Area modules render"]
  Views --> Command["Command with original revision"]
  Command --> API["Engine operation"]
  API --> State
```

- **Snapshot.** `GET /api/state` returns everything the open profile shows. `state.js` keeps it with its revision
  and discards responses that belong to an older profile, generation or revision.
- **Drafts.** Settings and import drafts keep the revision they started from. Leaving a view with unsaved changes
  asks for one confirmation; closing the tab with pending settings triggers the browser's warning. A save with a
  stale revision is refused (`data.conflict`) and the user reloads.
- **Uncertain outcomes.** A lost response is not a failure and is never retried automatically. The interface
  distinguishes a refusal, an uncertain outcome, a confirmed write whose reread failed, and a revoked session.
- **Browser storage.** `sessionStorage` holds only the instance token and the session reference used after a
  reload. Passwords, financial data and drafts never enter browser storage.
- **Activity.** Trusted pointer, keyboard and wheel input counts as user activity and is sent at a limited rate;
  synthetic events and presence messages do not extend a protected session. A warning appears 60 seconds before
  the inactivity lock.
- **Revocation.** A lock, session loss or stop clears views, dialogs, caches and avatar object URLs.
- **Already open.** A page refused the single operational interface (see
  [ARCHITECTURE.md](ARCHITECTURE.md#single-operational-interface)) shows the access-page layout with the heading
  "Pecunia is already open", the reason, an information notice telling the user to return to the open window or
  close it, and one primary **Try again** button. The heading receives focus when the screen appears and again after
  a refused retry, so the explanation is read again. The page makes no other request and builds no application
  controls; a successful retry continues the ordinary start. A page whose interface ends while it is open (Pecunia
  stopped) shows the terminal screen.
- **Terminal screen.** A stopped tab clears and invalidates pending work without rebuilding operational controls.
  Its stop notification ends any other started page directly (with a single operational interface there is normally
  none; a refused page has not started and keeps its explanation); it does not trigger an ordinary bootstrap. Repeated stops and late
  replies or ordinary notifications cannot reactivate it. Broadcast delivery is not guaranteed: the existing
  connection-loss handling and backend authority remain necessary. The final screen uses resources already
  available in the document and must not request anything from the stopped server, including fonts, images or CSS
  generated content. Its informational notice keeps its text, colours and semantics, with no decorative icon and
  equal inline padding. Ordinary notices retain their icons.
  System palette changes remain local after stop. Operational theme controls are unbound, and the profile theme
  observer stops updating its hidden SVG; neither control creates new resource references in the terminal document.

## Making a change

- Find the owning module in [ARCHITECTURE.md](ARCHITECTURE.md). Bind events once in the area's initialisation;
  reuse the transport, state and dialog helpers. Do not add global variables, a second financial model or
  observers that override another module.
- Shared modules (`api.js`, `state.js`, `ui.js`, `layout.js`, `theme.js`, `i18n.js`) never import area modules;
  composition belongs in `app.js`. `tests/test_frontend.cjs` checks the import graph.
- A new static file needs an explicit entry in `STATIC_FILES` in `pecunia/api.py` with its MIME type. Paths are
  never derived from URLs. A new style sheet also needs its `<link>` in `index.html`, at its place in the cascade
  order.
- Change every catalogue together and run `scripts/dev.ps1 check`.
- Keep labels, focus, keyboard alternatives and explicit consent; see [ACCESSIBILITY.md](ACCESSIBILITY.md).
