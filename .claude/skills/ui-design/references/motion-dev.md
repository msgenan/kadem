# Motion (motion.dev) study: reference for signature motion moments

Library version shown on the docs: v14.12.0 (docs homepage). License: MIT (stated on the GSAP comparison page and the Motion+ page; the docs index itself shows no license line). Formerly Framer Motion / Motion One, now independent.
Works without a bundler: yes. ES module: `import { animate, scroll } from "https://cdn.jsdelivr.net/npm/motion@<pinned-version>/+esm"` inside `<script type="module">`; legacy global build at `.../dist/motion.js` exposes `Motion`. Pin a version instead of `latest`. Source: https://motion.dev/docs/quick-start
Sizes quoted by the docs: mini `animate` 3.2 kb (`motion/mini`), hybrid `animate` 22 kb (`motion`), `scroll` ~3.8 kb, `inView` ~0.5 kb.
Browser support: all modern browsers, no IE11 (https://motion.dev/docs/faqs). Older Safari: animating to `scale(0)` can finish instantly; CSS variable animation needs `CSS.registerProperty`.

## 1. Map of the docs

- Platforms: Motion for JavaScript (`/docs/quick-start`), React (`/docs/react`), Vue (`/docs/vue`), plus guides for Svelte, Three.js, vgpu (WebGPU, early access), Webflow, WordPress, Squarespace, Framer.
- JS core pages: animate, timeline-sequences, scroll, inview, hover, press, drag, spring, stagger, easing-functions, tween, 3d-transforms, svg-animation, layout-animations (`animateLayout`), animate-view (`animateView`), performance, lenis, arc, css (spring to CSS), upgrade-guide, faqs, gsap-vs-motion, migrate-from-gsap-to-motion.
- JS utilities: mix, transform, pipe, clamp, wrap, progress, distance, delay, frame, resize, resolveElements, motionValue, springValue, mapValue, transformValue, styleEffect, attrEffect, propEffect, svgEffect, scopeMotion, pinch.
- React extras: motion component, variants/animation, gestures, hover, drag, useDragControls, layout animations, LayoutGroup, AnimatePresence, AnimateView, Reorder, useScroll, useInView, useSpring, useTransform, useVelocity, useMotionTemplate, useAnimate, useAnimationFrame, useTime, useReducedMotion, MotionConfig, LazyMotion, accessibility, SVG animation, text animation, Tailwind, Radix/Base UI.
- Tools: AI Kit (skill + MCP, `npx motion-ai`), Motion Studio (visual editor), Performance Doctor (paid), CSS Studio.
- Examples (~110 tutorials listed) and Magazine articles (performance tier list, ticker, view transitions, GTA VI site, etc.).

## 2. Mental model

1. Two engines, one API. Where the browser can run a property on the compositor (transform, opacity, filter, clip-path, scroll timelines), Motion hands the work to WAAPI/CSS so it stays smooth under a busy main thread. Everything else (colors, CSS variables, arbitrary strings, objects, motion values, Three.js) runs in a JS frame loop. The hybrid `animate()` picks automatically; mini `animate()` is WAAPI-only and smaller. Treat acceleration as a bonus, not a guarantee.
2. Springs vs tweens. A tween = start, end, duration, easing curve. A spring = physics; duration is a result. Springs inherit the current velocity, so interrupting one (hover out mid-hover) looks continuous. Tweens are for opacity/color and choreographed timing; springs for anything that moves or responds to a hand. Use `visualDuration` + `bounce` for springs you must time against other things; use stiffness/damping/mass when you want physics that react to velocity.
3. Independent transforms. `x`, `y`, `scale`, `rotateY` etc. animate separately with their own easing (CSS makes you animate one combined transform string). This is what lets a card have a spring tilt, a tween fade and a looping float all at once.
4. Motion values. A small observable that holds a value and its velocity, writes straight to the DOM once per frame, bypassing React renders. Everything reactive (scroll, pointer, drag) is "feed a motion value, derive others from it" (map ranges, smooth with a spring, template into strings). Vanilla JS equivalents: `motionValue`, `mapValue`, `springValue`, `transformValue` bound to the DOM with `styleEffect`/`svgEffect`.
5. Scroll timelines. `scroll()` / `useScroll` bind progress (0 to 1) to an animation or callback. Where supported, the browser's ScrollTimeline runs it off the main thread; otherwise JS observes scroll. Distinguish scroll-linked (value follows position) from scroll-triggered (`inView`, fires once or on enter/leave).
6. Layout animation (FLIP). Measure before, change the DOM/CSS, measure after, then animate only a transform from old to new box. That is how "impossible" changes (justify-content, width auto, reordering, shared elements between two components) become smooth. Costs: upfront DOM measurement; scale distortion of radius/shadow/children needs correction.
7. View transitions. `animateView()` wraps the browser View Transition API (snapshots, page-level crossfades, wipes) and adds springs and interruption handling. Layout animations animate live elements; view transitions animate screenshots, one at a time.

When to use which: hover/press feedback = spring via `hover`/`press` or `whileHover`; entrance on scroll = `inView` + tween/spring (+ stagger); continuous scrubbed effect = `scroll()` with transform/opacity/clip-path/filter; reorder/expand/shared card = layout animation; whole-page or section swap = `animateView` or Curtains (paid); 3D/WebGL = `animate` on Three objects driven by scroll motion values.

## 3. Technique catalog

### Springs
- What: physics motion with velocity carry-over. Options: `bounce` (default 0.25, -1 to 1; negative = overdamped, no overshoot, same finish time), `visualDuration` (seconds until it visually arrives; bounce tail runs past), `duration` (ignores velocity), physics set `stiffness` (default 1 here), `damping` (10), `mass` (1), `velocity`, `restSpeed`, `restDelta`. Setting any physics option overrides the time options. `damping: 0` never ends.
- Snippet: `animate(el, { scale: 1.1 }, { type: "spring", visualDuration: 0.4, bounce: 0.3 })`
- CSS spring with no runtime JS: `spring(visualDuration, bounce)` stringifies to a CSS `linear()` easing; usable in server-rendered CSS, Astro, Vue. Add a plain transition first as fallback for browsers without `linear()`.
- Perf: springs on transform/opacity are WAAPI-accelerated in hybrid; mini `animate` supports `type: "spring"` only where noted (the troubleshooting page says mini lacks it in some forms, check version). `spring()` called directly takes duration in milliseconds, elsewhere seconds.
- Reduced motion: replace movement springs with short opacity fades.
- Docs: https://motion.dev/docs/spring , https://motion.dev/docs/css

### Tweens and easing
- Duration (default 0.3s, 0.8s with multiple keyframes), `ease` (named, cubic-bezier array, function, or an array of one ease per keyframe segment), `times` for keyframe positions, `repeat`/`repeatType` (loop, reverse, mirror)/`repeatDelay`. Easing functions importable: cubicBezier, easeIn/Out/InOut, back*, circ*, anticipate, steps, plus `reverseEasing`/`mirrorEasing`. A `null` keyframe means "use the current value" (smoother interruptions).
- Docs: https://motion.dev/docs/tween , https://motion.dev/docs/easing-functions

### Stagger
- `stagger(step, { startDelay, from, ease })` goes into `delay`. `from`: "first", "center", "last", "edges", "random" or an index. `ease` reshapes the delay distribution (accelerating cascades). In React `delayChildren: stagger(...)` also takes a `grid` option. Physical stagger (delay by distance from an origin point, measured with getBoundingClientRect) is a tutorial, not a built-in (the code is paywalled).
- Snippet: `animate("li", { y: [24, 0], opacity: [0, 1] }, { delay: stagger(0.06, { from: "center" }) })`
- Perf: it is just delays; cost is the number of animated elements.
- Docs: https://motion.dev/docs/stagger , https://motion.dev/examples/js-staggered-grid

### Timelines / sequences
- `animate([ [target, keyframes, options], ... ])`. Default: each segment starts after the previous. `at`: number (absolute seconds), "+0.5"/"-0.2" (relative to previous end), "<" (same start as previous), "<+0.5", label names with offsets. Strings in the array are labels. Nested groups `{ sequence, at }`. Segments can target DOM, SVG, motion values, plain objects, functions (called each frame with progress). Whole-sequence options (total duration, repeat) rescale everything. Controls: play/pause/speed/time, `add/move/remove`, `addPause`, `seek`, `playTo`, `reverse`, `progress`, `autoplay: false`; `timeline.call(fn, at)` fires once on crossing in either direction. A timeline can be scrubbed by `scroll(timeline)`.
- Snippet: `animate([["h1", { y: [40, 0], opacity: [0, 1] }], ["img", { scale: [1.2, 1] }, { at: "<" }]])`
- Perf: segments on accelerated properties stay accelerated per segment in hybrid; function/object segments run on JS.
- Docs: https://motion.dev/docs/timeline-sequences

### Scroll-linked animation
- `scroll(callbackOrAnimation, { container, target, axis, offset, trackContentSize })`. Callback gets `(progress, info)` where `info.x/y` has current, offset, progress, scrollLength, velocity. Passing an `animate()` result uses ScrollTimeline hardware path. Returns a cancel function. `target` progress uses layout position (ignores CSS transforms). `offset` pairs like `["start end", "end start"]`: first word is the point on the target, second the point on the container; accepts 0-1 numbers, start/center/end, px, %, vh/vw. React: `useScroll` returns scrollX/Y and scrollXProgress/YProgress motion values; `scrollYLength` too.
- Recipes: element enters bottom, finishes at bottom `["start end","end end"]`; leaves through top `["start start","end start"]`; own-container scroll `container: ref`. Pinning: tall wrapper (e.g. 500vh) with a `position: sticky; top: 0` child, then scroll(animate(strip, { transform: ["none","translateX(-400vw)"] }), { target: wrapper }). Scroll direction: compare `scrollY` with `getPrevious()`.
- Hardware acceleration in React works when progress drives opacity directly, or transform/clipPath/filter via `useTransform`. Other values fall back to JS.
- Smooth scroll: Lenis works with `scroll()`/`useScroll` unchanged if you drive it from Motion's frame loop (`autoRaf: false`, `frame.setup`). Caveats: no CSS scroll-snap, wheel scrolling is main-thread so a long task freezes even accelerated animations, Safari caps at 60fps, honours reduced motion from Lenis 1.3.26.
- Reduced motion: skip parallax and scrubbed movement; keep progress bars as opacity or static.
- Docs: https://motion.dev/docs/scroll , https://motion.dev/docs/react-use-scroll , https://motion.dev/docs/react-scroll-animations , https://motion.dev/docs/lenis , https://motion.dev/examples/js-scroll-pinning

### inView (scroll-triggered)
- `inView(target, (el, entry) => { ...; return () => leave }, { root, margin, amount })`. Fires once on enter by default; returning a function makes it run on leave and keep watching. `amount`: "some", "all", 0-1. `margin` like CSS rootMargin (negative shrinks). Built on IntersectionObserver (off main thread, pooled). React: `whileInView` + `viewport={{ once, amount, margin, root }}`, or `useInView`.
- Docs: https://motion.dev/docs/inview , https://motion.dev/docs/react-use-in-view

### Hover and press gestures
- `hover(el, (el, event) => { in; return (event) => out })`; filters out emulated touch hover; options `passive`, `once`. `press(el, (el, event) => (end, info) => ...)`; `info.success` false if cancelled or released outside; keyboard: focusable, Enter activates; options `count` (multi-press), `countTimeout`, `hold` (seconds, `onHold` gets 0-1 progress each frame), `repeat`, `once`, `passive`. Hold-to-confirm is a built-in pattern. React: `whileHover`, `whileTap`, `whileFocus` (focus-visible), `onTap`, `onPan` (needs touch-action).
- Perf: animate transform/opacity/filter in these handlers; springs make interrupts smooth.
- Docs: https://motion.dev/docs/hover , https://motion.dev/docs/press , https://motion.dev/docs/react-gestures

### Drag
- Vanilla `drag(el, options)`: `axis`, `constraints` (px box or container element), `elastic` (0-1, default 0.35), `momentum` (default true), `transition` for inertia (`power`, `timeConstant`, `bounceStiffness`, `bounceDamping`), `snapToOrigin`, `directionLock`, `x`/`y` motion values to drive something else, callbacks `onStart/onMove/onEnd`. React: `drag`, `dragConstraints` (object or ref), `dragElastic`, `dragMomentum`, `dragTransition`, `dragSnapToOrigin`, `dragDirectionLock`, `whileDrag`, `useDragControls` (start a drag from another element, `dragListener={false}`), events with `info.point/delta/offset/velocity`. Gotchas: scaled/rotated parents break distances (`transformPagePoint`), child `<img>` need `draggable={false}`, SVG drag needs `transformViewBoxPoint`. `Reorder.Group/Item` gives sortable lists with keyboard support (Space grab, arrows, Escape).
- Perf: moves via transform, fine on mobile; keep `touch-action` correct for the axis.
- Docs: https://motion.dev/docs/drag , https://motion.dev/docs/react-drag , https://motion.dev/docs/react-reorder

### Layout and shared-element transitions
- React: `layout` prop animates any size/position change (even justify-content, auto sizes) via transforms; `layout="position"` or `"size"` for images that change aspect; `layoutId` matches elements across components for shared transitions (crossfade if both mounted; destination's `transition` wins); `LayoutGroup` syncs components that do not re-render together; `layoutScroll` on scrollable ancestors, `layoutRoot` on fixed ones; `mass: "auto"` makes bigger elements heavier; `transition.layout.path: arc()` curves travel. Set borderRadius/boxShadow through `style`/`animate` so Motion counter-scales them; children need `layout` to avoid stretching. Limits: no `display: inline`, SVG not supported (animate cx etc.), paused on horizontal window resize, scrollbar changes cause jumps (`scrollbar-gutter: stable`), borders can stretch.
- Vanilla (v14.1+): `animateLayout(() => domChange(), transition)` on elements with `data-layout`; shared elements via `data-layout-id`; `.shared(id, transition)` override; radius/shadow correction only if bound as motion values via `styleEffect`; no crossfade-back equivalent of AnimatePresence yet.
- Perf tier: B (measurement then transform-only).
- Docs: https://motion.dev/docs/react-layout-animations , https://motion.dev/docs/layout-animations , https://motion.dev/docs/react-layout-group , https://motion.dev/examples/js-app-store-layout

### AnimatePresence and exit
- Wrap the conditional inside; direct children need stable unique `key`; `exit` prop (object or variant). Props: `initial={false}`, `custom` (direction-aware exits), `mode` sync/wait (one child)/popLayout (exiting child leaves layout flow, needs forwardRef on custom components), `onExitComplete`, `propagate`. Hooks: `useIsPresent`, `usePresence` (call `safeToRemove` yourself), `usePresenceData`. Gotchas: if AnimatePresence itself unmounts, no exit; nested ones block parent exits without `propagate`. React/Vue only; vanilla has no equivalent (use animate then remove, or animateView).
- Docs: https://motion.dev/docs/react-animate-presence

### SVG path drawing and morphing
- `pathLength`, `pathSpacing`, `pathOffset` are 0-1 progress values (path, circle, ellipse, line, polygon, polyline, rect). Looping `pathOffset` gives a chasing-line loader. Morph by animating `d` (works in Safari too) when both paths have the same point structure; use Flubber for different shapes. SVG transforms: Motion applies `transform-box: fill-box` so rotation is around the element centre; opt out with `transformBox: "view-box"`. `viewBox` can be animated for pan/zoom (it repaints). Motion along a path: `arc()` or CSS `offset-path`/`offsetDistance`. Filters (`feTurbulence` baseFrequency etc.) can be animated with `svgEffect`/motion components (JS each frame).
- Perf: drawing/morphing = paint (tier C); transform/opacity on SVG elements = accelerated. Cost scales with the painted area.
- Docs: https://motion.dev/docs/svg-animation , https://motion.dev/docs/react-svg-animation , https://motion.dev/docs/svg-effect , https://motion.dev/docs/arc

### Motion values, transforms, mix, interpolation
- `motionValue(v)`: get/set/jump/stop/isAnimating/getVelocity (per second), events change/animationStart/Complete/Cancel. React `useMotionValue`, `useTransform(value, inputRange, outputRange, { clamp, ease, mixer })` (also function form, and object-of-outputs form), `useSpring(value | number, springOpts)` (follows a source value; `skipInitialAnimation` for measured values), `useVelocity` (chain for acceleration), `useMotionTemplate` for strings like `blur(${b}px)` or `circle(${r}% at 50% 50%)` (the clip-path/gradient use is my extension), `useTime`, `useAnimationFrame`. Vanilla: `mapValue(mv, inRange, outRange)`, `transformValue`, `springValue(mvOrNumber, opts)`, bound with `styleEffect(sel, { x, filter })` (one render per frame, plain numbers get default units).
- `mix(a, b)(t)` interpolates numbers, colors (blended in linear RGB, avoids grey dips), arrays, complex strings like shadows; `transform(inRange, outRange, opts)` is the function form; `pipe`, `clamp`, `wrap`, `progress`, `distance` are small helpers.
- Docs: https://motion.dev/docs/react-motion-value , https://motion.dev/docs/react-use-transform , https://motion.dev/docs/react-use-spring , https://motion.dev/docs/mix , https://motion.dev/docs/transform , https://motion.dev/docs/map-value , https://motion.dev/docs/spring-value , https://motion.dev/docs/style-effect , https://motion.dev/docs/react-use-motion-template

### CSS variables and independent transforms
- `animate(el, { "--angle": "360deg" })` works in hybrid (any variable) and in mini only if registered via `CSS.registerProperty`. Not accelerated and triggers paint; if the variable feeds a transform, animate the transform directly instead. Inherited variables can force style recalculation across a subtree. 3D: `z`, `rotateX/Y/Z`, `transformPerspective` (per-element vanishing point) or parent `perspective` (shared); `preserve-3d` on the container; `backface-visibility: hidden` for flips; opacity < 1, overflow, filter or clip-path on a parent flatten the 3D.
- Docs: https://motion.dev/docs/animate , https://motion.dev/docs/3d-transforms

### Text and number animation
- Free in core: build your own split, rolling-label hover (two stacked copies in an overflow-hidden box), scroll-linked word opacity, and number counters (pass a MotionValue as a React child, or animate a value and format in `onUpdate`).
- Paid (Motion+): `splitText` (returns chars/words/lines elements, aria-label preserved, wait for `document.fonts.ready`), ScrambleText, Typewriter, AnimateNumber.
- Perf: per-character blur is expensive; scramble/typewriter reflow text each tick (monospace and `contain: layout` help).
- Docs: https://motion.dev/docs/text-animation , https://motion.dev/docs/split-text

### View transitions
- `animateView(updateFn).new(...).old(...).add(...).enter(...).exit(...)`, spring transitions, `crop()`, `group()`, `class()`, stagger; queues interrupted transitions (`interrupt: "immediate"` overrides). No-op fallback without browser support. Known limit: scroll change during update animates unexpectedly. Native-style cost: snapshots, one at a time, not interruptible natively (tier C). Example: circular clip-path wipe from the click point plus a shared ring. Source says `animateView` is imported from `motion` / `motion-dom`; Motion UI (paid page lists AnimateView under Motion UI), so check version before relying on it.
- Docs: https://motion.dev/docs/animate-view , https://motion.dev/examples/js-page-wipe

### Three.js
- `animate.addEffect(threeEffect)` (from `motion/three`), then `animate(mesh, { y, rotateX: 45, scale })`; rotations in degrees; also uniforms/materials; mix with DOM in sequences; drive scene from scroll via bound motion values; render in the frame loop's render step.
- Docs: https://motion.dev/docs/three

## 4. Gotchas and performance rules

From https://motion.dev/docs/performance and the tier list https://motion.dev/magazine/web-animation-performance-tier-list:
- Animate transform and opacity first. Compositor-only (tier S): transform, opacity, filter, clip-path (Chrome/Firefox), incl. scroll-linked versions. Safari may silently drop acceleration in some cases (e.g. playbackRate other than 1).
- Paint (tier C): background-color, color, border-radius, box-shadow, SVG `d/cx/r`, CSS variables. Fine on small areas, costly on large layers. Substitutes: `filter: drop-shadow()` for box-shadow, `clip-path: inset(... round r)` for border-radius.
- Layout (tier D): width, height, margin, top, padding, scrolled `scrollTop` reads. Avoid unless the element is isolated (absolute, few children). Thrash (alternating DOM reads and writes) is the worst tier.
- Frame budget: 16.7 ms at 60 fps, 8 ms at 120 fps. Test on low-power phones with remote debugging.
- `will-change: transform` sparingly: each layer eats GPU memory. 3D transforms promote more layers than expected. On mobile, huge layers (tickers with cloned content, big blurred planes) can exhaust GPU memory and crash; blur cost rises with radius and layer size (warning sign above ~10px).
- Do not animate CSS variables to move things; animate the transform.
- Do not depend on acceleration; keep the page usable when the main thread is busy (stick to transform, filter, clipPath, opacity for scroll-linked effects).
- Layout animation: no inline elements, correct radius/shadow through motion values, `layout="position"` for images, `scrollbar-gutter: stable`.
- Scroll: `scroll()` target progress ignores transforms; enable `trackContentSize` only if content resizes; use `position: sticky` for pinning (most performant).
- React specifics: AnimatePresence needs keys and the condition inside it; reducing bundle with LazyMotion; troubleshooting pages exist for `useScroll` ref hydration, dragConstraints ref, spring needing exactly two keyframes, spring duration limit, repeat count too high (https://motion.dev/troubleshooting/spring-two-frames etc.).
- rAF can be throttled by browsers in the background (https://motion.dev/magazine/when-browsers-throttle-requestanimationframe).
- Reduced motion (https://motion.dev/docs/react-accessibility): React `MotionConfig reducedMotion="user"` disables transform and layout animations but keeps opacity/color; "always"/"never" overrides; `useReducedMotion()` for custom logic (swap slide for fade, stop autoplay video, stop parallax). No vanilla helper in the docs: in static pages use `matchMedia("(prefers-reduced-motion: reduce)")` yourself (my note, not from the docs) and skip scrubbed movement. `scopeMotion` has a `matchMedia` option to run setup only while a query matches (https://motion.dev/docs/scope-motion), which fits this.

- Pointer-following (owner-tested, 2026-11-13): never restart `animate()` springs on every pointermove/wheel event. Trackpads send many events per frame; each restart inherits a velocity estimated over a near-zero interval and the element flings sideways (seen in Firefox on a MacBook trackpad, not reproducible with a mouse or headless). Let input only set a target and move the element with one follower integrated in the frame loop (critically damped step, e.g. Unity-style SmoothDamp, or Motion's `springValue` bound to a source value). Same for wheel-driven values. Test with a real trackpad.

## 5. Original website section ideas

1. Depth-plate hero: a photo split into 4 to 5 transparent layers (sky, far, mid, subject, foreground). Pointer sets two motion values; each plate maps them with `useTransform`/`mapValue` at different ranges and a spring follow; scroll then pulls the camera forward by scaling plates at different rates. Needs layered plates with alpha edges and a soft inpainted background behind each.
2. Light-leak scroll grade: a fixed full-bleed loop video of drifting light; `scroll()` drives CSS filter (hue/contrast) and a gradient mask from `mapValue` so each chapter of the page has a different "time of day". Needs a seamless loop video with neutral grading.
3. Iris chapters: section changes via `animateView` with a circular clip-path opening from the clicked element, revealing the next scene (a different photo). Needs matching pairs of full-frame photos with the same subject placement.
4. Flipbook from a video: scroll scrubs a pinned (sticky) sequence; a 3 to 6 second video is exported as frames/short loop and the timeline `scroll(animate(...))` maps progress to time or to stepped `steps()` ease. Needs a clean orbit or dolly shot.
5. Physical-stagger tile wall: a grid of image tiles where a click picks an origin and tiles flip or fade by distance (delay computed from getBoundingClientRect). Needs a single large generated image cut into tiles so they reassemble into a picture.
6. Shared-element dossier: click a small card, it becomes a full page with `layoutId`/`animateLayout`, arc travel, mass "auto"; the photo keeps its aspect with `layout="position"`. Needs two crops of the same photo (thumb and cinematic) so the morph feels intentional.
7. Ink-trace storytelling: SVG strokes (route, signature, silhouette outline) drawn with `pathLength` tied to scroll progress while a marker rides `offsetDistance`; photos fade in at path milestones via `timeline.call`. Needs a vector tracing of a photo subject, plus photos placed at stops.
8. Velocity-skew gallery: photo planes in 3D (`transformPerspective`, `rotateY`, `z`) whose lean and gap come from scroll velocity through `useVelocity`+`useSpring`, settling when you stop. Needs a set of photos with consistent perspective and soft shadow baked in.
9. Magnetic specimen cabinet: a drag-and-throw board (`drag` with constraints, elastic, inertia) of objects; release triggers springs back to labeled slots; the nearest slot highlights via `distance`. Needs isolated object cutouts with a contact shadow.
10. Hold-to-develop: `press` with `hold` and `onHold` progress drives a photo "developing" (blur to sharp, desaturated to colour, via `mapValue`+`styleEffect` on filter); release rewinds with a spring. Needs a blurred/mono and a sharp/colour version, or one image with filters.
11. Reveal-by-light cursor: pointer sets a spring-following radial mask (`useMotionTemplate` with `radial-gradient`/`circle()`) uncovering a second image layer beneath a dark one (night vs day, x-ray vs surface). Needs two aligned generated images of the same scene.
12. Typographic weather: headline split into characters (own split or splitText), each letter's `fontVariationSettings` weight and y offset driven by scroll velocity with stagger `from: "center"`; reduced motion shows static weight. Needs a variable font and a calm background plate so type is legible.
13. Parallax tunnel with arc-curved cards: cards travel along arcs (`arc()` with direction cw/ccw) from edges to the centre as you scroll, with `rotate` following the tangent. Needs cutout cards or objects with transparent backgrounds, plus a vignette backdrop video.
14. Accordion of scenes: horizontal panels that expand with `layout` (justify/width changes), the open panel plays a loop video while the others hold a still frame, hover springs for neighbours. Needs a still plus a short loop per panel from the same shot.
15. Time-scrubber landscape: a `drag` handle on a track (via `useDragControls` or vanilla `drag`) mapping position to a colour/lighting state with `mix` on colours plus a crossfade between 3 to 5 time-of-day images. Needs a consistent set of the same view at different times.
16. Reorder-to-compose: visitors reorder labelled layers (`Reorder`) and the preview recolours/reorders in real time; AnimatePresence handles add/remove. Needs a set of stackable transparent plates (poster layers).
17. Page-wipe door: Curtains-like `doors`/`shutter` between pages, but built free with `animateView` plus clip-path or CSS; sound-free; reduced motion becomes a short fade. Needs a distinctive pattern plate for the doors (texture, wood, glass).
18. Sticky depth zoom: a pinned scene where the camera "dives" through a layered illustration (scale and blur ramp per layer, `useTransform` ranges staggered), ending on the next section's image. Needs layered plates with generous bleed and a consistent vanishing point.
19. Living spec sheet: counters and gauges animate with motion values when `inView` fires; a thin SVG outline of the product draws, then labels appear via a sequence with labels (`at: "label+0.2"`). Needs a clean product render or line drawing.
20. Cursor-heated glass: an element with `backdrop-filter` and a conic gradient whose angle is an animated CSS variable following the pointer (JS-driven, small area to limit paint cost). Needs a rich colourful background plate behind the glass.

## 6. Pages visited, and what I could not access

Fetched via WebFetch (about 62 fetches; the docs pages returned usable text, so Claude in Chrome was not needed; I loaded its tools but did not open a browser tab, so there is no tab to close).
Docs: /docs, /llms.txt (full page index), /docs/quick-start, /docs/animate, /docs/scroll, /docs/spring, /docs/stagger, /docs/timeline-sequences, /docs/inview, /docs/hover, /docs/press, /docs/drag, /docs/react-drag, /docs/layout-animations, /docs/react-layout-animations, /docs/react-animate-presence, /docs/react-scroll-animations, /docs/react-use-scroll, /docs/react-motion-value, /docs/react-use-transform, /docs/react-use-spring, /docs/react-transitions, /docs/react-animation, /docs/performance, /docs/react-accessibility, /docs/react-use-reduced-motion, /docs/svg-animation, /docs/react-svg-animation, /docs/text-animation, /docs/animate-view, /docs/easing-functions, /docs/mix, /docs/transform, /docs/motion-value, /docs/style-effect, /docs/spring-value, /docs/map-value, /docs/3d-transforms, /docs/tween, /docs/faqs, /docs/gsap-vs-motion, /docs/lenis, /docs/react-reorder, /docs/react-gestures, /docs/arc, /docs/upgrade-guide, /docs/css, /docs/scope-motion, /docs/svg-effect, /docs/split-text, /docs/curtains, /docs/react-use-velocity, /docs/react-use-motion-template, /docs/three, /docs/react-use-in-view, /plus.
Other: /magazine/web-animation-performance-tier-list; examples js-scroll-pinning, react-scroll-zoom-hero, js-staggered-grid, js-page-wipe, js-tilt-card, react-scroll-velocity-linked-offset (all under https://motion.dev/examples/).
All URLs are under https://motion.dev.

Not read (listed in the index, summarised only from the index title): Vue pages, React LazyMotion/MotionConfig/LayoutGroup details, useAnimate, useAnimationFrame, useTime, migrate-from-gsap, wrap/distance/delay/frame/resize/pinch/pipe/clamp/progress/resolveElements/attrEffect/propEffect/transformValue pages, Webflow/WordPress/Squarespace/Framer guides, Svelte, vgpu, AI Kit and Studio pages, most magazine articles, and the other ~100 example pages. The docs sidebar fetched from /docs was partial; /llms.txt gave the full index.

Paid or gated (not accessed):
- Motion+ is $399 one-time per developer (teams: yearly per seat), MIT-licensed code you keep, 14-day refund if source not accessed (https://motion.dev/plus). Includes Motion UI (50 animated sections), Gallery, Carousel, Ticker, Cursor, AnimateNumber, AnimateText, Typewriter, ScrambleText, AnimateActivity, Curtains, splitText, AnimateView in Motion UI listing, 520+ example sources, 110+ tutorials, Performance Doctor, AI Kit extras (CSS spring generation, transition editor, examples search), Studio agent editing, Discord/early access.
- Tutorials show the intro and "Get started" free; the "Let's animate!" and "Conclusion" sections (the actual animation code) are Motion+ only. A free account runs 10 Motion+ demos; I did not sign up.
- Free: the open-source `motion` package (animate, scroll, inView, hover, press, drag, stagger, springs, layout, animateLayout, animateView docs (pricing not stated on its page), motion values, effects, three), basic examples, AI Kit best-practices skill (MIT), Studio visual editor.
- Docs caveats: the GSAP comparison page is Motion's own marketing, so treat its claims as one-sided. A few pages were summarised by a fetch model and may have omitted details (e.g. the splitText options, transform() ease/mixer, mini spring support). Verify against the version you pin before building.
