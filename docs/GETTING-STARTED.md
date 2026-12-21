# Getting started

This tutorial takes you from the first start of Pecunia to your first recorded transaction and your first backup.
It takes about ten minutes. Everyday tasks are explained in the [user guide](USER-GUIDE.md).

## Before you start

Choose the Windows x64 installer or portable ZIP from the
[releases page](https://github.com/stelligera/pecunia/releases). Neither distribution requires Python or development
tools.

- Installer: run Setup and choose an installation for your account or, with administrator permission, for all users.
- Portable: extract the entire Pecunia folder and keep `Pecunia.exe` and `_internal` together.

The executable and the installer are not Authenticode-signed, so Windows may show a security warning. Do not disable
Windows security protections.

Both distributions store data in your user folder (`%LOCALAPPDATA%\Pecunia`), separately from the program files.
Extracting a second portable copy does not create a separate data folder. Read
[Known limitations](KNOWN-LIMITATIONS.md) before you enter real financial data.

To run Pecunia from source instead, prepare the environment described in [DEVELOPMENT.md](DEVELOPMENT.md).

## The steps at a glance

```mermaid
flowchart LR
  accTitle: First steps with Pecunia
  accDescr: Start Pecunia, create a profile, add your accounts, record a transaction, check the dashboard, set up backups and exit.
  A["Start Pecunia"] --> B["Create a profile"]
  B --> C["Add accounts"]
  C --> D["Record a transaction"]
  D --> E["Check the dashboard"]
  E --> F["Set up backups"]
  F --> G["Exit"]
```

## 1. Start Pecunia

Open Pecunia from its shortcut in the Start menu, or double-click `Pecunia.exe` in the extracted portable folder.
Pecunia opens a tab in your default web browser. It has no window of its own: use **Exit Pecunia** in the profile
menu to stop it (see step 7). Pecunia works in one browser window or tab at a time: starting it again while it is
running opens a tab that says Pecunia is already open. Return to the open window, or close it and choose
**Try again**.

To run a prepared source copy, use this command from the repository root and keep the command window open while you
use Pecunia:

```powershell
.\.venv\Scripts\python.exe -B -E -s -m pecunia.app
```

## 2. Create a profile

The first time, Pecunia shows **New profile**.

1. Enter a name, for example "Household".
2. Choose the **Currency**. It cannot be changed later.
3. Decide whether to tick **Protect this profile with a password**. With a password, the profile is encrypted on
   disk and locks after a period of inactivity. Without it, anyone who can read the file can read your data.
4. If you chose a password, consider **Create recovery sheet** to print a reminder. There is no way to recover a
   forgotten password.
5. Select **Create profile**.

The profile opens on the **Dashboard**. Language and theme can be changed at any time in **Settings**, under
**Interface** and **Appearance**.

## 3. Add your accounts

Pecunia calls accounts "products".

1. Open **Settings** and find **Products**.
2. Select **New product**. Enter a name, for example "Main bank account", and choose its type: current account,
   prepaid card, digital wallet or cash.
3. Optionally set an opening balance: the amount on a given day. Transactions before that day are then ignored for
   this product's balance.
4. Save. Repeat for your other accounts. Use **New group** if you want to group products, for example by bank.

Settings changes are saved only when you confirm them; Pecunia warns you before you leave a page with unsaved
changes.

## 4. Record a transaction

1. Open **Transactions** and select **New transaction**.
2. Choose the type (expense, income or internal transfer), the product, the date and the amount. Write the amount
   as you normally would in your language, for example `12,50` in Italian or `12.50` in English.
3. Enter a description and, if you like, a category. The native date control may display dates according to
   your browser or system language; Pecunia reads and saves civil dates as `YYYY-MM-DD`.
4. Select **Save transaction**.

The list and the balances update as soon as Pecunia confirms the save.

## 5. Check the dashboard

Open **Dashboard**. You see your balances by product, the flows of the current year month by month, how you spend
by category and your upcoming planned income and expenses.

## 6. Set up backups

1. Open **Settings**, section **Profile**.
2. Select **Create backup** to download a backup file now. Keep it on another disk or device.
3. Select **Automatic backups** to let Pecunia keep copies when you open the profile: choose how often, how many
   copies and the folder.

## 7. Exit

Open the profile menu (your avatar and name in the header) and choose **Exit Pecunia**. Pecunia closes the profile and stops. If you just close the
browser, Pecunia stops by itself after about ten minutes.

## Next steps

- Import a bank statement instead of typing transactions: see "Importing a bank statement" in the
  [user guide](USER-GUIDE.md#importing-a-bank-statement).
- Plan recurring expenses: see [planned transactions](USER-GUIDE.md#planned-transactions).
