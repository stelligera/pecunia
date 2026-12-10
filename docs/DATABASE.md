# Database

This document is the reference for the profile database: the schema, its types and constraints, how transactions
work, how a database is validated when it is opened, how crashes are recovered and how versions are handled. It is
written for developers who change storage, accounting or backup code.

The schema lives in one file, [`pecunia/schema.sql`](../pecunia/schema.sql). It is the only source of the DDL: the
engine compares every database it opens with the schema that this file creates. The engine runs it only to create a
new database in the private `staging/` folder, never when it opens one.

`schema.sql` deliberately contains no comments. SQLite can retain comments and spacing within stored `CREATE`
definitions, and the engine compares the resulting schema text exactly. Even a semantically unchanged edit may
therefore make databases and backups with a different stored schema incompatible. Opening refuses such files without
changing them; no migration or permissive comparison is provided, and the schema version remains `1`.
The explanations of the DDL live in this document.

## One database per profile

Each profile is one SQLite database file, `profiles/<id>.db`, opened through the `sqlcipher3` driver:

- a **protected** profile has a password and SQLCipher 4 encrypts the whole file;
- an **unprotected** profile has no password and is an ordinary SQLite file, readable by anyone who can read the file.

Both kinds use the same schema, transactions, validation and recovery. The kind is read from the first bytes of the
file (`SQLite format 3` means plain) and is never switched implicitly: a password is refused for a plain file and a
missing password is refused for an encrypted file (`profile.credentials`). Encryption details are in
[SECURITY-MODEL.md](SECURITY-MODEL.md).

## Profile files and lifecycle

A profile is made of up to three files in `profiles/`, all named after its 32-character hexadecimal id:

| File | Content | Encrypted |
| --- | --- | --- |
| `<id>.db` | The database | Only for a protected profile |
| `<id>.json` | Public metadata: `{"format": "pecunia-profile", "format_version": 1, "id", "name", "currency_code", "created_at", "avatar"}` | No |
| `<id>.png` | Optional avatar: PNG, at most 2 MiB and 512 by 512 pixels, structurally checked | No |

The profile list reads only the JSON files. A profile is **available** when its JSON is valid and its database
exists, **unavailable** when the database is missing, and **damaged** when the JSON cannot be read. Nothing is
repaired or deleted automatically.

| Operation | Rule |
| --- | --- |
| Create | Name of 1 to 80 characters, unique among profiles regardless of case and Unicode composition; currency `EUR`, `USD`, `GBP` or `CHF`; optional password; optional avatar. The database is built and validated in `staging/`, then the avatar, the JSON and finally the database are published by atomic renames. A crash in between leaves at most an unavailable profile, never a half-usable one |
| Rename | Same name rules; only the JSON changes |
| Avatar | Set or removed with an atomic replacement of the PNG and the JSON |
| Protect, change password | See "Encryption changes" below |
| Delete | Needs the exact profile name, explicit consent and, for a protected profile, the current password. The database is fully validated first. The database is deleted first (the irreversible point), then the avatar, then the JSON |
| Forget | Removes the JSON of an unavailable profile from the list, on request |

## Entity-relationship diagram

```mermaid
erDiagram
  accTitle: Profile database schema
  accDescr: Products optionally belong to a product group. Movements and planned movements belong to a product and may have a category. Movements may belong to an import batch. A plan match links one planned movement to one movement of the same product. Rules belong to a category. Meta, backup settings and automatic backup copies stand alone.
  product_groups |o--o{ products : "groups"
  products ||--o{ transactions : "holds"
  products ||--o{ planned : "holds"
  categories |o--o{ transactions : "classifies"
  categories |o--o{ planned : "classifies"
  categories ||--o{ rules : "target of"
  import_batches |o--o{ transactions : "created"
  planned ||--o| plan_matches : "resolved by"
  transactions ||--o| plan_matches : "resolves"
  transactions |o--o| transactions : "transfer peer"
  planned |o--o| planned : "planned transfer peer"
  meta {
    integer singleton PK
    text currency_code
    integer data_revision
    integer ungrouped_position
    integer lock_minutes
    text created_at
  }
  product_groups {
    text id PK
    text name
    text name_key UK
    integer position UK
  }
  products {
    text id PK
    text group_id FK
    text name
    text name_key UK
    text type
    integer position
    text opening_date
    integer opening_balance_minor
    text savings_mode
    integer savings_bps
    integer savings_fixed_minor
  }
  categories {
    text id PK
    text name
    text name_key UK
  }
  rules {
    text id PK
    integer position UK
    text pattern
    text category_id FK
  }
  import_models {
    text id PK
    text name
    text name_key UK
    text product_type
    text definition
  }
  import_batches {
    text id PK
    text created_at
    text file_name
    text file_sha256
    text sheet_name
    integer created_count
  }
  transactions {
    text id PK
    text product_id FK
    text date
    text kind
    integer amount_minor
    text category_id FK
    text category_before_transfer_id FK
    text transfer_id
    text transfer_leg
    text import_batch_id FK
    integer source_row
    text import_key
    integer change_count
  }
  planned {
    text id PK
    text product_id FK
    text date
    text kind
    integer amount_minor
    text category_id FK
    text transfer_id
    text transfer_leg
  }
  plan_matches {
    text planned_id PK
    text transaction_id UK
    text product_id
    text matched_at
  }
  backup_settings {
    integer singleton PK
    integer auto_enabled
    text frequency
    integer copies
    text folder
  }
  auto_backup_copies {
    text folder PK
    text file_name PK
    integer size
    text sha256
    text created_at
  }
```

The diagram omits some columns (descriptions, notes, timestamps and transfer peer columns); the tables below list
them all.

## Tables

All tables are `STRICT`: SQLite refuses a value of the wrong type instead of converting it. Identifiers are
32 lowercase hexadecimal characters generated by the engine. Dates are civil days `YYYY-MM-DD` between
`1900-01-01` and `2199-12-31`, checked with `strftime` so that an impossible day such as `2026-02-30` is refused.
Timestamps are UTC `YYYY-MM-DDTHH:MM:SSZ`.

| Table | Purpose and key columns |
| --- | --- |
| `meta` | Exactly one row: immutable `currency_code` (`EUR`, `USD`, `GBP`, `CHF`), `data_revision`, `ungrouped_position`, `lock_minutes` (5 to 240, default 15), `created_at` |
| `product_groups` | Named groups of products, ordered by unique `position` |
| `products` | Accounts: `type` is `checking`, `prepaid_card`, `wallet` or `cash`; optional opening balance (`opening_date` and `opening_balance_minor` together or neither); savings goal (`savings_mode` `none`, `percentage` with `savings_bps` 0 to 10000, or `fixed` with `savings_fixed_minor`) |
| `categories` | Names used to classify movements and planned movements |
| `rules` | Description patterns (1 to 200 characters) that suggest a category during import, in `position` order |
| `import_models` | Saved CSV/XLSX import configurations: canonical JSON in `definition` (at most 65,536 characters), optional `product_type` |
| `import_batches` | One row per confirmed import: file name, SHA-256 of the original bytes, sheet name (NULL for CSV), `created_count`. The file itself is never stored |
| `transactions` | Movements: income, expense or one side of a transfer |
| `planned` | Planned movements, with the same kinds and transfer structure as `transactions` |
| `plan_matches` | Links one planned movement to the movement that resolved it, on the same product |
| `backup_settings` | Exactly one row: automatic backup choice, frequency, copies, folder and last outcomes |
| `auto_backup_copies` | Automatic backups this profile produced and verified; the only files retention may delete |

### Names

`product_groups`, `products`, `categories` and `import_models` store `name` (1 to 80 characters, no outer spaces)
and `name_key`, the case-folded NFC form of the name, which is `UNIQUE`. Two names that differ only in case or
Unicode composition therefore conflict.

### Movements (`transactions`)

| Column | Meaning |
| --- | --- |
| `kind` | `income` (amount > 0), `expense` (amount < 0) or `transfer` |
| `amount_minor` | Signed integer in minor units, never 0, absolute value at most 10^13 |
| `category_id` | Current category; always NULL on a transfer side |
| `category_before_transfer_id` | Category remembered when a movement became a transfer side; restored when the transfer is unlinked |
| `transfer_id`, `transfer_leg`, `transfer_peer_leg`, `transfer_peer_amount_minor` | Transfer structure: all present or all NULL |
| `description`, `note` | Up to 500 and 2000 characters |
| `bank_category` | Category text read from the bank file, up to 200 characters |
| `deduction_minor` | Tax-deductible part of an expense, from 1 to the expense amount |
| `import_batch_id`, `source_row`, `import_key` | Import provenance: batch, original row number and duplicate key |
| `change_count` | Number of updates since creation; maintained only by a trigger |
| `created_at`, `updated_at` | Informative timestamps |

### Constraints that carry business rules

- **Sign and kind.** Income is positive, expense negative; a transfer side's leg matches its sign (`out` is
  negative, `in` positive).
- **Transfers.** A composite foreign key `(transfer_id, transfer_peer_leg, transfer_peer_amount_minor)` references
  `(transfer_id, transfer_leg, amount_minor)` of the same table. It is `DEFERRABLE INITIALLY DEFERRED`, so both sides
  can be written in one transaction and are checked at `COMMIT`. Unique indexes allow one `out` and one `in` side per
  transfer. The same structure exists in `planned`.
- **Plan matches.** `plan_matches` references `(planned.id, product_id)` and `(transactions.id, product_id)`, so a
  match always joins a planned movement and a movement of the same product. Each side can be matched once. Both
  foreign keys cascade on delete.
- **Import provenance.** `import_batch_id` and `source_row` are both present or both NULL; an imported row needs an
  `import_key`; at most one movement exists per `(import_batch_id, source_row)`.
- **Deletion rules.** A product with movements or planned movements cannot be deleted (`RESTRICT`). Deleting a
  category sets `category_id` to NULL ("to classify") and deletes its rules (`CASCADE`).
- **Triggers.** `meta_currency_immutable` refuses any currency change, `meta_revision_step` allows the revision to
  grow only by exactly 1, `meta_no_delete` protects the singleton, and `transactions_count_changes` with
  `transactions_change_count_guard` maintain `change_count` (the engine never writes it).

### Invariants checked by the engine

SQL constraints cannot express everything. `storage.py` checks four invariants after every write and during
validation; a write that would break one is rolled back.

| Invariant | Rule |
| --- | --- |
| I1 | Every transfer side, actual or planned, has exactly one peer: opposite leg, opposite amount, another product |
| I2 | A planned movement and the movement that resolves it have the same sign |
| I3 | `meta` and `backup_settings` hold exactly one row each |
| I4 | Every `name_key` equals the case-folded NFC form of its `name` |

A foreign key alone does not prove that a transfer is reciprocal; I1 does.

### Notes on the DDL

- **Date checks use `IS`.** A `CHECK` whose expression is NULL passes. `strftime` returns NULL for text that is not
  a date, so `date = strftime(...)` would let such text through; `date IS strftime(...)` is never NULL and refuses
  it. The same applies to `opening_date`.
- **Change counter.** `transactions_count_changes` runs after every update that leaves `change_count` unchanged and
  adds 1 with its own `UPDATE`. Because `recursive_triggers` is `OFF`, that inner update does not fire the trigger
  again. `transactions_change_count_guard` refuses any change to `change_count` other than a step of exactly 1. The
  engine never writes the column itself.
- **Parent keys of plan matches.** The unique indexes `transactions_id_product` and `planned_id_product` exist only
  so that the composite foreign keys of `plan_matches` have a parent key to reference.
- **Plan state.** A planned movement is realised if and only if it has a row in `plan_matches`.
- **Batch rows.** `transactions_batch_row` allows at most one movement per source row of the same import batch;
  different batches stay independent. `transactions_import_key` is deliberately not unique, because two genuine
  movements can have the same key.
- **Backup settings in the database.** Automatic backup settings, including the destination folder, are stored in
  the profile database rather than in the public JSON, so a protected profile keeps them encrypted. A NULL `folder`
  means the default folder. `auto_backup_copies` lists only the copies this profile produced and verified, and
  retention deletes nothing else.
- **Rules follow their category.** Deleting a category deletes its rules (`ON DELETE CASCADE`); the interface warns
  about this before the user confirms.
- **`updated_at`** is informative only; no rule depends on it.

### Indexes

Besides primary keys and `UNIQUE` columns: `products_order` (unique group and position), `products_group`,
`rules_category`, `import_batches_file`, the transfer and identity indexes of `transactions` and `planned`,
`transactions_product_date`, `transactions_date`, `transactions_category`, `transactions_import_key` (not unique:
equal keys are legitimate), `transactions_batch_row`, `planned_date` and `planned_category`.

## Transactions and revisions

Every write goes through `storage.write(connection, expected_revision, operation)`:

```mermaid
flowchart TD
  accTitle: Sequence of one write
  accDescr: A write begins an immediate transaction, compares the stored revision with the expected one, runs the operation, checks the invariants, increments the revision and commits. Any failure rolls the whole transaction back.
  A["BEGIN IMMEDIATE"] --> B{"stored revision = expected?"}
  B -- no --> X["ROLLBACK: data.conflict"]
  B -- yes --> C["operation(connection)"]
  C --> D{"invariants I1 to I4 hold?"}
  D -- no --> Y["ROLLBACK: data.invalid"]
  D -- yes --> E["data_revision + 1"]
  E --> F["COMMIT (deferred foreign keys checked)"]
  F --> G["return new revision"]
  C -. "any exception" .-> Z["ROLLBACK, error raised unchanged"]
```

- `data_revision` counts committed financial writes of the profile. The interface sends the revision it displayed;
  a different stored revision means the data changed meanwhile, and nothing is written.
- Read operations use one read transaction (`BEGIN`, only `SELECT`, `ROLLBACK`) so that every value of a response
  comes from the same snapshot. They refuse to run inside a transaction that is already open.
- The inactivity setting (`meta.lock_minutes`) is an ordinary `storage.write` and increments the revision.
- Backup settings, automatic-backup records and outcomes, and journal maintenance are written in their own short
  `BEGIN IMMEDIATE` transactions and do not change `data_revision`.

Session settings applied to every connection: `foreign_keys = ON`, `recursive_triggers = OFF` (the change counter
relies on it), `synchronous = FULL` and `journal_mode = DELETE`. Pecunia does not use WAL.

## Opening and validation

Opening never modifies a database that does not pass validation. The file is first opened read-only (`mode=ro`) and
checked in this order:

1. no `-wal` or `-shm` file, and a `-journal` file only if crash recovery is allowed (see below);
2. the kind from the header, and the password matching that kind;
3. `application_id` equal to `1346588225` (the ASCII bytes `PCNA`) and `user_version` equal to `1`;
4. the exact schema, compared with the one `schema.sql` creates;
5. `journal_mode` is `delete`;
6. `PRAGMA quick_check` (the full `integrity_check` before protection, password change, deletion and journal
   maintenance);
7. `PRAGMA cipher_integrity_check` for encrypted files;
8. `PRAGMA foreign_key_check`, then invariants I1 to I4;
9. the currency in the database equals the currency in the public profile JSON.

Only then is the session connection opened read-write (`mode=rw`, which never creates a file). Failures map to stable
codes: `profile.incompatible` (another application, version or schema), `profile.damaged` (failed integrity checks,
broken references, invalid UTF-8 text, currency mismatch), `profile.credentials` (wrong or missing password) and
`storage.io` (file system errors).

## Crash recovery

Atomicity comes from SQLite's rollback journal. If the process stops during a write, SQLite leaves a "hot" journal
and rolls it back the next time the database is opened for writing. Pecunia adds one safeguard: it proves that the
recovered database is valid before letting SQLite touch the original.

```mermaid
sequenceDiagram
  accTitle: Recovery of a hot journal
  accDescr: When opening finds a hot journal, the engine copies the database and journal into the private staging folder, lets SQLite roll back the copy, validates the copy completely, removes it, checks the original did not change, and only then lets SQLite roll back the original.
  participant P as profiles.open_profile
  participant S as storage
  participant C as Private copy in staging/
  participant O as Original database
  P->>S: open_database(recovery_dir=staging)
  S->>O: read-only open: is the journal hot?
  S->>C: byte copy of database and journal
  S->>C: open read-write: SQLite rolls back the copy
  S->>C: full validation (password, schema, integrity, currency)
  S->>C: remove the copy
  S->>O: check original unchanged, then open read-write
  Note over O: SQLite rolls back the original
```

- Only `profiles.open_profile`, which holds the instance lock, allows recovery. Without it a journal is refused with
  `storage.journal_present`.
- The copy of a protected profile stays encrypted; nothing is decrypted on disk.
- Pecunia never edits, renames or deletes a journal itself. Leftover copies of an interrupted recovery are removed
  at the next start.
- A journal that is not hot (for example left after a crash that wrote no page) can remain next to the database.
  The interface shows it in the backup settings. An explicit maintenance action, with consent, writes the same
  `user_version` in one transaction so that SQLite itself removes the journal; it changes no data and no revision.

## Encryption changes

Protecting a plain profile and changing a password never use `PRAGMA rekey` and never write a plain copy:

1. the source is validated read-only and attached read-only;
2. a new encrypted copy is written in `staging/` with `sqlcipher_export`, and `user_version` and `application_id`
   are set on it;
3. the copy is reopened with the new password and fully validated; a SHA-256 digest of every row of the 12 tables,
   in primary-key order with types, must equal the source digest;
4. the copy is flushed to disk and replaces the original with one `os.replace`.

Precondition: no connection to that profile may be open. Removing a password is not supported.

## Versions and incompatibility

- `SCHEMA_VERSION` and `PRAGMA user_version` are `1`. The schema evolves only when a change is necessary, designed,
  authorised and qualified; such a change must protect the supported public formats.
- A database whose schema differs from the supported one fails the exact schema comparison and is refused without
  being modified. There are no migrations, compatibility readers or repair tools for unsupported development formats.
- Restoring a backup applies the same validation to the archived database.

## Data volumes

The schema allows amounts up to 10^13 minor units per row. Aggregates returned to the interface must stay within
2^53 - 1 so that JavaScript represents them exactly; larger totals are refused with `amount.aggregate_limit` rather
than rounded. Qualified data volumes are listed in [KNOWN-LIMITATIONS.md](KNOWN-LIMITATIONS.md). Pecunia does not
run `VACUUM` or `PRAGMA optimize` automatically.
