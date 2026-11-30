// Nightshift report viewer: data loading, routing, live updates and the maintainer copy.
import {
  h, icon, issueMarkdown, money, renderBoard, renderFields, renderPass, renderRunDetails,
  renderRunHeader, runDate, sortFindings,
} from "./render.js";

const POLL_MS = 4000;
const state = {
  live: false,
  runs: [],
  reports: new Map(), // id -> {mtime, report}
  changed: new Map(), // run id -> Set of finding ids changed since the reader last looked
  route: null,
  error: null,
};

const app = document.getElementById("app");
const rail = document.getElementById("rail");
const liveBadge = document.getElementById("live-badge");

/* ---------- Data ---------- */

async function fetchJson(url) {
  const response = await fetch(url, { cache: "no-store", headers: { Accept: "application/json" } });
  if (!response.ok) throw new Error(`${response.status} ${response.statusText || "request failed"} for ${url}`);
  return response.json();
}

async function loadIndex() {
  try {
    const data = await fetchJson("api/runs");
    state.live = true;
    return data.runs || [];
  } catch {
    state.live = false;
    const data = await fetchJson("samples/index.json");
    return data.runs || [];
  }
}

async function loadReport(entry) {
  const cached = state.reports.get(entry.id);
  if (cached && cached.mtime === entry.mtime) return cached.report;
  const report = state.live
    ? await fetchJson(`api/runs/${encodeURIComponent(entry.id)}`)
    : await fetchJson(`samples/${encodeURIComponent(entry.file)}`);
  if (cached) noteChanges(entry.id, cached.report, report);
  state.reports.set(entry.id, { mtime: entry.mtime, report });
  return report;
}

function noteChanges(runId, before, after) {
  const previous = new Map((before.findings || []).map((f) => [f.id, f.status]));
  const changed = state.changed.get(runId) || new Set();
  for (const finding of after.findings || []) {
    if (previous.get(finding.id) !== finding.status) changed.add(finding.id);
  }
  state.changed.set(runId, changed);
}

/* ---------- Routing ---------- */

function parseRoute() {
  const parts = location.hash.replace(/^#\/?/, "").split("/").filter(Boolean).map(decodeURIComponent);
  if (parts[0] === "runs" && parts[1]) return { run: parts[1], finding: parts[2] === "findings" ? parts[3] : null };
  return { run: null, finding: null };
}

const runHref = (id) => `#/runs/${encodeURIComponent(id)}`;
const findingHref = (runId, findingId) => `${runHref(runId)}/findings/${encodeURIComponent(findingId)}`;

/* ---------- Rail ---------- */

function renderRail(selectedId) {
  const runs = state.runs;
  const list = h("ol", { class: "rail-list" });
  for (const run of runs) {
    const counts = run.status_counts || {};
    const waiting = counts.ai_reviewed || 0;
    const ruledOut = counts.rejected || 0;
    const open = (counts.unresolved || 0) + (counts.raw_anomaly || 0) + (counts.reproducible || 0);
    const validated = (counts.human_validated || 0) + (counts.maintainer_confirmed || 0);
    list.append(h("li", {},
      h("a", {
        class: "rail-run", href: runHref(run.id),
        "aria-current": run.id === selectedId ? "page" : null,
        dataset: { waiting: waiting ? "true" : null },
      },
        h("span", { class: "rail-top" },
          h("span", { class: "rail-name" }, run.library?.name || run.run_id || run.id),
          run.synthetic ? h("span", { class: "chip", dataset: { tone: "sample" } }, "Sample") : null),
        h("span", { class: "rail-meta mono" }, [run.mode || "?", runDate(null, run) || (run.synthetic ? "sample data" : "")].filter(Boolean).join(" · ")),
        h("span", { class: "rail-counts" },
          [["review", waiting, waiting > 0 ? "waiting" : null], ["valid", validated], ["open", open], ["out", ruledOut]]
            .map(([label, count, kind]) => h("span", { class: "rail-count", dataset: { kind } },
              h("span", { class: "mono rail-count-n" }, count), h("span", { class: "rail-count-label" }, label)))),
        run.stopped_reason ? h("span", { class: "rail-stopped mono" }, "stopped early") : null)));
  }
  rail.replaceChildren(
    h("div", { class: "rail-head" },
      h("h2", { class: "label rail-title" }, "Runs"),
      h("span", { class: "mono rail-total" }, String(runs.length))),
    runs.length ? list : h("p", { class: "rail-empty" }, "No runs found yet."));
  if (matchMedia("(max-width: 860px)").matches) {
    rail.querySelector("[aria-current=page]")?.scrollIntoView({ block: "nearest", inline: "start" });
  }
}

/* ---------- Views ---------- */

function emptyView() {
  const command = "nightshift run https://github.com/<owner>/<repo> --package <import_name>";
  return h("section", { class: "empty-view" },
    h("h1", { class: "empty-title" }, "No runs yet"),
    h("p", {}, "Start a campaign and it appears here while it runs. The report refreshes on its own."),
    h("figure", { class: "code" },
      h("figcaption", { class: "code-head" }, h("span", { class: "label" }, "Terminal"),
        h("button", { type: "button", class: "code-copy", onclick: (e) => copyText(e, command, "Command copied") }, icon("copy"), h("span", {}, "Copy"))),
      h("pre", { tabindex: "0" }, h("code", {}, command))));
}

function errorView(message) {
  return h("section", { class: "empty-view" },
    h("h1", { class: "empty-title" }, "This report could not be read"),
    h("p", {}, message),
    h("p", {}, state.live
      ? "If a campaign is still writing it, the viewer retries on its own. Otherwise check the file is valid JSON."
      : "The static viewer reads samples/index.json beside this page."));
}

async function showRun(entry, findingId) {
  const report = await loadReport(entry);
  const changed = state.changed.get(entry.id) || new Set();
  if (findingId) {
    const findings = sortFindings(report.findings || []);
    const index = findings.findIndex((f) => f.id === findingId);
    if (index === -1) {
      app.replaceChildren(errorView(`Finding ${findingId} is not in this report.`));
      return;
    }
    const finding = findings[index];
    changed.delete(finding.id);
    document.title = `${finding.id} · ${report.library?.name || "run"} · Nightshift`;
    const prev = findings[index - 1];
    const next = findings[index + 1];
    app.replaceChildren(
      h("nav", { class: "pass-nav", "aria-label": "Findings in this run" },
        h("a", { class: "nav-back", href: runHref(entry.id) }, icon("arrowLeft"), h("span", {}, `All findings · ${report.library?.name || ""}`)),
        h("span", { class: "nav-step" },
          prev ? h("a", { href: findingHref(entry.id, prev.id), "aria-label": `Previous finding ${prev.id}` }, icon("arrowLeft"), h("span", { class: "mono" }, prev.id)) : null,
          h("span", { class: "mono nav-pos" }, `${index + 1} / ${findings.length}`),
          next ? h("a", { href: findingHref(entry.id, next.id), "aria-label": `Next finding ${next.id}` }, h("span", { class: "mono" }, next.id), icon("arrowRight")) : null)),
      report.synthetic ? h("p", { class: "notice", dataset: { tone: "sample" } }, icon("alert"),
        h("span", {}, h("strong", {}, "Sample finding. "), "Invented to show the format; it describes no real library.")) : null,
      renderPass(report, finding, {
        onCopyIssue: (event) => copyText(event, issueMarkdown(report, finding), "Issue draft copied. Paste it into the library's tracker."),
        onCopyLink: (event) => copyText(event, location.href, "Link copied."),
        onPrint: () => window.print(),
      }),
      renderFields(report, finding, { onCopyCode: (event, text) => copyText(event, text, "Copied") }));
    app.querySelector("#pass-title")?.focus({ preventScroll: true });
    return;
  }
  document.title = `${report.library?.name || "Run"} · Nightshift`;
  const board = renderBoard(report, {
    href: (finding) => findingHref(entry.id, finding.id),
    changed,
    onSeen: (id, row) => {
      changed.delete(id);
      row.dataset.changed = "seen";
    },
  });
  app.replaceChildren(
    renderRunHeader(report, entry),
    h("section", { class: "board-wrap", "aria-labelledby": "board-title" },
      h("div", { class: "board-head" },
        h("h2", { class: "board-title", id: "board-title" }, "Findings"),
        h("p", { class: "board-legend mono" }, `${(report.findings || []).length} total · most urgent first · ${money(report.stats?.cost_usd)} spent`)),
      board),
    renderRunDetails(report));
}

/* ---------- Live rerank ---------- */

function rowPositions() {
  const positions = new Map();
  app.querySelectorAll(".board-row").forEach((row) => positions.set(row.dataset.id, row.getBoundingClientRect().top));
  return positions;
}

function playRerank(before) {
  if (matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  app.querySelectorAll(".board-row").forEach((row) => {
    const top = before.get(row.dataset.id);
    if (top === undefined) return;
    const delta = top - row.getBoundingClientRect().top;
    if (!delta) return;
    row.animate([{ transform: `translateY(${delta}px)` }, { transform: "translateY(0)" }],
      { duration: 520, easing: "cubic-bezier(0.16, 1, 0.3, 1)" });
  });
}

async function render({ fromPoll = false } = {}) {
  const route = parseRoute();
  const entry = state.runs.find((r) => r.id === route.run) || (!route.run ? state.runs[0] : null);
  renderRail(entry?.id);
  if (!state.runs.length) {
    app.replaceChildren(emptyView());
    return;
  }
  if (!entry) {
    app.replaceChildren(errorView(`No run called ${route.run} in this viewer.`));
    return;
  }
  const before = fromPoll && !route.finding ? rowPositions() : null;
  const scroll = fromPoll ? window.scrollY : 0;
  try {
    await showRun(entry, route.finding);
  } catch (error) {
    app.replaceChildren(errorView(error.message));
    return;
  }
  if (before) {
    window.scrollTo({ top: scroll });
    playRerank(before);
  } else if (!fromPoll) {
    window.scrollTo({ top: 0 });
  }
}

async function poll() {
  if (document.hidden || !state.live) return;
  try {
    const runs = await loadIndex();
    const current = parseRoute().run || state.runs[0]?.id;
    const before = state.runs.find((r) => r.id === current);
    const after = runs.find((r) => r.id === current);
    const listChanged = runs.length !== state.runs.length || runs.some((r, i) => r.id !== state.runs[i]?.id || r.mtime !== state.runs[i]?.mtime);
    state.runs = runs;
    if (!listChanged) return;
    if (before && after && before.mtime !== after.mtime) await render({ fromPoll: true });
    else renderRail(current);
  } catch {
    /* A report mid-write or a stopped server: try again next tick. */
  }
}

/* ---------- Actions ---------- */

async function copyText(event, text, message) {
  const status = event?.currentTarget?.closest(".pass-stub")?.querySelector(".stub-status");
  try {
    await navigator.clipboard.writeText(text);
    flash(event?.currentTarget, status, message);
  } catch {
    flash(event?.currentTarget, status, "Copy was blocked by the browser. Select the text and copy it by hand.");
  }
}

function flash(button, status, message) {
  if (status) status.textContent = message;
  if (!button) return;
  button.dataset.done = "true";
  setTimeout(() => delete button.dataset.done, 1600);
}

function setupTheme() {
  const toggle = document.getElementById("theme-toggle");
  const root = document.documentElement;
  const read = () => {
    try { return localStorage.getItem("nightshift-theme"); } catch { return null; }
  };
  const apply = (theme) => {
    if (theme) root.dataset.theme = theme;
    else delete root.dataset.theme;
    const dark = theme ? theme === "dark" : matchMedia("(prefers-color-scheme: dark)").matches;
    toggle.replaceChildren(icon(dark ? "sun" : "moon"), h("span", { class: "visually-hidden" }, dark ? "Use light theme" : "Use dark theme"));
    toggle.setAttribute("aria-pressed", String(dark));
  };
  apply(read());
  toggle.addEventListener("click", () => {
    const dark = toggle.getAttribute("aria-pressed") === "true";
    const next = dark ? "light" : "dark";
    try { localStorage.setItem("nightshift-theme", next); } catch { /* per-viewer convenience only */ }
    apply(next);
  });
}

async function start() {
  setupTheme();
  try {
    state.runs = await loadIndex();
  } catch (error) {
    rail.replaceChildren();
    app.replaceChildren(errorView(`Could not load the run list: ${error.message}`));
    return;
  }
  liveBadge.hidden = !state.live;
  window.addEventListener("hashchange", () => render());
  await render();
  if (state.live) setInterval(poll, POLL_MS);
}

start();
