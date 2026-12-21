# Financial engine

This document explains the financial rules that Pecunia's engine applies: how amounts are represented, what each
kind of movement means, how balances, forecasts and reports are computed, and how imports and exports work. It is
the authoritative place for these rules. It is written for developers and reviewers; the user-facing explanation is
in [USER-GUIDE.md](USER-GUIDE.md).

The engine owns every financial rule. The interface never recomputes balances, classifications or projections; it
displays the values the engine returns (see [ARCHITECTURE.md](ARCHITECTURE.md)). Storage and transaction details
are in [DATABASE.md](DATABASE.md); the HTTP form of each operation is in [API.md](API.md).

## Terms

| Term | Meaning |
| --- | --- |
| Profile | One person's or household's finances, stored in one database with one currency |
| Product | An account: current account (`checking`), prepaid card (`prepaid_card`), digital wallet (`wallet`) or cash (`cash`) |
| Group | A named set of products used to organise views and reports |
| Movement | A real money flow already recorded: income, expense, or one side of a transfer. The English interface calls it a "transaction"; these documents say "movement" to avoid confusion with database transactions |
| Transfer | Money moved between two products of the same profile: two linked sides, `out` and `in` |
| Planned movement | A movement expected in the future, used for forecasts until it is matched to a real one |
| Match | The link between a planned movement and the real movement that resolved it |
| Minor unit | The smallest unit of the currency (a cent for EUR, USD, GBP and CHF) |
| Revision | The profile's counter of committed writes, used to detect stale screens |

## Money and dates

- **Integer minor units.** Every amount is an integer number of minor units (`*_minor` fields): `12.34 EUR` is
  `1234`. A single amount is at most 10^13 minor units in absolute value. Floats, text, `Decimal` and booleans are
  refused as amounts; they are never converted.
- **Sign.** Income is positive and expense negative in storage. The HTTP layer sends signed amounts; the engine
  refuses a sign that contradicts the kind and never takes an absolute value to fix it.
- **One currency per profile.** The currency (`EUR`, `USD`, `GBP` or `CHF`) is chosen at creation and cannot change.
  There are no mixed currencies and no conversions. The interface language never changes the currency.
- **Exact aggregates.** Sums are computed with SQLite integer `SUM()`, which fails instead of rounding on overflow,
  and with Python integers. Any total returned to the interface must be at most 2^53 - 1 so that JavaScript
  represents it exactly; otherwise the operation fails with `amount.aggregate_limit` and returns nothing partial.
- **Decimal input.** Amounts read from bank files are parsed with `Decimal`, at most two decimals, without rounding.
  The interface parses typed amounts with the separators of the profile currency's money format and converts them
  with `BigInt` (see [DESIGN.md](DESIGN.md)).
- **Civil dates.** Dates are `YYYY-MM-DD` days from `1900-01-01` to `2199-12-31`. Readers never read the clock: the
  caller supplies the reference day. Over HTTP the reference day is the local date of the computer, read once inside
  the operation.

## Products, groups and settings

`settings.save_settings` saves any of four sections in one transaction: the product layout (groups and products),
categories, rules and import models.

- A section that is sent is the complete desired state: an item without `id` is created, an item with a known `id`
  is updated, and an existing item that is missing is deleted. An omitted section is untouched.
- Names have 1 to 80 characters after Unicode NFC normalisation and removal of outer spaces. They are unique within
  their kind without regard to case (products across all groups).
- The order of groups, of products within a group and of rules is the list order. `ungrouped_position` places the
  block of products without a group among the groups.
- A product that has movements or planned movements cannot be deleted (`product.in_use`, with the counts). Moving a
  product to another group keeps its id and its data.
- Deleting a category leaves its movements and planned movements "to classify" and deletes its rules.
- `settings.preview_settings` describes the effects of a proposed save without writing: opening-balance changes with
  the movements they include or exclude, products that cannot be removed, categories and rules that would be removed.

### Opening balance

A product may have an opening balance: an amount (which may be zero or negative) on an opening day D. The opening
balance replaces everything before D: movements dated before D do not count in that product's balance. Zero on a day
is different from no opening balance.

Given the real end-of-day balance on R, the opening balance calculator subtracts the signed sum of the
product’s actual movements from D through R, both inclusive. It refuses R before D. The interval uses the
proposed D and excludes any saved opening amount. Transfer sides use their own product and date. Tax
deductions are informational, and planned movements do not count. The calculation reads one revision and
returns exact integer minor units. An opening amount outside the normal limit is refused. The existing
settings confirmation is the only write.

### Savings goal

A product may have a monthly savings goal: `none`, `percentage` (in basis points, 1 to 10,000, where 10,000 is
100 %) or `fixed` (an amount per month). See "Savings report" below for how it is applied.

### Rules

A rule associates a description pattern (1 to 200 characters, stored after NFC and trimming) with a category. Rules
are evaluated in order during import; the first rule whose pattern is contained in the movement description
suggests the category. The comparison ignores case and accents (both sides are NFKD-normalised, combining marks are
removed and the text is case-folded). Saving a rule never reclassifies existing movements. A rule needs an existing
category, so a new category is saved before a rule that uses it.

## Movements

`ledger.save_movement` creates or replaces an income or expense.

- Amount: 1 to 10^13 minor units in magnitude.
- Description: NFC, outer spaces removed, 1 to 500 characters. Note: NFC, at most 2,000 characters, spaces and line
  breaks kept. Text must be valid Unicode.
- Tax deduction: only on an expense, from 1 to the expense amount. It is informative: it never reduces the expense.
- An edit replaces every editable field (product, kind, amount, date, description, note, category, deduction).
  Import provenance, bank category and creation time are kept, and the database counts the change.
- A movement matched to a planned movement may change product or sign only if the caller explicitly drops the
  match (`drop_plan_match`); otherwise `movement.plan_match_conflict`.
- Transfer sides are not edited here; they have their own operations.

## Transfers

A transfer is two movements written in one transaction, with the same `transfer_id`: the `out` side (negative) on
the source product and the `in` side (positive) on the destination product. A transfer changes product balances but
never the global balance, and it is never counted as income or expense.

```mermaid
stateDiagram-v2
  accTitle: Life of a transfer
  accDescr: Two ordinary movements can be linked into a transfer, or a transfer can be created directly. A transfer can be edited, moved to another product or reversed. Unlinking turns its sides back into ordinary movements. Deleting one side turns the other back into an ordinary movement.
  [*] --> Transfer: create (two new sides)
  Ordinary --> Transfer: link two existing movements
  Transfer --> Transfer: edit, move one side to another product, or reverse
  Transfer --> Ordinary: unlink (categories restored)
  Transfer --> Ordinary: delete one side (the other survives)
  Transfer --> [*]: delete both sides
```

| Operation | Effect | Main refusals |
| --- | --- | --- |
| Create | Two new sides with one date, one positive amount, one description and note; no category | `transfer.same_product` |
| Link | Turns an existing expense and an existing income of exactly opposite amounts on two different products into a transfer; each side keeps its own date and texts; its category is remembered | `transfer.incompatible` (already a transfer, resolves a planned movement, amounts not opposite), `transfer.has_deduction`, `transfer.same_product` |
| Unlink | Turns the sides back into an expense and an income and restores their remembered categories | Unknown transfer |
| Update | Edits date, description and note per side and the amount of the pair; optionally moves one side to another product in the same request | Matched side cannot move: `movement.plan_match_conflict` |
| Reverse | Swaps the direction under a new `transfer_id` | Either side matched: `movement.plan_match_conflict` |

A pair found incomplete or inconsistent is reported as `profile.damaged` and never repaired. Only one transfer is
unlinked per operation.

## Deleting movements

Deletion is a two-step operation: a preview that writes nothing, then a confirmation.

- The preview lists the movements to delete, the transfer sides that survive (one side deleted: the other becomes an
  income or expense with its remembered category), the planned movements whose match disappears (they become
  pending or expired again), the change of each product balance and of the income and expense totals.
- The confirmation carries the preview's revision and reference day. A different revision, or a different local day
  than the preview's, refuses the deletion with `data.conflict`: the user must look at a new preview.
- Import batches left without movements are deleted with them.

## Balances

`ledger.read_balances` computes, for a reference day R, the real balance of every product and the global balance:

- **No opening balance:** sum of the product's movements dated on or before R.
- **Opening balance on day D, with D on or before R:** opening amount plus movements dated from D to R.
- **Opening balance after R:** zero.

Each transfer side counts on its own product and date. Planned movements never count in a real balance. The global
balance is the sum of the product balances.

**Income and expense totals** are different from balances. They add ordinary income and the magnitude of ordinary
expenses, never transfer sides or opening balances. Without a period they cover every movement, including future
ones; with a closed period only the days in it.

### Projected balances

`ledger.read_projected_balances` gives, for a horizon day H on or after R, each product's real balance at H and its
projected balance: the real balance at H plus the pending planned movements dated from R to H (and not before the
product's opening day). A matched planned movement never counts; its real movement does.

## Planned movements

A planned movement has the same shape as a movement: product, date, kind, signed amount, category and description.
A planned transfer is a pair of planned sides with its own dates and descriptions.

```mermaid
stateDiagram-v2
  accTitle: Status of a planned movement
  accDescr: A planned movement is pending until its date passes, then expired. Matching it to a real movement makes it matched, from either state. Removing the match returns it to pending or expired.
  [*] --> Pending
  Pending --> Expired: date before the reference day
  Pending --> Matched: match or confirm
  Expired --> Matched: match or confirm
  Matched --> Pending: unmatch (date not passed)
  Matched --> Expired: unmatch (date passed)
```

The status is derived when reading and never stored.

| Operation | Effect |
| --- | --- |
| Save | Creates or edits a planned income or expense. A matched one keeps its product and kind |
| Save transfer | Creates or edits a planned transfer pair; if one side is matched, both products stay |
| Confirm | Creates the real movement (or real transfer) with the values the user confirms, and matches it, in one transaction |
| Match | Links an existing real movement of the same product and sign. A different date or amount needs explicit consent (`plan.match_differences`) |
| Unmatch | Removes the match only; the real movement stays |
| Delete | Deletes a planned movement; a planned transfer is always deleted whole. Matches go with it; real movements stay |

Candidates for a manual match are all real movements of the same product and sign that are not matched; no distance
in days or amount limits a manual choice. Suggestions during import use a window (see "Import").

## Reports

All reports read one snapshot and accept a scope: the whole profile, one group, the products without a group, one
product, or every product of one type. At most one scope is given.

### Annual flows

`reports.read_annual_report` returns twelve months and the year total of **flows**, not balances:

- income, expense and ordinary net;
- transfers in and out of the products in scope (never counted as income or expense);
- tax deductions of expenses (informative);
- for a single product, total in, total out and total net including transfers.

Real flows include every movement dated in the month, regardless of opening balances. The **scenario** adds the
pending planned movements dated in the year on or after the reference day. With planned movements excluded, the
scenario equals the real flows. A transfer received by a prepaid card is counted as a transfer in, not as income.

The standalone dashboard tax-deduction summary uses a separate global aggregate for the selected calendar
month or year. It sums declared deductions on actual expenses across the authenticated profile, with inclusive
period bounds, including stored future-dated actuals and movements before an opening date. Plans contribute
nothing. The aggregate shares the application-state read transaction and exact integer limits. It does not
change scoped annual flows, expenses, balances or savings.

### Savings report

`reports.read_savings_report` applies a product's goal to its monthly flows. For a period: I = income plus transfers
in; U = expense plus transfers out; N = I - U; C = number of movements counted.

| Condition | Status |
| --- | --- |
| C = 0 | `no_data` |
| Goal `none` | `not_applicable` |
| Percentage goal and I = 0 | `no_income` |
| R < 0 | `over_budget` |
| Otherwise | `on_track` |

- Target T: the fixed amount, or `(I * bps + 5000) // 10000` (rounded half up to a minor unit).
- Spending budget B = I - T; remaining R = B - U. Both may be negative.
- For the year, T is the sum of the monthly targets, not twelve times the fixed amount.
- Savings rate: N / I x 100 with one decimal, rounded half away from zero, computed from integers, shown only when a
  goal is set, C > 0 and I > 0.

### Category report

`reports.read_category_report` splits ordinary income and expense of a month or year by current category, with row
counts. Movements without a category form one "to classify" row. Transfers are excluded. The category sums equal the
annual report's income and expense for the same scope and period.

## Import

Importing a bank statement is a pipeline. Each step validates untrusted input and nothing is written before the
explicit confirmation.

```mermaid
flowchart LR
  accTitle: Import pipeline
  accDescr: The uploaded file is inspected, a model maps its columns to candidate movements, the preview classifies duplicates and proposes categories and links, and the commit writes the chosen rows in one transaction as one import batch.
  U["Upload CSV or XLSX"] --> I["Inspect: format, encoding, sheets, sample"]
  I --> M["Apply model: candidates and row problems"]
  M --> P["Preview: duplicates, categories, suggestions"]
  P --> C["Commit: chosen rows, one transaction, one batch"]
  C --> B["Batch history: detail, delete with preview"]
```

### Inspect

- Formats: `.csv` and `.xlsx` only, recognised from the file name. At most 15 MiB, 50,000 rows in the whole file,
  200 columns and 1,000 characters per cell.
- CSV: strict UTF-8 (with or without BOM); if that fails, Windows-1252 with the warning
  `csv.encoding_fallback_windows_1252`. The separator is `;`, `,` or tab; "automatic" chooses one only when it is
  unambiguous, otherwise the user must choose (`csv.delimiter_ambiguous`, `csv.delimiter_not_recognised`).
- XLSX: the ZIP structure is checked first (entry names, encryption, sizes, at most 1,000 entries, 100 MiB
  uncompressed, 50 MiB per part, compression ratio at most 100:1). The workbook is read by `openpyxl` with the
  hardened `defusedxml` parser, without evaluating formulas (cached values only), macros or external links.
- The sample shows up to 10 rows per table and 100 in total. Nothing is decided about headers at this step.

### Models

An import model describes how to read one bank's file:

| Field | Meaning |
| --- | --- |
| `columns` | Bank header of `date` (required), `amount` (signed mode) or `income`/`expense` (either split mode), and optionally `category` and `note` |
| `description_headers` | 1 to 64 headers joined with ` · ` to form the description |
| `currency_headers` | 0 to 64 headers holding the currency code |
| `sheet_names` | Worksheets the model accepts (XLSX) |
| `header_row` | Row of the headers, or none to find the only row holding all of them |
| `amount_mode` | `signed` (one column, the sign gives income or expense) or `split` (one positive value in income or expense); for the current import only, also `split_negative_expense` (see below) |
| `delimiter`, `decimal`, `date_format` | `auto` or an explicit `;` `,` tab; `comma` or `dot`; `dmy`, `mdy` or `ymd` |
| `product_type` | Optional: the model applies only to products of that type |

Headers and sheet names are stored exactly as written, including spaces. "Automatic" options decide only when the
whole column allows one reading: `1.234` is refused as ambiguous with an automatic decimal separator. At most 200
models per profile. Models are exchanged as JSON (`"format": "pecunia-import-templates"`, `"format_version": 1`,
a list of `templates`); the file contains no financial data. A name conflict on import is reported, never renamed
automatically.

Amounts in two columns can also be read as a positive income and a **negative** expense
(`amount_mode` `split_negative_expense`). Each row must then hold exactly one non-zero value: positive in the income
column or negative in the expense column; a blank or zero other column is allowed, and an unmapped column is simply
absent. A negative income is `amount.negative_in_split`, a positive expense `amount.expense_not_negative`, two non-zero
values `amount.both_split_columns`, none `amount.missing`; a wrong sign is never corrected. The validated negative
expense becomes the positive amount of an expense candidate exactly once. Decimal separators, limits, currency and
dates follow the same rules as the other modes, and the mode is never inferred from the file, a header or a language.

This mode exists only for the import in progress: the model test, the preview and the import accept it, but saving a
model (`settings/save`, `models/validate`) and exchanging models (`models/export`, `models/import-preview`) refuse it
with `data.invalid` on `amount_mode`, and a stored definition holding it reads as `profile.damaged`. The stored and
exchanged grammar stays `signed` and `split`, the only modes Pecunia 1.0.0 reads: 1.0.0 refuses a whole profile, or a
whole model file, that holds any other amount mode, so a profile used with this version stays readable by 1.0.0.

Dates are read by the engine only, with the same rules in the model test, the preview and the import:

- Native XLSX dates (either workbook epoch) at midnight. A time of day is refused; a 1900-system
  1900-02-28 is refused as ambiguous, because it may be the non-existent 1900-02-29.
- Numeric text `DD/MM/YYYY`, `MM/DD/YYYY` or `YYYY-MM-DD` with one separator among `/`, `-` and `.`.
  `date_format` gives the order of these dates; with `auto` only one order may read every numeric text date of the
  file (when every day equals its month both orders agree and `dmy` is used).
- Text with the month in letters, in Italian or English, in every `date_format`: full names and three-letter
  abbreviations (also English `Sept`), in any case, an abbreviation optionally followed by a dot.
  Day, month, year in both languages (`12 dicembre 2026`, `12 dic. 2026`, `12 Dec 2026`). English also accepts
  month, day, year with an optional comma before the year (`December 12, 2026`) and a correct ordinal suffix on the
  day (`12th`, `1st`, `22nd`, `23rd`). Parts are separated by spaces, tabs or no-break spaces.
  The vocabulary is fixed: neither the system locale nor the interface language takes part. These dates name the
  month, so they neither need nor decide the order of numeric dates: in `auto` they leave the order to the numeric
  text, and a file with only such dates and native dates reports no order (`date_format` null in the result).

Years have four digits and every date is a real day from 1900-01-01 to 2199-12-31, normalised to `YYYY-MM-DD`.
Any other text, including a two-digit year, a wrong ordinal, an unknown word, a time or trailing text, is a
`date.invalid` row problem with an explicit order. With `auto` no order reads it, so the whole model is refused
(`data.invalid` on `model.date_format`) rather than the row being dropped.

### Row problems and warnings

Every data row gives one candidate movement or at least one row problem, identified by a stable code:

| Field | Problem codes |
| --- | --- |
| Date | `date.missing`, `date.invalid`, `date.out_of_range`, `date.has_time`, `date.not_a_date`, `date.ambiguous_excel_serial` |
| Amount | `amount.missing`, `amount.invalid`, `amount.zero`, `amount.too_many_decimals`, `amount.out_of_range`, `amount.both_split_columns`, `amount.negative_in_split`, `amount.expense_not_negative` |
| Description, note | `description.invalid`, `description.not_text`, `note.invalid`, `note.not_text` |
| Bank category | `category.invalid`, `category.not_text`, `category.too_long` |
| Currency | `currency.empty`, `currency.unrecognised` |

File warnings: `csv.encoding_fallback_windows_1252`, `csv.delimiter_ambiguous`, `csv.delimiter_not_recognised`,
`xlsx.sample_limit_reached`, `currency.column_missing` (the file has no currency column: the user must confirm it
uses the profile currency) and `date.header_looks_like_value_date`. A currency code different from the profile's
refuses the whole file (`import.currency_mismatch`).

### Duplicate classification

The preview compares the candidates with the movements of the chosen product and classifies each valid row:

- **existing**: the same file bytes (SHA-256), the same sheet and the same source row were already imported into this
  product and the movement still exists. Not importable.
- **possible**: a movement with the same key already exists. Not selected; importable only with the row's own
  consent.
- **new**: no matching movement. Selected by default.

The key is the product, the date, the signed amount and the description normalised for comparison (NFKC, case
folded, white space collapsed). `import_key` is the SHA-256 of that tuple serialised as compact JSON. Each existing
movement can justify only one "possible" row: with two equal rows in the file and one equal movement, one row is
possible and the other new. A new row whose only matches were taken by rows of another key is marked contended and
needs its own consent. Similar date, amount and description never prove that two bank transactions are the same, so
no row is silently suppressed.

### Proposals and suggestions

On possible and new rows the preview also offers, without writing anything:

- a **category**: the first matching rule, else an existing category whose name equals the bank category; optionally
  a new category named after the bank category, created only if the row is confirmed;
- **transfer suggestions**: existing income or expense on another product with exactly the opposite amount within 3
  days, without deduction or match;
- **planned-movement suggestions**: unmatched planned movements of the same product and sign within 10 days whose
  amount differs by at most 10 %.

Suggestions only inform; the user decides each link explicitly, and a manual choice is not limited by these windows.

### Commit

The commit writes the chosen rows in one transaction:

1. it checks the revision of the preview the user saw;
2. it applies the model again, recomputes the classification and the proposals, and refuses any difference from
   the preview (`data.conflict`);
3. it checks every consent: possible and contended rows, a file without currency column, plan matches with
   different date or amount;
4. it inserts one `import_batches` row and one movement per chosen row, already final, with its provenance, then
   any chosen transfer links, planned-movement matches and new categories;
5. it increments the revision once.

Any failure rolls everything back. The original file is never stored. From the interface a single commit can carry
up to 49,999 rows (the file limit minus the header row).

### Import batches

The history lists the batches that still have movements, newest first, with the number of rows created, remaining and
changed since import. Deleting a batch uses the same preview and confirmation as deleting movements. If rows of the
batch were changed after import, the deletion needs a second, explicit consent.

## Export

`exports.export_movements_xlsx` builds an XLSX workbook, in memory, with exactly the movements whose ids the caller
sends (all movements, or all rows matching the current filters, across every page).

- One sheet, headers in the interface language: date, group, product type, product, type, category, description,
  amount, tax deduction, notes. Rows sorted by date then id, both descending.
- Dates are real Excel dates in the language's format (`dd/mm/yyyy` for `it-IT`, `yyyy-mm-dd` for `en-GB`).
  Amounts are numbers with two decimals and the ISO currency code in the number format, exact to the minor unit.
- Every text is written as text: a value such as `=1+1` stays text and is never a formula. No ids, bank categories,
  import provenance, formulas, links or hidden data are exported.
- File name: `<prefix>_YYYYMMDD_HHMMSS.xlsx` in local time, with the prefix from the language catalogue
  (`movimenti`, `movements`).
- A text that cannot be written faithfully refuses the whole export (`export.unrepresentable`); more than 1,048,575
  rows gives `export.limits`. There is never a partial file.

The exported file is **not encrypted**. It is a document to read, not a backup and not an import format. There is no
CSV export.

Native movement printing uses `exports.read_movement_print`, sharing the XLSX export's identity checks, snapshot
and date/id descending order. It reads all chosen actual movements across pages, including future-dated actual
movements, and never adds planned items, opening balances or the other side of a transfer implicitly.
Its summary counts money in and money out as the movement list does: ordinary income and expenses, with each
included transfer side in its respective direction. These are labelled as money flows including transfers,
not the ordinary income/expense totals of the dashboard. Expense deductions are summed separately. All sums
are Python integers from the same snapshot; HTTP carries aggregate minor units as decimal strings. The browser
formats the supplied values and builds a temporary print document; it does not calculate financial totals.

The native print document renders only the movement table. Summary fields remain in the print snapshot API,
but the document does not display them. This presentation choice does not change any financial calculation.
