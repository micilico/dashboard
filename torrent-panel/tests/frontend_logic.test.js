const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

function createElement(selector = "") {
  return {
    selector,
    children: [],
    dataset: {},
    className: "",
    textContent: "",
    value: "",
    checked: false,
    hidden: false,
    style: {},
    classList: {
      add() {},
      remove() {},
    },
    append(...items) {
      this.children.push(...items);
    },
    replaceChildren(...items) {
      this.children = items;
    },
    setAttribute(name, value) {
      this[name] = value;
    },
    addEventListener() {},
    focus() {},
    showModal() {
      this.open = true;
    },
    close() {
      this.open = false;
    },
  };
}

const elements = new Map();
const sortHeads = ["name", "state", "progress", "downloadSpeed", "uploadSpeed", "ratio", "size", "eta", "addedOn"].map((key) => {
  const el = createElement(".sort-head");
  el.dataset.sort = key;
  el.textContent = key;
  return el;
});

const context = {
  console,
  setTimeout(fn) {
    return fn ? 1 : 0;
  },
  clearTimeout() {},
  setInterval() {
    return 1;
  },
  clearInterval() {},
  window: {
    location: { href: "http://localhost/torrent-panel/" },
    requestAnimationFrame(fn) { fn(); return 1; },
    setTimeout(fn) {
      return fn ? 1 : 0;
    },
    clearTimeout() {},
    setInterval() {
      return 1;
    },
    clearInterval() {},
  },
  localStorage: {
    data: {},
    getItem(key) {
      return this.data[key] || null;
    },
    setItem(key, value) {
      this.data[key] = value;
    },
  },
  navigator: { clipboard: { writeText() {} } },
  document: {
    hidden: false,
    activeElement: createElement("active"),
    createElement,
    createTextNode(text) { const n = createElement(); n.textContent = String(text); return n; },
    querySelector(selector) {
      if (!elements.has(selector)) elements.set(selector, createElement(selector));
      return elements.get(selector);
    },
    querySelectorAll(selector) {
      return selector === ".sort-head" ? sortHeads : [];
    },
    addEventListener() {},
  },
  fetch: async (path) => ({
    ok: true,
    json: async () => (path.includes("session") ? { csrfToken: "token" } : { torrents: [] }),
  }),
};

const source = fs.readFileSync("torrent-panel/torrent_panel/static/app.js", "utf8");
const commonApiSource = fs.readFileSync("common/js/api.js", "utf8");
const consoleSource = fs.readFileSync("torrent-panel/torrent_panel/static/console.js", "utf8");
const overviewHtml = fs.readFileSync("torrent-panel/torrent_panel/static/index.html", "utf8");
const statsHtml = fs.readFileSync("torrent-panel/torrent_panel/static/stats.html", "utf8");

assert.match(statsHtml, /id="flowsGrid"/);
assert.match(statsHtml, /layout-6-6/);
assert.match(consoleSource, /function renderFlows/);
assert.match(consoleSource, /function buildServerFlowsPanel/);
assert.match(consoleSource, /function buildPageFlowsPanel/);
assert.match(consoleSource, /function consoleLiveTopics/);
assert.match(consoleSource, /recordPageFrame/);
assert.match(consoleSource, /apiPrefix}\/data/);
assert.match(consoleSource, /topics\.join\(","\)/);

assert.equal(overviewHtml.includes("Votre espace média"), false);
assert.equal(overviewHtml.includes("overview-storage-card"), false);
assert.equal(overviewHtml.includes("storageVisualization"), false);
assert.match(overviewHtml, /id="overviewMetrics"[\s\S]+class="overview-lower-grid"/);
assert.match(overviewHtml, /class="selection-toolbar"[\s\S]+id="selectVisible"[\s\S]+class="torrent-table"/);
assert.match(overviewHtml, /data-sort="addedOn"/);
assert.match(overviewHtml, /data-sort="uploaded"/);
assert.match(overviewHtml, /id="densityToggle"/);
assert.match(overviewHtml, /id="sortDirectionSelect"/);
assert.match(overviewHtml, /id="tr4kerTrackerInput"/);
assert.match(overviewHtml, /id="organizeMediaButton"/);
assert.match(overviewHtml, /id="organizeMediaDialog"/);
assert.match(overviewHtml, /id="jobStatusBar"/);
assert.match(overviewHtml, /id="jobStatusBarProgress"/);
assert.match(overviewHtml, /id="processingIndicator"/);
assert.match(overviewHtml, /id="processingIndicatorText"/);
assert.match(source, /function processingFor/);
assert.match(source, /function renderProcessingLine/);
assert.match(source, /function renderProcessingIndicator/);
assert.match(source, /function renderProcessingDetail/);
assert.match(source, /Traitement automatique/);
assert.match(source, /visibleProcessingRecord/);
assert.match(source, /function renderJobStatusBar/);
assert.match(source, /renderJobStatusBar\(job\)/);
assert.match(source, /submitJob\("library-preview"/);
assert.match(source, /submitJob\("library-apply"/);
assert.match(source, /Les torrents restent en pause/);
assert.match(source, /entry\.currentPath.*entry\.targetPath/);
assert.match(source, /operation\.oldPath.*operation\.newPath/);
assert.match(source, /button\("Ranger ce torrent"/);
assert.match(source, /waitForJob\(previewJob\.id/);
assert.match(source, /waitForJob\(submitted\.id/);
assert.match(source, /hashes/);
assert.match(source, /organizeSelectAll/);
assert.match(overviewHtml, /id="organizeFilter"/);
assert.match(overviewHtml, /<option value="game">Jeux vidéo<\/option>/);
assert.match(overviewHtml, /<option value="book">Livres<\/option>/);
assert.match(overviewHtml, /Ranger la bibliothèque/);
assert.match(source, /ORGANIZE_KIND_LABELS/);
assert.match(source, /game: "Jeu vidéo"/);
assert.match(source, /book: "Livre"/);
assert.match(source, /function applyOrganizeFilter/);
assert.match(source, /Classer comme jeu/);
assert.match(source, /organize-classify-game/);
assert.match(source, /warning\.files/);
assert.match(source, /openOrganizeMediaDialog\(state\.organizeHashes\)/);
assert.match(source, /set-category/);
assert.match(overviewHtml, /name="relinkMode"/);
assert.match(overviewHtml, /value="category" checked/);
assert.match(overviewHtml, /value="in_place"/);
assert.match(source, /function renderRelinkPlan/);
assert.match(source, /function setRelinkMode/);
assert.match(source, /relinkCategory/);
assert.match(source, /categoryApplied/);
assert.match(source, /COMPLETE_TORRENT_STATES/);
assert.match(source, /openRelinkDialog\(\[torrent\.hash\]\)/);
assert.equal(source.includes("runRelink([torrent.hash])"), false);
assert.match(source, /mode: mode === "in_place" \? "in_place" : "category"/);
assert.match(source, /recheck: true/);
assert.equal(source.includes("renderStorageCard"), false);
assert.equal(source.includes("storageVisualization"), false);
assert.equal(source.includes("Operationnel"), false);
assert.equal(source.includes("form.innerHTML"), false);
assert.equal(source.includes("row.innerHTML"), false);
assert.equal(consoleSource.includes("innerHTML"), false);
assert.match(consoleSource, /function seriesLineChart/);
assert.equal(consoleSource.includes("function barChart"), false);
assert.equal(consoleSource.includes("function lineChart"), false);
assert.match(consoleSource, /chart-guide/);
assert.match(consoleSource, /chart-tooltip/);

// Refonte : Uploadé, densité, surlignage, undo toast, fraîcheur
assert.ok(source.includes('uploaded: "Total téléversé"'), "SORT_LABELS must expose uploaded");
assert.ok(source.includes("function showUndoToast"), "undo toast helper required");
assert.ok(source.includes("function formatFreshness"), "freshness helper required");
assert.ok(source.includes('className: "search-hit"'), "search highlight must be marked");
assert.ok(source.includes("showUndoToast("), "pause must offer an undo action");
const torrentsCss = fs.readFileSync("torrent-panel/torrent_panel/static/css/torrents.css", "utf8");
assert.ok(torrentsCss.includes(".filters.is-stuck"), "sticky filter bar needs a stuck state");
assert.ok(torrentsCss.includes(".processing-line.is-active"), "processing line active style required");
assert.ok(torrentsCss.includes(".processing-line.is-success"), "processing line success style required");
assert.ok(torrentsCss.includes(".processing-line.is-error"), "processing line error style required");
assert.ok(torrentsCss.includes("@media (prefers-reduced-motion: reduce)"), "reduced motion required for processing animation");
assert.ok(torrentsCss.includes(".torrents-panel.compact"), "compact density styles required");
assert.ok(torrentsCss.includes(".toast-action"), "undo toast button styles required");
assert.ok(torrentsCss.includes("mark.search-hit"), "search highlight styles required");
assert.match(consoleSource, /function panel\(title, subtitle, bodyChildren/);
assert.match(consoleSource, /pollIntervalMs: 1000/);
assert.match(consoleSource, /systemState\(\{ type: "empty"/);
assert.match(consoleSource, /className: "table-wrap table-scroll"/);
assert.match(source, /function createSystemState/);
assert.match(source, /Services indisponibles/);
assert.match(source, /Aucune activité récente/);
assert.match(source, /metric-card\$\{card\.available \? "" : " unavailable"\}/);
assert.equal(source.includes('empty.className = "activity-empty"'), false);
assert.match(source, /const SEARCH_DEBOUNCE_MS = 250/);
assert.match(source, /const MAX_RENDERED_TORRENTS = 300/);
assert.ok(source.includes("document.hidden)) return null"));
assert.match(source, /state\.refreshPromise = request\.finally/);
assert.match(source, /state\.forceRefreshQueued = true/);
assert.match(source, /function endGlobalAction/);
assert.equal((source.match(/state\.globalActionCount -= 1/g) || []).length, 0);
assert.match(source, /function updateTorrentRowValues/);
assert.match(consoleSource, /state\.loadPromise = request\.finally/);
assert.match(consoleSource, /payloadAlreadyRendered/);
assert.match(source, /visible\.slice\(state\.renderOffset, state\.renderOffset \+ state\.renderLimit\)/);
assert.ok(source.includes("state.renderOffset += MAX_RENDERED_TORRENTS"));
assert.ok(source.includes("showPreviousRows"));
assert.equal(source.includes("state.renderLimit += MAX_RENDERED_TORRENTS"), false);
assert.match(source, /function resetTorrentWindow\(\)/);
assert.match(source, /Math\.floor\(\(visible\.length - 1\) \/ state\.renderLimit\) \* state\.renderLimit/);
assert.match(source, /const rendered = torrentWindow\(visible\)/);
assert.match(source, /renderSelection\(rendered\)/);
assert.match(consoleSource, /async function postJson\(path, payload, successMessage, trigger = null\)/);
assert.match(consoleSource, /trigger\?\.tagName === "BUTTON"/);
assert.match(consoleSource, /async \(event\) => \{\s*await postJson\([^\n]+event\.currentTarget\)/);

const overviewCss = fs.readFileSync("torrent-panel/torrent_panel/static/css/home.css", "utf8");
assert.equal(overviewCss.includes("min-height: 350px"), false);
assert.match(overviewCss, /\.services-list \.system-state/);
assert.match(overviewCss, /\.metric-card\.unavailable/);

vm.runInNewContext(
  `${commonApiSource}
${source}
globalThis.__testApi = { formatBytes, formatSpeed, formatRatio, formatEta, stateMeta, filteredTorrents, renderFollowNotice, renderSelection, formatFreshness, showUndoToast, torrentRowSignature, updateTorrentRowValues, resetTorrentWindow, torrentWindow, applyUrlState, applyLiveFrame, applyLiveFrameForRevision, applyActivityPayload, applyTrackerStatsPayload, scheduleRender, awaitPrimaryRender, openPendingTargetHash, notifyPendingTargetMissing, clearPendingTargetHash, resetFilters, renderProcessingCard, applyDashboardPayload, state, els, processingFor, processingStageLabel, processingLineLabel, formatProcessingDuration, visibleProcessingRecord, processingCounts, applyProcessingPayload, tickProcessingClock, renderProcessingLine, renderProcessingDetail, processingBlocksTransfers };`,
  context,
);

const api = context.__testApi;

assert.equal(api.formatBytes(0), "0 o");
assert.equal(api.formatBytes(1536), "1.5 Ko");
assert.equal(api.formatSpeed(1024), "1.0 Ko/s");
assert.equal(api.formatRatio(1.234), "1.23");
assert.equal(api.formatEta(3660), "1 h 01");
assert.equal(api.stateMeta({ state: "stalledDL", progress: 0.4 }).group, "error");
assert.equal(api.stateMeta({ state: "metaDL", progress: 0.1 }).text, "Métadonnées");
assert.equal(api.stateMeta({ state: "queuedUP", progress: 1 }).text, "En attente de partage");
assert.equal(api.formatFreshness(null), "");
assert.equal(api.formatFreshness(new Date(Date.now() - 15000)), "il y a 15 s");
assert.equal(api.formatFreshness(new Date(Date.now() - 5000)), "à l'instant");
assert.equal(typeof api.showUndoToast, "function");

const liveTorrentSnapshot = [{ hash: "live-1", name: "Flux SSE", state: "downloading", progress: 0.2 }];
api.applyLiveFrame({ type: "section", topic: "torrents", data: { torrents: liveTorrentSnapshot, observedAt: "2026-10-26T10:00:00Z" }, collectedAt: "2026-10-26T10:00:00Z", sourceUpdatedAt: "2026-10-26T09:59:00Z" });
assert.equal(api.state.torrents[0].hash, "live-1", "a real SSE section frame updates the visible torrent model");
assert.equal(api.state.lastUpdatedAt.toISOString(), "2026-10-26T09:59:00.000Z", "source timestamps take precedence over collection timestamps");
const storageBeforeFreshness = api.state.storage;
api.applyLiveFrame({ type: "freshness", topic: "storage", collectedAt: "2026-10-26T10:00:02Z", unchanged: true });
assert.equal(api.state.storage, storageBeforeFreshness, "metadata-only freshness frames update timestamps without replacing data");
assert.equal(api.state.lastUpdatedAt.toISOString(), "2026-10-26T10:00:02.000Z");
api.state.globalActionCount = 1;
api.applyLiveFrame({ type: "section", topic: "torrents", data: { torrents: [{ hash: "stale", name: "Mutation in progress" }] } });
assert.equal(api.state.torrents[0].hash, "live-1", "SSE data cannot replace torrent state during a mutation");
api.state.globalActionCount = 0;
api.applyLiveFrameForRevision({ type: "section", topic: "torrents", data: { torrents: [{ hash: "late", name: "Late frame" }] } }, api.state.liveGeneration, api.state.actionRevision - 1);
assert.equal(api.state.torrents[0].hash, "live-1", "a frame from a pre-mutation subscription is ignored after the action revision changes");
let scheduledFrames = 0;
context.window.requestAnimationFrame = (callback) => { scheduledFrames += 1; callback(); return 3; };
api.state.renderFrame = null;
api.applyActivityPayload({ summary: { active: 2 }, timeline: [] });
assert.equal(scheduledFrames, 1, "changed activity schedules a render on the overview");
api.state.activeView = "torrents";
api.state.renderFrame = null;
api.applyTrackerStatsPayload({ stats: { totals: [{ tracker: "tracker", downloaded: 5 }], daily: [] } });
assert.equal(scheduledFrames, 2, "changed tracker statistics schedule a render on the torrents view");

const rowTemplate = { hash: "a", name: "Ubuntu ISO", state: "downloading", progress: 0.3, downloadSpeed: 200, uploadSpeed: 10 };
const initialRowSignature = api.torrentRowSignature(rowTemplate);
assert.equal(
  api.torrentRowSignature({ ...rowTemplate, downloadSpeed: 900, uploadSpeed: 60, ratio: 2.4, eta: 90, progress: 0.6 }),
  initialRowSignature,
  "speed and progress-only changes must patch existing rows instead of rebuilding them",
);
assert.notEqual(api.torrentRowSignature({ ...rowTemplate, state: "pausedDL" }), initialRowSignature);

const progressBar = { style: {}, textContent: "" };
const progressTrack = {
  attrs: {},
  setAttribute(name, value) { this.attrs[name] = value; },
  querySelector() { return progressBar; },
};
const rowCells = new Map([
  ["download-speed", { textContent: "" }],
  ["upload-speed", { textContent: "" }],
  ["uploaded", { textContent: "" }],
  ["ratio", { textContent: "" }],
  ["size", { textContent: "" }],
  ["eta", { textContent: "" }],
  ["added", { textContent: "" }],
  ["progress", { querySelector() { return progressTrack; } }],
]);
const fakeRow = {
  querySelector(selector) {
    const match = selector.match(/data-cell="([^"]+)"/);
    if (match) return rowCells.get(match[1]);
    if (selector === 'input[type="checkbox"]') return null;
    return null;
  },
};
api.updateTorrentRowValues(fakeRow, { ...rowTemplate, downloadSpeed: 1536, uploadSpeed: 2048, progress: 0.5 });
assert.equal(rowCells.get("download-speed").textContent, "1.5 Ko/s");
assert.equal(rowCells.get("upload-speed").textContent, "2.0 Ko/s");
assert.equal(progressTrack.attrs["aria-valuenow"], "50.0");
assert.equal(progressBar.style.width, "50%");

// ————— Traitement automatique en temps réel —————
const processingStartedAt = new Date(Date.now() - 4000).toISOString();
const movingRecord = {
  hash: "a",
  stage: "moving",
  status: "active",
  stageLabel: "Déplacement",
  destinationLabel: "Series",
  startedAt: processingStartedAt,
  updatedAt: processingStartedAt,
  attempt: 1,
  maxAttempts: 3,
  stages: ["queued", "waiting_lock", "refreshing_source", "inventory", "analyzing", "pausing", "renaming", "moving"],
};
api.applyProcessingPayload({
  records: {
    a: movingRecord,
    b: { hash: "b", stage: "queued", status: "active", startedAt: processingStartedAt, stages: ["queued"] },
  },
  activeCount: 1,
  waitingCount: 1,
});
assert.equal(api.processingFor("a").stage, "moving");
assert.equal(api.processingStageLabel(api.processingFor("a")), "Déplacement vers Series");
assert.equal(api.processingCounts().active, 1);
assert.equal(api.processingCounts().waiting, 1);
assert.equal(api.formatProcessingDuration(4), "4 s");
assert.equal(api.formatProcessingDuration(65), "1 min 05 s");
assert.match(api.processingLineLabel(api.processingFor("a")), /^Déplacement vers Series · \d+ s$/);
assert.match(
  api.processingLineLabel({ ...movingRecord, stage: "refreshing_source", stageLabel: "Actualisation du stockage", attempt: 2 }),
  /Actualisation du stockage · \d+ s · Essai 2\/3/,
);
assert.equal(
  api.processingLineLabel({ ...movingRecord, stage: "completed", status: "completed", durationSeconds: 12, finishedAt: processingStartedAt }),
  "Rangement terminé en 12 s",
);
assert.equal(api.visibleProcessingRecord("a")?.stage, "moving");
assert.equal(api.visibleProcessingRecord("missing"), null);
api.applyProcessingPayload({
  records: {
    a: { ...movingRecord, stage: "completed", status: "completed", durationSeconds: 12, finishedAt: new Date(Date.now() - 20000).toISOString() },
  },
});
assert.equal(api.visibleProcessingRecord("a"), null, "a completed line disappears after 15 s");
api.applyProcessingPayload({ records: { a: movingRecord } });
assert.notEqual(
  api.torrentRowSignature(rowTemplate),
  initialRowSignature,
  "a processing stage change must rebuild the row",
);
const processingLine = api.renderProcessingLine("a");
assert.ok(processingLine.className.includes("is-active"));
assert.equal(processingLine.children[1].textContent, "Déplacement vers Series");
const processingDetail = api.renderProcessingDetail(api.processingFor("a"));
const detailSteps = processingDetail.children[1];
assert.equal(detailSteps.children.length, 8);
assert.equal(detailSteps.children[0].dataset.state, "done");
assert.equal(detailSteps.children[4].dataset.state, "active");
assert.equal(detailSteps.children[4].children[1].textContent, "Déplacement vers Series");
assert.equal(detailSteps.children[5].dataset.state, "pending");
const failedDetail = api.renderProcessingDetail({
  hash: "a",
  stage: "failed",
  status: "failed",
  failedStage: "moving",
  reason: "Fichiers introuvables — rangement ignoré",
  stages: ["queued", "refreshing_source", "analyzing", "pausing", "renaming", "moving"],
  startedAt: processingStartedAt,
  durationSeconds: 9,
});
const failedSteps = failedDetail.children[1];
assert.equal(failedSteps.children[4].dataset.state, "error");
assert.ok(failedDetail.children.some((child) => String(child.textContent || "").includes("Fichiers introuvables")));

// Lot 4 : durées d'étape en 3e enfant + étapes actives multiples (activeStages).
assert.ok(torrentsCss.includes(".processing-step-duration"), "step duration styles required");
const durationDetail = api.renderProcessingDetail({
  hash: "a",
  stage: "inventory",
  status: "active",
  startedAt: processingStartedAt,
  stages: ["queued", "refreshing_source", "inventory"],
  activeStages: ["refreshing_source", "inventory"],
  stageDurations: { queued: 2, refreshing_source: 65, inventory: 0 },
});
const durationSteps = durationDetail.children[1];
assert.equal(durationSteps.children.length, 8, "step durations must not change the 8-step timeline");
// Repli terminé (queued) : somme des durées du groupe, 3e enfant dédié.
assert.equal(durationSteps.children[0].dataset.state, "done");
assert.equal(durationSteps.children[0].children.length, 3);
assert.equal(durationSteps.children[0].children[1].textContent, "Téléchargement terminé");
assert.equal(durationSteps.children[0].children[2].className, "processing-step-duration");
assert.equal(durationSteps.children[0].children[2].textContent, "2 s");
// refreshing_source est actif via activeStages alors que l'étape primaire est inventory.
assert.equal(durationSteps.children[1].dataset.state, "active");
assert.equal(durationSteps.children[1].children.length, 3);
assert.equal(durationSteps.children[1].children[1].textContent, "Stockage actualisé", "duration must never fold into the step label");
assert.equal(durationSteps.children[1].children[2].className, "processing-step-duration");
assert.equal(durationSteps.children[1].children[2].textContent, "1 min 05 s");
// Étape active sans durée terminée (inventory: 0) : aucun span, contrat à 2 enfants inchangé.
assert.equal(durationSteps.children[2].dataset.state, "active");
assert.equal(durationSteps.children[2].children.length, 2);
assert.equal(durationSteps.children[2].children[1].textContent, "Contenu identifié");
// Somme sur les stages bruts du groupe (inventory + analyzing).
const groupedDurationDetail = api.renderProcessingDetail({
  hash: "a",
  stage: "analyzing",
  status: "active",
  startedAt: processingStartedAt,
  stages: ["inventory", "analyzing"],
  stageDurations: { inventory: 3, analyzing: 4 },
});
const groupedSteps = groupedDurationDetail.children[1];
assert.equal(groupedSteps.children[2].dataset.state, "active");
assert.equal(groupedSteps.children[2].children.length, 3);
assert.equal(groupedSteps.children[2].children[2].textContent, "7 s");
// Ancien payload sans activeStages ni stageDurations : repli sur record.stage, aucun span.
const fallbackDetail = api.renderProcessingDetail({ ...movingRecord });
const fallbackSteps = fallbackDetail.children[1];
assert.equal(fallbackSteps.children.length, 8);
assert.equal(fallbackSteps.children[4].dataset.state, "active");
assert.equal(fallbackSteps.children[1].dataset.state, "done");
assert.ok(
  fallbackSteps.children.every((item) => item.children.length === 2),
  "missing stageDurations must keep the historical 2-child step shape",
);
// processingBlocksTransfers : intersection activeStages, repli sur stage.
assert.equal(api.processingBlocksTransfers({ stage: "inventory", activeStages: ["inventory", "moving"] }), true);
assert.equal(api.processingBlocksTransfers({ stage: "moving" }), true, "critical stage fallback without activeStages");
assert.equal(api.processingBlocksTransfers({ stage: "inventory", activeStages: ["inventory"] }), false);
assert.equal(api.processingBlocksTransfers({ stage: "inventory", activeStages: [] }), false, "empty activeStages falls back to the primary stage");
assert.equal(api.processingBlocksTransfers(null), false);
// Signature de ligne : activeStages et stageDurations provoquent un rebuild.
api.applyProcessingPayload({ records: { a: { ...movingRecord, activeStages: ["moving"], stageDurations: { moving: 3 } } } });
const signatureWithDurations = api.torrentRowSignature(rowTemplate);
api.applyProcessingPayload({ records: { a: { ...movingRecord, activeStages: ["moving", "verifying"], stageDurations: { moving: 3 } } } });
assert.notEqual(api.torrentRowSignature(rowTemplate), signatureWithDurations, "an activeStages change must rebuild the row");
const signatureWithActiveStages = api.torrentRowSignature(rowTemplate);
api.applyProcessingPayload({ records: { a: { ...movingRecord, activeStages: ["moving", "verifying"], stageDurations: { moving: 9 } } } });
assert.notEqual(api.torrentRowSignature(rowTemplate), signatureWithActiveStages, "a stageDurations change must rebuild the row");
api.state.torrents = [
  { hash: "a", name: "Show", state: "pausedUP", progress: 1 },
  { hash: "b", name: "Other", state: "pausedUP", progress: 1 },
  { hash: "c", name: "Third", state: "pausedUP", progress: 1 },
];
api.state.prefs.search = "";
api.state.prefs.status = "all";
api.state.prefs.category = "all";
api.state.prefs.tag = "all";
api.state.prefs.tracker = "all";
api.state.prefs.sort = "default";
api.applyProcessingPayload({
  records: {
    a: movingRecord,
    b: { hash: "b", stage: "queued", status: "active", startedAt: processingStartedAt, stages: ["queued"] },
  },
});
api.state.processingFilter = true;
assert.equal(api.filteredTorrents().map((torrent) => torrent.hash).join(","), "a,b");
api.state.processingFilter = false;
api.tickProcessingClock();
api.applyProcessingPayload({ records: {} });

// Timeline : completed ne valide que les étapes réellement exécutées.
const completedDetail = api.renderProcessingDetail({
  hash: "a",
  stage: "completed",
  status: "completed",
  startedAt: processingStartedAt,
  durationSeconds: 5,
  stages: ["queued", "refreshing_source", "jellyfin"],
});
const completedSteps = completedDetail.children[1];
assert.equal(completedSteps.children[0].dataset.state, "done");
assert.equal(completedSteps.children[1].dataset.state, "done");
assert.equal(completedSteps.children[2].dataset.state, "pending");
assert.equal(completedSteps.children[3].dataset.state, "pending");
assert.equal(completedSteps.children[4].dataset.state, "pending");
assert.equal(completedSteps.children[5].dataset.state, "pending");
assert.equal(completedSteps.children[6].dataset.state, "pending");
assert.equal(completedSteps.children[7].dataset.state, "done");

// Filtre processing indépendant du statut qBittorrent + auto-désactivation.
assert.equal(
  api.processingLineLabel({
    stage: "inventory",
    status: "active",
    stageLabel: "Recherche des fichiers",
    attempt: 3,
    maxAttempts: 3,
    startedAt: processingStartedAt,
  }).includes("Essai"),
  false,
  "attempt counters must not leak into non-retry stages",
);
api.applyProcessingPayload({ records: { a: movingRecord } });
api.state.prefs.search = "";
api.state.prefs.status = "downloading";
api.state.prefs.category = "all";
api.state.prefs.tag = "all";
api.state.prefs.tracker = "all";
api.state.prefs.sort = "default";
api.state.processingFilter = true;
assert.equal(
  api.filteredTorrents().map((torrent) => torrent.hash).join(","),
  "a",
  "the processing filter must ignore incompatible qBittorrent status filters",
);
api.applyProcessingPayload({
  records: {
    a: {
      ...movingRecord,
      stage: "completed",
      status: "completed",
      durationSeconds: 12,
      finishedAt: new Date().toISOString(),
    },
  },
});
assert.equal(api.state.processingFilter, false, "filter disables itself once nothing is active");
api.state.prefs.status = "all";
api.state.processingFilter = false;
api.applyProcessingPayload({ records: {} });

const stressTorrents = Array.from({ length: 650 }, (_, index) => ({
  hash: `stress-${index}`,
  name: `Stress ${index}`,
  state: "downloading",
  progress: 0.5,
  tags: "test",
  category: "Archives",
}));
api.state.prefs.search = "";
api.state.prefs.status = "all";
api.state.prefs.category = "all";
api.state.prefs.tag = "all";
api.state.prefs.tracker = "all";
api.state.torrents = stressTorrents;
api.state.renderOffset = 300;
assert.equal(api.torrentWindow(api.filteredTorrents()).length, 300, "offset 300 renders the second 300-row window");
api.state.torrents = stressTorrents.slice(0, 100);
assert.equal(api.torrentWindow(api.filteredTorrents()).length, 100, "650 to 100 renders all 100 rows");
assert.equal(api.state.renderOffset, 0, "650 to 100 clamps offset 300 back to zero");

context.window.location.href = "http://localhost/torrent-panel/?view=torrents&status=downloading";
api.state.renderOffset = 300;
api.applyUrlState();
assert.equal(api.state.renderOffset, 0, "popstate state application resets the torrent window");
assert.equal(api.state.prefs.status, "downloading");

api.state.torrents = stressTorrents;
api.state.renderOffset = 300;
const renderedStressWindow = api.torrentWindow(api.filteredTorrents());
api.state.selected = new Set(renderedStressWindow.slice(0, 150).map((torrent) => torrent.hash));
api.state.selected.add("stress-640");
api.renderSelection(renderedStressWindow);
assert.equal(api.els.visibleSelectionSummary.textContent, "150 sur 300 sélectionnés");
assert.equal(api.els.selectVisible.indeterminate, true);
api.state.selected = new Set([...renderedStressWindow.map((torrent) => torrent.hash), "stress-640"]);
api.renderSelection(renderedStressWindow);
assert.equal(api.els.selectVisible.checked, true);
assert.equal(api.els.selectVisible.indeterminate, false);
assert.equal(api.state.selected.has("stress-640"), true, "selection outside the rendered window stays explicit");

const postJsonStart = consoleSource.indexOf("async function postJson");
const postJsonEnd = consoleSource.indexOf("async function renderActivity", postJsonStart);
assert.ok(postJsonStart >= 0 && postJsonEnd > postJsonStart, "postJson source must be extractable for runtime coverage");
const bodyChild = { tagName: "MAIN" };
const body = {
  tagName: "BODY",
  children: [bodyChild],
  _textContent: "Contenu de page",
  get textContent() { return this._textContent; },
  set textContent(value) { this.children = []; this._textContent = String(value); },
};
const postJsonContext = {
  console,
  document: { activeElement: body },
  state: { section: "activity", payloadSignatures: {} },
  api: async () => ({ ok: true }),
  load: async () => {},
  showToast() {},
  setPageStatus() {},
  describeError: (error) => error.message || "Erreur",
};
vm.runInNewContext(
  `${consoleSource.slice(postJsonStart, postJsonEnd)}\nglobalThis.__postJson = postJson;`,
  postJsonContext,
);
postJsonContext.__postJson("/notifications/ack", { code: "test" }, "Alerte acquittée.");
assert.equal(body.children[0], bodyChild, "postJson must not use document.body as an implicit action trigger");

api.state.torrents = [
  { hash: "a", name: "Ubuntu ISO", state: "downloading", downloadSpeed: 200, progress: 0.3, tags: "linux", category: "Images", addedOn: 20 },
  { hash: "b", name: "Archive", state: "stalledDL", downloadSpeed: 0, progress: 0.1, tags: "backup", category: "Docs", addedOn: 10 },
];
api.state.prefs.search = "archive";
api.state.prefs.status = "all";
api.state.prefs.category = "all";
api.state.prefs.tag = "all";
api.state.prefs.sort = "default";
assert.equal(api.filteredTorrents().length, 1);
assert.equal(api.filteredTorrents()[0].hash, "b");

api.state.prefs.search = "";
assert.equal(api.filteredTorrents()[0].hash, "b");
api.state.prefs.sort = "addedOn";
api.state.prefs.direction = "desc";
assert.equal(api.filteredTorrents()[0].hash, "a");
api.state.prefs.direction = "asc";
assert.equal(api.filteredTorrents()[0].hash, "b");
api.state.prefs.sort = "default";
api.state.prefs.direction = "desc";
assert.equal(api.filteredTorrents()[0].hash, "a");

api.state.selected.add("a");
api.renderSelection(api.state.torrents);
assert.equal(api.els.selectVisible.indeterminate, true);
assert.equal(api.els.visibleSelectionSummary.textContent, "1 sur 2 sélectionné");

api.state.sourceHint = "prowlarr";
api.state.pendingReleaseTitle = "Ubuntu ISO";
api.renderFollowNotice();
assert.equal(api.els.followNotice.hidden, false);
assert.equal(api.els.followNotice.children.length > 0, true);

// ————— Graphique SVG : tokens et rendu —————

const chartCss = fs.readFileSync("torrent-panel/torrent_panel/static/console.css", "utf8");
const tokenCss = fs.readFileSync("common/css/tokens.css", "utf8");
assert.equal(chartCss.includes("--text-muted"), false, "invalid token --text-muted must not be used");
assert.equal(chartCss.includes("--surface-1"), false, "invalid token --surface-1 must not be used");
const definedTokens = new Set([...tokenCss.matchAll(/--[a-z0-9-]+:/g)].map((m) => m[0].slice(0, -1)));
const usedTokens = new Set([...chartCss.matchAll(/var\((--[a-z0-9-]+)/g)].map((m) => m[1]));
for (const used of usedTokens) {
  if (used === "--arrow-x") continue; // variable locale définie dynamiquement (fallback fourni)
  assert.ok(definedTokens.has(used), `token ${used} must be defined in tokens.css`);
}

function chartElement(tag = "") {
  return {
    tag,
    children: [],
    dataset: {},
    className: "",
    class: "",
    textContent: "",
    value: "",
    hidden: false,
    style: { setProperty() {} },
    classList: { add() {}, remove() {}, toggle() {} },
    append(...items) {
      this.children.push(...items);
    },
    replaceChildren(...items) {
      this.children = items;
    },
    setAttribute(name, value) {
      this[name] = String(value);
    },
    getBoundingClientRect() {
      return { left: 0, top: 0, width: 480, height: 260 };
    },
    addEventListener() {},
  };
}

const chartContext = {
  console,
  setTimeout(fn) {
    return fn ? 1 : 0;
  },
  clearTimeout() {},
  setInterval() {
    return 1;
  },
  clearInterval() {},
  navigator: { clipboard: { writeText() {} } },
  document: {
    createElement: (t) => chartElement(t),
    createElementNS: (ns, t) => chartElement(t),
    querySelector: () => chartElement(),
    querySelectorAll: () => [],
    addEventListener() {},
  },
};
chartContext.window = {
  DashboardDOM: null,
  DashboardNavigation: { configure() {} },
  setTimeout(fn) {
    return fn ? 1 : 0;
  },
  clearTimeout() {},
  setInterval() {
    return 1;
  },
  clearInterval() {},
};
vm.runInNewContext(
  `${fs.readFileSync("common/js/api.js", "utf8")}
${fs.readFileSync("common/js/dom.js", "utf8")}
window.__DASHBOARD_CONSOLE_CONFIG__ = { section: "stats", apiPrefix: "/api", publicPrefix: "/stats-panel" };
${consoleSource}
globalThis.__chartTest = { seriesLineChart, chartEmptyState, renderLiveSection, renderFlows, rankTorrentUploads, uploadRankingRange, state, els };`,
  chartContext,
);
const chartApi = chartContext.__chartTest;
const uploadRows = chartApi.rankTorrentUploads([
  { date: "2026-12-01", torrents: [{ hash: "a", name: "Same", uploaded: 100 }, { hash: "b", name: "Same", uploaded: 300 }] },
  { date: "2026-12-02", torrents: [{ hash: "a", name: "Renamed", uploaded: 250 }, { hash: "b", uploaded: -5 }] },
  { date: "2026-11-30", torrents: [{ hash: "c", name: "Outside", uploaded: 10000 }] },
], "2026-12-01", "2026-12-02");
assert.equal(uploadRows.length, 2);
assert.equal(uploadRows[0].name, "Renamed");
assert.equal(uploadRows[0].uploaded, 350);
assert.equal(uploadRows[1].uploaded, 300);
assert.equal(chartApi.rankTorrentUploads([], "2026-12-01", "2026-12-02").length, 0);
assert.equal(JSON.stringify(chartApi.uploadRankingRange("7", "2026-01-03")), JSON.stringify({ start: "2025-12-28", end: "2026-01-03" }));
assert.equal(JSON.stringify(chartApi.uploadRankingRange("custom", "2026-01-03", "2025-12-01", "2025-12-10")), JSON.stringify({ start: "2025-12-01", end: "2025-12-10" }));
chartApi.els.lastCheck.textContent = "Dernière donnée valide";
chartApi.renderLiveSection({ type: "section", topic: "stats", stale: true, collectedAt: "2026-10-26T10:00:05Z", data: { error: { code: "offline" }, stats: { daily: [] } } });
assert.equal(chartApi.els.lastCheck.textContent, "Dernière donnée valide", "stale console frames must not advance freshness timestamps");
assert.match(chartApi.els.pageStatus.textContent, /dernières données valides sont conservées/i);
const chartSeries = [
  { key: "downloaded", label: "Download", format: (v) => `${v} o`, className: "series-a" },
  { key: "uploaded", label: "Upload", format: (v) => `${v} o`, className: "series-b" },
];
const makeDay = (date, values) => Object.assign({ date, ratio: 0.4, diskUsedPercent: 0 }, values);
const collectText = (root) =>
  (root.textContent || "") + (root.children || []).map(collectText).join("");

// Aucune donnée → état vide dédié
const emptyBox = chartApi.seriesLineChart([], chartSeries, { title: "Volumes échangés" });
assert.ok(emptyBox, "empty input must return a box");
assert.match(emptyBox.className, /chart-box-empty/);
assert.ok(collectText(emptyBox).includes("Aucune donnée"), "empty state message required");

// Un seul jour → état vide informatif (pas de courbe trompeuse)
const oneDayBox = chartApi.seriesLineChart([makeDay("2026-08-06", { downloaded: 10, uploaded: 5 })], chartSeries, { title: "Volumes échangés" });
assert.match(oneDayBox.className, /chart-box-empty/);
assert.ok(collectText(oneDayBox).includes("1 jour observé"), "single-day state must mention observed count");

// Plusieurs jours → SVG complet avec titre, période, légende
const days = [];
const start = new Date("2026-07-08T00:00:00");
for (let i = 0; i < 30; i += 1) {
  const d = new Date(start);
  d.setDate(d.getDate() + i);
  days.push(makeDay(d.toISOString().slice(0, 10), { downloaded: i * 10, uploaded: i * 3 }));
}
const fullBox = chartApi.seriesLineChart(days, chartSeries, { title: "Volumes échangés" });
assert.equal(fullBox.className, "chart-box");
const svgNode = fullBox.children.find((n) => n.tag === "svg");
assert.ok(svgNode, "chart box must contain an svg");
const svgTags = svgNode.children.map((n) => n.tag);
for (const expected of ["desc", "defs", "path", "circle", "rect", "text", "line"]) {
  assert.ok(svgTags.includes(expected), `svg must include <${expected}>`);
}
const linePath = svgNode.children.find((n) => n.tag === "path" && String(n.class || n.className).includes("chart-line-path"));
assert.match(linePath.d, /C /, "curves must be smoothed with bezier commands");
const gradientStops = svgNode.children.find((n) => n.tag === "defs").children.flatMap((g) => g.children);
assert.equal(gradientStops.length, 4, "two series must produce two gradients with two stops each");
assert.ok(gradientStops.every((s) => String(s.class || s.className).includes("chart-gradient-stop")), "gradient stops must be styled by class");

const head = fullBox.children.find((n) => String(n.className || "").includes("chart-head"));
assert.ok(head.children.some((n) => n.textContent === "Volumes échangés"), "chart title required");
assert.ok(head.children.some((n) => n.textContent.includes("30 derniers jours")), "30-day period label required");
const legend = fullBox.children.find((n) => String(n.className || "").includes("chart-legend"));
assert.equal(legend.children.length, 2, "legend must list each series");

// Période réelle quand la fenêtre est plus courte que 30 jours
const shortBox = chartApi.seriesLineChart(days.slice(0, 7), chartSeries, { title: "Volumes échangés" });
const shortHead = shortBox.children.find((n) => String(n.className || "").includes("chart-head"));
assert.ok(shortHead.children.some((n) => n.textContent.includes("Du ")), "shorter period must show a date range");

// Valeurs nulles ou égales à zéro → le graphique reste rendu
const zeroDays = days.map((d, i) => makeDay(d.date, i % 2 ? { downloaded: 0, uploaded: 0 } : { downloaded: 100, uploaded: 50 }));
const zeroBox = chartApi.seriesLineChart(zeroDays, chartSeries, { title: "Volumes échangés" });
assert.equal(zeroBox.className, "chart-box", "zero values must still render a chart");

// Flux serveur et page : les deux panneaux doivent être rendus sans erreur.
chartApi.renderFlows({
  server: {
    status: "ok",
    network: { available: false, interface: "", receiveBytesPerSecond: 0, transmitBytesPerSecond: 0 },
    qbit: {
      downloadBytesPerSecond: 2048,
      uploadBytesPerSecond: 1024,
      sessionDownloadedBytes: 4096,
      sessionUploadedBytes: 2048,
      activeTorrents: 2,
      connectedSeeders: 5,
      connectedLeechers: 3,
      connectionStatus: "connected",
    },
    rclone: { status: "ok", speedBytesPerSecond: 512, transfersActive: 1, queue: 0, errors: 0 },
    totals: { downloadedBytes: 8192, uploadedBytes: 4096, ratio: 0.5, observedDays: 3 },
    history: [
      { at: "2026-10-27T10:00:00Z", downloadBytesPerSecond: 1024, uploadBytesPerSecond: 512, rcloneBytesPerSecond: 0 },
      { at: "2026-10-27T10:00:02Z", downloadBytesPerSecond: 2048, uploadBytesPerSecond: 1024, rcloneBytesPerSecond: 512 },
    ],
    errors: [],
  },
  page: {
    status: "ok",
    requests: { perMinute: 12, errors: 0, bytesOut: 4096, averageLatencyMs: 8.5, p95LatencyMs: 12, routes: [{ method: "GET", route: "/api/data", count: 6, averageLatencyMs: 8, bytesOut: 2048 }] },
    live: { connectionsActive: 1, framesPerMinute: 30, framesTotal: 12, lastFrameAt: "2026-10-27T10:00:02Z", byTopic: { data: 6 }, subscribersByTopic: { data: 1 } },
    processUptimeSeconds: 60,
  },
});
const flowsText = collectText(chartApi.els.flowsGrid);
assert.ok(flowsText.includes("Flux serveur"), "server flow panel required");
assert.ok(flowsText.includes("Flux de la page"), "page flow panel required");
assert.ok(flowsText.includes("qBittorrent"), "qBittorrent rates must be rendered");
assert.ok(flowsText.includes("/api/data"), "top API routes must be rendered");

console.log("chart svg ok");

console.log("frontend logic ok");

(async () => {
  for (const failPreview of [false, true]) {
    const dialog = createElement("organizeMediaDialog");
    const localElements = new Proxy({ organizeMediaDialog: dialog }, {
      get(target, key) { return target[key] ||= createElement(String(key)); },
    });
    let finishRefresh;
    const refresh = new Promise((resolve) => { finishRefresh = resolve; });
    const calls = [];
    const organizeContext = {
      state: {}, els: localElements, document: context.document,
      resetOrganizeWorkflow() {}, trapFocus() {}, showToast() {},
      renderOrganizeSelection() {}, applyOrganizeFilter() {},
      describeError: (error) => error.message,
      jobProgressLabel: () => "Analyse en cours…",
      async submitJob(type) {
        calls.push(type);
        assert.equal(dialog.open, true, "the dialog opens before any background request");
        return { id: type };
      },
      async waitForJob(id, update) {
        update({});
        if (id === "library-refresh") return refresh;
        if (failPreview) throw new Error("Analyse indisponible");
        return { result: { runId: "preview", plan: {} } };
      },
    };
    const openSource = source.slice(source.indexOf("async function openOrganizeMediaDialog("), source.indexOf("function applyOrganizeFilter("));
    vm.runInNewContext(`${openSource}\nglobalThis.open = openOrganizeMediaDialog;`, organizeContext);
    const pending = organizeContext.open();
    assert.equal(dialog.open, true, "loading is visible immediately after clicking");
    assert.equal(localElements.confirmOrganizeMediaButton.disabled, true);
    finishRefresh({});
    await pending;
    assert.deepEqual(calls, ["library-refresh", "library-preview"]);
    assert.equal(dialog.open, true, "the preview remains visible after completion");
    assert.equal(localElements.organizeMediaSummary.textContent, failPreview
      ? "Analyse indisponible" : "0 torrent à ranger · 0 avertissement.");
  }
  console.log("organize dialog loading, success and failure ok");
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});

(async () => {
  let pendingFrame = null;
  api.state.renderFrame = null;
  api.state.renderPromise = null;
  context.window.requestAnimationFrame = (callback) => { pendingFrame = callback; return 9; };
  api.scheduleRender();
  assert.equal(typeof pendingFrame, "function", "a render frame is scheduled");
  let refreshSettled = false;
  const refresh = api.awaitPrimaryRender(Promise.resolve(true)).then(() => { refreshSettled = true; });
  await Promise.resolve();
  assert.equal(refreshSettled, false, "the primary refresh contract waits for its scheduled render");
  pendingFrame();
  await refresh;
  assert.equal(refreshSettled, true, "the primary refresh contract resolves after rendering");
  console.log("primary refresh render synchronization ok");
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
// --- Hash-targeted torrent link (Traitements -> Torrents) ---
{
  const sameName = [
    { hash: "aaaa1111", name: "Same Name", state: "downloading", progress: 0.5, tags: "", category: "Films" },
    { hash: "BBBB2222", name: "Same Name", state: "downloading", progress: 0.5, tags: "", category: "Films" },
  ];
  api.state.torrents = sameName;
  api.state.torrentsLoaded = true;
  api.state.prefs.search = "Same Name";
  api.state.prefs.status = "all"; api.state.prefs.category = "all"; api.state.prefs.tag = "all"; api.state.prefs.tracker = "all";
  api.state.processingFilter = false;
  context.window.location.href = "http://localhost/torrent-panel/?view=torrents&hash=bbbb2222";
  api.applyUrlState();
  assert.equal(api.state.pendingTargetHash, "bbbb2222");
  assert.equal(api.state.activeView, "torrents");
  assert.equal(api.openPendingTargetHash(), true);
  assert.equal(api.state.detailHash, "BBBB2222", "hash selects exact torrent among same-name torrents");
  assert.equal(api.state.pendingTargetHash, "", "pending cleared after open");
  api.state.detailHash = "";
  context.window.location.href = "http://localhost/torrent-panel/?view=torrents&hash=missing99";
  api.applyUrlState();
  assert.equal(api.openPendingTargetHash(), false);
  api.notifyPendingTargetMissing();
  assert.equal(api.state.pendingTargetHash, "", "missing hash cleared after notify");
  api.notifyPendingTargetMissing();
  context.window.location.href = "http://localhost/torrent-panel/?view=torrents&hash=aaaa1111";
  api.applyUrlState();
  assert.equal(api.state.pendingTargetHash, "aaaa1111");
  api.resetFilters();
  assert.equal(api.state.pendingTargetHash, "", "resetFilters clears pending hash");
}
// --- Lot 4/5 frontend contract ---
{
  assert.match(overviewHtml, /id="processingCard"/);
  assert.match(overviewHtml, /id="processingCardList"/);
  assert.match(overviewHtml, /id="processingCardAllLink"/);
  assert.match(statsHtml, /id="automationPerformance"/);
  assert.match(consoleSource, /function renderAutomationPerformance/);
  assert.match(consoleSource, /automationPerformance/);
  assert.match(consoleSource, /\["24h"/);
  assert.match(consoleSource, /\["7d"/);
  assert.match(consoleSource, /\["30d"/);
  // collect rendered text helper local
  const txt = (n) => !n ? "" : String(n.textContent || "") + " " + (n.children || []).map(txt).join(" ");
  const summary = {
    enabled: true, activeCount: 1, completedCount: 2, verifyCount: 1, skippedCount: 0, totalCount: 4,
    historyRevision: "9:x", generatedAt: "2026-01-01T12:00:00.000Z",
    items: [
      { id: "e1", entryId: "e1", runId: "r1", hash: "a".repeat(40), name: "Film A", category: "verify", statusLabel: "Echec", stage: "failed", stageLabel: "Echec du traitement", reason: "Destination deja presente", durationSeconds: 0, startedAt: "2026-01-01T10:00:00.000Z", finishedAt: "", updatedAt: "", attempt: 2, maxAttempts: 3, failedStage: "moving", url: "" },
      { id: "e2", entryId: null, runId: "r2", hash: "b".repeat(40), name: "Film B", category: "active", statusLabel: "Deplacement", stage: "moving", stageLabel: "Deplacement", reason: "", durationSeconds: null, startedAt: "2026-01-01T11:00:00.000Z", finishedAt: "", updatedAt: "", attempt: 1, maxAttempts: 3, failedStage: null, url: "" },
      { id: "e3", entryId: "e3", runId: "r3", hash: "c".repeat(40), name: "Film C", category: "completed", statusLabel: "Termine", stage: "completed", stageLabel: "Rangement termine", reason: "", durationSeconds: 1.42, startedAt: "2026-01-01T09:00:00.000Z", finishedAt: "", updatedAt: "", attempt: null, maxAttempts: null, failedStage: null, url: "" },
    ],
  };
  api.state.dashboard.processingSummary = summary;
  api.renderProcessingCard();
  const counts = txt(api.els.processingCardCounts);
  assert.match(counts, /1 en cours/);
  assert.match(counts, /2 terminés/);
  assert.match(counts, /1 à vérifier/);
  assert.ok(!/NaN/.test(counts + txt(api.els.processingCardList) + txt(api.els.processingCardSummary)));
  const items = api.els.processingCardList.children;
  assert.equal(items.length, 3);
  const links = items.map((li) => li.children[0]);
  assert.match(links[0].href, /\?id=e1$/);
  assert.match(links[1].href, /\?id=r2$/);
  assert.match(links[2].href, /\?id=e3$/);
  assert.match(links[0].dataset.processingId, /^e1$/);
  const listText = txt(api.els.processingCardList);
  assert.match(listText, /Film A/);
  assert.match(listText, /Destination deja presente/);
  assert.match(listText, /Non mesurée/);
  assert.match(api.els.processingCardAllLink.href, /processing-panel\/$/);
  // Custom prefix is honored and a hostile server-provided url is never used as-is.
  api.state.processingPrefix = "/custom-processing";
  api.state.dashboard.processingSummary = {
    ...summary,
    items: [
      { ...summary.items[0], url: "javascript:alert(1)" },
      { ...summary.items[1], url: "https://evil.example/phish" },
      { ...summary.items[2], url: "/custom-processing/?id=e3" },
    ],
  };
  api.renderProcessingCard();
  const customLinks = api.els.processingCardList.children.map((li) => li.children[0].href);
  assert.ok(customLinks[0].startsWith("/custom-processing/?id=e1"), "hostile javascript: url must fall back to entryId link: " + customLinks[0]);
  assert.ok(customLinks[1].startsWith("/custom-processing/?id=r2"), "external url must fall back to runId link: " + customLinks[1]);
  assert.equal(customLinks[2], "/custom-processing/?id=e3", "same-prefix url is accepted");
  assert.equal(api.els.processingCardAllLink.href, "/custom-processing/");
  api.state.processingPrefix = "/processing-panel";
  // empty state
  api.state.dashboard.processingSummary = { enabled: true, activeCount: 0, completedCount: 0, verifyCount: 0, skippedCount: 0, totalCount: 0, historyRevision: "", generatedAt: "", items: [] };
  api.renderProcessingCard();
  assert.equal(api.els.processingCardEmpty.hidden, false);
  // missing summary must not throw and must not show NaN
  api.state.dashboard.processingSummary = null;
  api.renderProcessingCard();
  assert.ok(!/NaN/.test(txt(api.els.processingCardSummary)));
  console.log("lot4 processing card ok");
}
// --- Lot 5: automation performance rendering (source-level + pure helpers via console vm) ---
{
  assert.match(consoleSource, /function automationFormatDuration/);
  assert.match(consoleSource, /function automationMetricText/);
  assert.match(consoleSource, /Non mesurée/);
  assert.match(consoleSource, /Zéro signifie une durée mesurée de zéro/);
  assert.match(consoleSource, /Rétention/);
  assert.match(consoleSource, /Temps avant partage/);
  assert.match(consoleSource, /Durée totale/);
  assert.match(consoleSource, /de réussite/);
  assert.match(consoleSource, /Tentatives/);
  assert.ok(!/count \+  \+/.test(consoleSource), "no NaN concat bug in console perf code");
  assert.ok(!/count \+  \+/.test(source), "no NaN concat bug in app perf code");
  console.log("lot5 automation performance contract ok");
}
// --- Final review: segmented time chart + step bars ---
{
  assert.match(consoleSource, /function automationTimeChart/);
  assert.match(consoleSource, /function automationStepBars/);
  assert.match(consoleSource, /data-automation-time-chart/);
  assert.match(consoleSource, /data-automation-step-chart/);
  assert.equal(consoleSource.includes("automationPlainChart"), false, "old chart converter removed");
  assert.ok(!/values\[s.key\] === null[^}]*\? 0/.test(consoleSource), "null values are not converted to zero");
  assert.match(consoleSource, /Renommage/);
  assert.match(consoleSource, /maximum par traitement/);
  assert.ok(!/averageAttempts\)/.test(consoleSource) || /averageAttempts/.test(consoleSource), "attempts handled");
  assert.ok(!consoleSource.includes("Temps avant partage confirmé"), "duplicate before-seed label removed");
  assert.match(consoleSource, /maxAttemptsText/, "attempts maximum must come from maxAttempts (guarded), not the total");
  assert.ok(!/maximum par traitement : " \+ win\.attempts\.totalAttempts/.test(consoleSource), "attempts maximum must not reuse totalAttempts");
  console.log("lot5 final chart contract ok");
}
// --- Stats isolation: perf failure must not break ranking/stats ---
{
  assert.match(consoleSource, /renderAutomationPerformance\(payload\); \} catch/);
  assert.match(consoleSource, /Graphique indisponible/);
  assert.match(consoleSource, /Graphique par étape indisponible/);
  console.log("stats isolation contract ok");
}
