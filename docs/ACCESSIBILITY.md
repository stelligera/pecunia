# Accessibility

This document states Pecunia's accessibility goal, what has been verified and where, the known limits, and the
rules developers follow to keep the interface accessible. It is written for developers and reviewers.

## Goal and status

The accessibility goal is conformance with **WCAG 2.2 level AA** for the local web interface.

The interface has passed an internal qualification against that goal. It is not a W3C certification or an
independent audit, and it does not guarantee conformance on configurations that were not evaluated.

| Aspect | Evaluated scope |
| --- | --- |
| Criteria | 55 success criteria of WCAG 2.2 levels A and AA (31 A, 24 AA): 47 pass, 8 not applicable, none open |
| Platform | Windows 11 |
| Browsers | Chromium-based: automated tests in Chromium, manual checks in Microsoft Edge |
| Languages | Italian (`it-IT`) and English (`en-GB`) |
| Assistive technology | Windows Narrator with Edge, observed manually |
| Zoom and reflow | Reflow at 320 CSS pixels, CSS zoom, Edge browser zoom at 200 % and 400 % |
| Print | Physical print of the recovery sheet |

Manual checks passed for the screen-reader announcement in Italian, physical recovery-sheet printing and the zoom
and display check. They do not establish English screen-reader behaviour, touch use or a Windows display scale
other than 100 %. A public conformance statement must refer to the evaluated release and be renewed when the
interface changes.

The criterion-by-criterion evaluation above was made on release 1.0.0. Release 1.1.0 changed the interface and was
not re-evaluated criterion by criterion: its automated accessibility tests passed, and the maintainer's manual checks
passed for Narrator with Edge (sign-in page, the «already open» page and the sidebar in Italian and English; the
transaction editor, confirmations and the inactivity-lock notice in Italian), real Edge zoom at 200 % and 400 %,
Windows display scaling at 125, 150, 175 and 200 %, real high-contrast themes, keyboard use and recovery-sheet
printing to PDF. The Narrator checks of import-mapping validation, the column-width dialog and a prolonged start-up
were not run and are deferred to a full WCAG 2.2 AA requalification planned for release 1.3.0.

## Known limits

- **Pronunciation.** When an English text appears inside the Italian interface (or the reverse), screen readers may
  pronounce it with the wrong voice even though the markup carries the correct `lang`. Not verified for English.
- **Table column announcements.** How screen readers announce column headers of some tables was not determined.
- **Password managers.** Generating a password with a browser or third-party password manager was not tested.
- **Touch.** Touch-only use was not tested.
- **Other platforms and browsers.** macOS, Linux, Firefox, Safari and other screen readers were not evaluated.

These limits are also listed in [KNOWN-LIMITATIONS.md](KNOWN-LIMITATIONS.md).

## Rules for developers

### Language

- `<html lang>` follows the interface language. A text shown from another catalogue (fallback) carries its own
  `lang`, and so do language names in the language selector.
- User data is never translated and keeps no language attribute.

### Names, roles and announcements

- Every control has an accessible name in both languages. Icon-only buttons have a translated `aria-label`; icons
  are `aria-hidden`.
- Errors use `role="alert"`; status messages use `role="status"`. A notification's live region contains only its
  message, not its close button.
- Invalid fields have `aria-invalid="true"` and an `aria-describedby` link to the message.
- Validation keeps a field's name separate from its reason. Nested labels declare a `data-field-caption` element;
  shared validation uses that caption while the reason is present, preserving any explicit author-supplied name.
  Existing description references and invalid state are restored on cleanup. Native label association and clicking
  still work. An accessibility-tree check of these properties does not establish spoken announcement order;
  simultaneous errors and delayed startup advice need real screen-reader observation in the changed interface.
- Meters, such as the password strength indicator, use `role="meter"` with a label.

### Keyboard and focus

- Everything is reachable and usable with the keyboard, in a logical order, with a visible focus indicator.
- Every drag operation has an alternative: reordering uses Move up and Move down buttons or Alt+Up and Alt+Down;
  column widths can be typed in a dialog or changed with arrow keys; the avatar crop has buttons and arrow keys.
- Dialogs move focus inside on opening and return it to the opener or to its replacement on closing. Escape cancels
  a dialog unless the dialog exists to prevent a loss (the inactivity warning).

### Timing

A protected profile locks after a period without activity, so the timing rules matter:

```mermaid
sequenceDiagram
  accTitle: Inactivity warning before a lock
  accDescr: Sixty seconds before the lock the interface shows a warning dialog with the remaining time. Choosing Continue session sends an activity message and rereads the state. If both succeed the session continues and focus returns. Choosing Lock now, or letting the time run out, locks the profile.
  participant U as User
  participant I as Interface
  participant E as Engine
  I->>U: warning 60 s before the lock: remaining time, Continue session, Lock now
  alt Continue session
    U->>I: activate Continue session
    I->>E: POST /api/session/activity
    I->>E: GET /api/state
    E-->>I: session still valid
    I->>U: close warning, restore focus and unsaved values
  else Lock now or time runs out
    I->>U: access page with password field
  end
```

- The user can set the interval from 5 to 240 minutes (default 15) in the profile settings.
- The warning shows the remaining time without announcing every second; a checkbox hides the countdown. Reading or
  focusing the warning never counts as activity.
- Notifications that time out (4 to 8 seconds) pause while hovered or focused; errors stay until dismissed.

### Visual presentation

- Text and interface contrast meet AA in light and dark themes. Colour is never the only carrier of meaning: amounts
  carry a sign, statuses carry text.
- Layouts reflow down to 320 CSS pixels and support text-spacing overrides without loss of content.
- Dashboard summary amounts, product balances and the deduction total retain the exact formatter text and reading
  order. Presentational spans and optional breaks keep digit groups, the sign prefix and the decimal tail readable
  when an amount cannot fit on one line. They add no alternate accessible label or duplicate monetary string.
- `prefers-reduced-motion: reduce` removes transitions. `forced-colors: active` uses the system palette.
- Target sizes meet the WCAG 2.2 minimum, or a documented exception applies (inline links, native controls).

## Checking a change

- Automated browser checks cover names, roles, focus, keyboard paths, contrast samples, reflow and both languages;
  see [TESTING.md](TESTING.md). They do not replace manual checks with a screen reader, real zoom and physical
  printing.
- A change to dialogs, focus, timing, notifications, colours or text needs the related automated test and, when it
  alters what assistive technology perceives, a manual check in both languages.
