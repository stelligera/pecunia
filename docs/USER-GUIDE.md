# User guide

This guide explains how to carry out everyday tasks in Pecunia. If you are starting for the first time, follow
[Getting started](GETTING-STARTED.md) first. Names in **bold** are the labels of the English interface.

## Contents

- [Profiles](#profiles)
- [Products and groups](#products-and-groups)
- [Categories and rules](#categories-and-rules)
- [Transactions](#transactions)
- [Planned transactions](#planned-transactions)
- [Importing a bank statement](#importing-a-bank-statement)
- [Reports and savings goals](#reports-and-savings-goals)
- [Exporting to Excel](#exporting-to-excel)
- [Backups](#backups)
- [Language and appearance](#language-and-appearance)
- [About and updates](#about-and-updates)
- [Installing and uninstalling](#installing-and-uninstalling)
- [Exiting](#exiting)

## Profiles

A profile holds one set of finances in one currency. You can have several profiles, but only one is open at a time.

- **Open or switch.** At start Pecunia opens your only profile, or shows the list. The profile menu in the header and **Settings**,
  section **Profile**, offer **Switch profile**.
- **Create.** Use **New profile** on the start page or in **Settings** > **Profile**. The currency (euro, US
  dollar, pound sterling, Swiss franc) cannot be changed later.
- **Rename** and **Edit avatar.** In **Settings** > **Profile**. The avatar can be a PNG or JPEG image, which you
  crop to a square.
- **Protect profile.** Adds a password to an unprotected profile and encrypts it. Protection cannot be removed
  afterwards.
- **Change password.** Needs the current password and the new one twice.
- **Recovery sheet.** While choosing a password you can print a recovery sheet. Including the password on it is
  optional; anyone who reads a sheet with the password can open the profile. Pecunia cannot recover a forgotten
  password.
- **Automatic lock.** A protected profile locks after a period without activity: 15 minutes by default, adjustable
  from 5 to 240 minutes with **Automatic lock**. One minute before, a warning offers **Lock now** and
  **Continue session**.
- **Delete profile.** Deletes the profile's files for good. You must type the exact profile name, confirm, and give
  the password of a protected profile. Make a backup first.
- **Unavailable profiles.** If a profile's database file is missing, the list shows it as unavailable; you can remove
  it from the list. Pecunia never deletes such files by itself.

## Products and groups

Products are your accounts: **Current account**, **Prepaid card**, **Digital wallet** or **Cash**. Manage them in
**Settings** > **Products**.

- **New product** and **New group** add items; drag them, or use the move buttons, to change their order. **Sort A-Z**
  orders them alphabetically.
- **Opening balance.** Enter the balance before the start day, or open **Calculate opening balance** from the
  balance field. Give the real balance at the end of a reference day on or after the start. The calculation
  depends on the transactions recorded for that product during the period. Open **Effects of the change**, review it and tick **I have checked the effects of the change**,
  then select **Confirm changes** to save. Cancelling returns to your manual draft. Transactions
  before the start day do not count in the product balance.
- **Savings goal.** A monthly target, as a percentage of income or a fixed amount. The dashboard then shows how much
  you can still spend in the month.
- A product that has transactions or planned transactions cannot be deleted.

Changes in **Settings** are saved only when you confirm them. If someone (or another tab) changed the same profile
meanwhile, Pecunia asks you to reload instead of overwriting.

## Categories and rules

- **Categories** classify income and expenses. Deleting a category leaves its transactions "uncategorised"; it does
  not delete them. In **Settings > Categories**, type part of a name in **Search categories**. The search
  ignores case and accents. Clear the search to see all categories again. **Delete categories** always applies
  to the whole catalogue and asks for confirmation.
- **Description rules** suggest a category during imports when a transaction's description contains a given text.
  The comparison ignores upper and lower case and accents. The first matching rule in the list wins; reorder rules
  with their handle. Rules never change transactions that are already saved.

The dashboard tax-deduction summary covers all products in the selected calendar month or year, including
recorded future-dated expenses. Changing the financial group keeps this fiscal scope. **View tax deductions**
opens the contributing actual expenses for the entire selected period. Declared deductions are informative
and do not reduce recorded spending or determine legal tax eligibility.

## Transactions

Open **Transactions** to see, filter and change your transactions.

**Print transactions**, between Export to Excel and New transaction, opens the browser or system print dialog.
Choose all actual transactions or every transaction matching the current filters, across all pages. Printing
uses the same newest-first order as Excel export, independently of interactive sorting. The document contains only the movement table, with complete descriptions and notes. All seven columns have
equal widths; headings repeat across A4 landscape pages. Pecunia adds no title, summary or footer. Browser-generated
headers and footers depend on the native print settings; disable them there if required. Planned transactions and opening balances are excluded. Invalid date filters block printing.
The system print dialog may offer Save as PDF. Printed or saved documents are not encrypted; keep them safe.

Scroll the page to read transactions. In a sufficiently wide and tall desktop window, Export and New transaction
remain at the top. Column headings stay below them while the table fits its width. When the table needs local
horizontal scrolling, its headings scroll vertically with the rows. Filters, totals, checkboxes and pagination
follow the page. Small windows and high zoom release pinning and keep every control reachable.

Dashboard summary controls compact while pinned. Include planned transactions hides during pinning and returns
with the same value when you scroll up; it stays visible while you are using it with keyboard focus. Forecast
status and warnings remain available. The greeting and dashboard content scroll normally.

- **New transaction** records an **Expense**, an **Income** or an **Internal transfer** between two products. The
  same button on the **Dashboard**, beside **Import transactions**, opens the same form. Both need at least one
  product: without one, the Dashboard hides them and points to creating a product first.
  To plan the transaction instead, select **Planned transaction** below the introduction.
- Amounts are written in your interface language's format, for example `1.234,56` in Italian or `1,234.56` in
  English. A different format is refused rather than guessed.
- **Dates** can be typed or chosen from the calendar button beside each date field. The order of day, month and
  year in the field comes from your browser or system language, not from Pecunia's. An incomplete day, a day that
  does not exist (such as 29 February 2025) or one outside the allowed period is not saved; Pecunia says why.
  While a date filter holds such a day, the list ignores it and **Export to Excel** asks you to correct it first.
- A **tax deduction** can be noted on an expense. It is for your information and does not reduce the expense.
- **Filters** select by period, product or product group, type, category and text; **Reset filters** clears them.
  The product selector also offers all products and ungrouped products. Groups use their current membership.
  An unavailable selection shows no transactions; choose another selection or reset the filters.
- Select a data-column heading to sort all filtered transactions, including those on other pages. The first
  activation sorts ascending; the next reverses it. The arrow shows the active direction. Keyboard users can
  reach headings with Tab and activate them with Enter or Space. A sort change returns to the first page and
  keeps selected transaction identities. Filters and edits retain the sort; closing or switching profile clears it.
  Category sorting keeps uncategorised transactions after named categories and internal transfers last in both
  directions. Excel exports retain their date-descending order.
- Resize the Description, Category and Product columns of actual or planned transactions. They share the space
  that the other columns leave, so widening one narrows its neighbours and the table never grows sideways. Drag
  the divider between two of them; a single click only focuses it. Double-click a divider, or Product's right
  edge, to fit the column to its heading and all filtered content, including other pages, within the space
  available. Tab to a divider and use Left/Right for small adjustments. The separate width button in each of these
  headings opens **Column width**, which shows the permitted range; it appears on heading hover or keyboard focus
  and remains visible on touch screens. Enter a width or select **Fit**. Dates, amounts, types and statuses always
  keep enough space for their complete value; when even the narrowest layout does not fit, the table scrolls locally.
  Activate a shortened label with Enter, Space or a tap to read its full value.
  The Transactions table starts with equal Description, Category and Product widths. Widths last only for the
  current profile session; closing the profile, reloading or restarting Pecunia restores the defaults.
  No separate width-reset action is shown; resizing retains filters, order and selections.
- **Include planned transactions**, above the table, adds the pending planned transactions to the same list, with
  the text badge **Planned**. Matched plans are already represented by their real transaction and expired plans stay
  on the Dashboard. Filters, sorting and pages apply to both; **Tax deductions only** never shows a plan. The
  count, income and net expenses above the table then cover every listed row, actual and planned, on all pages, and
  the count says how many are planned; tax deductions remain those of actual transactions. Balances, selection,
  printing and export stay actual-only. A planned row offers only **Edit** (the planned form) and **Delete**. The option is off when Pecunia
  starts, stays on while you change view or reset filters, and turns off when the profile closes or changes.
- On the **Dashboard**, select a category name in the spending chart to open its expenses for the displayed
  month or year and product scope. This clears earlier filters and selections. Future-dated actual expenses are
  included within that period. When the Dashboard includes planned transactions, the list includes the same
  pending planned expenses and matches the chart; otherwise it shows actual expenses only.
- **Select transactions** lets you choose rows on several pages. Then:
  - **Link as transfer** turns an expense and an income of the same amount on two different products into one
    transfer;
  - **Unlink transfer** turns a transfer back into an expense and an income, with their earlier categories;
  - **Delete selected** shows exactly what will change (including the other side of a transfer and matched plans)
    and asks for confirmation.

Transfers move money between your products: they change the product balances but are never counted as income or
expense. In **Transactions**, their Category cell shows a dash meaning "Category not applicable".
**Uncategorised only** includes income and expenses without a category and excludes both sides of transfers.

## Planned transactions

Planned transactions are future income and expenses, shown on the **Dashboard** under **Upcoming income and
expenses**. They make the projected balances and the yearly scenario.

```mermaid
stateDiagram-v2
  accTitle: Life of a planned transaction
  accDescr: A planned transaction is pending. After its date it needs review. Confirming it as occurred, or matching it with an existing transaction, makes it matched. Unlinking returns it to pending or to review.
  [*] --> Pending: New planned transaction
  Pending --> Expired: planned date passed
  Pending --> Matched: Confirm as occurred or Match transaction
  Expired --> Matched: Confirm as occurred or Match transaction
  Matched --> Pending: Unlink transaction
  Matched --> Expired: Unlink transaction after the date
```

- **New planned transaction** opens the same form with **Planned transaction** selected. Choose **Save plan**
  to save a planned income, expense or internal transfer. Switching before saving keeps compatible common
  values and clears fields that do not apply. Editing an existing transaction keeps its original type.
- Select a planned-date, transaction, product, amount or status heading to sort the whole planned list. Activate
  it again to reverse the direction. Status sorts alphabetically by its label. This table keeps its own sort,
  separately from Transactions, until the profile closes or changes.
- **Confirm as occurred** creates the real transaction from the plan, letting you adjust date and amount.
- **Match transaction** links the plan to a transaction you already recorded or imported. If date or amount differ,
  Pecunia asks you to accept the difference.
- **Unlink transaction** removes the link only; the real transaction stays.
- **Delete** removes a planned income or expense. For a planned transfer it removes both planned sides, and the
  confirmation says so. Real transactions stay.
- A matched plan no longer counts in forecasts; its real transaction does.

## Importing a bank statement

Pecunia reads CSV and Excel (XLSX) statements. Nothing is saved until you confirm.

```mermaid
flowchart LR
  accTitle: Importing a statement
  accDescr: Upload the file, match its columns to Pecunia's fields, check each transaction with its duplicate status and suggestions, then confirm the import. The import then appears among previous imports, where it can be deleted.
  U["Upload the file"] --> M["Match the columns"]
  M --> C["Check the transactions"]
  C --> I["Confirm import"]
  I --> H["Previous imports"]
```

1. **Upload the file.** Choose the product the statement belongs to and the file (up to 15 MiB and 50,000 rows).
   For a workbook, choose the sheet. A new import needs a product: without one, the page explains this and offers
   **Create product**; previous imports remain available.
2. **Match the columns.** Tell Pecunia which columns hold the date, the amount (one signed column, or separate
   income and expense columns), the description and, optionally, the currency, the bank's category and a note.
   Each column shows its header and its spreadsheet letter (A … Z, AA, AB …), counted from the file's first
   column even when that column is empty. Templates keep the header names, not the letters.
   With separate columns, choose whether expenses are written as positive or as negative amounts: Pecunia never
   guesses it and refuses a row with the wrong sign. Separate columns with negative expenses can be used for the
   current import only: they cannot be saved as a template yet, and the page says so.
   Choose the date order and decimal separator, or leave them automatic when the file is unambiguous. The date order
   applies to numeric dates such as `03/04/2026`. Dates with the month in Italian or English letters, such as
   `12 dicembre 2026`, `12 dic. 2026`, `12 Dec 2026` or `December 12th, 2026`, are read whatever the order and the
   interface language. Save the settings as an **import template** to reuse them next time.
3. **Check the transactions.** Each row is shown as:
   - **New**: selected by default;
   - **Possible duplicate**: a transaction with the same date, amount and description already exists; select it
     only if it is really a different transaction;
   - **Already imported**: the same row of the same file was imported before; it cannot be imported again.

   Rows with problems (a missing date, an invalid amount) are listed with the reason. You can also accept suggested
   categories, **Match transfers** with existing transactions on other products, and match planned transactions.
4. **Confirm import.** All chosen rows are saved together, or none if something changed meanwhile.

A file whose currency differs from the profile's is refused. If the file has no currency column, Pecunia asks you to
confirm that it uses the profile currency.

**Previous imports** lists each import with the number of transactions created and still present. Deleting an import
removes its remaining transactions after a preview; if some were edited after the import, Pecunia asks once more.

**Import templates** are managed in **Settings**. **Export all** saves them as a JSON file (without any financial
data) and **Import JSON** loads templates from such a file.

## Reports and savings goals

The **Dashboard** shows, for the selected year:

- balances by product and group, today and projected;
- **Month by month**: income, expenses and transfers, actual and with planned transactions;
- **How you spend**: income and expenses by category, with uncategorised transactions shown apart;
- savings goals: for each product with a goal, the target, the remaining budget and the savings rate.

The year selector lists the current year and years with actual transactions anywhere in the profile. With planned
transactions enabled, it also lists years with pending plans eligible for the projection. Opening balances alone
do not add years. Group and month filters do not change the available years.

If the selected year's last qualifying data disappears, the dashboard returns to the current year. Full year stays
selected where possible; otherwise the current year defaults to the current month and another year to full year.
Historical periods ending before today use actual transactions, with planned transactions unchecked. The displayed
period and figures always come from the same accepted engine snapshot.

Reports can be limited to a group, a product or a product type.

## Exporting to Excel

In **Transactions**, **Export to Excel** saves either all transactions or those matching the current filters
(across all pages) as an XLSX workbook. Dates and amounts are real Excel values. The file is **not encrypted**: store
it with care.

## Backups

In **Settings** > **Profile**:

- **Create backup** downloads a `.pecunia` file with the whole profile. A protected profile's backup stays encrypted
  and needs its password to be restored; an unprotected profile's backup is readable by anyone who has the file.
- **Automatic backups** keeps copies in a folder of your choice, or in Pecunia's own folder: daily, weekly or
  monthly, keeping 1 to 30 copies. A backup is made when you open the profile and one is due. Pecunia deletes only
  the old copies it made itself. Prefer a folder on another disk.
- **Restore backup** (also on the start page) reads a backup file, shows its name, currency and date, and creates a
  **new** profile from it. It never replaces an existing profile.
- **Database maintenance** appears only when Pecunia finds a leftover temporary file next to the profile after an
  interruption; it tidies it up with your consent.

## Language and appearance

In **Settings** > **Interface**, choose the **Language** (Italian, English, or the system's language, which is used until you choose) and the
**Appearance** (light, dark or system). The language changes how dates and amounts are written, never the amounts or
the currency.

## About and updates

Open the profile menu and choose **About Pecunia** to see the version, the licence and the third-party notices.
These texts are part of Pecunia and open without an internet connection.

Choose **Check for updates** to ask whether a new version exists. This is the only feature of Pecunia that uses the
internet: it reads the public list of releases and sends none of your data. If a new version exists, Pecunia shows
what changed and checks the signature and the file before offering it:

- **Portable copy**: choose **Download update**. Extract the downloaded ZIP into a separate folder, close Pecunia,
  then start the new version. Your profiles are preserved.
- **Installed copy, only for you**: choose **Update Pecunia** and confirm. Pecunia closes and the installer starts;
  follow its steps. Your profiles are preserved.
- **Installed copy for all users**: Pecunia explains how to update. Open the full changelog, download the installer
  from that official release page and run it; Windows asks for an administrator's permission.

You can close the update dialog while a check runs and continue using Pecunia. Reopening the dialog shares
that check. **Cancel** during a download stops that transfer before another download can start. Exiting Pecunia
also stops update network work; it does not interrupt a financial operation.

Tick **Check for updates automatically** to let Pecunia check at most once a day after you open a profile. It is off
until you turn it on, and a failed automatic check shows nothing.

## Installing and uninstalling

The installer asks whether to install Pecunia **only for you** (the default, no administrator permission) or **for
all users** of the computer (administrator permission needed). Pecunia always runs with your normal rights, and
every Windows account keeps its own profiles, even when the program is shared.

Uninstalling removes the program and keeps your data. When you uninstall a copy installed only for you, the
uninstaller first asks whether to remove Pecunia; then, before anything is removed, a window shows your Pecunia
data folder and the box **Also delete Pecunia's personal data**, unticked. Tick it only if you want to delete
every profile, setting and backup kept in that folder, which the portable version uses too, then choose
**Uninstall**: the deletion happens once the program has been removed and cannot be undone. **Cancel** stops the
uninstallation and changes nothing. Backups saved in other folders are not touched. An installation for all users
never deletes personal data when it is uninstalled.

## Exiting

Open the profile menu (your avatar and name in the header) and choose **Exit Pecunia**. Exiting closes Pecunia in all its tabs; unconfirmed changes are lost. If you
close the browser without exiting, Pecunia stops by itself after about ten minutes.
