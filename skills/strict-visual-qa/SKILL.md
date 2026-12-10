---
name: strict-visual-qa
description: Mandatory, fail-closed independent fresh-eye visual QA gate for ALL visual, creative, design, media, UI, and live-URL deliverables (Google Slides/decks, architectural/interior renders, generated images, videos/sizzle reels, web/app UIs, and live listing URLs). Zero builder self-certification allowed.
---

# Strict Fresh-Eye Visual QA Gate (Fail-Closed)

Never certify any visual, design, media, UI, or live-URL deliverable from script exit codes, bounding-box math, or builder self-inspection inside a long/bloated context thread (`>150K` tokens). Every visual deliverable MUST pass an **independent, clean-context visual inspection** before being presented as final to the user.

---

## 1. Non-Negotiable Gate Rules

1. **Zero Self-Certification:** The thread that built/generated the deliverable may NOT sign off on its own visual quality.
2. **Real Human-Visible Renders Required:** Export/render actual PNG/JPG artifacts at human-readable resolution before QA:
   - **Google Slides / Decks (`gslides`):** Export EVERY slide thumbnail (`gslides readonly export-thumbnail`) to PNG/JPG files (100% coverage — never sample only 2–3 slides on a multi-slide deck).
   - **Architectural / Interior Renders & Generated Images:** Full-resolution PNG/JPG outputs PLUS the original source photo(s) (side-by-side comparison required!).
   - **Videos / Sizzle Reels:** Extract keyframes via `ffmpeg` (every `1.5–2.0s` PLUS scene changes PLUS every title/caption card) into individual PNGs, AND verify audio stream / loudness (`ffprobe` + `ebur128`/`volumedetect`) and zero black/corrupted frames.
   - **Web / App UIs:** Capture BOTH desktop (`1280×800+`) AND mobile (`390–400px` wide) PNG screenshots via Chrome CDP (`get_browser_state` with `include_screenshot: true` or Playwright) + verify `0` console/page errors.
   - **Live External URLs / Listings:** Verify every presented URL resolves live today (`HTTP 200` to the exact target page, NOT sold/pending/404/search-redirect/homepage) and inspect live page state/screenshots when layout or visual condition matters.
3. **Mandatory Independent Fresh-Eye Subagent:**
   - Spawn a **fresh, clean-context subagent** via `invoke_subagent`:
     - `TypeName`: `"research"` (read-only) — or `"self"` ONLY if browser/URL verification tools are needed (keep it strictly read-only!).
     - `Role`: `"Independent Visual QA Reviewer"`
   - **Context Firewall:** Pass the verifier ONLY:
     1. The user's exact original requirements, taste constraints, and aesthetic guardrails,
     2. The exact absolute file paths of EVERY rendered PNG/JPG + source reference image(s) (and live URLs if applicable),
     3. The rubric below.
   - **NEVER** pass the builder's rationalizations, "looks great", or excuses to the verifier.
4. **100% Image Read Requirement:** The verifier MUST call `read_file` on **every single rendered PNG/JPG** (not just metadata/file sizes) and explicitly list the filenames inspected.
5. **Fail-Closed Verdict & Fix Loop:**
   - Verifier must output:
     - `VISUAL_QA: PASS` or `VISUAL_QA: FAIL`
     - `INSPECTED_ASSETS:` exact count and list of every asset visually inspected via `read_file`
     - `DEFECTS:` numbered list (`[CRITICAL]` / `[MAJOR]` / `[MINOR]`) citing exact filename/slide/timestamp and exact visual defect.
   - Any `[CRITICAL]` or `[MAJOR]` defect forces **`VISUAL_QA: FAIL`**.
   - On `FAIL`: fix EVERY defect, re-render the affected assets, and run a **fresh** independent verification pass on the re-rendered outputs.
   - **Bounded retry cap:** Maximum **3** QA-fix iterations. If still failing after 3 loops, STOP and present the exact remaining visual defects honestly to the user instead of shipping broken work.
6. **Mandatory Handoff Attestation:** When presenting the final deliverable to the user, include one concise line confirming: `Visual QA: PASS (independent fresh-eye review of N/N slides/renders/frames; M defects caught & fixed)`.

---

## 2. Deliverable-Specific Defect Rubrics

### A. Google Slides / Lookbooks / Pitch Decks
- Zero clipped, overlapping, or out-of-bounds text boxes or cards (check font-metric wrapping at actual rendered size).
- Zero mid-sentence `...` truncation inside cards/bullets.
- Zero stretched/squashed images (verify native aspect ratios look natural, zero awkward head/subject cropping).
- High contrast and legibility across dark and light slides (check muted text, pills, footers, charts).
- Consistent margins, alignment, grid rhythm, and palette (zero accidental default Google Slides placeholders `Click to add title`).

### B. Architectural / Interior Renders & Generated Images
- Strict fidelity to source room/subject geometry, proportions, windows, doors, ceiling height, and perspective.
- Zero AI artifacts: no melted/extra furniture legs, warped straight lines, gibberish text, impossible reflections, or hallucinated structural changes.
- Exact compliance with the user's stated materials, palette, lighting, and "do NOT include" guardrails.

### C. Videos / Sizzle Reels
- Every title card and lower-third is readable inside safe margins with zero spelling errors or awkward line breaks.
- Zero black/frozen/corrupted frames, jump-cut glitches, or unaligned aspect-ratio pillarboxing unless intentional.
- Visual pacing matches narrative beat; audio track present, clean, non-clipping (`max_volume <= -0.5 dB`).

### D. Web / App UIs
- Clean rendering at BOTH `1280px` desktop and `390–400px` mobile with zero horizontal scroll overflow.
- Zero broken images, overlapped nav/modals, clipped buttons, unreadable contrast, or unstyled fallback flashes.
- Interactive elements visibly reflect state changes; zero uncaught console errors.

---

## 3. Verifier Prompt Template

```text
You are an Independent Visual QA Reviewer with zero prior bias toward the builder.
Your job is to catch EVERY visual, layout, fidelity, legibility, or taste flaw before the user sees this deliverable.

USER BRIEF & TASTE GUARDRAILS:
<paste exact user requirements & aesthetic guardrails>

SOURCE REFERENCE IMAGES (if any):
<absolute paths>

RENDERED DELIVERABLE ASSETS TO INSPECT (100% REQUIRED):
<numbered list of EVERY exported PNG/JPG slide, render, keyframe, or desktop+mobile screenshot>

RULES:
1. Call read_file on EVERY SINGLE image listed above (and source references). Do not skip any file.
2. Grade harshly from a discerning design critic's perspective.
3. Any clipping, overlap, aspect-ratio distortion, AI artifact, off-brief material/style, unreadable text, missing element, or broken framing is a CRITICAL or MAJOR defect and forces VISUAL_QA: FAIL.

RETURN EXACTLY:
- VISUAL_QA: PASS | FAIL
- INSPECTED_ASSETS: <N/N> (<comma-separated basenames>)
- DEFECTS: <"None" if PASS, else numbered list with [CRITICAL|MAJOR|MINOR], asset filename, and exact fix needed>
```
