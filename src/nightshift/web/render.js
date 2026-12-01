// Rendering for Nightshift reports: the findings board and the finding pass.
// Every string from a report is untrusted: it only ever reaches the page through
// textContent or a validated attribute, never through innerHTML.

const SVG_NS = "http://www.w3.org/2000/svg";

export const STATUS = {
  ai_reviewed: { label: "Needs review", rank: 0, meaning: "Survived replay and the refutation checks. A person has not looked at it yet." },
  human_validated: { label: "Validated", rank: 1, meaning: "A person reproduced it and agrees it breaks the documented behaviour." },
  maintainer_confirmed: { label: "Confirmed", rank: 2, meaning: "The library's maintainers confirmed it." },
  reproducible: { label: "Reproduced", rank: 3, meaning: "Replays in fresh processes; refutation has not finished." },
  unresolved: { label: "Unresolved", rank: 4, meaning: "Neither confirmed nor ruled out. The reason is recorded below." },
  raw_anomaly: { label: "Anomaly", rank: 5, meaning: "A contract failed once. Nothing has checked it yet." },
  rejected: { label: "Ruled out", rank: 6, meaning: "A check explained it away. Kept on the record with the reason." },
};

const EFFECT = {
  supports: { label: "Supports the finding", mark: "check" },
  refutes: { label: "Argues against it", mark: "cross" },
  neutral: { label: "Neutral", mark: "dash" },
};

const ICONS = {
  notEqual: ["M5 9h14", "M5 15h14", "M16 4 8 20"],
  copy: ["M9 9h10a1 1 0 0 1 1 1v10a1 1 0 0 1-1 1H9a1 1 0 0 1-1-1V10a1 1 0 0 1 1-1z", "M5 15H4a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1h10a1 1 0 0 1 1 1v1"],
  print: ["M7 9V3h10v6", "M6 18H4a1 1 0 0 1-1-1v-7a1 1 0 0 1 1-1h16a1 1 0 0 1 1 1v7a1 1 0 0 1-1 1h-2", "M7 14h10v7H7z"],
  link: ["M10 14a4 4 0 0 0 5.66 0l3-3a4 4 0 0 0-5.66-5.66l-1 1", "M14 10a4 4 0 0 0-5.66 0l-3 3a4 4 0 0 0 5.66 5.66l1-1"],
  arrowLeft: ["M20 12H4", "M10 6l-6 6 6 6"],
  arrowRight: ["M4 12h16", "M14 6l6 6-6 6"],
  alert: ["M12 3a9 9 0 1 1 0 18 9 9 0 0 1 0-18z", "M12 7.5v5.5", "M12 16.5v.01"],
  external: ["M14 4h6v6", "M20 4l-9 9", "M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5"],
  check: ["M5 12.5l4.5 4.5L19 7.5"],
  cross: ["M7 7l10 10", "M17 7 7 17"],
  dash: ["M7 12h10"],
  sun: ["M12 8a4 4 0 1 1 0 8 4 4 0 0 1 0-8z", "M12 2v2", "M12 20v2", "M4.9 4.9l1.4 1.4", "M17.7 17.7l1.4 1.4", "M2 12h2", "M20 12h2", "M4.9 19.1l1.4-1.4", "M17.7 6.3l1.4-1.4"],
  moon: ["M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5z"],
  chevron: ["M6 9l6 6 6-6"],
  terminal: ["M4 5h16a1 1 0 0 1 1 1v12a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1z", "M7 10l3 2-3 2", "M12 15h5"],
};

/** Build an element. Strings and numbers become text nodes; attributes are set, never parsed as HTML. */
export function h(tag, attrs, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "class") node.className = value;
    else if (key === "dataset") {
      for (const [name, data] of Object.entries(value)) {
        if (data !== null && data !== undefined && data !== false) node.dataset[name] = String(data);
      }
    }
    else if (key.startsWith("on") && typeof value === "function") node.addEventListener(key.slice(2), value);
    else if (key === "href") node.setAttribute("href", value);
    else node.setAttribute(key, value === true ? "" : String(value));
  }
  append(node, children);
  return node;
}

function append(node, children) {
  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
}

export function icon(name, label) {
  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("class", `icon icon-${name}`);
  if (label) {
    svg.setAttribute("role", "img");
    svg.setAttribute("aria-label", label);
  } else {
    svg.setAttribute("aria-hidden", "true");
  }
  for (const d of ICONS[name] || []) {
    const path = document.createElementNS(SVG_NS, "path");
    path.setAttribute("d", d);
    svg.append(path);
  }
  return svg;
}

/** Only http(s) links from a report become clickable. */
export function safeUrl(value) {
  if (typeof value !== "string") return null;
  try {
    const url = new URL(value);
    return url.protocol === "https:" || url.protocol === "http:" ? url.href : null;
  } catch {
    return null;
  }
}

function linkOrText(value, className) {
  const url = safeUrl(value);
  if (!url && typeof value === "string" && value.startsWith("file://")) {
    const parts = value.replace(/\/+$/, "").split("/");
    return h("span", { class: className, title: value }, `local checkout …/${parts.slice(-2).join("/")}`);
  }
  if (!url) return h("span", { class: className }, value ?? "");
  return h("a", { class: className, href: url, target: "_blank", rel: "noopener noreferrer" }, value, icon("external"));
}

export function money(value) {
  if (typeof value !== "number" || !Number.isFinite(value)) return "—";
  if (value === 0) return "$0.00";
  if (Math.abs(value) < 0.01) return `$${value.toFixed(4)}`;
  return `$${value.toFixed(2)}`;
}

export function shortHash(value) {
  if (typeof value !== "string" || !value) return "—";
  return value.replace(/^sha256:/, "").slice(0, 12);
}

export function statusOf(status) {
  return STATUS[status] || { label: String(status || "unknown"), rank: 9, meaning: "Status not recognised by this viewer." };
}

export function sortFindings(findings) {
  const natural = (id) => String(id).replace(/\d+/g, (n) => n.padStart(6, "0"));
  return [...findings].sort((a, b) => statusOf(a.status).rank - statusOf(b.status).rank || natural(a.id).localeCompare(natural(b.id)));
}

export function statusChip(status, extra = {}) {
  return h("span", { class: "chip", dataset: { status: String(status) }, ...extra }, statusOf(status).label);
}

export function replayPips(passed = 0, attempted = 0) {
  const total = Math.max(attempted, 3);
  const pips = h("span", { class: "pips", "aria-hidden": "true" });
  for (let i = 0; i < total; i += 1) {
    pips.append(h("span", { class: "pip", dataset: { state: i < passed ? "hit" : i < attempted ? "miss" : "none" } }));
  }
  return h("span", { class: "replays", title: `${passed} of ${attempted} fresh-process replays reproduced it` },
    pips, h("span", { class: "mono replays-count" }, attempted ? `${passed}/${attempted}` : "—"),
    h("span", { class: "visually-hidden" }, `${passed} of ${attempted} replays reproduced it`));
}

export function checkTally(checks = []) {
  const counts = { supports: 0, refutes: 0, neutral: 0 };
  for (const check of checks) counts[EFFECT[check.effect] ? check.effect : "neutral"] += 1;
  const tally = h("span", { class: "tally", title: `${counts.supports} support, ${counts.refutes} argue against, ${counts.neutral} neutral` });
  for (const effect of ["supports", "refutes", "neutral"]) {
    tally.append(h("span", { class: "tally-item", dataset: { effect } }, icon(EFFECT[effect].mark), h("span", { class: "mono" }, counts[effect])));
  }
  tally.append(h("span", { class: "visually-hidden" }, `${counts.supports} checks support it, ${counts.refutes} argue against it, ${counts.neutral} neutral`));
  return tally;
}

/** A thin bar code derived from the contract hash: the same finding prints the same strip wherever it is forwarded. */
export function scanStrip(hash) {
  const hex = String(hash || "").replace(/^sha256:/, "").replace(/[^0-9a-f]/gi, "") || "0";
  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("class", "scan-strip");
  svg.setAttribute("aria-hidden", "true");
  svg.setAttribute("preserveAspectRatio", "none");
  let x = 0;
  const bars = [];
  for (let i = 0; i < Math.min(hex.length, 48); i += 1) {
    const value = parseInt(hex[i], 16);
    const width = 1 + (value % 4);
    if (i % 2 === 0) bars.push([x, width]);
    x += width + (value >> 2 === 0 ? 1 : 0);
  }
  svg.setAttribute("viewBox", `0 0 ${Math.max(x, 1)} 10`);
  for (const [bx, bw] of bars) {
    const rect = document.createElementNS(SVG_NS, "rect");
    rect.setAttribute("x", bx);
    rect.setAttribute("y", 0);
    rect.setAttribute("width", bw);
    rect.setAttribute("height", 10);
    svg.append(rect);
  }
  return svg;
}

export function runDate(report, entry) {
  const match = /^(\d{4}-\d{2}-\d{2})-(\d{2})(\d{2})(\d{2})/.exec(report?.run_id || entry?.run_id || "");
  if (match) return `${match[1]} ${match[2]}:${match[3]} UTC`;
  if (entry?.mtime) return new Date(entry.mtime * 1000).toISOString().slice(0, 16).replace("T", " ") + " UTC";
  return "";
}

/* ---------- Board ---------- */

export function renderBoard(report, { href, selected, changed = new Set(), onSeen } = {}) {
  const findings = sortFindings(report.findings || []);
  const table = h("table", { class: "board" },
    h("caption", { class: "visually-hidden" }, `Findings for ${report.library?.name || "this run"}, most urgent first`),
    h("thead", {}, h("tr", {},
      h("th", { scope: "col", class: "col-no label" }, "No."),
      h("th", { scope: "col", class: "col-claim label" }, "Documented behaviour"),
      h("th", { scope: "col", class: "col-family label" }, "Relation"),
      h("th", { scope: "col", class: "col-replays label" }, "Replays"),
      h("th", { scope: "col", class: "col-checks label" }, "Checks"),
      h("th", { scope: "col", class: "col-cost label" }, "Cost"),
      h("th", { scope: "col", class: "col-status label" }, "Status"))));
  const body = h("tbody");
  for (const finding of findings) {
    const isChanged = changed.has(finding.id);
    const row = h("tr", {
      class: "board-row",
      dataset: { id: finding.id, status: finding.status, changed: isChanged ? "true" : null, selected: finding.id === selected ? "true" : null },
      onpointerenter: isChanged && onSeen ? () => onSeen(finding.id, row) : null,
      onfocusin: isChanged && onSeen ? () => onSeen(finding.id, row) : null,
    },
      h("td", { class: "col-no mono" }, finding.id),
      h("td", { class: "col-claim" },
        h("a", { class: "row-link", href: href(finding) }, finding.title || finding.contract?.claim || "Untitled finding"),
        h("span", { class: "row-sub mono" }, finding.contract?.contract_id || "")),
      h("td", { class: "col-family mono" }, finding.contract?.family || "—"),
      h("td", { class: "col-replays" }, replayPips(finding.replays_passed, finding.replays_attempted)),
      h("td", { class: "col-checks" }, checkTally(finding.checks)),
      h("td", { class: "col-cost mono" }, money(finding.cost_usd)),
      h("td", { class: "col-status" }, statusChip(finding.status)));
    body.append(row);
  }
  if (!findings.length) {
    body.append(h("tr", { class: "board-empty" }, h("td", { colspan: 7 },
      h("strong", {}, "No findings in this run."),
      " Every campaign either passed, could not run, or was refused before execution. The Campaigns and Errors tabs below say which.")));
  }
  table.append(body);
  return table;
}

/* ---------- Run header ---------- */

export function renderRunHeader(report, entry = {}) {
  const lib = report.library || {};
  const findings = report.findings || [];
  const waiting = findings.filter((f) => f.status === "ai_reviewed").length;
  const stats = report.stats || {};
  const notices = [];
  if (report.synthetic) {
    notices.push(h("p", { class: "notice", dataset: { tone: "sample" } }, icon("alert"),
      h("span", {}, h("strong", {}, "Sample report. "), "The library, findings and costs are invented to show the format. Nothing here describes real software.")));
  }
  if (report.stopped_reason) {
    notices.push(h("p", { class: "notice", dataset: { tone: "stopped" } }, icon("alert"),
      h("span", {}, h("strong", {}, "Run stopped early. "), report.stopped_reason)));
  }
  if (waiting) {
    notices.push(h("p", { class: "notice", dataset: { tone: "waiting" } }, icon("alert"),
      h("span", {}, h("strong", {}, `${waiting} ${waiting === 1 ? "finding needs" : "findings need"} your review.`),
        " The tool's own checks could not explain ", waiting === 1 ? "it" : "them", " away. A person has to reproduce it before anyone calls it a bug.")));
  }
  const spent = report.accounting?.spent_usd ?? stats.cost_usd;
  const limit = report.accounting?.limit_usd;
  const segments = [
    ["Mode", report.mode || "—"],
    ["Contracts", stats.contracts ?? "—"],
    ["Campaigns", stats.campaigns ?? stats.attempted_campaigns ?? "—"],
    ["Infra failures", stats.infra_failures ?? 0],
    // Older reports counted rejected harnesses under infra failures and lack this field.
    ...(stats.harness_rejections !== undefined ? [["Harnesses rejected", stats.harness_rejections]] : []),
    ["Spent", limit !== undefined ? `${money(spent)} / ${money(limit)}` : money(spent)],
    ["Retrieval", report.airgapped ? "air-gapped" : `${stats.tavily_credits ?? 0} credits`],
  ];
  return h("header", { class: "run-header" },
    h("div", { class: "run-identity" },
      h("h1", { class: "run-name" }, lib.name || report.run_id || "Run"),
      h("p", { class: "run-sub mono" },
        h("span", {}, lib.version ? `rev ${String(lib.version).slice(0, 12)}` : ""),
        h("span", {}, runDate(report, entry)),
        lib.repo ? linkOrText(lib.repo, "run-repo") : null)),
    h("dl", { class: "segments" }, segments.map(([label, value]) =>
      h("div", { class: "segment" }, h("dt", { class: "label" }, label), h("dd", { class: "mono" }, value)))),
    notices.length ? h("div", { class: "notices" }, notices) : null);
}

/* ---------- Run details tabs ---------- */

export function renderRunDetails(report) {
  const tabs = [
    ["contracts", "Contracts", () => contractsPanel(report)],
    ["campaigns", "Campaigns", () => campaignsPanel(report)],
    ["cost", "Cost", () => costPanel(report)],
    ["retrieval", "Retrieval", () => retrievalPanel(report)],
    ["errors", `Errors${(report.errors || []).length ? ` (${report.errors.length})` : ""}`, () => errorsPanel(report)],
  ];
  const panel = h("div", { class: "tab-panel", role: "tabpanel", tabindex: "0" });
  const list = h("div", { class: "tabs", role: "tablist", "aria-label": "Run details" });
  const select = (index, focus = false) => {
    list.querySelectorAll("[role=tab]").forEach((tab, i) => {
      tab.setAttribute("aria-selected", String(i === index));
      tab.tabIndex = i === index ? 0 : -1;
      if (i === index && focus) tab.focus();
    });
    panel.setAttribute("aria-labelledby", `tab-${tabs[index][0]}`);
    panel.replaceChildren(tabs[index][2]());
  };
  tabs.forEach(([id, label], index) => {
    list.append(h("button", {
      type: "button", role: "tab", id: `tab-${id}`, class: "tab",
      onclick: () => select(index),
      onkeydown: (event) => {
        const step = event.key === "ArrowRight" ? 1 : event.key === "ArrowLeft" ? -1 : 0;
        if (step) select((index + step + tabs.length) % tabs.length, true);
      },
    }, label));
  });
  select(0);
  return h("section", { class: "run-details", "aria-label": "Run details" }, list, panel);
}

/** Dotted identifiers may wrap after a dot, never inside a name. */
function ident(text) {
  const parts = String(text ?? "—").split(".");
  return parts.flatMap((part, i) => (i < parts.length - 1 ? [`${part}.`, document.createElement("wbr")] : [part]));
}

function emptyLine(text) {
  return h("p", { class: "empty-line" }, text);
}

function dataTable(headers, rows, className = "") {
  if (!rows.length) return null;
  return h("div", { class: "table-scroll" }, h("table", { class: `data-table ${className}` },
    h("thead", {}, h("tr", {}, headers.map((label) => h("th", { scope: "col", class: "label" }, label)))),
    h("tbody", {}, rows.map((cells) => h("tr", {}, cells.map((cell, i) => h("td", { dataset: { label: headers[i] } }, cell)))))));
}

function contractsPanel(report) {
  const contracts = report.contracts || [];
  if (!contracts.length) return emptyLine("This report lists no contracts. Baseline runs and runs stopped before extraction have none.");
  return dataTable(["Contract", "Relation", "APIs", "Status", "Claim"], contracts.map((c) => [
    h("span", { class: "mono" }, ident(c.contract_id || "—"), ` v${c.version ?? 1}`),
    h("span", { class: "mono" }, c.family || "—"),
    h("span", { class: "mono" }, (c.apis || []).length ? c.apis.flatMap((api, i) => [i ? " · " : "", ...ident(api)]) : "—"),
    h("span", { class: "mono" }, c.status || "—"),
    c.claim || "—",
  ]));
}

function campaignsPanel(report) {
  const campaigns = report.campaigns || [];
  if (!campaigns.length) return emptyLine("No campaign records. Sample reports and Baseline runs do not keep them.");
  return dataTable(["Contract", "Variant", "Outcome", "Inputs entered", "Reached assertion", "Reach"], campaigns.map((c) => {
    const stats = c.stats || {};
    return [
      h("span", { class: "mono" }, ident(c.contract_id || "—")),
      h("span", { class: "mono" }, `${c.variant ?? "—"}.${c.attempt ?? 0}`),
      h("span", { class: "mono" }, c.kind || "—"),
      h("span", { class: "mono" }, stats.entered ?? "—"),
      h("span", { class: "mono" }, stats.assertion_reached ?? "—"),
      h("span", { class: "mono" }, typeof c.reach_rate === "number" ? `${Math.round(c.reach_rate * 100)}%` : "—"),
    ];
  }));
}

function costPanel(report) {
  const byModel = Object.entries(report.cost_by_model || {});
  const byStage = Object.entries(report.accounting?.by_stage || report.cost_by_stage || {});
  const blocks = [];
  if (byModel.length) blocks.push(h("div", {}, h("h3", { class: "panel-title" }, "By model tier"),
    dataTable(["Tier", "Spent"], byModel.map(([k, v]) => [h("span", { class: "mono" }, k), h("span", { class: "mono" }, money(v))]))));
  if (byStage.length) blocks.push(h("div", {}, h("h3", { class: "panel-title" }, "By stage"),
    dataTable(["Stage", "Spent"], byStage.map(([k, v]) => [h("span", { class: "mono" }, k), h("span", { class: "mono" }, money(v))]))));
  const acct = report.accounting;
  if (acct) blocks.push(h("p", { class: "panel-note" }, `${acct.calls ?? 0} model calls. `,
    acct.pending_usd ? `${money(acct.pending_usd)} is still pending reconciliation with the provider. ` : "",
    acct.blocked_reason ? `Budget blocked: ${acct.blocked_reason}` : ""));
  return blocks.length ? h("div", { class: "cost-grid" }, blocks) : emptyLine("No cost breakdown recorded.");
}

function retrievalPanel(report) {
  const receipts = report.retrieval_receipts || [];
  if (report.airgapped && !receipts.length) return emptyLine("This run was air-gapped: no documentation or issue retrieval, no cached results.");
  if (!receipts.length) return emptyLine("No external retrieval. Contracts came from the pinned repository's own documentation.");
  return dataTable(["Source", "Endpoint", "Status", "Credits", "Content hash"], receipts.map((r) => [
    linkOrText(r.url, "mono break"),
    h("span", { class: "mono" }, r.endpoint || "—"),
    h("span", { class: "mono" }, r.status || "—"),
    h("span", { class: "mono" }, r.credits ?? "—"),
    h("span", { class: "mono" }, shortHash(r.content_hash)),
  ]));
}

function errorsPanel(report) {
  const errors = report.errors || [];
  if (!errors.length) return emptyLine("No errors recorded.");
  return dataTable(["Stage", "Error", "Message"], errors.map((e) => [
    h("span", { class: "mono" }, e.stage || e.contract_id || "—"),
    h("span", { class: "mono" }, e.error || "—"),
    h("span", { class: "break" }, e.message || ""),
  ]));
}

/* ---------- Finding pass ---------- */

function routeScale(finding) {
  const longest = Math.max(String(finding.expected || "—").length, String(finding.actual || "—").length);
  return longest <= 14 ? "short" : "long";
}

export function renderPass(report, finding, actions = {}) {
  const contract = finding.contract || {};
  const checks = finding.checks || [];
  const segments = [
    ["Status", statusChip(finding.status)],
    ["Replays", replayPips(finding.replays_passed, finding.replays_attempted)],
    ["Checks", h("span", { class: "mono" }, String(checks.length))],
    ["Cost", h("span", { class: "mono" }, money(finding.cost_usd))],
    ["Relation", h("span", { class: "mono" }, contract.family || "—")],
  ];
  const actionButton = (name, label, handler) => handler
    ? h("button", { type: "button", class: "stub-action", onclick: (event) => handler(event, finding) }, icon(name), h("span", {}, label))
    : null;
  return h("article", { class: "pass", "aria-labelledby": "pass-title" },
    h("div", { class: "pass-body" },
      h("div", { class: "pass-top" },
        h("p", { class: "pass-id" }, h("span", { class: "label" }, "Finding"), h("span", { class: "mono" }, finding.id)),
        h("p", { class: "pass-contract mono" }, contract.contract_id ? `${contract.contract_id} · v${contract.version ?? 1}` : "")),
      h("h1", { class: "pass-title", id: "pass-title", tabindex: "-1" }, finding.title || contract.claim || "Untitled finding"),
      h("div", { class: "route", dataset: { scale: routeScale(finding) } },
        h("div", { class: "route-end" },
          h("p", { class: "route-value mono" }, finding.expected || "—"),
          h("p", { class: "label" }, "Documentation promises")),
        h("span", { class: "route-mark" }, icon("notEqual", "does not equal")),
        h("div", { class: "route-end route-actual" },
          h("p", { class: "route-value mono" }, finding.actual || "—"),
          h("p", { class: "label" }, "Observed"))),
      h("dl", { class: "pass-segments" }, segments.map(([label, value]) =>
        h("div", { class: "segment" }, h("dt", { class: "label" }, label), h("dd", {}, value)))),
      h("div", { class: "pass-scan" }, scanStrip(contract.hash),
        h("p", { class: "mono scan-hash" }, `contract ${shortHash(contract.hash)}`),
        h("p", { class: "mono scan-hash" }, report.library?.name ? `${report.library.name} ${String(report.library.version || "").slice(0, 12)}` : ""))),
    h("div", { class: "pass-stub" },
      h("p", { class: "stub-title" }, "Hand this to a maintainer"),
      h("p", { class: "stub-note" }, "Copies the evidence as an issue draft, with the AI-assistance note and current status."),
      h("div", { class: "stub-actions" },
        actionButton("copy", "Copy as issue", actions.onCopyIssue),
        actionButton("link", "Copy link", actions.onCopyLink),
        actionButton("print", "Print or save PDF", actions.onPrint)),
      h("p", { class: "stub-status", role: "status", "aria-live": "polite" })));
}

function field(number, title, ...content) {
  return h("section", { class: "field", "aria-labelledby": `field-${number}` },
    h("h2", { class: "field-title", id: `field-${number}` }, h("span", { class: "field-no mono", "aria-hidden": "true" }, number), title),
    h("div", { class: "field-body" }, content));
}

function codeBlock(text, label, onCopy) {
  if (!text) return emptyLine("Nothing recorded.");
  return h("figure", { class: "code" },
    h("figcaption", { class: "code-head" }, h("span", { class: "label" }, label),
      onCopy ? h("button", { type: "button", class: "code-copy", onclick: (event) => onCopy(event, text) }, icon("copy"), h("span", {}, "Copy")) : null),
    h("pre", { tabindex: "0" }, h("code", {}, text)));
}

function prettyResult(text) {
  try {
    return JSON.stringify(JSON.parse(text), null, 2);
  } catch {
    return String(text ?? "");
  }
}

export function renderFields(report, finding, { onCopyCode } = {}) {
  const contract = finding.contract || {};
  const evidence = contract.evidence || [];
  const checks = finding.checks || [];
  const known = finding.known_behaviour;
  const status = statusOf(finding.status);

  const evidenceList = evidence.length
    ? h("ul", { class: "evidence" }, evidence.map((e) => h("li", {},
      h("blockquote", { class: "excerpt" }, e.excerpt || ""),
      h("p", { class: "evidence-meta mono" },
        linkOrText(e.source, "break"),
        e.retrieved ? h("span", {}, e.retrieved) : null,
        e.content_hash ? h("span", {}, shortHash(e.content_hash)) : null))))
    : emptyLine("No documentation excerpt was recorded for this contract.");

  const checkList = checks.length
    ? h("ol", { class: "checks" }, checks.map((check, index) => {
      const effect = EFFECT[check.effect] ? check.effect : "neutral";
      return h("li", { class: "check", dataset: { effect } },
        h("span", { class: "check-mark" }, icon(EFFECT[effect].mark, EFFECT[effect].label)),
        h("div", { class: "check-main" },
          h("p", { class: "check-question" }, check.question || "Unlabelled check"),
          h("p", { class: "check-meta mono" }, h("span", {}, `#${index}`), h("span", {}, check.tool || "—"), h("span", {}, EFFECT[effect].label)),
          check.result ? h("details", { class: "check-result" }, h("summary", {}, icon("chevron"), "Recorded result"),
            h("pre", { tabindex: "0" }, h("code", {}, prettyResult(check.result).slice(0, 20000)))) : null));
    }))
    : emptyLine("No refutation checks ran. Treat this finding as unexamined.");

  const route = finding.route_trace || [];
  const knownBlock = known ? h("div", { class: "known" },
    h("p", {}, h("span", { class: "label" }, "Known-issue search "), h("span", { class: "mono" }, String(known.outcome || "—").replaceAll("_", " "))),
    known.note ? h("p", {}, known.note) : null,
    (known.links || []).length ? h("ul", { class: "plain-links" }, known.links.map((link) => h("li", { class: "evidence-meta" }, linkOrText(link, "mono break")))) : null) : null;

  const answerKey = finding.answer_key ? h("p", { class: "answer-key" },
    h("span", { class: "label" }, "Benchmark answer key "),
    h("span", { class: "mono" }, `${finding.answer_key.verdict}${(finding.answer_key.exposes || []).length ? `: ${finding.answer_key.exposes.join(", ")}` : ""}`)) : null;

  return h("div", { class: "fields" },
    field("1", "What the documentation promises",
      h("p", { class: "claim" }, contract.claim || "—"),
      h("p", { class: "contract-meta mono" },
        h("span", {}, contract.contract_id || "—"), h("span", {}, `v${contract.version ?? 1}`),
        h("span", {}, contract.family || "—"), h("span", {}, contract.status || "—"), h("span", {}, shortHash(contract.hash))),
      evidenceList),
    field("2", "The smallest repro we got",
      codeBlock(finding.repro, "Repro script (reduced, not claimed minimal)", onCopyCode),
      h("dl", { class: "compare" },
        h("div", {}, h("dt", { class: "label" }, "Expected"), h("dd", { class: "mono break" }, finding.expected || "—")),
        h("div", {}, h("dt", { class: "label" }, "Actual"), h("dd", { class: "mono break" }, finding.actual || "—")),
        finding.control ? h("div", {}, h("dt", { class: "label" }, "Passing control input"), h("dd", { class: "mono break" }, finding.control)) : null),
      finding.traceback ? h("details", { class: "check-result" }, h("summary", {}, icon("chevron"), "Traceback"),
        h("pre", { tabindex: "0" }, h("code", {}, finding.traceback))) : null),
    field("3", "Checks that tried to disprove it",
      h("p", { class: "field-lede" }, replayPips(finding.replays_passed, finding.replays_attempted),
        h("span", {}, finding.replays_attempted
          ? ` Reproduced in ${finding.replays_passed} of ${finding.replays_attempted} fresh processes.`
          : " No fresh-process replays recorded.")),
      checkList),
    field("4", "Status, and what is still uncertain",
      h("p", { class: "status-line" }, statusChip(finding.status), h("span", {}, status.meaning)),
      finding.uncertainty ? h("p", { class: "uncertainty" }, finding.uncertainty) : null,
      finding.rejection_reason ? h("p", { class: "rejection" }, h("strong", {}, "Why it was ruled out: "), finding.rejection_reason) : null,
      knownBlock,
      finding.root_cause ? h("p", {}, h("strong", {}, "Suggested root cause: "), finding.root_cause) : null,
      finding.patch_diff ? codeBlock(finding.patch_diff, "Candidate patch (unreviewed)", onCopyCode) : null,
      finding.patch_validation ? h("p", { class: "panel-note" }, finding.patch_validation) : null,
      answerKey),
    field("5", "What it cost",
      h("p", { class: "field-lede" }, h("span", { class: "mono cost-figure" }, money(finding.cost_usd)),
        h("span", {}, ` for this finding. The whole run cost ${money(report.stats?.cost_usd)}, including every candidate that was ruled out.`)),
      route.length ? dataTable(["Stage", "Model", "Reasoning", "Cost", "Note"], route.map((step) => [
        h("span", { class: "mono" }, step.stage || "—"),
        h("span", { class: "mono" }, step.model || "—"),
        h("span", { class: "mono" }, step.thinking ?? "—"),
        h("span", { class: "mono" }, step.cached ? "cached" : money(step.cost_usd)),
        step.escalation_reason || "",
      ])) : emptyLine("No model calls recorded for this finding.")));
}

/* ---------- Maintainer copy ---------- */

export function issueMarkdown(report, finding) {
  const contract = finding.contract || {};
  const fence = (text) => {
    const body = String(text || "");
    const ticks = "`".repeat(Math.max(3, ...(body.match(/`+/g) || [""]).map((m) => m.length + 1)));
    return `${ticks}python\n${body.trimEnd()}\n${ticks}`;
  };
  const lines = [
    `### ${finding.title || contract.claim || "Documented behaviour not met"}`,
    "",
    `**Library:** ${report.library?.name || "unknown"} (${report.library?.version || "unknown revision"})`,
    "",
    "**What the documentation says**",
    "",
    ...(contract.evidence || []).map((e) => `> ${String(e.excerpt || "").replace(/\n/g, "\n> ")}\n>\n> — ${e.source || "source not recorded"}`),
    "",
    `Contract tested: ${contract.claim || "—"}`,
    "",
    "**Reproduction**",
    "",
    fence(finding.repro),
    "",
    `Expected: \`${String(finding.expected || "—").replace(/`/g, "'")}\``,
    `Actual: \`${String(finding.actual || "—").replace(/`/g, "'")}\``,
    "",
    "**Checks that tried to rule it out**",
    "",
    ...(finding.checks || []).map((c) => `- ${c.question || "check"} (${c.tool || "tool"}): ${c.effect || "neutral"}`),
    "",
    `Replayed in ${finding.replays_passed ?? 0} of ${finding.replays_attempted ?? 0} fresh processes.`,
    "",
    "---",
    `Found with Nightshift, an automated tool that uses AI models. Status: ${statusOf(finding.status).label.toLowerCase()}.`
      + (finding.status === "ai_reviewed" ? " A person has not yet confirmed this; please treat it as a lead." : ""),
  ];
  if (finding.uncertainty) lines.push(`Open questions: ${finding.uncertainty}`);
  return lines.join("\n");
}
