# Documentation guide

This guide explains how Pecunia's documentation is organised and how to keep it correct. It is written for anyone
who changes the code or the documents.

## Map of the documents

Each document has one reader, one purpose and one type. A contract or rule is described in one place only; other
documents link to it.

| Document | Reader | Type | Purpose |
| --- | --- | --- | --- |
| [README.md](../README.md) | Everyone | Overview | What Pecunia is, its principles and where to go next |
| [GETTING-STARTED.md](GETTING-STARTED.md) | New user | Tutorial | From the first start to the first recorded movement |
| [USER-GUIDE.md](USER-GUIDE.md) | User | How-to | Tasks: profiles, movements, plans, imports, exports, backups |
| [KNOWN-LIMITATIONS.md](KNOWN-LIMITATIONS.md) | User, reviewer | Reference | What is not supported, not qualified or still open |
| [ARCHITECTURE.md](ARCHITECTURE.md) | Developer | Explanation | Components, lifecycle, request path, decisions |
| [DATABASE.md](DATABASE.md) | Developer | Reference | Schema, transactions, validation, recovery, versions |
| [FINANCIAL-ENGINE.md](FINANCIAL-ENGINE.md) | Developer, reviewer | Reference | Financial rules: money, movements, balances, reports, import, export |
| [API.md](API.md) | Developer | Reference | Internal local HTTP interface |
| [SECURITY-MODEL.md](SECURITY-MODEL.md) | Developer, reviewer | Explanation | Threats, boundaries, encryption, sessions, residual risks |
| [UPDATES.md](UPDATES.md) | Developer, reviewer | Reference | About facts, update checks, release manifest, signing key, installer contract |
| [BACKUP-AND-RECOVERY.md](BACKUP-AND-RECOVERY.md) | Developer, reviewer | Explanation | Backup format, automatic backups, restore, crash recovery |
| [DESIGN.md](DESIGN.md) | Developer | Reference | Interface screens, visual system, components, localisation |
| [DESIGN-TOKENS.md](DESIGN-TOKENS.md) | Maintainer, designer | How-to | Changing spacing and shapes through the design tokens |
| [ACCESSIBILITY.md](ACCESSIBILITY.md) | Developer, reviewer | Reference | WCAG goal, verified scope, limits, rules |
| [DEVELOPMENT.md](DEVELOPMENT.md) | Developer | How-to | Environment, commands, conventions |
| [TESTING.md](TESTING.md) | Developer | How-to | Test layers, choosing tests, writing tests, status |
| [DOCUMENTATION.md](DOCUMENTATION.md) | Contributor | How-to | This guide |
| [CONTRIBUTING.md](../CONTRIBUTING.md) | Contributor | How-to | How to propose a change |
| [SECURITY.md](../SECURITY.md) | Security researcher | Reference | How to report a vulnerability |
| [AGENTS.md](../AGENTS.md) | Automated coding assistant | Reference | Permanent working rules for the repository |
| [licenses/README.md](../licenses/README.md) | Everyone | Reference | Third-party components and their licences |

```mermaid
flowchart LR
  accTitle: How the documents relate
  accDescr: The README leads users to the getting started tutorial, the user guide and the known limitations, and leads developers to the architecture overview. The architecture overview leads to the reference documents for the database, financial engine, API, security, updates, backup, design and accessibility; the design document leads to the design-token guide. Development and testing guides support all technical work.
  R["README.md"] --> GS["GETTING-STARTED"]
  R --> UG["USER-GUIDE"]
  R --> KL["KNOWN-LIMITATIONS"]
  R --> AR["ARCHITECTURE"]
  AR --> DB["DATABASE"]
  AR --> FE["FINANCIAL-ENGINE"]
  AR --> API["API"]
  AR --> SM["SECURITY-MODEL"]
  AR --> UP["UPDATES"]
  AR --> BR["BACKUP-AND-RECOVERY"]
  AR --> DE["DESIGN"]
  DE --> AC["ACCESSIBILITY"]
  DE --> DT["DESIGN-TOKENS"]
  AR --> DV["DEVELOPMENT"]
  DV --> TE["TESTING"]
```

## Where each contract lives

| Subject | Authoritative home |
| --- | --- |
| Schema, constraints, invariants, PRAGMAs, opening and validation | DATABASE.md (and `pecunia/schema.sql` for the DDL) |
| Amounts, kinds, transfers, balances, plans, reports, import rules, export | FINANCIAL-ENGINE.md |
| Routes, admission, headers, body limits, error format | API.md |
| Threats, encryption, passwords, sessions, folder privacy | SECURITY-MODEL.md |
| Update checks, release publication, signing key, distribution label, Inno Setup contract | UPDATES.md |
| Backup format, automatic backups, retention, restore | BACKUP-AND-RECOVERY.md |
| Screens, visual tokens, components, localisation, amount input | DESIGN.md |
| WCAG scope and results | ACCESSIBILITY.md |
| Pinned versions and hashes | `scripts/dev-environment.json` and `scripts/requirements-runtime.txt` |
| Test status | TESTING.md |
| Product limits and open issues | KNOWN-LIMITATIONS.md |

## Writing rules

- **Language.** British English (en-GB). Short sentences, active voice, one idea per sentence. Explain the reason
  behind non-obvious rules.
- **Evergreen.** Describe the product as it is. No dates of changes, development phases, increments, task names,
  people's working sessions or names of tools used to write the text. History belongs in Git.
- **Truthful.** State only what the code does and what tests or checks have shown. Mark limits and unverified
  behaviour explicitly. No slogans or unproven claims.
- **Neutral.** No dependency on a particular editor, assistant or hosting platform. Standard Markdown with relative
  links; no personal paths.
- **Terms.** Use one term per concept:

  | Term | Meaning |
  | --- | --- |
  | profile | One set of finances in one database |
  | protected / unprotected | Profile with or without a password (encrypted or plain database) |
  | product | An account of a profile |
  | movement | A recorded income, expense or transfer side; the English interface says "transaction" |
  | planned movement | A future movement used for forecasts; "planned transaction" in the interface |
  | minor units | Integer amount in the smallest currency unit |
  | engine / interface | The Python process / the browser application |

  User-facing documents use the words of the interface ("transaction", "planned transaction").

- **Punctuation.** No em dashes; use a colon, comma or a new sentence.
- **File names.** SCREAMING-KEBAB-CASE for documents in `docs/`; conventional names (`README.md`, `AGENTS.md`,
  `SECURITY.md`, `CONTRIBUTING.md`, `LICENSE`) stay as they are.

## Diagrams

Each editorial document has at least one useful Mermaid diagram, except the presentation-only README and legal
or third-party notices. The README uses small local badges and links; it contains no diagram or installation
guide. Do not claim certifications or publish remote badge assets.

- Use portable Mermaid syntax (`flowchart`, `sequenceDiagram`, `stateDiagram-v2`, `erDiagram`) without themes,
  styles or HTML, except `<br/>` for a line break in a label.
- Give every diagram `accTitle` and `accDescr`, English labels and a sentence in the text that explains it.
- Check a diagram against the code it shows: names of modules, routes, states and the order of steps must be real.

Code names, comments, docstrings, test independence, Primitive First and evidence rules follow
[AGENTS.md](../AGENTS.md). Keep operational registers, historical names and raw evidence private. Describe
implemented behaviour, measured qualification and remaining work separately; avoid promotional or absolute claims.

## Keeping documents current

- Change the document in the same change as the behaviour it describes.
- When a rule moves, update every link to it and remove the old text; never keep two versions.
- When code comments refer to a document, use a relative path that exists.
- Before finishing, check that links and anchors resolve and that every diagram has its accessibility fields.
