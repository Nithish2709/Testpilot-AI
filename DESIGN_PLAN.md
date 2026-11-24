# TestPilot AI — Frontend Design Plan (per frontend-design skill)

## Subject matter
**Product:** TestPilot AI — an autonomous multi-agent application testing platform.
**What it does:** Accepts a target application URL and feature descriptions, generates realistic user personas and workflows, executes hybrid API-level (Locust) and real-browser (Playwright) tests concurrently, validates behavior, measures performance, detects concurrency failures, and produces evidence-backed reports.
**Audience:** The solo developer / project owner (5 hrs/week cadence) and the platform administrator.
**Primary job:** Give the developer confidence their application won't fail under real concurrent use — backed by evidence, not demos.

**Vernacular to draw from:** test bench, instrumentation, signal traces, oscilloscopes, engineering logs, evidence, verification, simulation, concurrency, parallel agents.

## Pass 1 — Design plan

### Color — core base palette (5 named hex values)
- `--paper: #FAF9F6` — warm off-white engineering-notebook base (not the #F4F1EA cream tell; it's neutral/white-leaning)
- `--ink: #1C1917` — deep neutral text (not tinted near-black #0B0B0B/#111)
- `--muted: #6E655B` — secondary text
- `--signal: #1D4ED8` — calibrated blue, the single accent ("signal" / measurement)
- `--alert: #B45309` — amber, used only for failures/attention (evidence)
- `--surface: #FFFFFF` — white card/surface
- `--border: #C9C2B8` and `--border-weak: #EFEADD` — 1px structural borders

### Type — two families, clearly distinct roles
- **Headlines/display:** Source Serif 4 (serif) — the type treatment itself is an active part of the design (large, generous, headline as visual element)
- **Body:** Inter (sans) — narrative copy, sentence case, < 80 char measure
- **Data/evidence/labels:** JetBrains Mono (monospace) — strictly for metrics, IDs, timestamps, status codes; never used as a generic "small label" face

### Layout
- **Alignment:** left-aligned throughout (never centered/justified as default)
- **Measure:** body text constrained to < 80 characters
- **Structure:** single column; sections separated by whitespace and 1px structural rules — not chopped into identical rounded cards (anti SaaS-card kit)
- **Hero:** a single animated signal-trace (waveform) SVG that draws itself once on page load — "the most characteristic thing in the subject's world" (the signal/trace of concurrent test execution). This is the one orchestrated motion moment; no fade-and-slide-up entrances, no hover transitions on every card.
- **No numbered markers (01/02/03) — content is not a sequence.**
- **No ALL-CAPS labels, no tracked-out text, no middle dots, no spaced em dashes, no `→` appended to buttons.**

### Principles (what makes this page unique)
1. **Evidence over decoration:** every border, rule, and label encodes information about test state/metrics rather than decorating.
2. **One bold element:** the animated signal trace hero; everything around it is quiet and disciplined.
3. **Type as visual element:** serif headlines carry personality; body is neutral and legible.
4. **Signal, not chrome:** no gradient washes, no soft shadows, no backdrop blur, no identical rounded cards.
5. **Quality floor without announcing it:** responsive to mobile, visible keyboard focus, `prefers-reduced-motion` respected, sufficient contrast.

## Pass 2 — Review against the brief (generic-default check)

If I ran a similar prompt ("testing platform dashboard"), would I land here?
- Warm cream + terracotta? No — using off-white paper + signal blue + alert amber. ✓
- Near-black + acid green? No — deep neutral ink, not tinted near-black; no acid green. ✓
- Broadsheet hairline rules + dense columns? No — whitespace-separated single column. ✓
- SaaS-card kit (identical rounded cards, soft grey shadow, gradient washes)? No — white surfaces, 1px borders, no shadows, no gradient decoration. ✓
- Template chrome (ALL-CAPS eyebrows, middle dots, spaced em dashes, tinted near-black, mono data labels, `→` on buttons)? No — none of these. ✓

The plan is a choice made for *this* brief (testing/instrumentation vernacular), not a generic default. Confirmed unique enough to build.

## Build notes (CSS specificity)
- Avoid type-based selectors like `.section` conflicting with element selectors. Use utility-style, single-class selectors; keep specificity flat so padding/margin between sections don't cancel out.
