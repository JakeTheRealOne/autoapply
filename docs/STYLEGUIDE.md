# AutoApply style guide

A quiet work tool: warm paper neutrals, ink text, one teal accent. Color only means something
(accent = act/selected, status colors = status). Everything is a CSS variable in `index.html`'s `:root`;
dark mode swaps the same tokens under `:root[data-theme="dark"]`. The theme follows the system setting until you
pick one with the ☾/☀ button in the header; that choice is kept in the browser (`localStorage.theme`).

## Color tokens

| Token | Light | Dark | Use |
|---|---|---|---|
| `--bg` | `#f6f5f1` | `#131312` | App background, list header |
| `--surface` | `#ffffff` | `#1b1b19` | Panels, rail, rows, inputs |
| `--surface-2` | `#f0eee8` | `#252522` | Hover, segmented controls, pills |
| `--line` | `#e7e4dc` | `#2c2b28` | Dividers |
| `--line-strong` | `#d5d1c6` | `#3b3a36` | Input and button borders |
| `--fg` | `#1c1b19` | `#ecebe6` | Text |
| `--muted` | `#6e6a61` | `#9d998f` | Secondary text, labels |
| `--faint` | `#a8a398` | `#6a665e` | Placeholders, empty dots |
| `--accent` / `--accent-soft` | `#0d6e5a` / `#e2f1ec` | `#3fc29d` / `#16332b` | Primary buttons, selection, focus, NEW |
| `--todo` / `-soft` | `#8f5f00` / `#fbefd5` | `#e3b44f` / `#3a2e13` | To do |
| `--applied` / `-soft` | `#2b55c4` / `#e7edfb` | `#87a6f2` / `#1d2741` | Applied |
| `--bad` / `-soft` | `#b3261e` / `#fbe8e6` | `#f08a80` / `#3d1d1a` | Rejected, failed, remove |

## Type

System UI font, `13.5px/1.45` body. Scale: 11 (labels, uppercase +.05em), 12 (meta), 13.5 (body),
15 (detail title), 16 (brand). Weights: 400 body, 550 titles/buttons, 650 headings. Numbers use
`tabular-nums`. Keys and URLs use the system monospace font.

## Space and shape

4 px grid: gaps 4/6/8/12/16. Radius `--r: 7px` for panels and inputs, `--r-sm: 5px` for buttons and
pills (pills are fully round). Borders are 1 px; no shadows except floating layers (drawer, toast).
Controls are 30 px tall (small: 24 px).

## Components

- **Buttons:** primary (accent fill), ghost (surface + strong border), small, danger (red text).
- **Status pill:** soft background + strong text of the status color, fully round.
- **Row:** two lines (title, then meta with `·` separators); selected row = accent-soft + 3 px accent bar.
- **Dot:** 8 px company search state: accent = matches, faint = none, bad = failed, ring = never searched.
- **Focus:** 2 px accent outline, 1 px offset, on every interactive element.

## Motion

Motion only explains a change; nothing moves for decoration. Tokens: `--t-fast` 120 ms (hover, press, colour),
`--t` 200 ms (things appearing or leaving), `--ease` (fast start, soft stop).

- Hover and press: colour fades; buttons shrink to 95 % while pressed.
- Opening a posting or company: the detail rises in. On narrow screens the drawer slides in from the right.
- Keeping or dismissing a posting: its row slides out to the right before the list closes the gap.
- Toasts rise in from the bottom and fade out.
- Long work (search, suggest, tailor, rate fit, fill, check email): the button shows a spinner and is disabled.
- Switching tabs fades the content; switching theme cross-fades the colours.
- With the system's "reduce motion" setting on, all of this is instant (spinners become a static ring).
