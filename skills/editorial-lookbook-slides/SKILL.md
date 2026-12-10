---
name: editorial-lookbook-slides
description: Preferred editorial architectural lookbook format for Google Slides decks (16:9 720x405pt, warm charcoal-and-alabaster sandwich rhythm, alternating image/spec spreads, contact-sheet gallery, 3-tier matrix, Top-3 closing, and 100% full-res human-eye visual QA). Activate whenever the user asks for a design lookbook, architectural proposal, or multi-option visual comparison presentation.
---

# Editorial Lookbook Slides Format

Use this presentation architecture when building visual design lookbooks, architectural proposals, product/furniture shortlists, or multi-option visual comparison decks in Google Slides (`gslides`).

## 1. Canvas, Palette & Typography

- **Canvas:** 16:9 widescreen (`720 × 405 pt`, minimum `30 pt` outer safe margin on all sides).
- **Sandwich Rhythm (Dark → Light → Dark):**
  - **Dark Accent Slides** (Cover, Chapter Dividers, Closing / Top-3 Playbook):
    - Background: `#221F1C` (warm charcoal)
    - Card Fill: `#2E2A26`
    - Primary Text: `#F6F3EE` (warm alabaster)
    - Muted Text: `#C8BFB2`
    - Accent / Tag / Hairline: `#C2A676` (muted warm brass)
  - **Light Content Spreads** (Diagnosis, Design System Swatches, Individual Options, Portfolio Gallery, Decision Matrix):
    - Background: `#F6F3EE`
    - Spec / Swatch Card Fill: `#EAE4DA`
    - Primary Ink: `#221F1C`
    - Secondary Body Text: `#5E554B`
    - Accent Label: `#A88952`
    - Cost / Metric Pill: `#221F1C` fill with `#F6F3EE` bold text
- **Typography:** `Georgia` (or `Playfair Display`) bold headers (`24–31 pt` cover/section, `16.5 pt` option titles) + `Lato` clean sans-serif body/specs (`9.5–13.5 pt`). Always set explicit `color` on every textbox.
- **Zero-Truncation Copy Rule:** Write concise, complete 1–2 line copy inside slide cards (zero `...` mid-sentence truncation). Put full itemized breakdowns, dimensions, and contractor/sourcing notes into Slide Speaker Notes (`set-notes`).

## 2. Standard 24-Slide / Multi-Chapter Blueprint

1. **Slide 1 — Dark Editorial Cover:** Brass eyebrow tag, 2-line serif title (`31 pt`), brass hairline (`110 × 3 pt`), concise subtitle, and a framed `BEFORE` / context inset card on the right.
2. **Slide 2 — Spatial / Problem Diagnosis (Light):** Context photo on the left + 4 crisp stacked diagnosis cards on the right + full-width dark bottom `BRIEF LOCK` constraint bar.
3. **Slide 3 — Material DNA & Guardrails (Light):** 5 horizontal material swatch cards at top + bottom dark panel pairing adjacent-room reference thumbs with explicit aesthetic guardrails.
4. **Chapter Dividers (Dark):** Left editorial chapter title + subtitle + included IDs; right 2×2 dark-framed preview thumbnail grid (`T01`, `T02`, …).
5. **Option Spreads (Light, Alternating Layout A / Layout B):**
   - **Odd options (Layout A):** Hero render framed on Left (`x=30`, exact native aspect ratio via Pillow), spec column on Right (`x=314`).
   - **Even options (Layout B):** Spec column on Left (`x=30`), hero render framed on Right (`x=426`).
   - **Spec Column Stack:** Brass eyebrow tag → 2-line serif title → Dark Cost/Metric Pill + Trade/Timeline badge → 2-line rationale → `#EAE4DA` Spec Card with 4 well-spaced labeled rows (`Shelf` / `Core Spec`, `Surround & Hearth` / `Construction`, `Code / Clearance`, `Styling / Finish`).
6. **Portfolio Gallery Slide (Light):** Full-width dark-framed labeled contact sheet (`BEFORE` + all options side-by-side) for instant visual comparison.
7. **3-Tier Budget & Strategy Matrix (Light):** 3 clean vertical columns grouping every option by budget tier (cleaner and more readable than dense multi-row tables).
8. **Closing — Top 3 Shortlist & Execution Playbook (Dark):** Top 3 personalized picks as vertical cards (badge, thumbnail, price, 3-line rationale) alongside a 4-step actionable execution plan card.

## 3. Non-Negotiable Visual QA & `gslides` Execution Rules

- **Strict Fresh-Eye Visual QA Gate (Zero Self-Certification):** Follow `~/.gemini/config/skills/strict-visual-qa/SKILL.md` strictly. Never score renders or slide layouts programmatically, and never let the builder thread self-certify. Export **100% of slides** (`gslides readonly export-thumbnail`) plus every generated render and source photo, then spawn a **fresh, clean-context `Independent Visual QA Reviewer` subagent** (`invoke_subagent`) to call `read_file` on every single PNG/JPG and return `VISUAL_QA: PASS` before presenting the deck to the user. Fix every `[CRITICAL]`/`[MAJOR]` defect and re-verify on `FAIL`.
- **Exact Image Aspect Ratio:** Always compute `(width, height)` proportionally from actual pixel dimensions (`Pillow`) before calling `gslides mutate insert-image-from-file --x --y --width --height`.
- **Rate-Limit-Safe `gslides` Publishing:** Delete default `i0`/`i1` placeholders on slide `p`, apply all layout/text/shapes/notes via `gslides mutate batch`, then upload images sequentially with ~`2.0s` pacing, resumable state tracking, and exponential backoff (`20s+`) on Drive `RATE_LIMIT_EXCEEDED` errors. Never share presentations publicly unless explicitly asked.
