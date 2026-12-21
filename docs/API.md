# Local HTTP API

This document describes the HTTP interface between Pecunia's browser interface and its engine: how requests are
admitted, which routes exist, how bodies, limits and errors work, and what the outcome of a write means. It is
written for developers who change `pecunia/api.py` or `web/api.js`.

**This API is internal.** It is not a stable public interface and has no compatibility promise: routes and bodies
change together with the interface that ships in the same version. It serves only the browser of the same computer,
on `127.0.0.1`. Do not build other clients on it.

The financial meaning of each operation is in [FINANCIAL-ENGINE.md](FINANCIAL-ENGINE.md); the security reasons
for the admission rules are in [SECURITY-MODEL.md](SECURITY-MODEL.md).

## Admission

Every request passes the same checks in `api.py` before any engine code runs. A failed check answers with an error
and closes the connection.

```mermaid
flowchart TD
  accTitle: Admission of an HTTP request
  accDescr: A request must have the exact loopback Host, an allowed Origin, a known route and method, single framing headers, a valid instance token unless it is static or the handshake, the identifier of the single operational interface while one is held (except on the claim, bootstrap and launch-code routes), an allowed media type and a size within the route limit. Only then is the body parsed against the exact schema of the route.
  R["Request"] --> H{"Host = 127.0.0.1:port?"}
  H -- no --> E1["403 request.host"]
  H -- yes --> O{"POST: Origin = http://127.0.0.1:port?<br/>GET: no Origin or the same"}
  O -- no --> E2["403 request.origin"]
  O -- yes --> P{"route and method in the allowlist?"}
  P -- no --> E3["404 or 405 request.invalid"]
  P -- yes --> T{"static file or handshake?"}
  T -- no --> K{"X-Pecunia-Token valid?"}
  K -- no --> E4["403 auth.token"]
  K -- yes --> I{"interface held and route not exempt:<br/>X-Pecunia-Interface matches?"}
  I -- no --> E6["409 interface.required"]
  I -- yes --> L
  T -- yes --> L{"media type and length allowed?"}
  L -- no --> E5["415 request.media_type or 413 request.too_large"]
  L -- yes --> B["Exact body schema, then engine call"]
```

- **Host and Origin.** `Host` must be exactly `127.0.0.1:<port>`. A `POST` must carry `Origin:
  http://127.0.0.1:<port>`; a `GET` may omit it. This blocks DNS rebinding and cross-site requests.
- **Paths.** The path is compared exactly, never decoded or normalised. A query string is accepted only on
  `/api/state`, `/api/plans/candidates` and `/api/public/avatar`. A target starting with `//` is refused.
- **Framing.** `Transfer-Encoding`, `Content-Encoding` and `Expect` are refused. `Content-Length` is required on a
  `POST`, must be decimal and within the route limit, and must be absent or `0` on a `GET`. Duplicate framing or
  credential headers are refused.
- **Body schema.** JSON bodies are objects with exactly the route's fields and exact types: a boolean is never an
  integer, an integer is never a float, unknown or missing fields are refused (`request.invalid`).

### Credentials

| Header | Value | Meaning |
| --- | --- | --- |
| `X-Pecunia-Token` | 64 lowercase hexadecimal characters | Instance token: proves the browser was admitted by this running instance |
| `X-Pecunia-Session` | 64 lowercase hexadecimal characters | Session reference: names the open profile session |
| `X-Pecunia-Interface` | 64 lowercase hexadecimal characters | Identifier of the single operational interface, held by this page |

- The browser gets the instance token by exchanging a **launch code** at `POST /api/public/handshake`. The code
  arrives in the URL fragment `#c=<code>`, which browsers never send to a server. A code is valid for 60 seconds and
  once only; at most 64 codes can be pending.
- Static files and the handshake need no token. Every other route needs the token. Routes under `/api/public/`
  need no session; the others need the session reference of the open profile, and the profile always comes from
  the session, never from the body.
- The interface keeps the token and the session reference in `sessionStorage` for the tab only.
- **Single interface.** `POST /api/public/interface` (body `{}`) claims the operational interface. The answer is
  `200` with the identifier in the `X-Pecunia-Interface` response header and no body: it stays open while the page
  holds the interface and ends when either side closes the connection. Another holder answers `409 interface.busy`.
  While a page holds the interface, every route except the claim, `GET /api/public/bootstrap` and
  `POST /api/instance/launch-code` needs its identifier (`409 interface.required`); while none does, a request
  without an identifier is admitted on the token alone and a request with one is refused. See
  [ARCHITECTURE.md](ARCHITECTURE.md#single-operational-interface).

### Connections

The server speaks HTTP/1.1. A connection is kept open only after a successful response to a bodyless `GET` that was
fully admitted; every error response, every `POST` and every response while the instance stops closes the
connection. Idle sockets time out after 10 seconds.

## Response headers

Every response carries:

```text
Content-Security-Policy: default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self';
  img-src 'self' blob:; connect-src 'self'; form-action 'none'; frame-ancestors 'none'; base-uri 'none'
X-Content-Type-Options: nosniff
Referrer-Policy: no-referrer
Cache-Control: no-store
Cross-Origin-Opener-Policy: same-origin
Cross-Origin-Resource-Policy: same-origin
```

Downloads add `Content-Disposition: attachment` with a UTF-8 file name.

## Errors

An error is a JSON body with a stable code. The interface translates the code with the catalogue key
`errors.<code>`; it never shows engine messages, paths or exceptions.

```json
{"error": {"code": "data.invalid", "field": "amount_minor", "params": {}}}
```

| Status | Codes |
| --- | --- |
| 400 | Validation and domain refusals: `data.invalid`, `profile.*` except credentials, `import.*`, `backup.*`, `transfer.*`, `plan.*`, `request.invalid` |
| 403 | `auth.token`, `auth.launch_code`, `profile.credentials`, `request.host`, `request.origin` |
| 404, 405 | `request.invalid` (unknown route or method) |
| 409 | `session.required`, `session.stale`, `session.expired`, `session.unavailable`, `data.conflict`, `interface.busy`, `interface.required` |
| 413 | `request.too_large` |
| 415 | `request.media_type` |
| 400 | `update.*` refusals other than those below |
| 409 | `update.offer_unavailable`, `update.busy` |
| 500 | `internal` |
| 503 | `instance.stopping`, `update.stopping` |

For `data.invalid`, import preview and model test can send `field` for `model.date_format`,
`model.delimiter`, `model.decimal`, `model.header_row` or `sheet_name`. Opening balance calculation can send
`start_date`, `reference_date`, `reference_balance_minor` or `opening_balance_minor`. Other errors have
`field: null`. `params` carries safe values such as counts (for example `product.in_use`). Errors outside
the allowlists of `api.py` become `internal`.

## Outcomes of writes

A write that the engine confirmed returns `"outcome": "completed"` with session facts: `session_available`,
`session_error_code` and `session_warnings`. A session may become unavailable after a confirmed write, for example
when a protected profile expires; the write still happened.

Some failures leave the result uncertain, for example a lost connection after the request was sent, or a file
system error while an avatar was replaced. The engine then answers `"unconfirmed"` where it knows it, and the
interface treats a lost response as uncertain: it never repeats a write automatically. It rereads
`GET /api/state` and, after a `409` to a write, shows that the data may have changed (`errors.data.conflict_write`).

Every financial write carries `expected_revision`. A stale revision refuses the write with `data.conflict`.

## Routes

The allowlist contains 62 API routes (55 `POST`, 7 `GET`), the static root `/` and 88 static files.

### Instance, access and preferences

`preferences` in bootstrap and save responses contains `theme`, `language` and the boolean `sidebar_collapsed`.
The save route accepts a non-empty subset of these keys; unknown fields, nulls and non-boolean sidebar values
(including 0 and 1) are refused. The manager validates and merges against the latest file under its existing lock,
then uses the existing atomic replacement. No profile session or database write is involved; normal instance,
Host, Origin and content checks still apply. The existing preference format remains version 1. Files without
`sidebar_collapsed` read as false without a rewrite; invalid stored sidebar values also read as false. The default
false is omitted on save. Existing readers ignore the additional key; they may discard it on a later save.

| Method and path | Body or query | Purpose |
| --- | --- | --- |
| `POST /api/public/handshake` | `code` | Exchange a launch code for the instance token |
| `POST /api/public/interface` | none | Claim the single operational interface; held while the response stays open |
| `POST /api/instance/launch-code` | none | Issue a launch code (used by a second launch) |
| `GET /api/public/bootstrap` | none | Profile list, preferences, product version and About facts (`about`: distribution, donation link, fixed project website (`website_url`), automatic-check preference) |
| `POST /api/public/preferences` | Non-empty subset of `theme`, `language`, `sidebar_collapsed` | Merge global UI preferences atomically; omitted fields stay unchanged |
| `POST /api/public/profiles/create` | `name`, `password` (optional), `currency_code` | Create a profile and open it |
| `POST /api/public/open` | `profile_id`, `password` (optional) | Open a profile; returns the access result |
| `POST /api/public/profiles/forget` | `profile_id` | Remove a missing profile from the list |
| `GET /api/public/avatar` | `profile_id=<id>` | Profile avatar PNG, or `204` |
| `POST /api/presence` | none | Browser presence; keeps the instance alive, not user activity |
| `POST /api/app/exit` | none | Stop the instance (`202`) |

### About and updates

These routes need the instance token but no session: they work on the access page and never touch a profile.
[UPDATES.md](UPDATES.md) describes the checks behind them. A concurrent check returns the current snapshot with
`checking: true` and `performed: false` without waiting for the check already running. The request that started
the check receives `performed: true` when it completes. Download cancellation returns a terminal state only
after collection of its network worker; a concurrent restart can be refused with update.busy. No route accepts
a worker command, environment, process identifier or path.

The browser sends only an opaque `offer_id` returned by a check; it never sends a URL, a path or a version.

An available `check` includes `version`, `offer_id`, `notes`, `changelog_url` and `published_at`.
`published_at` is the release list's optional informational UTC timestamp in `YYYY-MM-DDTHH:MM:SSZ` form,
or `null` when absent or invalid. Current, failed and unconfigured checks carry no publication date.
It adds no request and has no effect on update authority or actions; see [UPDATES.md](UPDATES.md).

| Method and path | Body or query | Purpose |
| --- | --- | --- |
| `GET /api/public/licences` | none | Pecunia's licence and the bundled third-party notices, as plain text |
| `GET /api/public/updates` | none | Update state: distribution, running version, configuration, last check and download; an installed copy adds `installation` (`current-user`, `all-users` or `null`, see [UPDATES.md](UPDATES.md#distribution)) |
| `POST /api/public/updates/check` | `automatic` | Check for a new version; an automatic check runs at most once a day and only if enabled (`performed: false` otherwise) |
| `POST /api/public/updates/preference` | `automatic` | Save the automatic-check preference |
| `POST /api/public/updates/download` | `offer_id` | Start downloading the package for this copy's distribution; an installation for all users is refused with `update.installation_shared` |
| `POST /api/public/updates/cancel` | `offer_id` | Cancel that download |
| `POST /api/public/updates/deliver` | `offer_id` | The verified portable ZIP as an attachment |
| `POST /api/public/updates/install` | `offer_id`, `consent: true` | Prepare the verified installer and stop the instance (`202`); refused with `update.busy` while an upload is in progress |

### Session and profile

| Method and path | Body or query | Purpose |
| --- | --- | --- |
| `GET /api/state` | `year`, `month`, `include_planned`, `group_id`, `product_id`, `product_type`, `horizon_date` | One snapshot of everything the interface shows |
| `POST /api/session/activity` | none | Record user activity (protected profiles) |
| `POST /api/session/close` | none | Close the session |
| `POST /api/profile/rename` | `new_name` | Rename the profile |
| `POST /api/profile/protect` | `new_password` | Encrypt a plain profile |
| `POST /api/profile/password` | `current_password`, `new_password` | Change the password |
| `POST /api/profile/lock-minutes` | `lock_minutes`, `expected_revision` | Inactivity lock, 5 to 240 minutes |
| `POST /api/profile/delete` | `password`, `confirmation_name`, `consent` | Delete the profile and its files |
| `POST /api/profile/avatar` | PNG body, or JSON to remove | Set or remove the avatar |
| `POST /api/profile/maintenance` | `consent` | Journal maintenance (see [DATABASE.md](DATABASE.md)) |

### Accounting

| Method and path | Purpose |
| --- | --- |
| `POST /api/settings/preview`, `POST /api/settings/save` | Products, groups, categories, rules and import models |
| `POST /api/settings/opening-balance/calculate` | Read a proposed opening balance and actual period totals for one product |
| `POST /api/transactions/save` | Create or edit an income or expense |
| `POST /api/transactions/delete/preview`, `POST /api/transactions/delete/confirm` | Delete movements |
| `POST /api/transfers/save` | `operation`: `create`, `update`, `change_product` or `reverse` |
| `POST /api/transfers/link`, `POST /api/transfers/unlink` | Link two movements or unlink a transfer |
| `POST /api/plans/save` | `operation`: `create`, `update`, `create_transfer` or `update_transfer` |
| `POST /api/plans/delete` | Delete a planned movement or planned transfer |
| `POST /api/plans/confirm` | `operation`: `ordinary` or `transfer` |
| `POST /api/plans/match`, `POST /api/plans/unmatch` | Link or unlink a planned movement |
| `GET /api/plans/candidates` | `planned_id=<id>`: movements a planned movement can match |
| `GET /api/imports` | Import batch history |
| `POST /api/imports/delete/preview`, `POST /api/imports/delete/confirm` | Delete an import batch |

Opening balance calculation requires `expected_revision`, `product_id`, `start_date`, `reference_date`
and signed `reference_balance_minor`. Dates are ISO calendar days. The response fields are `revision`,
`product_id`, `currency_code`, both input dates, `incoming_minor`, `outgoing_minor` (positive magnitude),
`net_minor` and `opening_balance_minor`. The current profile, revision and sums come from one snapshot.
The operation neither writes nor renews activity. It refuses stale revisions, invalid ranges, unknown
products and values outside the exact representable bounds. See [the calculation rule](FINANCIAL-ENGINE.md#opening-balance).

### Files, imports, exports and backups

| Method and path | Purpose |
| --- | --- |
| `POST /api/files` | Upload a bank file (`application/octet-stream`) into the session |
| `POST /api/import/inspect`, `POST /api/import/preview`, `POST /api/import/commit` | Import pipeline |
| `POST /api/models/validate`, `POST /api/models/test` | Check a model for saving, or try it on the uploaded file (the test and `import/preview` also accept the current-import amount mode, see [FINANCIAL-ENGINE.md](FINANCIAL-ENGINE.md#models)) |
| `POST /api/models/export`, `POST /api/models/import-preview` | Exchange import models as JSON |
| `POST /api/export` | Download the chosen movements as XLSX |
| `POST /api/transactions/print` | Read the complete chosen movements and exact print summary |
| `POST /api/backups/download` | Create a backup and download it |
| `POST /api/backups/settings` | Save the automatic backup settings |
| `POST /api/backups/auto/run` | Run the automatic backup now if it is due |
| `POST /api/public/backups/inspect` | Upload a backup archive (`application/octet-stream`) and inspect it |
| `POST /api/public/backups/restore` | Restore the inspected archive as a new profile |

Only one upload of each kind (bank file or backup archive) can be in progress at a time; a second one gets
`data.conflict`. An uploaded file lives only in a private temporary file of the session and is removed when the
session closes or a new file replaces it.

`POST /api/transactions/print` requires `ids` and `expected_revision`, under the same token, session and origin
checks as export. It reads a coherent snapshot without writing files or financial data. The response has
`revision`, `currency_code`, `rows`, and `money_in_minor`, `money_out_minor`, `deduction_minor` as exact decimal
integer strings. Rows have date, current group/product/type/category names, description, signed minor-unit
amount, nullable deduction and note; no provenance or implicit transfer peer. Rows follow Excel's date/id
descending order, independent of the interactive sort. Invalid, duplicate or unknown ids refuse the whole read;
an empty set has no rows and zero totals. A stale revision gives `data.conflict`.

The existing state response includes `global_deduction_minor`, a non-negative integer in minor units for
all actual expense deductions in the selected calendar period across the authenticated profile. It shares the
response snapshot and revision. It is independent of report scope and forecast mode. Zero is explicit and
aggregate overflow refuses the entire response with `amount.aggregate_limit`.

## Body size limits

| Route | Limit |
| --- | --- |
| JSON bodies | 1 MiB |
| `POST /api/export` | 4 MiB |
| `POST /api/transactions/print` | 4 MiB |
| `POST /api/import/commit` | 320 bytes per row for 50,000 rows, plus 64 KiB |
| `POST /api/profile/avatar` (PNG) | 2 MiB |
| `POST /api/models/export`, `POST /api/models/import-preview` | 64 MiB |
| `POST /api/files` | 15 MiB |
| `POST /api/public/backups/inspect` | 8 GiB |

A body larger than its limit is refused with `413` before it is read. The server may close the connection without
reading the rest; a browser can then report a network error instead of the `413` response (see
[KNOWN-LIMITATIONS.md](KNOWN-LIMITATIONS.md)).

## Static files

`GET /` serves `web/index.html`. The other static files are listed one by one in `STATIC_FILES`: the six style sheets,
the 17 JavaScript modules, fonts, icons, logos, the EU flag, the language registry and exactly one catalogue per registered
language. Any other path is refused; there is no directory listing and no path is built from the request.
