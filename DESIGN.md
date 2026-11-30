---
name: Nightshift
description: Findings board and finding pass for a bug hunter that reports what the docs promise and the code breaks.
colors:
  ink: "#0b0d10"
  slate: "#1c2127"
  steel: "#555b63"
  panel: "#e6e8eb"
  stock: "#ffffff"
  rule: "#c5cad0"
  rule-strong: "#8d939a"
  text-soft: "#3b4148"
  alert: "#ffd400"
  alert-wash: "#fff4b8"
  code-ground: "#14181d"
  code-text: "#e6e9ed"
  night-ground: "#0b0d10"
  night-stock: "#161a1f"
  night-rule: "#2b3139"
  night-text: "#eef0f2"
typography:
  display:
    fontFamily: "Martian Mono, ui-monospace, monospace"
    fontSize: "clamp(2.75rem, 1.2rem + 5.6vw, 6rem)"
    fontWeight: 800
    lineHeight: 1.02
    letterSpacing: "-0.03em"
    fontVariation: "'wdth' 75"
  headline:
    fontFamily: "Martian Mono, ui-monospace, monospace"
    fontSize: "clamp(2.25rem, 1.4rem + 3.2vw, 4rem)"
    fontWeight: 800
    lineHeight: 1.05
    letterSpacing: "-0.025em"
    fontVariation: "'wdth' 75"
  title:
    fontFamily: "system-ui, -apple-system, Segoe UI, Roboto, sans-serif"
    fontSize: "1.75rem"
    fontWeight: 650
    lineHeight: 1.2
    letterSpacing: "-0.015em"
  body:
    fontFamily: "system-ui, -apple-system, Segoe UI, Roboto, sans-serif"
    fontSize: "1rem"
    fontWeight: 400
    lineHeight: 1.5
  data:
    fontFamily: "Martian Mono, ui-monospace, monospace"
    fontSize: "0.875rem"
    fontWeight: 400
    fontFeature: "'tnum' 1"
    fontVariation: "'wdth' 87.5"
  label:
    fontFamily: "Martian Mono, ui-monospace, monospace"
    fontSize: "0.75rem"
    fontWeight: 500
    letterSpacing: "0.06em"
    fontVariation: "'wdth' 87.5"
rounded:
  chip: "3px"
  control: "4px"
  panel: "6px"
  pass: "10px"
spacing:
  "1": "4px"
  "2": "8px"
  "3": "12px"
  "4": "16px"
  "5": "24px"
  "6": "32px"
  "7": "48px"
  "8": "72px"
components:
  chip-needs-review:
    backgroundColor: "{colors.alert}"
    textColor: "{colors.ink}"
    typography: "{typography.label}"
    rounded: "{rounded.chip}"
    padding: "3px 9px"
  chip-validated:
    backgroundColor: "{colors.ink}"
    textColor: "{colors.stock}"
    typography: "{typography.label}"
    rounded: "{rounded.chip}"
    padding: "3px 9px"
  chip-outline:
    textColor: "{colors.ink}"
    typography: "{typography.label}"
    rounded: "{rounded.chip}"
    padding: "3px 9px"
  button-primary:
    backgroundColor: "{colors.ink}"
    textColor: "{colors.stock}"
    typography: "{typography.label}"
    rounded: "{rounded.control}"
    padding: "0 24px"
    height: "48px"
  button-primary-hover:
    backgroundColor: "{colors.stock}"
    textColor: "{colors.ink}"
  button-secondary:
    textColor: "{colors.ink}"
    typography: "{typography.label}"
    rounded: "{rounded.control}"
    padding: "0 24px"
    height: "48px"
  tab-selected:
    backgroundColor: "{colors.ink}"
    textColor: "{colors.stock}"
    typography: "{typography.label}"
    padding: "8px 16px"
  board-row-changed:
    backgroundColor: "{colors.alert-wash}"
    textColor: "{colors.ink}"
---

# Design System: Nightshift

## Overview

**Creative North Star: "The Departure Board"**

A run is a departures board and every finding is a boarding pass. The board ranks findings by how urgently they need a person and reranks in place when a running campaign changes them; a finding opens as a segmented pass with fixed fields, a perforated stub and a scan strip derived from its contract hash, so a forwarded copy is recognisable.

The system is flat, ruled and high contrast: ink bands, white card stock on a cool grey panel, hairline rules for structure, and exactly one alert colour. Condensed monospace carries identity, data and labels; a plain system sans carries prose, because evidence has to be read, not admired.

Density is a board's density: tight rows, tabular figures, labels above values. Quiet comes from the ruling, never from decoration.

**Key Characteristics:**
- One alert yellow, reserved for what needs a human or changed since you looked
- Condensed Martian Mono for names, numerals, labels and code; system sans for prose
- Ruled rows and vertical segment dividers instead of cards and shadows
- The pass: segmented fields, a perforated tear line, a hash-derived scan strip
- Light by default for daylight triage, a true dark board under the dark system theme

## Colors

A printed transit document: cool neutral stock and ink, with one signal colour.

### Primary
- **Gate Change Yellow** (alert): the only accent. Waiting-on-a-human chips, counts and notices, the selected run's edge in the rail, and held change washes on board rows. Buttons, hovers and decoration never use it.

### Neutral
- **Departure-Board Ink** (ink): header and footer bands, text, filled chips, the validated stamp.
- **Terminal Panel** (panel) and **Pass Stock** (stock): page ground and the card stock that boards, passes and tables are printed on.
- **Hairline Rule** (rule) and **Perforation Rule** (rule-strong): every structural line, including the dashed tear line.
- **Steel Label** (steel) and **Soft Ink** (text-soft): labels, metadata and secondary prose.
- **Terminal Ground** (code-ground): code and recorded results in both themes.
- **Night Board, Night Stock, Night Rule, Night Text**: the dark theme, applied with the system dark preference or the viewer's theme toggle. The pass is the exception: it stays white stock with ink type in every theme, a printed card on a dark board.

### Named Rules
**The Gate Change Rule.** Yellow means a human is needed or something changed. It is never decoration, never a button fill, never a hover state.

## Typography

**Display Font:** Martian Mono at 75% width (with ui-monospace fallback), self-hosted, OFL
**Body Font:** the platform system sans (system-ui)
**Label/Mono Font:** Martian Mono at 87.5% width

**Character:** A condensed board face for names, numerals and labels against an unremarkable reading sans, so identity is loud and evidence is easy.

### Hierarchy
- **Display** (800, clamp 2.75 to 6rem, 1.02): the run's library name; the site's hero line at up to 5.25rem.
- **Headline** (800, clamp 2.25 to 4rem, 1.05): section titles on the public site, empty-state titles.
- **Title** (650 sans, 1.75rem, 1.2): a finding's title on its pass; field titles at 1.25rem.
- **Body** (400 sans, 1rem, 1.5): prose, capped near 75ch.
- **Data** (mono 87.5%, 0.875 to 1rem, tabular): ids, costs, counts, hashes, relation names.
- **Label** (mono 87.5%, 500, 0.75rem, 0.06em, uppercase): field labels above values, table headers, chips, buttons.

### Named Rules
**The Two Voices Rule.** Mono speaks for identity, numbers, labels and code; sans speaks for sentences. A sentence set in mono is a costume.

## Layout

The viewer is a two-column shell: a runs rail (15 to 18rem) beside a fluid stage with 24 to 48px gutters. The run header stacks the monumental name, a strip of labelled segments (auto-fit, min 8.5rem) and notices; the findings board is a full-width ruled table; run details sit under a segmented tab strip. A finding opens as its own route: the pass (body plus a 14 to 17rem stub), then five numbered fields laid out as label column (12 to 16rem) and content column. The public site uses an 84rem container with a 5:7 hero (headline beside the live board).

Spacing follows a 4px base (4, 8, 12, 16, 24, 32, 48, 72px) with more space above a section than inside it. Breakpoints: at 1100px the pass stub moves below the pass and fields go single-column; at 860px the rail becomes a horizontal scroll strip above the stage; at 640px board rows become stacked cards with number and status on the first line and tabs scroll sideways.

## Elevation & Depth

Flat by construction. Depth is printed, not lit: stock on panel, 1px rules, dashed perforations and two semicircular notches where the stub tears away. There are no shadows. Motion is limited to the board's in-place rerank (520ms, ease-out cubic-bezier(0.16, 1, 0.3, 1)) when a live run changes, 160 to 220ms colour transitions on hover, and the held change wash fading once seen. Reduced motion removes all of it.

### Named Rules
**The Ruling Rule.** Structure comes from 1px rules and segment dividers on flat stock. No shadows, no gradients, no nested cards.

## Shapes

Small, square-shouldered corners: 3px on chips and number boxes, 4px on buttons and excerpt blocks, 6px on panels, tables and code, 10px on the pass. Status marks are rectangles; replay pips are narrow bars; the only circles are the stub notches and the live dot.

## Components

### Buttons
- **Shape:** gently squared (4px), 48px tall on the site, 44px in the pass stub.
- **Primary:** filled ink with white mono-caps label; hover inverts to stock with ink text.
- **Secondary:** transparent with a 1.5px ink outline; hover fills ink.
- **Stub actions:** the first action is filled ink, the rest outlined; hovers invert. A completed copy flashes yellow (a change the reader caused) and the stub status line says what happened.

### Chips
- **Style:** mono caps label in a 1px outline (3px corners). Needs review: yellow fill. Validated and confirmed: ink fill. Unresolved and reproduced: ink outline. Anomaly: dashed soft outline. Ruled out: steel outline. Sample data: dashed ink outline.

### Navigation
- **Header band:** ink, 56px, condensed wordmark beside a bar-code mark; mono caps links turning yellow on hover.
- **Runs rail:** ruled list; the selected run fills with stock and lights a 6px yellow edge; each run carries a four-cell segmented count row (review, valid, open, out) and only a nonzero review cell turns yellow. Under 860px the rail is a horizontal strip that scrolls the selected run into view.
- **Tabs:** a segmented outline strip; the selected tab fills ink.

### Findings Board
- Ruled table on stock under an ink head row (column labels in band-soft): number, documented behaviour (with contract id beneath), relation, replay pips, check tally, cost, status chip. Ruled-out rows strike their number. A row that changed during a live run holds a yellow wash until hovered or focused.

### Finding Pass
- White stock card (10px) in every theme: finding id and contract, the title, a route line (documentation promises, not-equal mark, observed) set in condensed mono at up to 4.5rem when both values are short, five labelled segments, and a scan strip drawn from the contract hash. A dashed perforation with notches separates the stub, which hands the finding on: copy as issue, copy link, print.

### Notices
- A full-height icon cell beside the message: yellow for waiting on review, ink for a stopped run, dashed outline for sample data.

## Do's and Don'ts

### Do:
- **Do** rank findings by status (needs review, validated, confirmed, reproduced, unresolved, anomaly, ruled out) and keep ruled-out rows visible with a struck number.
- **Do** print every finding with the same five numbered fields, empty ones printed as empty.
- **Do** label synthetic data on every surface it appears: a dashed SAMPLE chip and a dashed notice.
- **Do** set labels in Martian Mono at 87.5% width, 0.75rem, 0.06em tracking, uppercase, above the value they label.
- **Do** keep row and segment structure on 1px hairlines (#c5cad0 light, #2b3139 dark).

### Don't:
- **Don't** use the alert yellow for anything that does not need a person or has not changed.
- **Don't** add drop shadows, gradients or glass; the board is printed, not floating.
- **Don't** put travel words (flight, gate, boarding) into labels; the metaphor lives in form, never in copy.
- **Don't** render report strings as HTML; reports are untrusted text.
- **Don't** put a small label above a heading; labels sit above data values only.
