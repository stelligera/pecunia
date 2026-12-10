PRAGMA application_id = 1346588225;
PRAGMA user_version = 1;

CREATE TABLE meta (
  singleton          INTEGER PRIMARY KEY CHECK (singleton = 1),
  currency_code      TEXT    NOT NULL CHECK (currency_code IN ('EUR','USD','GBP','CHF')),
  data_revision      INTEGER NOT NULL CHECK (data_revision >= 0),
  ungrouped_position INTEGER NOT NULL CHECK (ungrouped_position >= 0),
  lock_minutes       INTEGER NOT NULL DEFAULT 15 CHECK (lock_minutes BETWEEN 5 AND 240),
  created_at         TEXT    NOT NULL CHECK (created_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z')
) STRICT;

CREATE TRIGGER meta_currency_immutable BEFORE UPDATE OF currency_code ON meta
BEGIN SELECT RAISE(ABORT, 'currency_immutable'); END;
CREATE TRIGGER meta_revision_step BEFORE UPDATE OF data_revision ON meta
WHEN NEW.data_revision <> OLD.data_revision + 1
BEGIN SELECT RAISE(ABORT, 'revision_step'); END;
CREATE TRIGGER meta_no_delete BEFORE DELETE ON meta
BEGIN SELECT RAISE(ABORT, 'meta_required'); END;

CREATE TABLE product_groups (
  id       TEXT    PRIMARY KEY CHECK (length(id) = 32 AND id NOT GLOB '*[^0-9a-f]*'),
  name     TEXT    NOT NULL CHECK (length(name) BETWEEN 1 AND 80 AND name = trim(name)),
  name_key TEXT    NOT NULL UNIQUE,
  position INTEGER NOT NULL UNIQUE CHECK (position >= 0)
) STRICT;

CREATE TABLE products (
  id                    TEXT    PRIMARY KEY CHECK (length(id) = 32 AND id NOT GLOB '*[^0-9a-f]*'),
  group_id              TEXT    REFERENCES product_groups(id) ON DELETE RESTRICT,
  name                  TEXT    NOT NULL CHECK (length(name) BETWEEN 1 AND 80 AND name = trim(name)),
  name_key              TEXT    NOT NULL UNIQUE,
  type                  TEXT    NOT NULL CHECK (type IN ('checking','prepaid_card','wallet','cash')),
  position              INTEGER NOT NULL CHECK (position >= 0),
  opening_date          TEXT,
  opening_balance_minor INTEGER,
  savings_mode          TEXT    NOT NULL DEFAULT 'none' CHECK (savings_mode IN ('none','percentage','fixed')),
  savings_bps           INTEGER NOT NULL DEFAULT 0 CHECK (savings_bps BETWEEN 0 AND 10000),
  savings_fixed_minor   INTEGER NOT NULL DEFAULT 0 CHECK (savings_fixed_minor BETWEEN 0 AND 10000000000000),
  CHECK ((opening_date IS NULL AND opening_balance_minor IS NULL) OR
         (opening_date IS NOT NULL AND opening_balance_minor IS NOT NULL
          AND length(opening_date) = 10
          AND opening_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
          AND opening_date IS strftime('%Y-%m-%d', opening_date)
          AND opening_date BETWEEN '1900-01-01' AND '2199-12-31'
          AND opening_balance_minor BETWEEN -10000000000000 AND 10000000000000))
) STRICT;
CREATE UNIQUE INDEX products_order ON products (ifnull(group_id, ''), position);
CREATE INDEX products_group ON products (group_id);

CREATE TABLE categories (
  id       TEXT PRIMARY KEY CHECK (length(id) = 32 AND id NOT GLOB '*[^0-9a-f]*'),
  name     TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 80 AND name = trim(name)),
  name_key TEXT NOT NULL UNIQUE
) STRICT;

CREATE TABLE rules (
  id          TEXT    PRIMARY KEY CHECK (length(id) = 32 AND id NOT GLOB '*[^0-9a-f]*'),
  position    INTEGER NOT NULL UNIQUE CHECK (position >= 0),
  pattern     TEXT    NOT NULL CHECK (length(pattern) BETWEEN 1 AND 200),
  category_id TEXT    NOT NULL REFERENCES categories(id) ON DELETE CASCADE
) STRICT;
CREATE INDEX rules_category ON rules (category_id);

CREATE TABLE import_models (
  id           TEXT PRIMARY KEY CHECK (length(id) = 32 AND id NOT GLOB '*[^0-9a-f]*'),
  name         TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 80 AND name = trim(name)),
  name_key     TEXT NOT NULL UNIQUE,
  product_type TEXT CHECK (product_type IS NULL OR product_type IN ('checking','prepaid_card','wallet','cash')),
  definition   TEXT NOT NULL CHECK (json_valid(definition) AND length(definition) <= 65536)
) STRICT;

CREATE TABLE import_batches (
  id            TEXT    PRIMARY KEY CHECK (length(id) = 32 AND id NOT GLOB '*[^0-9a-f]*'),
  created_at    TEXT    NOT NULL CHECK (created_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
  file_name     TEXT    NOT NULL CHECK (length(file_name) BETWEEN 1 AND 255),
  file_sha256   TEXT    NOT NULL CHECK (length(file_sha256) = 64 AND file_sha256 NOT GLOB '*[^0-9a-f]*'),
  sheet_name    TEXT    CHECK (sheet_name IS NULL OR length(sheet_name) <= 255),
  created_count INTEGER NOT NULL CHECK (created_count >= 1)
) STRICT;
CREATE INDEX import_batches_file ON import_batches (file_sha256);

CREATE TABLE transactions (
  id                          TEXT    PRIMARY KEY CHECK (length(id) = 32 AND id NOT GLOB '*[^0-9a-f]*'),
  product_id                  TEXT    NOT NULL REFERENCES products(id) ON DELETE RESTRICT,
  date                        TEXT    NOT NULL CHECK (length(date) = 10
                                                      AND date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
                                                      AND date IS strftime('%Y-%m-%d', date)
                                                      AND date BETWEEN '1900-01-01' AND '2199-12-31'),
  kind                        TEXT    NOT NULL CHECK (kind IN ('income','expense','transfer')),
  amount_minor                INTEGER NOT NULL CHECK (amount_minor <> 0
                                                      AND amount_minor BETWEEN -10000000000000 AND 10000000000000),
  category_id                 TEXT    REFERENCES categories(id) ON DELETE SET NULL,
  category_before_transfer_id TEXT    REFERENCES categories(id) ON DELETE SET NULL,
  transfer_id                 TEXT    CHECK (transfer_id IS NULL OR (length(transfer_id) = 32 AND transfer_id NOT GLOB '*[^0-9a-f]*')),
  transfer_leg                TEXT    CHECK (transfer_leg IS NULL OR transfer_leg IN ('out','in')),
  transfer_peer_leg           TEXT    CHECK (transfer_peer_leg IS NULL OR transfer_peer_leg IN ('out','in')),
  transfer_peer_amount_minor  INTEGER,
  description                 TEXT    NOT NULL CHECK (length(description) <= 500),
  note                        TEXT    NOT NULL DEFAULT '' CHECK (length(note) <= 2000),
  bank_category               TEXT    CHECK (bank_category IS NULL OR length(bank_category) <= 200),
  deduction_minor             INTEGER,
  import_batch_id             TEXT    REFERENCES import_batches(id) ON DELETE RESTRICT,
  source_row                  INTEGER CHECK (source_row IS NULL OR source_row >= 1),
  import_key                  TEXT    CHECK (import_key IS NULL OR (length(import_key) = 64 AND import_key NOT GLOB '*[^0-9a-f]*')),
  change_count                INTEGER NOT NULL DEFAULT 0 CHECK (change_count >= 0),
  created_at                  TEXT    NOT NULL CHECK (created_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
  updated_at                  TEXT    NOT NULL CHECK (updated_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
  CHECK ((kind = 'income' AND amount_minor > 0) OR (kind = 'expense' AND amount_minor < 0) OR kind = 'transfer'),
  CHECK ((kind = 'transfer') = (transfer_id IS NOT NULL)),
  CHECK ((transfer_id IS NULL AND transfer_leg IS NULL AND transfer_peer_leg IS NULL
          AND transfer_peer_amount_minor IS NULL) OR
         (transfer_id IS NOT NULL AND transfer_leg IS NOT NULL AND transfer_peer_leg IS NOT NULL AND transfer_peer_amount_minor IS NOT NULL
          AND transfer_peer_leg <> transfer_leg AND transfer_peer_amount_minor = -amount_minor)),
  CHECK (transfer_leg IS NULL OR (transfer_leg = 'out') = (amount_minor < 0)),
  CHECK (kind <> 'transfer' OR category_id IS NULL),
  CHECK (kind = 'transfer' OR category_before_transfer_id IS NULL),
  CHECK (deduction_minor IS NULL OR (kind = 'expense' AND deduction_minor BETWEEN 1 AND -amount_minor)),
  CHECK ((import_batch_id IS NULL) = (source_row IS NULL)),
  CHECK (import_batch_id IS NULL OR import_key IS NOT NULL),
  FOREIGN KEY (transfer_id, transfer_peer_leg, transfer_peer_amount_minor)
    REFERENCES transactions (transfer_id, transfer_leg, amount_minor)
    DEFERRABLE INITIALLY DEFERRED
) STRICT;
CREATE UNIQUE INDEX transactions_transfer_leg        ON transactions (transfer_id, transfer_leg);
CREATE UNIQUE INDEX transactions_transfer_leg_amount ON transactions (transfer_id, transfer_leg, amount_minor);
CREATE UNIQUE INDEX transactions_id_product          ON transactions (id, product_id);
CREATE INDEX transactions_product_date ON transactions (product_id, date);
CREATE INDEX transactions_date         ON transactions (date);
CREATE INDEX transactions_category     ON transactions (category_id);
CREATE INDEX transactions_import_key   ON transactions (product_id, import_key);
CREATE UNIQUE INDEX transactions_batch_row ON transactions (import_batch_id, source_row)
  WHERE import_batch_id IS NOT NULL;

CREATE TRIGGER transactions_count_changes AFTER UPDATE ON transactions
WHEN NEW.change_count = OLD.change_count
BEGIN
  UPDATE transactions SET change_count = OLD.change_count + 1 WHERE id = NEW.id;
END;
CREATE TRIGGER transactions_change_count_guard BEFORE UPDATE OF change_count ON transactions
WHEN NEW.change_count <> OLD.change_count + 1
BEGIN SELECT RAISE(ABORT, 'change_count_step'); END;

CREATE TABLE planned (
  id                         TEXT    PRIMARY KEY CHECK (length(id) = 32 AND id NOT GLOB '*[^0-9a-f]*'),
  product_id                 TEXT    NOT NULL REFERENCES products(id) ON DELETE RESTRICT,
  date                       TEXT    NOT NULL CHECK (length(date) = 10
                                                     AND date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
                                                     AND date IS strftime('%Y-%m-%d', date)
                                                     AND date BETWEEN '1900-01-01' AND '2199-12-31'),
  kind                       TEXT    NOT NULL CHECK (kind IN ('income','expense','transfer')),
  amount_minor               INTEGER NOT NULL CHECK (amount_minor <> 0
                                                     AND amount_minor BETWEEN -10000000000000 AND 10000000000000),
  category_id                TEXT    REFERENCES categories(id) ON DELETE SET NULL,
  transfer_id                TEXT    CHECK (transfer_id IS NULL OR (length(transfer_id) = 32 AND transfer_id NOT GLOB '*[^0-9a-f]*')),
  transfer_leg               TEXT    CHECK (transfer_leg IS NULL OR transfer_leg IN ('out','in')),
  transfer_peer_leg          TEXT    CHECK (transfer_peer_leg IS NULL OR transfer_peer_leg IN ('out','in')),
  transfer_peer_amount_minor INTEGER,
  description                TEXT    NOT NULL CHECK (length(description) <= 500),
  created_at                 TEXT    NOT NULL CHECK (created_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
  updated_at                 TEXT    NOT NULL CHECK (updated_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
  CHECK ((kind = 'income' AND amount_minor > 0) OR (kind = 'expense' AND amount_minor < 0) OR kind = 'transfer'),
  CHECK ((kind = 'transfer') = (transfer_id IS NOT NULL)),
  CHECK ((transfer_id IS NULL AND transfer_leg IS NULL AND transfer_peer_leg IS NULL
          AND transfer_peer_amount_minor IS NULL) OR
         (transfer_id IS NOT NULL AND transfer_leg IS NOT NULL AND transfer_peer_leg IS NOT NULL AND transfer_peer_amount_minor IS NOT NULL
          AND transfer_peer_leg <> transfer_leg AND transfer_peer_amount_minor = -amount_minor)),
  CHECK (transfer_leg IS NULL OR (transfer_leg = 'out') = (amount_minor < 0)),
  CHECK (kind <> 'transfer' OR category_id IS NULL),
  FOREIGN KEY (transfer_id, transfer_peer_leg, transfer_peer_amount_minor)
    REFERENCES planned (transfer_id, transfer_leg, amount_minor)
    DEFERRABLE INITIALLY DEFERRED
) STRICT;
CREATE UNIQUE INDEX planned_transfer_leg        ON planned (transfer_id, transfer_leg);
CREATE UNIQUE INDEX planned_transfer_leg_amount ON planned (transfer_id, transfer_leg, amount_minor);
CREATE UNIQUE INDEX planned_id_product          ON planned (id, product_id);
CREATE INDEX planned_date     ON planned (date);
CREATE INDEX planned_category ON planned (category_id);

CREATE TABLE plan_matches (
  planned_id     TEXT NOT NULL PRIMARY KEY,
  transaction_id TEXT NOT NULL UNIQUE,
  product_id     TEXT NOT NULL,
  matched_at     TEXT NOT NULL CHECK (matched_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
  FOREIGN KEY (planned_id, product_id)     REFERENCES planned (id, product_id)      ON DELETE CASCADE,
  FOREIGN KEY (transaction_id, product_id) REFERENCES transactions (id, product_id) ON DELETE CASCADE
) STRICT;

CREATE TABLE backup_settings (
  singleton       INTEGER PRIMARY KEY CHECK (singleton = 1),
  auto_enabled    INTEGER NOT NULL DEFAULT 0 CHECK (auto_enabled IN (0, 1)),
  frequency       TEXT    NOT NULL DEFAULT 'weekly' CHECK (frequency IN ('daily','weekly','monthly')),
  copies          INTEGER NOT NULL DEFAULT 3 CHECK (copies BETWEEN 1 AND 30),
  folder          TEXT    CHECK (folder IS NULL OR length(folder) BETWEEN 1 AND 1024),
  last_attempt_at TEXT    CHECK (last_attempt_at IS NULL OR last_attempt_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
  last_success_at TEXT    CHECK (last_success_at IS NULL OR last_success_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
  last_error_code TEXT    CHECK (last_error_code IS NULL OR length(last_error_code) <= 64)
) STRICT;

CREATE TABLE auto_backup_copies (
  folder     TEXT    NOT NULL CHECK (length(folder) BETWEEN 1 AND 1024),
  file_name  TEXT    NOT NULL CHECK (file_name GLOB 'backup_*.pecunia' AND length(file_name) <= 120
                                     AND instr(file_name, '/') = 0 AND instr(file_name, '\') = 0),
  size       INTEGER NOT NULL CHECK (size > 0),
  sha256     TEXT    NOT NULL CHECK (length(sha256) = 64 AND sha256 NOT GLOB '*[^0-9a-f]*'),
  created_at TEXT    NOT NULL CHECK (created_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'),
  PRIMARY KEY (folder, file_name)
) STRICT;
