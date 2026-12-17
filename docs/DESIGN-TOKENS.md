# Changing the look: design tokens

This guide is for anyone who wants to adjust Pecunia's spacing and shapes without programming: for example, to move
the panels of the Settings screen one pixel further apart. The values live in one place, the first rule of
[`web/css/foundation.css`](../web/css/foundation.css). This guide explains what they mean; the CSS file holds the
values. The reference rules for the visual system are in [DESIGN.md](DESIGN.md#visual-system).

## What a token is

A token is a named value written once, such as `--panel-gap:22px;`. Rules elsewhere use it by name, for example
`margin-top:var(--panel-gap)`, so changing the one line changes every place that means "the space between two
panels", and nothing else. All sizes are CSS pixels (`px`). A CSS pixel is not a screen pixel: on a high-density
screen or at 200 % zoom one CSS pixel covers several screen pixels, so the proportions stay the same.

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
| `--section-gap` | Space between the large blocks of the Dashboard (summary cards, deductions, balances, annual table, planned movements) | 24 px | - | Dashboard |
| `--panel-gap` | Space between two panels one under another, and between the two Dashboard chart panels | 22 px | the chart panels use 16 px up to 1150 | Dashboard, Settings |
| `--panel-padding` | Space inside a panel | 23 px | 20 px up to 1150 | all panels except those with their own padding: tables, the Movements filter panel, the import panel and, on very narrow windows, the Settings products and rules panels |
| `--panel-radius` | Corner rounding of panels and Dashboard summary cards | 11 px | - | panels, summary cards, the pinned Movements table header |
| `--panel-heading-gap` | Space between a panel's title and its content | 21 px | - | all panel titles |
| `--control-radius` | Corner rounding of text fields, lists and the file picker | 6 px | - | all form fields |
| `--action-gap` | Space between the buttons and lists of a screen's header and of the Movements action bars | 10 px | screen headers use 7 px up to 800 px, and the Movements header 8 px up to 600 px | screen headers, Movements selection and secondary actions |
| `--table-header-padding-block` | Space above and below the text of a table heading | 15 px | - | data tables |
| `--table-cell-padding-block` | Space above and below the text of a table cell | 16 px | - | data tables |
| `--table-cell-padding-inline` | Space left and right of the text in table headings and cells | 17 px | - | data tables |

The same rule also holds earlier tokens: type sizes (`--font-*`), standard and compact buttons (`--button-*`, with
`--button-radius` for button corners), the Settings section spacing (`--settings-section-*`) and the dialog spacing
scale (`--dialog-space-5` to `--dialog-space-25`). The colours are in the light and dark palettes that follow.

Some sizes are deliberately not tokens: a value used by one component only stays in that component's rule, and two
equal numbers with different purposes are kept apart so that changing one does not move the other.

## Trying a change, then keeping it

1. In the browser window that shows Pecunia, right-click anywhere and choose **Inspect**.
2. In the Elements panel select the `<html>` element. In the Styles pane find the `:root` rule from `foundation.css`.
3. Click the value of a token, for example `--panel-gap: 22px`, type `23px` and press Enter. The page changes at
   once; nothing is saved, and reloading the page restores it.
4. To keep the change, open `web/css/foundation.css` in a text editor, change the same line to
   `--panel-gap:23px;`, save, and reload Pecunia.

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
