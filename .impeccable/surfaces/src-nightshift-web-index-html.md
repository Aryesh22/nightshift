---
version: 1
slug: "src-nightshift-web-index-html"
primary_target: "src/nightshift/web/index.html"
related_targets: ["site/index.html"]
---

# Surface brief: report viewer (and the public site that shares its world)

Scope: `src/nightshift/web/` (Operate: triage runs and findings; served by `nightshift serve`, also shipped
static with synthetic samples) and `site/` (Persuade: evaluators deciding to try Nightshift).
Audience and job: campaign runners triage what a run left; maintainers receive one finding and decide in
minutes. Constraints: offline, no build step, report strings are untrusted text, samples labelled SAMPLE.

## Direction contract

THESIS: A run is a departures board that reranks in place as candidates move from anomaly to reviewed; each
finding prints as a segmented pass you hand to a maintainer. Refuses the dark stat-tile dashboard with a
slide-over drawer.

OWN-WORLD: Ink #0B0D10 bands, slate rows, steel labels, panel #E6E8EB ground, white pass stock, one alert
yellow reserved for "waiting on a human" and "changed since you looked". Martian Mono condensed for labels,
data and monumental numerals; system sans for prose. Ruled rows, vertical segment rules, perforated
tear line, a hash-derived scan strip. No shadows-as-depth, no gradients.

STORY: The reader sees at once what needs them, opens it, reads the five numbered fields, hands the pass on.

FIRST VIEWPORT: Ink header band; runs rail left with the selected run lit by a yellow edge; run identity at
monumental scale with segmented meta; the findings board below, waiting rows first, yellow chip on each.

FORM: Gate Board & Boarding Pass, bolder-register challenger (won both axes), seed c8a20ff5. Signature
interaction: live rerank with held change highlight; tear-off maintainer copy (issue Markdown, print, link).

FINISH: unreviewed and undocumented is unfinished; this build ends with the finish review, the verdict, DESIGN.md, and every shipping raster carrying its provenance
