---
name: ui-design
description: Plan, build and review user-facing web UI in four phases - design system (tokens, type, color, spacing), screens with every state, critique and accessibility, then a visual approval page for the owner before tests and merge. Use for a new screen, page, component, theme, landing page or dashboard, a redesign, "make it look better / less AI-generated / more polished", or "arayüz tasarla", "ekranı güzelleştir", "tasarım sistemi kur", "dashboard tasarla", "sayfayı tasarla", "görünümü iyileştir". Not for backend-only changes; for motion tuning alone use emil-design-eng or apple-design directly.
---

# UI design

Owner rules, always:
- No emoji anywhere in UI, labels or copy. Real icons are welcome and should look good: one line-icon set (the project's own, otherwise Lucide), consistent size (16/20px) and stroke.
- UI text in Turkish unless the project says otherwise.
- Anything visual is shown to the owner on the approval page (phase 4) before full tests, CI, review and merge.
- Visual work runs on Opus (owner, 25 Nov 2026): the main Opus session does it, or it is delegated to an Opus subagent, never to Sonnet, Haiku or Codex; this overrides any project file that says code is written by Sonnet. A visual review is done by a fresh Opus subagent that did not do the work.
- Anti-slop is a design-time constraint, not an after-the-fact fix (owner, 25 Nov 2026): read `references/unslop/SKILL.md` before choosing a direction or writing a screen, and design so the slop patterns never appear; phase 3 only confirms it.

Load references per phase, not all at once (about 14k tokens in total). Paths below are relative to this skill's folder.

## Phase 0 - read what exists
Project rules (`.claude/CLAUDE.md`, `projects/<project>/Kurallar.md` decisions if given), `DESIGN.md`, the tokens file / CSS variables / Tailwind config, and two or three existing screens. If a design system exists, follow it; do not invent a second one. For sections, heroes and visuals the sample library can help (`assetlib find --kind site-section|image|motion`; protocol in the image skill's `references/samples.md`): derive from a sample when one fits, otherwise go your own way; never copy.

## Phase 1 - design system (only when missing, or the owner asks for a new direction)
- Read `references/design-system.md`, `references/unslop/SKILL.md` and `references/unslop/references/tokens.md`. Write down which slop patterns this product would be tempted into (generic dashboard cards, pill badges, uppercase micro-labels, icons on everything, one default accent) and how the direction avoids them.
- Produce tokens as CSS variables in one file, light and dark: neutral ramp plus one accent (about 5-10% of pixels, never a second accent), semantic colors, type scale of ratio 1.2-1.25 with 6-8 sizes, 4px spacing grid, radii, shadows, motion durations. Summarize them in a short `DESIGN.md`.
- New product, new page family or a requested new direction: read `references/frontend-design.md` and commit to a bold, product-specific direction; "clean and minimal" is not a direction. Name 1-2 signature moments (a visual made from the product's own material, a distinctive chart or data style, one orchestrated motion moment) and build them. Functional but plain is a failure for new work (owner, 9 Nov 2026). Offer 2-3 genuinely different directions as a `choice` item on an approval page and wait for the owner's pick before building screens; this step is never skipped for a new product, a new page family or a redesign. If the owner cannot be reached, build nothing beyond the direction samples.

## Phase 2 - screens
- Use tokens only; no raw hex or px values outside the tokens file.
- Cover every state: read `references/state-coverage.md` (loading, empty, error, populated, overflow/partial). Shipping only the populated state is the most common failure.
- Build with the unslop rules already in mind (phase 1 list); then run its passes in order as a final pass: `references/unslop/SKILL.md` (its links are relative to `references/unslop/`). For the visuals pass there is no image API: make visuals in code (SVG, CSS, canvas). Skip its story video unless the owner asks.
- Motion: emil-design-eng skill; gesture or physical motion: apple-design skill. Implementation library for signature motion (scroll-linked, springs, layout/shared-element, SVG drawing, pointer-driven motion values; works from a CDN ES module on static pages): Motion, see `references/motion-dev.md` (API map, performance tiers, 20 section ideas). Pin the version; Motion+ parts are paid, do not use them.
- Marketing, landing, portfolio, event or any motion-led showcase page: read `references/awwwards/SKILL.md` and follow it
  (it won the owner's blind A/B on 10 Nov 2026), with these owner overrides: no network at runtime, so vendor pinned
  GSAP / one smooth-scroll engine / Three.js into the project (GSAP, only on the owner's machine: `~/projects/msgenan-skills/repo/templates/film/vendor/`);
  Lucide icons inline instead of Iconify; original imagery comes from the `image` skill (SVG, shader or Blender renders
  count as original generated imagery); no Aura.build; no avatars or logos unless real ones are provided. Keep this
  skill's state coverage (forms, loading, empty, error); the A/B showed that is where the reference is weaker.

## Phase 3 - review before the owner sees it
- Render real screenshots at the widths the project targets. Add a phone width only if the project has mobile UI or the owner asked. Headless options: browser-qa / Playwright, or `firefox --headless --profile <tmpdir> --screenshot out.png --window-size=1440,900 <url>`. Downscale before reading (`sips -Z 1600`).
- Run `references/design-critique.md` and `references/accessibility-review.md` against the screenshots and code. Fix critical and major findings yourself; list the rest for the owner.
- Confirm, on the whole-app screenshots and not feature by feature, that no slop pattern from the phase 1 list slipped in. Finding many here means phase 1-2 was skipped; go back rather than patching.

## Phase 4 - approval page
Small visual tweaks (one color, spacing or copy fix on an existing screen): skip the page; show one before/after screenshot in the chat. Use the full page for new screens, redesigns and anything with options to choose.
- Only on the owner's machine (the spec schema and builder live in the owner's private repo; elsewhere, show before/after screenshots in the chat instead):
  write a spec (schema: `~/projects/msgenan-skills/repo/templates/approval/README.md`) and build it:
  `python3 ~/projects/msgenan-skills/repo/scripts/approval_page.py spec.json <out>/onay.html --open`
  `<out>` is the project's output folder (`~/projects/_output/<project>/` until the projects layout migration), never the repo.
- One item per screen or decision, with `before` / `images` pairs; alternatives as a `choice` item; go/no-go with custom `actions`.
- Wait for the owner to paste the decisions. Apply "Değişsin" notes, then rebuild the page with only the changed items.

## Native (SwiftUI)
For iOS projects: tokens become an asset catalog plus Swift constants; follow the write-swift skill; screenshot with `xcrun simctl io booted screenshot <file>`; the same approval page with `"device": "phone"` images.

## Sources
Third-party references, copied unmodified with their licenses:
- `references/unslop/` - heydamir/unslop @ 97daa3e (CC-BY-4.0, by Damir).
- `references/frontend-design.md` - anthropics/skills skills/frontend-design @ 2c5958e (Apache-2.0).
- `references/design-system.md`, `design-critique.md`, `accessibility-review.md` - anthropics/knowledge-work-plugins design/skills @ e050c2e (Apache-2.0).
- `references/state-coverage.md` - nexu-io/open-design craft/ @ 07a86b1 (Apache-2.0).
- `references/awwwards/` - MengTo/Skills agent-skills/web-design/build-awwwards-quality-sites @ d6324a0 (MIT).
