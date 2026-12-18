# Changing the look: design tokens

This guide is for anyone who wants to adjust Pecunia's spacing and shapes without programming: for example, to move
the panels of the Settings screen one pixel further apart. The values live in one place, the first rule of
[`web/css/foundation.css`](../web/css/foundation.css). This guide explains what they mean; the CSS file holds the
values. The reference rules for the visual system are in [DESIGN.md](DESIGN.md#visual-system).

## What a token is

A token is a named value written once, such as `--panel-gap:24px;`. Rules elsewhere use it by name, for example
`margin-top:var(--panel-gap)`, so changing the one line changes every place that means "the space between two
panels", and nothing else. All sizes are CSS pixels (`px`). A CSS pixel is not a screen pixel: on a high-density
screen or at 200 % zoom one CSS pixel covers several screen pixels. Browser zoom changes the reported CSS viewport;
CSS `zoom` changes an element's layout scale and does not make viewport media queries equivalent to a narrower
window. Resizing the viewport and enlarging text alone are separate checks. Changing device pixel ratio is not a
substitute for real browser zoom.

Three kinds of space appear in the names:

| Word | What it is | Example |
| --- | --- | --- |
| `gap` | Space *between* items placed side by side or one under another | between two panels, between buttons in a row |
| `padding` | Space *inside* a box, between its border and its content | inside a panel |
| `margin` (in the names: `space-before`, `space-after`) | Space *outside* a box, pushing its neighbours away | above and below a page title |

## The main tokens

"Smaller windows" lists the values the token takes at the widths shown; they are set just below the first rule of
`foundation.css`, under "Responsive values of the spacing tokens". Changing the main value does not change them.

| Token | Meaning | Value | Smaller windows | Used by |
| --- | --- | --- | --- | --- |
| `--page-padding-inline` | Left and right space of the main area | 46 px | 65 px from 1500 px wide; 25 px up to 1150; 20 px up to 800; 16 px up to 480 | every screen |
| `--page-padding-block-start` | Space above the page title row | 26 px | 20 px up to 800; 16 px up to 480 | every screen |
| `--page-padding-block-end` | Space below the last panel of a screen | 64 px | 60 px up to 800; 56 px up to 480 | every screen |
| `--content-max-width` | Widest the content of a screen can be (from the left edge of the panels to their right edge); on wider windows the content is centred beside the navigation | 1670 px | - | every screen |
| `--page-header-space-before` | Space above a screen's title and its buttons | 35 px | 25 px up to 800 | every screen, including the pinned Movements header |
| `--page-header-space-after` | Space between a screen's title row and its content | 28 px | - | every screen, the pinned Dashboard and Movements controls |
| `--sticky-bar-padding-block` | Space above and below the buttons of a pinned bar | 15 px | - | the pinned Dashboard controls and Movements actions (the pinned table header follows below them) |
| `--section-gap` | Space between the blocks of the Dashboard (summary, deductions, products, goals, annual summary, charts, planned and recent movements) and of the import review (destination, counts, messages, toolbar, footer) | 24 px | - | Dashboard, import review, the automatic-check preference of the updates dialog |
| `--panel-gap` | Space between the cards or panels inside one block, across and down: summary cards, product cards, goal panels, chart panels; between Settings panels; between the import preview count cards | 24 px | - | Dashboard, Settings, Import |
| `--panel-padding` | Space inside a panel | 23 px | 20 px up to 1150 | all panels, the import panel included, except those with their own padding: tables, the Movements filter panel and, on very narrow windows, the Settings products and rules panels |
| `--panel-radius` | Corner rounding of panels and Dashboard summary cards | 11 px | - | panels, summary cards, the pinned Movements table header |
| `--panel-heading-gap` | Space between a panel's title and its content | 21 px | - | all panel titles |
| `--control-radius` | Corner rounding of text fields, lists, the file picker and ordinary buttons | 6 px | - | all form fields, the password and product picker fields, standard buttons (`.primary`, `.secondary`); the date picker button follows it inside the field border |
| `--control-min-height` | Smallest height of an ordinary control, so a field and the button beside it line up | 40 px | - | labelled single-line fields and lists, ordinary filters, date fields, standard buttons (`.primary`, `.secondary`) and the deduction copy action; compact buttons (`.small`) keep `--button-compact-min-height`; a minimum, so larger text still grows the control |
| `--action-gap` | Space between the buttons and lists of an action bar | 10 px | screen headers use 7 px up to 800 px, and the Movements header 8 px up to 600 px | screen headers, Movements selection and secondary actions, Settings section and panel actions, import mapping actions and review footer, table toolbars |
| `--table-header-padding-block` | Space above and below the text of a table heading | 12 px | - | data tables (the Movements, planned and other tables using the shared heading, the file samples of the import screen and model editor, and the effect tables of the deletion and transfer-unlinking dialogs; tables with their own heading padding, such as the annual summary, the model test sample and exchange tables, keep it) |
| `--table-cell-padding-block` | Space above and below the text of a table cell | 16 px | - | data tables, including the import file samples |
| `--table-cell-padding-inline` | Space left and right of the text in table headings and cells | 17 px | - | data tables, including the import file samples |
| `--message-icon-size` | Size of the type icon of a message | 20 px | - | notifications (toasts) and permanent message boxes |
| `--message-icon-gap` | Space between a message's icon and its text | 12 px | - | notifications (toasts) and permanent message boxes |
| `--notice-padding-block` | Space above and below the content of a message box | 13 px | 15 px inside dialogs | permanent message boxes (`.notice`); the icon follows it |
| `--notice-padding-inline` | Space left and right of a message box's content (the icon sits in the left space) | 16 px | 15 px inside dialogs | permanent message boxes |
| `--notice-radius` | Corner rounding of a message box | 7 px | - | permanent message boxes (notifications keep their own 8 px) |
| `--loader-height` | Thickness of a loading or progress bar | 6 px | - | every `<progress>`: the start screen, the update check and the update download |
| `--loader-radius` | Corner rounding of a loading bar | 3 px | - | every `<progress>`; half the height makes the ends fully round, so change it with `--loader-height` |

The loading bar colours are palette roles: `--loader-track` (the neutral track, from `--line`) and `--loader-fill`
(the indicator, from `--green`); both follow the theme. `--sticky-fade` is the soft shade under a pinned heading
(the Dashboard and Movements bars) and `--dialog-header-shade` the stronger one under a dialog heading over its scrolled
body, both set in each palette. The message box colours are the existing `--info-*`,
`--success-*`, `--warning-*` and `--error-*` roles, shared with the notifications.

The same rule also holds earlier tokens: type sizes (`--font-*`), standard and compact buttons (`--button-*`; their
corners use `--control-radius`), the Settings section spacing (`--settings-section-*`) and the dialog spacing
scale (`--dialog-space-5` to `--dialog-space-25`). The colours are in the light and dark palettes that follow.

Some sizes are deliberately not tokens: a value used by one component only stays in that component's rule, and two
equal numbers with different purposes are kept apart so that changing one does not move the other. Shapes of their
own keep their radius: icon buttons, menus, badges, notifications, tooltips, round buttons and the product and rule
headings. The start screen sets its logo size (64 px, as in the About dialog), the space below the logo (24 px),
the bar width (twice the logo) and the wait before its "taking longer than expected" hint (`--startup-hint-delay`,
15 s) as local properties of `.startup-notice` in `layout.css`.

On the Dashboard, `--section-gap` separates blocks and `--panel-gap` separates the cards or panels inside a block,
whatever the direction. The vertical space between two blocks is declared by only one of them, so the token is the
distance you see, also when a block is hidden or the controls are pinned. The forecast warning and the notice about
movements to classify, first below the controls, are blocks too: each declares `--section-gap` after itself
(message boxes elsewhere keep 16 px, except in the import review, where every shown block has `--section-gap` above it
and no bottom margin, so messages, counts and footer are all one token apart; the toolbar keeps its short distance to
its table). The space between the controls and the first block, and the line above the
summary cards, keep their own spacing. The summary cards keep `--panel-gap` between them also when a long amount
moves the last card to a second line.

**Pinned bars.** `--sticky-bar-padding-block` sets the space above and below the pinned buttons; the pinned table
header of Movements follows the bar's bottom edge, which the interface measures, so no other value needs changing.
Up to about 20 px the pinned Movements bar stays within the space its normal row reserves; a larger value makes the
content below move down by the excess when the bar pins.

**Import screen.** The import panel follows `--content-max-width`, `--page-padding-inline` and `--panel-padding`
like the other panels. Its fields keep one local gap (16 px, in the import rules of `screens.css`), not a token:
it is the import form's own spacing and the model editor dialog uses the dialog spacing instead. The preview count
cards follow `--panel-gap`, the action rows `--action-gap`, the row problem box the message box tokens, and the
review table heading `--table-header-padding-block`. The file sample uses the three table padding tokens and
`--panel-radius`; its box height is derived from them (heading, seven rows of one line each, `1lh` per line), so
changing a table padding token changes the sample's height and it still ends at a whole row. The two source
samples add the measured horizontal scrollbar block space through the local `--sample-scrollbar-height` property.
This is a runtime measurement, not an appearance token: overlay chrome contributes zero, classic chrome contributes
its actual size in unscaled CSS units. It is not applied to review or deletion tables with variable-height rows.

## Trying a change, then keeping it

1. In the browser window that shows Pecunia, right-click anywhere and choose **Inspect**.
2. In the Elements panel select the `<html>` element. In the Styles pane find the `:root` rule from `foundation.css`.
3. Click the value of a token, for example `--panel-gap: 24px`, type `25px` and press Enter. The page changes at
   once; nothing is saved, and reloading the page restores it.
4. To keep the change, open `web/css/foundation.css` in a text editor, change the same line to
   `--panel-gap:25px;`, save, and reload Pecunia.

If the change should also apply to smaller windows, check the "Smaller windows" column: those values are separate
lines in the responsive block of the same file.

## Take care with

- **Text must fit.** Do not make a padding or gap so small that text touches a border, nor so large that controls are
  pushed out of a narrow window. Check the screen at a narrow width (about 400 px) and at 200 % zoom.
- **Focus outlines** need room: a keyboard focus ring extends about 5 px beyond a control. Very small gaps between
  buttons can make neighbouring rings overlap.
- **Readability.** Smaller type and weaker colour contrast can break the WCAG 2.2 AA target; see
  [ACCESSIBILITY.md](ACCESSIBILITY.md) before changing type sizes or colours.
- **Pinned headers.** `--page-header-space-before` and `--page-header-space-after` also place the pinned controls
  of the Dashboard and Movements. After changing them, scroll those screens on a large window and check that the
  controls stay aligned with the title.
- **Content width and the pinned Dashboard.** The Dashboard pins its controls beside the title only when the content
  is at least 1130 px wide. A `--content-max-width` below 1130 px would keep it in normal flow on every window.
