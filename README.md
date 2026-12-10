# Pecunia

[![GPL v3 or later](docs/assets/badges/licence.svg)](LICENSE)
![Made in EU](docs/assets/badges/made-in-eu.svg)
![Python 3.14](docs/assets/badges/python.svg)
![Local-first](docs/assets/badges/local-first.svg)

Pecunia is a free and open-source personal finance application that runs locally on your computer.
It uses Python, SQLite, SQLCipher and standard web technologies. A Python engine serves the interface
to your browser over loopback and stores each profile in a separate database.

## Features

- Separate profiles, each with one currency and optional password encryption.
- Income, expenses and transfers between current accounts, prepaid cards, digital wallets and cash.
- Product groups, categories and classification rules.
- CSV and XLSX bank imports with reusable models, row review and explicit duplicate decisions.
- Planned transactions, projected balances and matching to recorded transactions.
- Monthly and yearly reports, category breakdowns and savings goals.
- Manual and automatic profile backups; restore into a new profile.
- XLSX transaction export and Italian and English interfaces.

Pecunia is distributed for Windows 11 x64. Choose the installer or portable package from the
[releases page](https://github.com/stelligera/pecunia/releases). The verified scope and remaining limits are
described in [Known limitations](docs/KNOWN-LIMITATIONS.md).

## Documentation

- [Getting started](docs/GETTING-STARTED.md): prerequisites and first steps.
- [User guide](docs/USER-GUIDE.md): everyday tasks.
- [Known limitations](docs/KNOWN-LIMITATIONS.md): verified scope and open issues.
- [Architecture](docs/ARCHITECTURE.md): components and technical references.
- [Development](docs/DEVELOPMENT.md) and [testing](docs/TESTING.md): contributor environment and checks.
- [Contributing](CONTRIBUTING.md) and [security policy](SECURITY.md).
- [Documentation guide](docs/DOCUMENTATION.md): the complete document map.

## Licence

Copyright © 2026 Flactarus. Made in EU.

Pecunia is licensed under the GNU General Public License, version 3 or (at your option) any later version
(`GPL-3.0-or-later`). See [LICENSE](LICENSE). Third-party notices are in
[licenses/README.md](licenses/README.md).
