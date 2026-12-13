"use strict";
/* Traitements page (PLAN_OPENCODE_VISIBILITE lots 1-3): pure helpers, stale
   payload guard, rendering, detail dialog and selection identity transitions.
   Runs the real static/processing.js against a minimal fake DOM. */

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const rootDir = path.resolve(__dirname, "..", "..");
const source = fs.readFileSync(path.join(rootDir, "torrent-panel/torrent_panel/static/processing.js"), "utf8");
const consoleSource = fs.readFileSync(path.join(rootDir, "torrent-panel/torrent_panel/static/console.js"), "utf8");
assert.equal(source.includes("innerHTML"), false, "processing.js must render via textContent/createElement only");
assert.match(consoleSource, /media-workflows\/processing/);
assert.match(consoleSource, /processing: "processing"/);
// Custom-prefix forwarding: every panel frontend must pass processingPrefix
// (and statsPrefix) from its config.js into DashboardNavigation.configure,
// otherwise a non-default TORRENT_PANEL_PROCESSING_PUBLIC_PREFIX breaks.
for (const [file, variable] of [
  ["torrent-panel/torrent_panel/static/app.js", "panelConfig"],
  ["prowlarr-panel/prowlarr_panel/static/app.js", "config"],
]) {
  const panelSource = fs.readFileSync(path.join(rootDir, file), "utf8");
  assert.match(panelSource, new RegExp(variable + "\\.processingPrefix"), file + " must forward processingPrefix");
  assert.match(panelSource, new RegExp(variable + "\\.statsPrefix"), file + " must forward statsPrefix");
}
for (const file of [
  "torrent-panel/torrent_panel/main.py",
  "prowlarr-panel/prowlarr_panel/main.py",
  "cloud-panel/cloud_panel/main.py",
]) {
  const mainSource = fs.readFileSync(path.join(rootDir, file), "utf8");
  assert.match(mainSource, /processingPrefix:/, file + " must emit processingPrefix in config.js");
}

class FakeClassList {
  constructor() { this.values = new Set(); }
  add(...names) { names.forEach((n) => this.values.add(n)); }
  remove(...names) { names.forEach((n) => this.values.delete(n)); }
  toggle(name, force) {
    if (force === undefined) force = !this.values.has(name);
    if (force) this.values.add(name); else this.values.delete(name);
    return force;
  }
  contains(name) { return this.values.has(name); }
}

let fakeNow = Date.parse("2026-01-01T12:00:00.000Z");
const RealDate = Date;
class FakeDate extends RealDate {
  constructor(...args) { super(...(args.length ? args : [fakeNow])); }
  static now() { return fakeNow; }
}

class FakeElement {
  constructor(tag) {
    this.tagName = String(tag || "div").toUpperCase();
    this.children = [];
    this.dataset = {};
    this.style = {};
    this.classList = new FakeClassList();
    this.listeners = {};
    this.attrs = {};
    this.textContent = "";
    this.value = "";
    this.hidden = false;
    this.open = false;
    this.scrollTop = 0;
    this._className = "";
  }
  set className(value) {
    this._className = String(value || "");
    this.classList.values = new Set(this._className.split(/\s+/).filter(Boolean));
  }
  get className() { return this._className; }
  append(...nodes) { this.children.push(...nodes); }
  replaceChildren(...nodes) { this.children = nodes; }
  setAttribute(name, value) {
    this.attrs[name] = String(value);
    if (name === "data-filter") this.dataset.filter = String(value);
    if (name === "aria-label") this.attrs["aria-label"] = String(value);
  }
  getAttribute(name) { return this.attrs[name] !== undefined ? this.attrs[name] : null; }
  addEventListener(type, handler) { (this.listeners[type] ||= []).push(handler); }
  dispatch(type, event) { (this.listeners[type] || []).forEach((h) => h(event || { target: this })); }
  focus() { documentFake.activeElement = this; }
  showModal() { this.open = true; }
  close() {
    if (!this.open) return;
    this.open = false;
    this.dispatch("close", { target: this });
  }
  walk(visit) {
    visit(this);
    this.children.forEach((child) => { if (child && typeof child.walk === "function") child.walk(visit); });
  }
  matches(selector) {
    if (selector.startsWith("[data-filter]")) return this.dataset.filter !== undefined;
    if (selector.startsWith("[data-processing-elapsed]")) return this.dataset.processingElapsed !== undefined;
    if (selector === "[data-item-key]") return this.dataset.itemKey !== undefined;
    if (selector === "[data-focus-key]") return this.dataset.focusKey !== undefined;
    const focusMatch = selector.match(/^\[data-focus-key="([^"]+)"\]$/);
    if (focusMatch) return this.dataset.focusKey === focusMatch[1];
    return false;
  }
  querySelectorAll(selector) {
    const found = [];
    this.walk((node) => { if (node !== this && node.matches && node.matches(selector)) found.push(node); });
    return found;
  }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
}

function collectText(node) {
  if (!node) return "";
  return String(node.textContent || "") + (node.children || []).map(collectText).join(" ");
}

const registry = new Map();
function elFor(selector, tag = "div") {
  if (!registry.has(selector)) registry.set(selector, new FakeElement(tag));
  return registry.get(selector);
}

// Dialog subtree: head (title + close) and body.
const dialogEl = elFor("#processingDetail", "dialog");
const detailTitleEl = elFor("#processingDetailTitle", "h2");
const closeButtonEl = new FakeElement("button");
closeButtonEl.dataset.focusKey = "close";
closeButtonEl.textContent = "Fermer";
dialogEl.append(detailTitleEl, closeButtonEl, elFor("#processingDetailBody"));
dialogEl.querySelector = (sel) => (sel.includes("close") ? closeButtonEl : null);

// Filter buttons inside the filters container.
const filtersEl = elFor("#processingFilters");
for (const key of ["all", "active", "completed", "verify", "skipped"]) {
  const button = new FakeElement("button");
  button.dataset.filter = key;
  button.setAttribute("data-filter", key);
  button.textContent = key;
  filtersEl.append(button);
}

// Tree root walked by document.querySelectorAll for elapsed ticks.
const treeRoot = new FakeElement("body");
const listEl = elFor("#processingList");
const summaryEl = elFor("#summaryGrid");
const staleEl = elFor("#processingStale");
const windowEl = elFor("#processingWindow", "p");
treeRoot.append(summaryEl, filtersEl, staleEl, windowEl, listEl, dialogEl);

const documentFake = {
  hidden: false,
  activeElement: null,
  addEventListener() {},
  querySelector(selector) { return registry.get(selector) || null; },
  querySelectorAll(selector) { return treeRoot.querySelectorAll(selector); },
  createElement(tag) { return new FakeElement(tag); },
};

let intervalCallback = null;
const windowFake = {
  document: documentFake,
  location: { href: "http://localhost/processing-panel/?id=entry9" },
  history: {
    last: null,
    replaceState(_state, _title, url) { this.last = String(url); },
  },
  setInterval(callback) { intervalCallback = callback; return 42; },
  clearInterval() { intervalCallback = null; },
  addEventListener() {},
  openDialog(dialog) { dialog.open = true; closeButtonEl.focus(); },
};
windowFake.window = windowFake;

const context = {
  console,
  window: windowFake,
  document: documentFake,
  Date: FakeDate,
  URL,
  setInterval: windowFake.setInterval,
  clearInterval: windowFake.clearInterval,
};
context.globalThis = context;
vm.createContext(context);
vm.runInContext(source, context, { filename: "processing.js" });
const page = windowFake.ProcessingPage;
assert.ok(page, "ProcessingPage must be installed");

// --- Pure helpers -----------------------------------------------------------
const items = [
  { category: "completed", durationSeconds: 10, name: "A" },
  { category: "completed", durationSeconds: 20, name: "B" },
  { category: "completed", durationSeconds: 30, name: "C" },
  { category: "completed", durationSeconds: null, name: "D" },
  { category: "verify", durationSeconds: 99, name: "E" },
];
const medianMain = page.medianDuration(items);
assert.equal(medianMain.value, 20);
assert.equal(medianMain.count, 3);
const medianZero = page.medianDuration([
  { category: "completed", durationSeconds: 0 },
  { category: "completed", durationSeconds: 10 },
]);
assert.equal(medianZero.value, 5, "zero is a valid measured duration");
assert.equal(medianZero.count, 2);
assert.equal(page.formatDurationOrMissing(0), "0 ms");
assert.equal(page.formatDurationOrMissing(0.085), "85 ms");
assert.equal(page.formatDurationOrMissing(1.42), "1,42 s");
assert.equal(page.formatDurationOrMissing(59.99), "59,99 s");
assert.equal(page.formatDurationOrMissing(null), "Non mesurée");
assert.equal(page.formatDurationOrMissing(undefined), "Non mesurée");

const startedIso = new Date(fakeNow - 5000).toISOString();
assert.equal(page.elapsedSeconds({ category: "active", startedAt: startedIso }, fakeNow), 5);
assert.equal(page.elapsedSeconds({ category: "completed", durationSeconds: 0 }, fakeNow), 0);
assert.equal(page.elapsedSeconds({ category: "active", startedAt: "" }, fakeNow), null);

const ordered = page.visibleItems([
  { category: "completed", name: "Film X", startedAt: "2026-01-02T00:00:00Z" },
  { category: "active", name: "film y", startedAt: "2026-01-03T00:00:00Z" },
  { category: "active", name: "Autre", startedAt: "2026-01-01T00:00:00Z" },
  { category: "skipped", name: "Film Z", startedAt: "2026-01-04T00:00:00Z" },
], "all", "");
assert.deepEqual(ordered.map((i) => i.name), ["Autre", "film y", "Film X", "Film Z"], "active first, oldest active first");
assert.deepEqual(page.visibleItems(ordered, "all", "FILM").map((i) => i.name), ["film y", "Film X", "Film Z"]);
assert.deepEqual(page.visibleItems(ordered, "skipped", "").map((i) => i.name), ["Film Z"]);

assert.equal(page.isNewerPayload({ generatedAt: "2026-01-01T00:00:01Z" }, "2026-01-01T00:00:02Z"), false);
assert.equal(page.isNewerPayload({ generatedAt: "2026-01-01T00:00:03Z" }, "2026-01-01T00:00:02Z"), true);

const boundItem = { entryId: "entry42", runId: "run99", id: "entry42" };
assert.equal(page.matchesSelection(boundItem, "run99"), true, "provisional selection survives binding");
assert.equal(page.matchesSelection(boundItem, "entry42"), true);
assert.equal(page.itemKey(boundItem), "entry:entry42");

assert.match(page.nextActionHint({ category: "verify", failedStage: "renaming" }), /rester en pause/);
assert.match(page.nextActionHint({ category: "skipped" }), /Aucun rangement/);
assert.match(page.nextActionHint({ category: "verify", state: "interrupted" }), /redémarrage/);

// --- Rendering with a fake ctx ---------------------------------------------
const pageStatusCalls = [];
const ctx = {
  state: { apiPrefix: "/api", torrentPanelPrefix: "/torrent-panel", cloudPanelPrefix: "/cloud-panel" },
  els: { summaryGrid: summaryEl },
  api: async () => { throw new Error("unused"); },
  reload: async () => {},
  text: (value, fallback = "—") => String(value ?? "").trim() || fallback,
  formatDuration: (seconds) => {
    const total = Math.max(0, Math.round(Number(seconds) || 0));
    return total < 60 ? total + " s" : Math.floor(total / 60) + " min";
  },
  formatDate: (value) => "le " + value,
  card: (label, value, hint) => {
    const node = new FakeElement("article");
    const strong = new FakeElement("strong"); strong.textContent = value;
    node.append(Object.assign(new FakeElement("span"), { textContent: label }), strong);
    if (hint) node.append(Object.assign(new FakeElement("p"), { textContent: hint }));
    return node;
  },
  configureSummaryGrid() {},
  setSidebarStatus() {},
  setPageStatus(message, tone) { pageStatusCalls.push([message, tone]); },
  systemState: ({ title, message }) => {
    const node = new FakeElement("div");
    node.append(Object.assign(new FakeElement("p"), { textContent: title }));
    if (message) node.append(Object.assign(new FakeElement("p"), { textContent: message }));
    return node;
  },
  showToast() {},
};
page.configure(ctx);

const activeStarted = new Date(fakeNow - 2000).toISOString();
const payload = {
  enabled: true,
  historyLimit: 60,
  revision: 3,
  generatedAt: "2026-01-01T12:00:01.000Z",
  items: [
    {
      id: "run:run1", entryId: null, runId: "run1", hash: "a".repeat(40),
      name: "Film En Cours", category: "active", statusLabel: "Déplacement",
      stage: "moving", stageLabel: "Déplacement", activeStages: ["moving"],
      startedAt: activeStarted, durationSeconds: null, stageDurations: {},
      stages: ["queued", "moving"], events: [], steps: {}, durations: {},
    },
    {
      id: "entry9", entryId: "entry9", runId: "run9", hash: "b".repeat(40),
      name: "Ancien-Sans-Mesures", category: "completed", statusLabel: "Terminé",
      stage: "completed", stageLabel: "Rangement terminé", activeStages: [],
      startedAt: "2025-12-01T00:00:00.000Z", finishedAt: "2025-12-01T00:01:00.000Z",
      durationSeconds: null, stageDurations: {}, stages: ["inventory"], events: [],
      destinationPath: "qbittorrent/Films/Ancien",
      steps: { jellyfin: { status: "success", result: "Scan Jellyfin lancé." } },
      durations: { pausedSeconds: null },
    },
  ],
};

page.applyPayload(payload);
assert.equal(page.state.loaded, true);
assert.equal(dialogEl.open, true, "URL selection must reopen its detail on load");
assert.equal(detailTitleEl.textContent, "Ancien-Sans-Mesures");
assert.match(collectText(listEl), /Film En Cours/);
assert.match(collectText(summaryEl), /Durée médiane/);
assert.ok(intervalCallback, "a single timer must run while a treatment is active");

// Controlled clock: +3 s advances the active row chronometer only.
fakeNow += 3000;
intervalCallback();
assert.match(collectText(listEl), /5 s/);

// Stale replay: older generatedAt payloads are ignored.
const before = collectText(listEl);
page.applyPayload({ ...payload, generatedAt: "2026-01-01T11:00:00.000Z", items: [] });
assert.equal(collectText(listEl), before);

// Open the completed legacy item's detail: missing duration is labelled,
// never fabricated; Jellyfin acceptance is not presented as availability.
const rows = listEl.children;
assert.equal(rows.length, 2);
const legacyRow = rows[1];
assert.match(collectText(legacyRow), /Ancien-Sans-Mesures/);
const detailButton = legacyRow.children.find((c) => c.tagName === "BUTTON") || legacyRow.querySelectorAll("[data-focus-key]")[0];
assert.ok(detailButton, "row must expose a Détails button");
detailButton.dispatch("click");
assert.equal(dialogEl.open, true);
const detailText = collectText(elFor("#processingDetailBody"));
assert.match(detailText, /Non mesurée/);
assert.match(detailText, /Ancien traitement/);
assert.match(detailText, /disponibilité du média dans Jellyfin n’est pas confirmée/);
assert.match(detailText, /Voir le torrent/);
assert.match(detailText, /Ouvrir le dossier/);

// Escape/close clears the selection and the URL id param.
dialogEl.close();
assert.equal(page.state.selectedId, null);
assert.ok(String(windowFake.history.last || "").length > 0, "close must sync the URL");
assert.ok(!String(windowFake.history.last).includes("id=entry9"), "closed selection must leave the URL");

// Stale banner after a flux failure, cleared by the next fresh payload.
page.setStale(true);
assert.equal(staleEl.hidden, false);
assert.match(staleEl.textContent, /Données non actualisées/);
page.applyPayload({ ...payload, generatedAt: "2026-01-01T12:05:00.000Z" });
assert.equal(page.state.stale, false);

// --- Review scenarios: SSE merge, GET authority, selection preservation ---
(async function reviewScenarios() {
  let getPayload = null;
  ctx.api = async () => getPayload;

  const termItem = {
    id: "entryTerm", entryId: "entryTerm", runId: "runTerm", hash: "c".repeat(40),
    name: "Terminee", category: "completed", statusLabel: "Terminé",
    stage: "completed", stageLabel: "Rangement terminé", activeStages: [],
    startedAt: "2026-01-01T10:00:00.000Z", finishedAt: "2026-01-01T10:00:05.000Z",
    durationSeconds: 5, stageDurations: {}, stages: ["inventory"], events: [], steps: {}, durations: {},
  };
  const liveActive = {
    id: "run:live1", entryId: null, runId: "live1", hash: "d".repeat(40),
    name: "Active Live", category: "active", statusLabel: "Déplacement",
    stage: "moving", stageLabel: "Déplacement", activeStages: ["moving"],
    startedAt: "2026-01-01T12:00:00.000Z", durationSeconds: null, stageDurations: {},
    stages: ["moving"], events: [], steps: {}, durations: {},
  };

  getPayload = {
    enabled: true, historyLimit: 60, historyRevision: "1:aaa",
    generatedAt: "2026-01-01T12:10:00.000Z",
    items: [termItem],
  };
  await page.loadFullPayload({ reason: "test-seed" });
  assert.equal(page.state.historyRevision, "1:aaa");
  assert.equal(page.state.items.length, 1);

  await page.applyLivePayload({
    enabled: true, historyRevision: "1:aaa", generatedAt: "2026-01-01T12:10:01.000Z",
    activeItems: [liveActive],
  });
  assert.equal(page.state.items.length, 2, "live active merged with terminal");
  assert.equal(page.state.items.filter((i) => i.entryId === "entryTerm").length, 1);

  await page.applyLivePayload({
    enabled: true, historyRevision: "1:aaa", generatedAt: "2026-01-01T12:10:01.000Z",
    activeItems: [liveActive],
  });
  assert.equal(page.state.items.length, 2);

  const boundActive = { ...liveActive, id: "entryLive", entryId: "entryLive" };
  getPayload = {
    enabled: true, historyLimit: 60, historyRevision: "1:aaa",
    generatedAt: "2026-01-01T12:10:02.000Z",
    items: [termItem, boundActive],
  };
  await page.loadFullPayload({ reason: "test-bind" });
  assert.equal(page.state.items.length, 2, "bound active not duplicated");
  assert.equal(page.state.items.filter((i) => i.runId === "live1").length, 1);

  getPayload = {
    enabled: true, historyLimit: 60, historyRevision: "2:bbb",
    generatedAt: "2026-01-01T12:10:03.000Z",
    items: [termItem],
  };
  await page.loadFullPayload({ reason: "test-ghost" });
  assert.equal(page.state.items.length, 1, "newer GET drops stale SSE ghost");
  assert.equal(page.state.activeItems.length, 0);

  const termRow = listEl.children.find((r) => collectText(r).includes("Terminee"));
  assert.ok(termRow, "terminal row rendered");
  const btn = termRow.children.find((c) => c.tagName === "BUTTON") || termRow.querySelectorAll("[data-focus-key]")[0];
  btn.dispatch("click");
  assert.equal(dialogEl.open, true);
  assert.equal(page.state.selectedId, "entryTerm");

  let resolveGet = null;
  ctx.api = () => new Promise((resolve) => { resolveGet = resolve; });
  const livePromise = page.applyLivePayload({
    enabled: true, historyRevision: "3:ccc", generatedAt: "2026-01-01T12:10:04.000Z",
    activeItems: [liveActive],
  });
  assert.equal(dialogEl.open, true, "detail preserved during revision resync");
  assert.equal(page.state.selectedId, "entryTerm");

  resolveGet({
    enabled: true, historyLimit: 60, historyRevision: "3:ccc",
    generatedAt: "2026-01-01T12:10:05.000Z",
    items: [termItem, { ...liveActive, id: "entryLive", entryId: "entryLive" }],
  });
  await livePromise;
  assert.equal(dialogEl.open, true, "detail still open after GET");
  assert.equal(page.state.selectedId, "entryTerm");
  assert.equal(page.state.items.filter((i) => i.entryId === "entryTerm").length, 1);
  assert.equal(page.state.items.filter((i) => i.category === "active").length, 1);

  let reconnectCalls = 0;
  ctx.api = async () => {
    reconnectCalls += 1;
    return {
      enabled: true, historyLimit: 60, historyRevision: "3:ccc",
      generatedAt: "2026-01-01T12:10:06.000Z",
      items: [termItem],
    };
  };
  await page.noteLiveReconnect();
  assert.ok(reconnectCalls >= 1, "reconnect refetches complete payload");

  let torrentHref = null;
  elFor("#processingDetailBody").walk((n) => {
    if (!torrentHref && n.tagName === "A") torrentHref = n.href || n.attrs?.href || n.getAttribute?.("href");
  });
  assert.ok(torrentHref && torrentHref.includes("hash=" + "c".repeat(40)), "torrent link uses hash param: " + torrentHref);
  assert.ok(!torrentHref.includes("search="), "torrent link must not fall back to name search");

  const itemA = {
    id: "entryA", entryId: "entryA", runId: "runA", hash: "e".repeat(40),
    name: "Item A", category: "completed", statusLabel: "Terminé",
    stage: "completed", stageLabel: "Rangement terminé", activeStages: [],
    startedAt: "2026-01-01T09:00:00.000Z", finishedAt: "2026-01-01T09:00:04.000Z",
    durationSeconds: 4, stageDurations: {}, stages: [], events: [], steps: {}, durations: {},
  };
  const itemB = {
    id: "run:runB", entryId: null, runId: "runB", hash: "f".repeat(40),
    name: "Item B Provisoire", category: "active", statusLabel: "Déplacement",
    stage: "moving", stageLabel: "Déplacement", activeStages: ["moving"],
    startedAt: "2026-01-01T12:20:00.000Z", durationSeconds: null, stageDurations: {},
    stages: ["moving"], events: [], steps: {}, durations: {},
  };
  ctx.api = async () => ({
    enabled: true, historyLimit: 60, historyRevision: "10:aaa",
    generatedAt: "2026-01-01T12:20:01.000Z", items: [itemA],
  });
  await page.loadFullPayload({ reason: "ghost-seed" });
  assert.equal(page.state.items.length, 1, "GET A loaded");
  const sigA = page.state.lastSignature;
  assert.ok(sigA, "GET signature cached");

  await page.applyLivePayload({
    enabled: true, historyRevision: "10:aaa", generatedAt: "2026-01-01T12:20:02.000Z",
    activeItems: [itemB],
  });
  assert.equal(page.state.items.length, 2, "SSE provisional B visible");
  assert.equal(page.state.lastSignature, "", "SSE mutation invalidated GET cache");

  // Polling GET: identical items to A, newer timestamp, no B -> B must vanish
  ctx.api = async () => ({
    enabled: true, historyLimit: 60, historyRevision: "10:aaa",
    generatedAt: "2026-01-01T12:20:03.000Z", items: [itemA],
  });
  await page.loadFullPayload({ reason: "ghost-poll" });
  assert.equal(page.state.items.length, 1, "identical newer GET drops ghost B");
  assert.equal(page.state.items[0].entryId, "entryA");
  assert.ok(!page.state.items.some((i) => i.runId === "runB"), "no ghost B remains");

  // Focus restoration: open detail from a row button, SSE re-renders the
  // list (replacing the button node), close must focus the replacement.
  ctx.api = async () => ({
    enabled: true, historyLimit: 60, historyRevision: "10:aaa",
    generatedAt: "2026-01-01T12:20:04.000Z", items: [itemA],
  });
  await page.loadFullPayload({ reason: "focus-seed" });
  const rowBefore = listEl.children.find((r) => collectText(r).includes("Item A"));
  assert.ok(rowBefore);
  const btnBefore = rowBefore.children.find((c) => c.tagName === "BUTTON");
  btnBefore.dispatch("click");
  assert.equal(dialogEl.open, true);
  // SSE re-render replaces list nodes while dialog is open
  await page.applyLivePayload({
    enabled: true, historyRevision: "10:aaa", generatedAt: "2026-01-01T12:20:05.000Z",
    activeItems: [itemB],
  });
  const rowAfter = listEl.children.find((r) => collectText(r).includes("Item A"));
  const btnAfter = rowAfter ? (rowAfter.children.find((c) => c.tagName === "BUTTON") || rowAfter.querySelectorAll("[data-focus-key]")[0]) : null;
  assert.ok(btnAfter && btnAfter !== btnBefore, "list re-render replaced trigger node");
  dialogEl.close();
  assert.equal(documentFake.activeElement, btnAfter, "focus restored to replacement row button");
  console.log("processing ghost+focus scenarios ok");

  // --- Chronology segments: per-attempt duration, end time ---
  {
    const segItem = {
      id: "entrySeg", entryId: "entrySeg", runId: "runSeg", hash: "1".repeat(40),
      name: "Segments", category: "completed", statusLabel: "Terminé",
      stage: "completed", stageLabel: "Rangement terminé", activeStages: [],
      startedAt: "2026-01-01T08:00:00.000Z", finishedAt: "2026-01-01T08:00:10.000Z",
      durationSeconds: 10, stageDurations: { moving: 9 },
      stages: ["moving"],
      events: [
        { stage: "moving", label: "Déplacement", at: "2026-01-01T08:00:01.000Z", endedAt: "2026-01-01T08:00:03.000Z", attempt: 1, maxAttempts: 2, activeStages: ["moving"], durationSeconds: 2 },
        { stage: "moving", label: "Déplacement", at: "2026-01-01T08:00:04.000Z", endedAt: "2026-01-01T08:00:08.000Z", attempt: 2, maxAttempts: 2, activeStages: ["moving"], durationSeconds: 4 },
        { stage: "inventory", label: "Recherche des fichiers", at: "2026-01-01T08:00:08.000Z", activeStages: ["inventory"] },
      ],
      steps: {}, durations: {},
    };
    ctx.api = async () => ({
      enabled: true, historyLimit: 60, historyRevision: "20:seg",
      generatedAt: "2026-01-01T12:30:00.000Z", items: [segItem],
    });
    await page.loadFullPayload({ reason: "seg-seed" });
    const segRow = listEl.children.find((r) => collectText(r).includes("Segments"));
    assert.ok(segRow, "segment row rendered");
    segRow.children.find((c) => c.tagName === "BUTTON").dispatch("click");
    const body = collectText(elFor("#processingDetailBody"));
    assert.match(body, /fin /, "segment end time shown when endedAt present");
    assert.match(body, /2 s/, "first attempt shows its own 2 s segment");
    assert.match(body, /4 s/, "second attempt shows its own 4 s segment");
    assert.equal((body.match(/9 s/g) || []).length, 1, "aggregate 9 s appears once (per-stage section), never per attempt");
    // Aggregate still shown once in the per-stage durations section
    assert.match(body, /Durées par étape/);
    // Event without durationSeconds invents nothing: inventory line has no duration token beyond times.
    assert.match(body, /Recherche des fichiers/);
    dialogEl.close();
    console.log("processing chronology segments ok");
  }
  // --- Labels: plural agreement, no NaN (Safari regression) ---
  {
    assert.equal(page.countLabel(1, "traitement chargé", "traitements chargés"), "1 traitement chargé");
    assert.equal(page.countLabel(4, "traitement chargé", "traitements chargés"), "4 traitements chargés");
    assert.equal(page.countLabel(0, "traitement chargé", "traitements chargés"), "0 traitements chargés");
    assert.equal(page.countLabel(1, "traitement nécessite une vérification.", "traitements nécessitent une vérification."), "1 traitement nécessite une vérification.");
    assert.equal(page.countLabel(2, "traitement nécessite une vérification.", "traitements nécessitent une vérification."), "2 traitements nécessitent une vérification.");

    const mk = (id, name, category, extra) => Object.assign({
      id, entryId: id, runId: "run-" + id, hash: id + "hash", name, category,
      statusLabel: category, stage: category, stageLabel: category, activeStages: [],
      startedAt: "2026-01-01T08:00:00.000Z", finishedAt: "2026-01-01T08:00:04.000Z",
      durationSeconds: 4, stageDurations: {}, stages: [], events: [], steps: {}, durations: {},
    }, extra || {});
    const four = [
      mk("n1", "Un", "completed"),
      mk("n2", "Deux", "completed"),
      mk("n3", "Trois", "active", { startedAt: "2026-01-01T12:00:00.000Z", durationSeconds: null }),
      mk("n4", "Quatre", "verify", { state: "failed", failedStage: "moving" }),
    ];
    ctx.api = async () => ({
      enabled: true, historyLimit: 60, historyRevision: "30:nan",
      generatedAt: "2026-01-01T12:40:00.000Z", items: four,
    });
    await page.loadFullPayload({ reason: "nan-seed" });
    assert.equal(page.state.items.length, 4);
    const windowText = documentFake.querySelector("#processingWindow")?.textContent || "";
    const renderedText = collectText(listEl) + " " + collectText(summaryEl) + " " + windowText;
    assert.match(windowText, /4 traitements chargés/, "window line uses plural for 4: " + windowText);
    assert.ok(!/NaN/.test(renderedText), "no NaN in rendered labels");
    assert.ok(!/undefined/.test(renderedText), "no undefined in rendered labels");
    // exactly one verify item -> singular page status was recorded
    const lastStatus = pageStatusCalls[pageStatusCalls.length - 1];
    assert.match(lastStatus[0], /1 traitement nécessite une vérification./, "singular verify status: " + lastStatus[0]);
    assert.ok(!/NaN/.test(lastStatus[0]));
    console.log("processing labels ok");
  }

  dialogEl.close();
  console.log("processing review scenarios ok");
})().catch((err) => { console.error(err); process.exitCode = 1; });

console.log("processing logic ok");
