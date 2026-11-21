---
name: ReviewGuard Editorial Integrity System
colors:
  surface: '#f8f9ff'
  surface-dim: '#d0dbed'
  surface-bright: '#f8f9ff'
  surface-container-lowest: '#ffffff'
  surface-container-low: '#eff4ff'
  surface-container: '#e5eeff'
  surface-container-high: '#dfe9fb'
  surface-container-highest: '#d9e3f5'
  on-surface: '#121c29'
  on-surface-variant: '#44474d'
  inverse-surface: '#27313f'
  inverse-on-surface: '#eaf1ff'
  outline: '#75777d'
  outline-variant: '#c4c6cd'
  surface-tint: '#505f77'
  primary: '#000c1f'
  on-primary: '#ffffff'
  primary-container: '#132338'
  on-primary-container: '#7b8ba4'
  inverse-primary: '#b8c7e3'
  secondary: '#006c53'
  on-secondary: '#ffffff'
  secondary-container: '#95f1d0'
  on-secondary-container: '#007057'
  tertiary: '#240002'
  on-tertiary: '#ffffff'
  tertiary-container: '#4e0008'
  on-tertiary-container: '#ef5455'
  error: '#ba1a1a'
  on-error: '#ffffff'
  error-container: '#ffdad6'
  on-error-container: '#93000a'
  primary-fixed: '#d4e3ff'
  primary-fixed-dim: '#b8c7e3'
  on-primary-fixed: '#0b1c31'
  on-primary-fixed-variant: '#38485e'
  secondary-fixed: '#98f4d3'
  secondary-fixed-dim: '#7cd8b8'
  on-secondary-fixed: '#002117'
  on-secondary-fixed-variant: '#00513e'
  tertiary-fixed: '#ffdad7'
  tertiary-fixed-dim: '#ffb3af'
  on-tertiary-fixed: '#410005'
  on-tertiary-fixed-variant: '#91081a'
  background: '#f8f9ff'
  on-background: '#121c29'
  surface-variant: '#d9e3f5'
typography:
  headline-xl:
    fontFamily: Newsreader
    fontSize: 36px
    fontWeight: '600'
    lineHeight: 44px
  headline-xl-mobile:
    fontFamily: Newsreader
    fontSize: 28px
    fontWeight: '600'
    lineHeight: 36px
  headline-lg:
    fontFamily: Newsreader
    fontSize: 28px
    fontWeight: '600'
    lineHeight: 36px
  headline-lg-mobile:
    fontFamily: Newsreader
    fontSize: 22px
    fontWeight: '600'
    lineHeight: 30px
  headline-md:
    fontFamily: Newsreader
    fontSize: 22px
    fontWeight: '500'
    lineHeight: 28px
  headline-sm:
    fontFamily: Newsreader
    fontSize: 18px
    fontWeight: '500'
    lineHeight: 24px
  body-lg:
    fontFamily: Source Sans 3
    fontSize: 16px
    fontWeight: '400'
    lineHeight: 24px
  body-md:
    fontFamily: Source Sans 3
    fontSize: 14px
    fontWeight: '400'
    lineHeight: 20px
  body-sm:
    fontFamily: Source Sans 3
    fontSize: 12px
    fontWeight: '400'
    lineHeight: 18px
  label-lg:
    fontFamily: JetBrains Mono
    fontSize: 13px
    fontWeight: '500'
    lineHeight: 18px
    letterSpacing: 0.02em
  label-md:
    fontFamily: JetBrains Mono
    fontSize: 11px
    fontWeight: '500'
    lineHeight: 16px
    letterSpacing: 0.04em
  label-sm:
    fontFamily: JetBrains Mono
    fontSize: 10px
    fontWeight: '500'
    lineHeight: 14px
    letterSpacing: 0.05em
rounded:
  sm: 0.125rem
  DEFAULT: 0.25rem
  md: 0.375rem
  lg: 0.5rem
  xl: 0.75rem
  full: 9999px
spacing:
  gutter: 1rem
  gutter-lg: 1.5rem
  margin: 1rem
  margin-md: 1.5rem
  margin-lg: 2.5rem
  space-xs: 0.25rem
  space-sm: 0.5rem
  space-md: 0.75rem
  space-lg: 1rem
  space-xl: 1.5rem
  space-2xl: 2rem
---

## Brand & Style

This design system embodies scholarly rigor, unflinching precision, and intellectual authority. Designed specifically for academic journal editors, editorial boards, and research integrity officers, the visual language balances the timeless dignity of legacy peer-reviewed publications with the rapid analytical clarity of a contemporary intelligence terminal. 

The aesthetic style merges **Modern Editorial Precision** with **Functional Data Density**:
- **Pristine Academic Authority:** High legibility, crisp structural rules, and measured editorial contrast evoke the gravitas of premier university presses.
- **Analytical Intelligence:** Information is organized with surgical discipline, allowing editors to digest intricate institutional histories and co-authorship evidence in seconds.
- **Calm, High-Trust Demeanor:** Avoids sensationalist alerts; instead, it presents investigative findings with absolute neutrality, robust verification trails, and contextual citations.

## Colors

The palette employs a deep Oxford navy foundation (`#132338`) paired with neutral cool slates to evoke scholarly gravitas. Functional status indicators serve as the primary cognitive anchors, engineered specifically for high-stakes decision-making:

- **Primary Canvas & Neutral Surfaces:**
  - Base Background: `#F8F9FA`
  - Elevated Container: `#FFFFFF`
  - Subdued / Inactive Borders: `#DDE2E8`
  - Neutral Secondary Slate: `#505A69`
- **Verdict & Status Palettes:**
  - **CLEAR (Emerald):** `#0D7A5F` (Surface: `#EDF7F4`, Border: `#B8E3D7`) — No rule fired: no recent co-authorship (R1), no shared current or recent institution (R2, R3), no shared recent co-authors (R4), not an author (R5), data complete (R6), suggested email checks out (R7).
  - **FLAG (Amber-Orange):** `#D96B00` accent, `#A65200` for text (Surface: `#FFF5EA`, Border: `#FCD8B0`) — Needs editor judgement: shared an institution with an author within the policy window (R3), shares ≥ N recent co-authors with an author (R4), or an author-suggested reviewer with a free-mail or mismatched email domain (R7). Inviting requires an override with a written justification.
  - **CONFLICT (Ruby Red):** `#C23338` (Surface: `#FDF1F2`, Border: `#F6BEC2`) — Hard disqualifier, never overridable: co-authored with a manuscript author within the policy window (R1), same current institution (R2), or is a manuscript author (R5).
  - **UNVERIFIED (Violet/Slate):** `#5E5B94` (Surface: `#F4F3F9`, Border: `#D5D2E8`) — Data missing or ambiguous (R6): person not found, no affiliation on record, same-name record without ORCID, a failed lookup, or an unresolved manuscript author. Never treated as CLEAR.
  - **OVERLOADED (Academic Blue):** `#1E65B8` (Surface: `#EFF5FC`, Border: `#BDD6F5`) — A badge, not a verdict (R8): active reviews at or above the policy limit (default 3). Shown but not ranked.

All verdict tokens meet WCAG AAA contrast ratios against their respective tint backgrounds for rapid scanning on mobile and desktop viewports.

## Typography

The typographic hierarchy utilizes a deliberate tripartite structure:

1. **Newsreader (Editorial & Headlines):** Infuses traditional journal gravitas into paper titles, candidate reviewer names, and section partitions. It maintains authentic editorial warmth without sacrificing crisp digital execution.
2. **Source Sans 3 (Primary Interface & Body):** A humanist grotesque optimized for dense academic reading, conflict explanations, and editorial notes. It remains open and legible at small sizes on touchscreens.
3. **JetBrains Mono (Systematic & Evidence Data):** Carries all technical metadata, including rule references (`R1`–`R8`), expertise and similarity scores, DOI strings, ORCID IDs, and timestamps. Its fixed metric prevents horizontal jitter during asynchronous vetting scans.

## Layout & Spacing

The layout operates on a disciplined fluid grid calibrated for data-heavy inspection views:
- **Mobile (< 768px):** Single-column stack. Page margins set to `margin` (`1rem`). Reviewer records render as modular cards with full-width swipeable evidence ribbons. Sticky bottom action bar for primary editorial actions (Approve, Disqualify, Override).
- **Tablet (768px – 1024px):** 6-column grid with `gutter` (`1rem`) and `margin-md` (`1.5rem`). Split-view layouts allow previewing paper metadata adjacent to reviewer conflict tables.
- **Desktop (≥ 1025px):** 12-column grid capped at 1440px max-width, with `gutter-lg` (`1.5rem`) and `margin-lg` (`2.5rem`). Supports side-by-side triage: manuscript conflict overview on the left (4 columns) and interactive reviewer evaluation stream on the right (8 columns).
- **Rhythm:** Spacing follows strict multiples of `0.25rem` (4px). Component interiors use tight bounds (`space-sm` to `space-md`) to ensure critical evidentiary details appear above the fold.

## Elevation & Depth

This system avoids heavy drop shadows in favor of **Tonal Layering and Low-Contrast Structural Rules**, keeping the visual focus squarely on data integrity:

- **Flat Canvas Layering:**
  - Base layer: `#F8F9FA` (Desk background).
  - Surface layer: `#FFFFFF` (Data tables, vetting dossiers, and card panels).
  - Inset layer: `#F1F3F5` (Evidence quotes, parsed citation snippets, and rule detail boxes).
- **Hairline Outlines:** Surfaces are demarcated by a 1px solid border (`#DDE2E8`). Interactive or hovered cards transition to `#132338` without increasing line thickness.
- **Micro Ambient Shadows:** Shadow is reserved exclusively for floating operational overlays (e.g., dropdown triage actions, filter menus, and modal evidence inspection panels):
  - `box-shadow: 0 4px 16px -2px rgba(19, 35, 56, 0.08), 0 2px 4px -1px rgba(19, 35, 56, 0.04);`
- **Alert States:** Border colors change dynamically to match verdict tokens (`#B8E3D7`, `#FCD8B0`, `#F6BEC2`, etc.), providing immediate status detection without shifting component dimensions.

## Shapes

The design uses **Soft (Level 1)** geometric boundaries to preserve an orderly, institutional feel:
- **Standard UI Elements (`0.25rem` / 4px):** Applied to tabular rows, inputs, micro-chips, action buttons, and DOI citation callouts.
- **Structural Containers (`rounded-lg` / `0.5rem` / 8px):** Applied to candidate assessment cards, rule evaluation matrices, and floating dialogs.
- **High-Density Data Badges:** Retain a subtle `0.25rem` corner radius rather than a full circular pill, reinforcing the aesthetic of formal index cards and data sheets.

## Components

### Verdict Status Badges
- **CLEAR:** Emerald background tint, `#0D7A5F` border and text, prefixed by an SVG checkmark icon (`✓`).
- **FLAG:** Amber background tint, `#D96B00` border and text, prefixed by an alert triangle (`▲`).
- **UNVERIFIED:** Violet background tint, `#5E5B94` border and text, prefixed by a question mark (`?`).
- **CONFLICT:** Ruby background tint, `#C23338` border and text, prefixed by an octagonal cross (`✕`).
- **OVERLOADED:** Academic blue background tint, `#1E65B8` border and text, prefixed by an operational cycle icon.
- *Layout:* Rendered with `label-md` in `JetBrains Mono`, 4px padding-y, 8px padding-x, and unified 1px border.

### Micro-Chips for Rules (R1–R8)
- Compact, monospaced indicators denoting automated heuristics (e.g., `R1 · Recent co-author`, `R3 · Shared institution`, `R6 · Data missing`). Rules are deterministic code, so chips never carry a confidence value.
- Default: `#F1F3F5` background, `#505A69` text, `0.25rem` radius.
- Triggered: Matches the status tint of the highest severity finding triggered by that rule.
- Interactive: Tapping on mobile or hovering on desktop reveals a bottom drawer or tooltip with specific evidentiary metadata.

### Evidence Callouts & DOI Citations
- Encased in a `space-md` padded container with a 2px left border keyed to the verdict level.
- Co-authored manuscript titles are set in `Source Sans 3` semi-bold italic, accompanied by interactive DOI chips styled with a monospaced font and an external link indicator.
- Shows the evidence itself instead of a confidence value: the paper title, year and DOI, or the institution and its overlap years.

### Tabular Cards & Candidate Dossiers
- Bordered modular containers displaying the candidate's name in `headline-sm` (`Newsreader`), current institution, ORCID, papers indexed, and current review load.
- Desktop presents a synchronized multi-column grid; mobile automatically stacks metadata and expands the interactive hit target to 48px minimum for tap-driven evaluation.

### Form Inputs & Checkboxes
- **Inputs:** 1px solid border (`#DDE2E8`), white background, focusing to a 1px `#132338` border with a 2px neutral focus ring (`#132338` at 15% opacity).
- **Checkboxes:** Squared with a `0.25rem` radius; checked state fills with `#132338` and a crisp white tick.

### Editorial Action Buttons
- **Primary (Assign / Confirm Exemption):** Deep Oxford navy fill (`#132338`), white text, no shadow.
- **Destructive (Exclude Reviewer):** `#FDF1F2` fill, `#C23338` text and border.
- **Secondary / Plain:** Clear background, `#505A69` border, hover fills to `#F1F3F5`.