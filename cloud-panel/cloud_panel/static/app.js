const CFG = window.__CLOUD_PANEL_CONFIG__ || {};
const PP = String(CFG.publicPrefix || "/cloud-panel").replace(/\/$/, "");
const BASE = `${PP}/`;
const SEARCH_DEBOUNCE_MS = 250;
window.DashboardNavigation?.configure(CFG, "cloud");

const S = {
  csrf: "", path: "", files: [], allFiles: [], page: 1, pageSize: 50,
  sortKey: "name", sortDir: "asc", search: "",
  renameTarget: null, deleteTarget: null, shareTarget: null,
  selected: new Set(), selectedItems: new Map(), focusedIdx: -1, favs: [],
  selectionMode: false, actionMenuTarget: null, actionMenuInvoker: null,
  view: "files", loading: false, hasMore: true, obs: null,
  diskUsed: "", diskTotal: "", diskPct: 0, diskAvailable: true, totalItems: 0,
  uploadRows: new Map(),
  folderSizes: new Map(),
  folderSizeEpoch: 0,
  clipboard: { mode: null, items: [] },
  viewMode: "list", showHidden: false, globalSearch: false, lastRangeIdx: -1,
  trash: [], autoRefreshTimer: null, uploadJobs: [],
  loadSequence: 0, latestLoadId: 0, activeLoad: null, queuedLoad: null,
  searchTimer: null, refreshReason: "initial",
  liveSubscription: null, eventPath: null, directoryFingerprint: null, eventConnected: false, liveMode: null,
  jobs: new Map(), jobWaiters: new Map(), jobPollers: new Map(), jobListeners: new Map(), lastFreshnessAt: 0,
  sourceScannedAt: null, sourceMaxAgeMs: 500,
  warmed: new Map(),
  downloads: new Map(), downloadsSummary: {}, downloadsLoaded: false,
  downloadsSubscription: null, downloadsBusy: new Set(), downloadPasswordTarget: "",
};

const $ = (id) => document.getElementById(id);
const qs = (s, p) => (p || document).querySelector(s);
const qsa = (s, p) => [...(p || document).querySelectorAll(s)];

const inspectorToggle = $("inspectorToggle");
const cloudInspector = $("cloudInspector");
if (cloudInspector && window.matchMedia("(max-width: 767px)").matches) cloudInspector.hidden = true;
inspectorToggle?.addEventListener("click", () => {
  const open = cloudInspector.hidden;
  cloudInspector.hidden = !open;
  inspectorToggle.setAttribute("aria-expanded", open ? "true" : "false");
  inspectorToggle.setAttribute("aria-label", open ? "Masquer les informations du cloud" : "Afficher les informations du cloud");
  const inspectorLabel = qs(".inspector-toggle-label", inspectorToggle);
  if (inspectorLabel) inspectorLabel.textContent = open ? "Masquer les informations du cloud" : "Afficher les informations du cloud";
});

function rt(p) { return p === "/" ? BASE : `${PP}${p.startsWith("/") ? p : "/" + p}`; }
function au(p) { return rt(`/api${p}`); }
function shareUrl(token) { return `${window.location.origin}${rt(`/download/${token}`)}`; }

// Formats Pillow can rasterize for grid thumbnails (SVG stays on its icon).
const THUMBNAIL_EXTS = ["jpg", "jpeg", "png", "gif", "webp", "bmp", "ico", "tif", "tiff", "avif"];
const WARM_WINDOW_MS = 5 * 60 * 1000;
const WARM_BYTES = 262144;

function downloadUrl(path) { return au(`/files/download?path=${encodeURIComponent(path)}`); }
function thumbnailUrl(file, width = 320) { return au(`/files/thumbnail?path=${encodeURIComponent(file.path)}&w=${width}`); }
function canThumbnail(name) {
  const value = name || "";
  if (!value.includes(".")) return false;
  return THUMBNAIL_EXTS.includes(value.split(".").pop().toLowerCase());
}

// A cold rclone/VFS open is what makes a download feel slow to start. Asking
// for the first 256 KiB while the user is still in the menu starts that open
// ahead of time, so the real request finds a warm mount.
function warmDownload(path) {
  if (!path) return;
  const now = Date.now();
  if (now - (S.warmed.get(path) || 0) < WARM_WINDOW_MS) return;
  if (S.warmed.size > 64) S.warmed.clear();
  S.warmed.set(path, now);
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 20000);
  fetch(downloadUrl(path), {
    headers: { Range: `bytes=0-${WARM_BYTES - 1}` },
    cache: "no-store",
    signal: controller.signal,
  })
    .catch(() => {})
    .finally(() => clearTimeout(timer));
}

const fmtSize = formatBytes;
function fmtDate(ts) { const n = Number(ts); return n > 0 ? new Date(n * 1000).toLocaleString("fr-FR", { dateStyle: "short", timeStyle: "short" }) : ""; }
function fmtRel(t) { if (!t) return "Jamais"; const d = Date.now() - new Date(t).getTime(); if (d < 6e4) return "À l’instant"; if (d < 36e5) return `Il y a ${Math.round(d / 6e4)} min`; return `Il y a ${Math.round(d / 36e5)} h`; }

function fileIcon(name, isDir) {
  if (isDir) return "folder";
  const ext = (name || "").split(".").pop().toLowerCase();
  if (["mp4","mkv","avi","mov","webm","m4v"].includes(ext)) return "video";
  if (["mp3","wav","flac","ogg","m4a","aac"].includes(ext)) return "audio";
  if (["jpg","jpeg","png","gif","webp","svg","bmp","ico"].includes(ext)) return "image";
  if (["pdf"].includes(ext)) return "pdf";
  if (["zip","rar","7z","tar","gz","bz2","xz"].includes(ext)) return "archive";
  if (["doc","docx","xls","xlsx","ppt","pptx","odt","ods"].includes(ext)) return "document";
  return "file";
}
function cloudIconSvg(name, { filled = false, size = 18 } = {}) {
  const delegated = window.DashboardDOM?.iconSvg?.(name, { filled });
  if (delegated) return delegated.replace("<svg ", `<svg width="${size}" height="${size}" `);
  const icons = window.DashboardDOM?.icons;
  const body = icons && Object.prototype.hasOwnProperty.call(icons, name) ? icons[name] : null;
  if (!body) return "";
  return `<svg viewBox="0 0 24 24" width="${size}" height="${size}" fill="${filled ? "currentColor" : "none"}" stroke="currentColor" stroke-width="${filled ? "1" : "1.75"}" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">${body}</svg>`;
}

function fileIconSVG(type) {
  const known = ["folder", "video", "audio", "image", "pdf", "archive", "document", "file"];
  const key = known.includes(type) ? type : "file";
  const delegated = window.DashboardDOM?.iconSvg?.(key);
  if (delegated) return delegated.replace("<svg ", '<svg width="18" height="18" ');
  // Repli local aligné sur DASHBOARD_ICON_PATHS (dom.js) si le bundle commun est absent.
  const m = {
    folder: '<path d="M3.75 6.75a2 2 0 0 1 2-2H10l2 2.5h6.25a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5.75a2 2 0 0 1-2-2z"/>',
    video: '<circle cx="12" cy="12" r="8.25"/><path d="M10 9.5v5l5-2.5z"/>',
    audio: '<circle cx="12" cy="12" r="8.25"/><path d="M12 8v8M8 10.5v3M16 10.5v3"/>',
    image: '<rect x="4" y="4" width="16" height="16" rx="3"/><circle cx="9" cy="9" r="2"/><path d="M4 16l4-4 3 3 3-4 6 5"/>',
    pdf: '<rect x="5" y="3" width="14" height="18" rx="2"/><path d="M8 9h8M8 13h5M8 17h8"/><path d="M15 3v4h4"/>',
    archive: '<path d="M5 8.5h14M5 8.5A2 2 0 0 1 3 6.5v-2A2 2 0 0 1 5 2.5h14a2 2 0 0 1 2 2v2a2 2 0 0 1-2 2M5 8.5v9a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2v-9"/>',
    document: '<rect x="5" y="3" width="14" height="18" rx="2"/><path d="M8 9h8M8 13h5M8 17h8"/><path d="M15 3v4h4"/>',
    file: '<path d="M7.75 3.75h4.5l6 6v10.5a1 1 0 0 1-1 1H7.75a1 1 0 0 1-1-1V4.75a1 1 0 0 1 1-1z"/><path d="M12.25 3.75v6h6"/>',
  };
  return `<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">${m[key]}</svg>`;
}

// ── API ──
const cloudApiClient = createApiClient({
  csrfHeader: "X-Cloud-Panel-CSRF",
  getCsrfToken: () => S.csrf,
  setCsrfToken: (token) => { S.csrf = token; },
  sessionPath: au("/session"),
  fetchOptions: { timeout: 60000 },
  refreshAttempts: 3,
});
const api = cloudApiClient.request;
const refreshSession = async () => {
  try { await cloudApiClient.refreshSession(); }
  catch { toast("Erreur: impossible d'initialiser la session. Rechargez la page."); }
};

const TERMINAL_JOB_STATES = new Set(["completed", "failed", "interrupted"]);
// A job frame can be missed while the live stream reconnects. Poll a slow
// safety net even in SSE mode so a tracked job always settles.
const JOB_POLL_FAST_MS = 1000;
const JOB_POLL_SSE_MS = 5000;
const JOB_POLL_MAX_MS = 30 * 60 * 1000;
const FOLDER_SIZES_STORAGE_KEY = "cloud-panel:folder-sizes:v1";
const FOLDER_SIZES_TTL_MS = 24 * 60 * 60 * 1000;
const FOLDER_SIZES_MAX_ENTRIES = 500;
const JOB_STATUS_LABELS = {
  queued: "En attente",
  running: "En cours",
  completed: "Terminé",
  failed: "Échec",
  interrupted: "Interrompu",
};

const ORGANIZE_CATEGORY_LABELS = {
  jeux: "Jeu",
  livres: "Livre",
  series: "Série",
  films: "Film",
};

function jobRatio(job) {
  if (!job) return null;
  const total = Number(job.total);
  const current = Number(job.progress);
  if (!(total > 0) || !Number.isFinite(current)) return null;
  const bounded = Math.min(total, Math.max(0, current));
  return { total, current: bounded, percent: Math.round((bounded / total) * 100) };
}

function setProgressElement(bar, ratio) {
  if (!bar) return;
  if (!ratio) {
    bar.max = 1;
    bar.removeAttribute("value");
    bar.setAttribute("aria-valuetext", "Progression indéterminée");
    return;
  }
  bar.max = ratio.total;
  bar.value = ratio.current;
  bar.setAttribute("aria-valuetext", `${ratio.current} sur ${ratio.total} (${ratio.percent} %)`);
}

function notifyJobListeners(job) {
  const listeners = S.jobListeners.get(job.id);
  if (!listeners) return;
  listeners.forEach((listener) => {
    try { listener(job); }
    catch { /* a listener must never break job tracking */ }
  });
}

function renderJobStatusBar() {
  const bar = $("jobStatusBar");
  if (!bar) return;
  const active = [...S.jobs.values()]
    .filter((job) => job.status === "running" || job.status === "queued")
    .sort((a, b) => String(a.createdAt || "").localeCompare(String(b.createdAt || "")));
  const job = active[active.length - 1];
  if (!job) {
    bar.hidden = true;
    bar.removeAttribute("data-state");
    document.body.classList.remove("has-job-status");
    return;
  }
  const ratio = jobRatio(job);
  bar.hidden = false;
  bar.dataset.state = job.status === "queued" ? "queued" : "running";
  document.body.classList.add("has-job-status");
  const label = $("jobStatusBarLabel");
  const count = $("jobStatusBarCount");
  if (label) label.textContent = job.message || job.metadata?.kind || job.type || "Traitement en cours";
  if (count) count.textContent = ratio ? `${ratio.current} / ${ratio.total} · ${ratio.percent} %` : "En cours…";
  setProgressElement($("jobStatusBarProgress"), ratio);
}

function renderJobTray() {
  const tray = $("jobTray");
  if (!tray) return;
  const jobs = [...S.jobs.values()].slice(-4).reverse();
  tray.replaceChildren();
  tray.hidden = jobs.length === 0;
  jobs.forEach((job) => {
    const row = document.createElement("div");
    row.className = "job-row";
    row.dataset.jobId = job.id;
    const label = document.createElement("span");
    label.className = "job-label";
    label.textContent = job.message || job.metadata?.kind || job.type || "Traitement";
    const status = document.createElement("span");
    status.className = "job-state";
    const ratio = jobRatio(job);
    status.textContent = `${JOB_STATUS_LABELS[job.status] || job.status}${ratio ? ` · ${ratio.percent} %` : ""}`;
    const bar = document.createElement("progress");
    bar.className = "job-progress";
    bar.setAttribute("aria-label", label.textContent);
    setProgressElement(bar, ratio);
    row.append(label, status, bar);
    tray.append(row);
  });
}

function settleJob(job) {
  if (!TERMINAL_JOB_STATES.has(job.status)) return;
  const waiters = S.jobWaiters.get(job.id);
  if (waiters) {
    S.jobWaiters.delete(job.id);
    waiters.forEach(({ resolve, reject }) => {
      if (job.status === "completed") resolve(job.result);
      else {
        const error = new Error(job.error?.message || "La tâche n’a pas pu aboutir.");
        error.code = job.error?.code || job.status;
        error.recovery = job.error?.recovery || "Réessayer";
        reject(error);
      }
    });
  }
  const timer = S.jobPollers.get(job.id);
  if (timer) clearTimeout(timer);
  S.jobPollers.delete(job.id);
  S.jobListeners.delete(job.id);
}

function updateJob(job) {
  if (!job?.id) return;
  const previous = S.jobs.get(job.id);
  const previousTerminal = previous && TERMINAL_JOB_STATES.has(previous.status);
  const incomingTerminal = TERMINAL_JOB_STATES.has(job.status);
  // A queued snapshot always precedes the job's own running state. Ignore it
  // when it arrives late so the tray never regresses from "running".
  const lateQueued = Boolean(previous && previous.status === "running" && job.status === "queued");
  if ((!previousTerminal || incomingTerminal) && !lateQueued) S.jobs.set(job.id, job);
  notifyJobListeners(S.jobs.get(job.id));
  renderJobTray();
  renderJobStatusBar();
  settleJob(S.jobs.get(job.id));
}

function ensureJobPolling(jobId) {
  if (S.jobPollers.has(jobId)) return;
  const deadline = Date.now() + JOB_POLL_MAX_MS;
  const tick = async () => {
    const job = S.jobs.get(jobId);
    if (!job || TERMINAL_JOB_STATES.has(job.status)) {
      S.jobPollers.delete(jobId);
      return;
    }
    const expired = Date.now() > deadline;
    const sseActive = S.liveSubscription?.isStarted() && S.liveSubscription?.status?.() === "sse";
    if (!document.hidden) {
      try { updateJob(await api(au(`/jobs/${encodeURIComponent(jobId)}`), { timeout: 7000 })); }
      catch { /* the next cycle or the shared live stream retries */ }
    }
    if (!TERMINAL_JOB_STATES.has(S.jobs.get(jobId)?.status) && !expired) {
      const delay = document.hidden || sseActive ? JOB_POLL_SSE_MS : JOB_POLL_FAST_MS;
      S.jobPollers.set(jobId, setTimeout(tick, delay));
    } else {
      S.jobPollers.delete(jobId);
    }
  };
  const sseActive = S.liveSubscription?.isStarted() && S.liveSubscription?.status?.() === "sse";
  S.jobPollers.set(jobId, setTimeout(tick, document.hidden || sseActive ? JOB_POLL_SSE_MS : JOB_POLL_FAST_MS));
}

// Reconcile tracked jobs with the server after a stream reconnect or a
// visibility change: the live stream may have dropped a terminal frame.
async function reconcileJobs() {
  try {
    const data = await api(au("/jobs"), { timeout: 7000 });
    (data?.jobs || []).forEach((job) => updateJob(job));
  } catch { /* the next reconnect or poll cycle retries */ }
}

function trackJob(job, onUpdate) {
  if (!job?.id) return Promise.reject(new Error("Tâche invalide."));
  // Register the waiter before applying the submitted snapshot. A fast job can
  // already be terminal when the POST response arrives, and settleJob must
  // find the waiter in place to resolve it.
  const tracked = new Promise((resolve, reject) => {
    const waiters = S.jobWaiters.get(job.id) || new Set();
    waiters.add({ resolve, reject });
    S.jobWaiters.set(job.id, waiters);
    if (typeof onUpdate === "function") {
      const listeners = S.jobListeners.get(job.id) || new Set();
      listeners.add(onUpdate);
      S.jobListeners.set(job.id, listeners);
    }
  });
  updateJob(job);
  const current = S.jobs.get(job.id) || job;
  if (!TERMINAL_JOB_STATES.has(current.status)) ensureJobPolling(job.id);
  return tracked;
}

async function runBackgroundJob(type, params, onUpdate) {
  const response = await api(au("/jobs"), {
    method: "POST",
    body: JSON.stringify({ type, params }),
    retry: false,
    timeout: 15000,
  });
  return trackJob(response.job, onUpdate);
}

// ── Toast ──
const toast = createToast(() => $("toast"));
function setButtonBusy(button, busy) {
  if (!button) return;
  button.disabled = busy;
  button.classList.toggle("is-loading", busy);
  button.setAttribute("aria-busy", busy ? "true" : "false");
}
function showError(e) { showErrorMessage($("alert"), e, { messageElement: qs("#alertText", $("alert")), fallback: "Action impossible." }); }
function clearError() { $("alert").hidden = true; }

function setListBusy(busy, reason = "") {
  S.loading = busy;
  const view = $("filesView");
  view?.classList.toggle("is-refreshing", busy && S.files.length > 0);
  view?.setAttribute("aria-busy", busy ? "true" : "false");
  const status = $("pageStatus");
  if (!status) return;
  if (busy && reason !== "poll") {
    status.textContent = reason === "search" ? "Recherche en cours…" : "Actualisation des fichiers…";
    status.hidden = false;
  } else if (!busy) {
    status.hidden = true;
    status.textContent = "";
  }
}

function setRowBusy(items, busy, label = "Action en cours") {
  const nodes = qsa("#fileBody tr, #fileGrid .grid-tile");
  (items || []).forEach((item) => {
    if (!item?.path) return;
    nodes.forEach((el) => {
      if (el.dataset.path !== item.path) return;
      el.classList.toggle("is-busy", busy);
      el.setAttribute("aria-busy", busy ? "true" : "false");
      if (busy) el.dataset.busyLabel = label;
      else delete el.dataset.busyLabel;
      qsa("button, input", el).forEach((control) => { control.disabled = busy; });
      if (el.matches(".grid-tile")) el.tabIndex = busy ? -1 : 0;
    });
  });
}

function clearPersistedFolderSizes() {
  try { window.localStorage.removeItem(FOLDER_SIZES_STORAGE_KEY); }
  catch { /* storage unavailable or disabled */ }
}

function readPersistedFolderSizes() {
  try {
    const raw = window.localStorage.getItem(FOLDER_SIZES_STORAGE_KEY);
    if (!raw) return;
    const parsed = JSON.parse(raw);
    if (!parsed || typeof parsed !== "object") return;
    const now = Date.now();
    Object.entries(parsed).forEach(([p, value]) => {
      if (typeof p !== "string" || !p || !value || typeof value !== "object") return;
      if (typeof value.at !== "number" || now - value.at > FOLDER_SIZES_TTL_MS) return;
      if (typeof value.size !== "string" || !Number.isFinite(value.size_bytes)) return;
      S.folderSizes.set(p, { size: value.size, size_bytes: value.size_bytes });
    });
  } catch { /* storage unavailable or disabled */ }
}

function persistFolderSizes() {
  try {
    const now = Date.now();
    const entries = [...S.folderSizes.entries()].slice(-FOLDER_SIZES_MAX_ENTRIES);
    const payload = {};
    entries.forEach(([p, value]) => {
      payload[p] = { size: value.size, size_bytes: value.size_bytes, at: now };
    });
    window.localStorage.setItem(FOLDER_SIZES_STORAGE_KEY, JSON.stringify(payload));
  } catch { /* quota exceeded or storage disabled: memory cache still works */ }
}

function invalidateFolderSizes() {
  S.folderSizeEpoch += 1;
  S.folderSizes.clear();
  clearPersistedFolderSizes();
  const seen = new Set();
  [...S.files, ...S.allFiles].forEach((item) => {
    if (!item?.path || seen.has(item.path)) return;
    seen.add(item.path);
    if (!item.is_dir) return;
    delete item.size;
    item.size_bytes = 0;
  });
}

function refreshAfterMutation() {
  invalidateFolderSizes();
  loadFiles({ reason: "mutation" });
}

// ── Navigation ──
function applyUrlState() {
  const u = new URL(window.location.href);
  S.path = u.searchParams.get("path") || "";
  S.search = u.searchParams.get("search") || "";
  S.view = ["files", "history", "links", "stats", "trash", "downloads"].includes(u.searchParams.get("view"))
    ? u.searchParams.get("view")
    : "files";
  S.sortKey = ["name", "size", "date", "type", "created"].includes(u.searchParams.get("sort")) ? u.searchParams.get("sort") : "name";
  S.sortDir = u.searchParams.get("direction") === "desc" ? "desc" : "asc";
  S.page = Math.max(1, Number.parseInt(u.searchParams.get("page") || "1", 10) || 1);
  S.viewMode = u.searchParams.get("viewmode") === "grid" ? "grid" : "list";
  S.globalSearch = Boolean(u.searchParams.get("global"));
  const searchInput = $("searchInput");
  if (searchInput) searchInput.value = S.search;
  const globalSearch = $("globalSearch");
  if (globalSearch) globalSearch.checked = S.globalSearch;
}

function rememberScrollPosition() {
  const state = window.history.state;
  if (state && typeof state === "object") {
    window.history.replaceState({ ...state, scrollY: window.scrollY }, "", window.location.href);
  }
}

function navigate(p, { push = true } = {}) {
  clearTimeout(S.searchTimer);
  const changedPath = p !== S.path;
  const changedView = S.view !== "files";
  if (push && (changedPath || changedView)) rememberScrollPosition();
  if (changedPath) S.directoryFingerprint = null;
  S.view = "files"; S.path = p; S.page = 1; S.hasMore = true; S.selected = new Set(); S.selectedItems = new Map(); S.focusedIdx = -1; S.selectionMode = false;
  ["files","history","links","stats","trash","downloads"].forEach(x => { const el = $(x + "View"); if (el) el.hidden = x !== "files"; });
  qsa(".cloud-view-nav .nav-btn").forEach(b => {
    const isActive = b.dataset.nav === "files" || b.dataset.nav === "root";
    b.classList.toggle("active", isActive);
    b.setAttribute("aria-selected", String(isActive));
  });
  $("cloudViewsMenu")?.classList.remove("active");
  const viewLabel = $("cloudViewMoreLabel");
  if (viewLabel) viewLabel.textContent = "Vues";
  updateUrl({ push: push && (changedPath || changedView) });
  renderBreadcrumb();
  loadFiles({ reason: "navigation" });
  stopDownloadsLive();
  stopEvents();
  connectEvents();
}
function updateUrl({ push = false } = {}) {
  const u = new URL(window.location.href);
  if (S.path) u.searchParams.set("path", S.path); else u.searchParams.delete("path");
  u.searchParams.set("view", S.view);
  if (S.viewMode === "grid") u.searchParams.set("viewmode", "grid"); else u.searchParams.delete("viewmode");
  if (S.search) u.searchParams.set("search", S.search); else u.searchParams.delete("search");
  if (S.globalSearch) u.searchParams.set("global", "1"); else u.searchParams.delete("global");
  if (S.sortKey !== "name") u.searchParams.set("sort", S.sortKey); else u.searchParams.delete("sort");
  if (S.sortDir !== "asc") u.searchParams.set("direction", S.sortDir); else u.searchParams.delete("direction");
  if (S.page > 1) u.searchParams.set("page", String(S.page)); else u.searchParams.delete("page");
  const state = { cloud: true, scrollY: push ? 0 : window.scrollY };
  const method = push ? "pushState" : "replaceState";
  window.history[method](state, "", u.toString());
}

// ── Load files ──
function visibleItems() {
  if (!S.showHidden) return S.files.filter(f => !f.name.startsWith("."));
  return S.files;
}

function dropQueuedFileLoad() {
  const queued = S.queuedLoad;
  S.queuedLoad = null;
  queued?.resolve?.();
  if (queued) queued.resolve = null;
}

function queueFileLoad(options = {}) {
  if (typeof options !== "object" || options === null) options = {};
  const request = {
    id: 0,
    path: S.path,
    page: S.page,
    pageSize: S.pageSize,
    search: S.search,
    globalSearch: S.globalSearch,
    reason: options.reason || "refresh",
  };
  const active = S.activeLoad;
  const matchesActive = active
    && active.path === request.path
    && active.page === request.page
    && active.pageSize === request.pageSize
    && active.search === request.search
    && active.globalSearch === request.globalSearch;
  if (matchesActive && !S.queuedLoad && !active.controller?.signal.aborted) {
    return active.promise;
  }
  request.id = ++S.loadSequence;
  S.latestLoadId = request.id;
  if (active) {
    request.promise = new Promise((resolve) => { request.resolve = resolve; });
    dropQueuedFileLoad();
    S.queuedLoad = request;
    if (!active.controller?.signal.aborted) active.controller?.abort();
    return request.promise;
  }
  return runFileLoad(request);
}

function runFileLoad(request) {
  S.activeLoad = request;
  request.controller = new AbortController();
  if (!request.promise) {
    request.promise = new Promise((resolve) => { request.resolve = resolve; });
  }
  S.refreshReason = request.reason;
  setListBusy(true, request.reason);
  if (!S.files.length) renderFileSkeleton();
  void (async () => {
    try {
      const offset = (request.page - 1) * request.pageSize;
      let data;
      if (request.globalSearch && request.search) {
        data = await runBackgroundJob("recursive_search", {
          q: request.search,
          path: request.path,
          offset,
          limit: request.pageSize,
        });
      } else {
        const params = new URLSearchParams({ path: request.path, offset: String(offset), limit: String(request.pageSize) });
        if (request.search) params.set("search", request.search);
        data = await api(au(`/files?${params.toString()}`), { signal: request.controller.signal });
      }
      if (request.id !== S.latestLoadId) return;
      const totalItems = Number(data.total) || (data.items || []).length;
      const totalPages = Math.max(1, Math.ceil(totalItems / request.pageSize));
      if (request.page > totalPages) {
        S.page = totalPages;
        updateUrl();
        queueFileLoad({ reason: "page-correction" });
        return;
      }
      S.diskUsed = data.disk_used || "";
      S.diskTotal = data.disk_total || "";
      S.diskPct = data.disk_percent || 0;
      S.diskAvailable = data.disk_available !== false;
      const items = data.items || [];
      items.forEach((item) => {
        if (S.selected.has(item.path)) S.selectedItems.set(item.path, item);
        if (!item.is_dir) return;
        const remembered = S.folderSizes.get(item.path);
        if (remembered) {
          item.size = remembered.size;
          item.size_bytes = remembered.size_bytes;
        }
      });
      S.files = items;
      S.allFiles = S.files;
      S.totalItems = totalItems;
      S.hasMore = Boolean(data.has_more);
      renderSidebarDisk();
      renderFiles({ preserveMenu: request.reason === "poll" });
    } catch (e) {
      if (request.id === S.latestLoadId) {
        if (!S.files.length) {
          $("fileBody").replaceChildren();
          $("fileGrid")?.replaceChildren();
          $("fileBody").setAttribute("aria-busy", "false");
          $("fileGrid")?.setAttribute("aria-busy", "false");
        }
        showError(e);
      }
    } finally {
      S.activeLoad = null;
      const queued = S.queuedLoad;
      S.queuedLoad = null;
      if (queued && queued.id === S.latestLoadId) runFileLoad(queued);
      else setListBusy(false);
      request.resolve?.();
      request.resolve = null;
    }
  })();
  return request.promise;
}

function loadFiles(options = {}) {
  return queueFileLoad(options);
}

// One bounded page is rendered at a time. Pagination remains the access path
// for every item, while previous page content stays visible during refresh.
function startObserving() {
  stopObserving();
  $("scrollSentinel")?.classList.remove("loading");
}
function stopObserving() { if (S.obs) { S.obs.disconnect(); S.obs = null; } }

// ── Sort & filter ──
function fileTypeLabel(f) {
  if (f.is_dir) return "Dossier";
  const t = fileIcon(f.name, false);
  const labels = { video: "Vidéo", audio: "Audio", image: "Image", pdf: "PDF", archive: "Archive", document: "Document", file: "Fichier" };
  return labels[t] || "Fichier";
}

function getSortedFiltered() {
  let items = visibleItems();
  if (S.search && !S.globalSearch) items = items.filter(f => f.name.toLowerCase().includes(S.search.toLowerCase()));
  const key = S.sortKey, dir = S.sortDir === "asc" ? 1 : -1;
  items = [...items].sort((a, b) => {
    if (a.is_dir !== b.is_dir) return a.is_dir ? -1 : 1;
    if (key === "name") return a.name.localeCompare(b.name, "fr") * dir;
    if (key === "size") return ((a.size_bytes || 0) - (b.size_bytes || 0)) * dir;
    if (key === "date") return ((a.modified || 0) - (b.modified || 0)) * dir;
    if (key === "created") return ((a.created || 0) - (b.created || 0)) * dir;
    if (key === "type") return fileTypeLabel(a).localeCompare(fileTypeLabel(b), "fr") * dir;
    return 0;
  });
  return items;
}

// ── Render ──
function rememberFolderSize(f, d, expectedEpoch = S.folderSizeEpoch) {
  if (expectedEpoch !== S.folderSizeEpoch) return false;
  f.size = d.size;
  f.size_bytes = d.size_bytes;
  S.folderSizes.set(f.path, { size: d.size, size_bytes: d.size_bytes });
  persistFolderSizes();
  return true;
}

function folderSizeCell(f) {
  if (!f.is_dir) {
    const span = document.createElement("span");
    span.textContent = f.size || fmtSize(f.size_bytes);
    return span;
  }
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "size-btn";
  btn.textContent = f.size_bytes ? f.size : "—";
  btn.setAttribute("aria-label", f.size_bytes ? `Taille de ${f.name} : ${f.size}. Recalculer` : `Calculer la taille de ${f.name}`);
  btn.title = "Calculer la taille du dossier";
  btn.addEventListener("click", async () => {
    const item = btn._cloudItem || f;
    const sizeEpoch = S.folderSizeEpoch;
    btn.disabled = true;
    btn.setAttribute("aria-busy", "true");
    btn.textContent = "…";
    try {
      const pp = item.path.split("/").slice(0, -1).join("/");
      const nm = item.path.split("/").pop();
      const result = await runBackgroundJob("folder_sizes", { paths: [item.path] });
      const d = (result.items || []).find(entry => entry.path === item.path);
      if (!d) throw new Error("Dossier introuvable ou taille indisponible.");
      if (rememberFolderSize(item, d, sizeEpoch)) {
        btn.textContent = d.size;
        btn.setAttribute("aria-label", `Taille de ${item.name} : ${d.size}. Recalculer`);
      } else btn.textContent = item.size_bytes ? item.size : "—";
    } catch (e) {
      btn.textContent = item.size_bytes ? item.size : "—";
      toast(describeError(e, "Calcul de la taille impossible."));
    } finally {
      btn.disabled = false;
      btn.removeAttribute("aria-busy");
    }
  });
  return btn;
}

function updateSizeCell(cell, f) {
  let control = cell.firstElementChild;
  if (f.is_dir) {
    if (!control || control.tagName !== "BUTTON") {
      control = folderSizeCell(f);
      cell.replaceChildren(control);
    }
    control._cloudItem = f;
    if (control.getAttribute("aria-busy") !== "true") {
      control.textContent = f.size_bytes ? f.size : "—";
      control.setAttribute("aria-label", f.size_bytes ? `Taille de ${f.name} : ${f.size}. Recalculer` : `Calculer la taille de ${f.name}`);
    }
    return;
  }
  if (!control || control.tagName !== "SPAN") {
    control = document.createElement("span");
    cell.replaceChildren(control);
  }
  control.textContent = f.size || fmtSize(f.size_bytes);
}

async function calcAllFolderSizes() {
  const dirs = S.allFiles.filter(f => f.is_dir);
  if (!dirs.length) { toast("Aucun dossier affiché."); return; }
  const btn = $("btnCalcSizes");
  const sizeEpoch = S.folderSizeEpoch;
  setButtonBusy(btn, true);
  try {
    const d = await runBackgroundJob("folder_sizes", { paths: dirs.map(f => f.path) });
    if (sizeEpoch !== S.folderSizeEpoch) {
      toast("Tailles ignorées : le dossier a changé pendant le calcul.");
      return;
    }
    const byPath = new Map((d.items || []).map(r => [r.path, r]));
    dirs.forEach(f => {
      const r = byPath.get(f.path);
      if (r) rememberFolderSize(f, r);
    });
    renderFiles();
    const ok = (d.items || []).length;
    const failed = Number(d.failed) || 0;
    toast(failed ? `Tailles calculées : ${ok} dossier(s), ${failed} en échec.` : `Tailles de ${ok} dossier(s) calculées.`);
  } catch (e) {
    toast(describeError(e, "Calcul des tailles impossible."));
  } finally {
    setButtonBusy(btn, false);
  }
}

function changePage(delta) {
  const totalPages = Math.max(1, Math.ceil(S.totalItems / S.pageSize));
  S.page = Math.max(1, Math.min(totalPages, S.page + delta));
  updateUrl();
  loadFiles({ reason: "page" });
}

function renderSkeleton(container, variant, count = 3, options = {}) {
  if (!container) return;
  if (window.DashboardDOM?.renderSkeleton) {
    window.DashboardDOM.renderSkeleton(container, variant, count, options);
    return;
  }
  const opts = options && typeof options === "object" ? options : {};
  const total = Math.max(0, Math.floor(Number(count) || 0));
  function line(className = "skeleton-line") {
    const node = document.createElement("span");
    node.className = className;
    return node;
  }
  function nodeFor() {
    if (variant === "metric-card") {
      const node = document.createElement("article");
      node.className = "overview-card metric-card skeleton-card";
      node.setAttribute("aria-hidden", "true");
      node.append(line("skeleton-line skeleton-line--xs"), line(), line());
      return node;
    }
    if (variant === "stat-card") {
      const node = document.createElement("article");
      node.className = "stat panel skeleton-card";
      node.setAttribute("aria-hidden", "true");
      node.append(line(), line());
      return node;
    }
    if (variant === "list-item") {
      const node = document.createElement("article");
      node.className = "list-item skeleton-card";
      node.setAttribute("aria-hidden", "true");
      node.append(line(), line());
      return node;
    }
    if (variant === "row") {
      const row = document.createElement("tr");
      row.className = "skeleton-row";
      row.setAttribute("aria-hidden", "true");
      const cell = document.createElement("td");
      cell.setAttribute("colspan", String(opts.columns || 1));
      cell.append(line());
      row.append(cell);
      return row;
    }
    if (variant === "tile") {
      const node = document.createElement("div");
      node.className = "grid-tile skeleton-tile";
      node.setAttribute("aria-hidden", "true");
      node.append(line());
      return node;
    }
    const node = document.createElement("div");
    node.className = "skeleton skeleton-line";
    node.setAttribute("aria-hidden", "true");
    return node;
  }
  if (typeof container.setAttribute === "function") container.setAttribute("aria-busy", "true");
  const status = document.createElement("span");
  status.className = "sr-only";
  status.setAttribute("role", "status");
  status.textContent = opts.label || "Chargement en cours";
  const nodes = [status];
  for (let index = 0; index < total; index += 1) nodes.push(nodeFor());
  if (typeof container.replaceChildren === "function") {
    container.replaceChildren(...nodes);
  } else {
    container.textContent = "";
    container.append(...nodes);
  }
}

function markContentLoaded(container, options = {}) {
  if (!container) return;
  if (window.DashboardDOM?.markContentLoaded) {
    window.DashboardDOM.markContentLoaded(container, options);
    return;
  }
  const opts = options && typeof options === "object" ? options : {};
  let wasBusy = false;
  try {
    wasBusy = typeof opts.wasBusy === "boolean"
      ? opts.wasBusy
      : (typeof container.getAttribute === "function"
        ? container.getAttribute("aria-busy") === "true"
        : container["aria-busy"] === "true");
  } catch {
    wasBusy = false;
  }
  try {
    if (typeof container.setAttribute === "function") container.setAttribute("aria-busy", "false");
  } catch { /* ignore */ }
  if (!wasBusy) return;
  const targets = opts.children ? Array.from(container.children || []) : [container];
  targets.forEach((target) => {
    try {
      if (target?.classList?.add) target.classList.add("content-in");
    } catch { /* ignore */ }
  });
}

function renderFileSkeleton() {
  $("emptyState").hidden = true;
  $("paginationBar").hidden = true;
  const tableWrap = $("filesView")?.querySelector(".table-wrap");
  const grid = $("fileGrid");
  if (S.viewMode === "grid") {
    if (tableWrap) tableWrap.hidden = true;
    if (grid) grid.hidden = false;
    renderSkeleton(grid, "tile", 8);
  } else {
    if (tableWrap) tableWrap.hidden = false;
    if (grid) grid.hidden = true;
    renderSkeleton($("fileBody"), "row", 5, { columns: 8 });
  }
}

function rangeSelectTo(idx) {
  const items = getSortedFiltered();
  if (S.lastRangeIdx < 0) S.lastRangeIdx = idx;
  const from = Math.min(S.lastRangeIdx, idx);
  const to = Math.max(S.lastRangeIdx, idx);
  S.selectionMode = true;
  for (let i = from; i <= to; i++) {
    const item = items[i];
    if (!item) continue;
    if (!S.selected.has(item.path)) {
      S.selected.add(item.path);
      S.selectedItems.set(item.path, item);
    }
  }
}

function wireRowEvents(tr, _f, _i) {
  tr.addEventListener("contextmenu", (e) => {
    e.preventDefault();
    if (tr.classList.contains("is-busy")) return;
    const f = tr._cloudItem;
    if (!S.selected.has(f.path)) {
      S.selected = new Set([f.path]);
      S.selectedItems = new Map([[f.path, f]]);
      S.selectionMode = true;
      renderFiles();
    }
    openFileActionMenu(f, tr.querySelector(".action-btn"));
  });
  tr.addEventListener("click", (e) => {
    if (tr.classList.contains("is-busy")) return;
    if (e.target.closest("button,a,input,.row-check")) return;
    const f = tr._cloudItem;
    const i = Number(tr.dataset.index);
    if (e.ctrlKey || e.metaKey) { toggleSelect(f); S.lastRangeIdx = i; return; }
    if (e.shiftKey) { rangeSelectTo(i); renderFiles(); renderBulkBar(); return; }
    S.focusedIdx = i;
    if (S.selectionMode) {
      toggleSelect(f);
      return;
    }
    if (f.is_dir) navigate(f.path);
    else openPreview(f, tr);
  });
}

function makeRow(f, i) {
  const tr = document.createElement("tr");
  tr._cloudItem = f;
  tr.dataset.path = f.path;
  tr.dataset.index = String(i);
  if (S.selected.has(f.path)) tr.classList.add("selected");
  if (i === S.focusedIdx) { tr.classList.add("focused"); tr.tabIndex = 0; }

  // Checkbox
  const td0 = document.createElement("td"); td0.className = "col-check";
  const cb = document.createElement("input"); cb.type = "checkbox";
  cb.checked = S.selected.has(f.path);
  cb.setAttribute("aria-label", `Sélectionner ${f.name}`);
  cb.addEventListener("change", () => toggleSelect(tr._cloudItem || f));
  const checkLabel = document.createElement("label");
  checkLabel.className = "row-check";
  checkLabel.append(cb);
  td0.append(checkLabel);

  // Name
  const td1 = document.createElement("td");
  const nc = document.createElement("div"); nc.className = "file-name-cell";
  const ic = document.createElement("span"); ic.className = `file-icon ${f.is_dir ? "folder" : fileIcon(f.name)}`; ic.innerHTML = fileIconSVG(fileIcon(f.name, f.is_dir));
  const nm = document.createElement("button");
  nm.type = "button";
  nm.className = `file-name${f.is_dir ? " dir" : ""}`;
  nm.textContent = f.name;
  nm.title = f.name;
  nm.setAttribute("aria-label", `Ouvrir ${f.name}`);
  nm.addEventListener("click", (e) => {
    e.stopPropagation();
    const item = tr._cloudItem || f;
    if (S.selectionMode) toggleSelect(item);
    else if (item.is_dir) navigate(item.path);
    else openPreview(item, nm);
  });
  nc.append(ic, nm); td1.append(nc);
  nc.classList.add("file-drag-source");
  nc.setAttribute("aria-label", `Déplacer ${f.name}`);

  // Type
  const tdType = document.createElement("td"); tdType.className = "type-cell"; tdType.textContent = fileTypeLabel(f);

  // Size
  const td2 = document.createElement("td"); td2.className = "size-cell"; updateSizeCell(td2, f);

  // Date
  const td3 = document.createElement("td"); td3.className = "date-cell"; td3.textContent = f.modified ? fmtDate(f.modified) : "—";

  // Created
  const tdCreated = document.createElement("td"); tdCreated.className = "created-cell"; tdCreated.textContent = f.created ? fmtDate(f.created) : "—";

  // Fav
  const td4 = document.createElement("td");
  const fb = document.createElement("button"); fb.className = `fav-btn${S.favs.some(x => x.path === f.path) ? " active" : ""}`;
  fb.setAttribute("aria-label", "Favori"); fb.innerHTML = cloudIconSvg("star", { filled: true, size: 14 });
  fb.addEventListener("click", async (e) => { e.stopPropagation(); await toggleFav(tr._cloudItem || f); });
  td4.append(fb);

  // Actions
  const td5 = document.createElement("td"); td5.className = "action-cell";
  const acts = document.createElement("div"); acts.className = "row-actions";
  const more = document.createElement("button"); more.className = "action-btn"; more.type = "button";
  more.setAttribute("aria-haspopup", "menu");
  more.setAttribute("aria-expanded", "false");
  more.setAttribute("aria-label", `Actions pour ${f.name}`);
  more.innerHTML = cloudIconSvg("dots", { size: 18 });
  more.addEventListener("click", (e) => { e.stopPropagation(); openFileActionMenu(tr._cloudItem || f, e.currentTarget); });
  acts.append(more);
  td5.append(acts);

  tr.append(td0, td1, tdType, td2, td3, tdCreated, td4, td5);
  wirePointerDragSource(tr, () => tr._cloudItem || f);
  if (f.is_dir) {
    wirePointerDropTarget(tr, () => (tr._cloudItem || f).path);
    tr.addEventListener("dragover", (e) => {
      if (!hasDesktopFiles(e)) return;
      e.preventDefault();
      e.dataTransfer.dropEffect = "copy";
      tr.classList.add("drop-target");
    });
    tr.addEventListener("dragleave", () => tr.classList.remove("drop-target"));
    tr.addEventListener("drop", (e) => {
      if (!hasDesktopFiles(e)) return;
      e.preventDefault();
      e.stopPropagation();
      tr.classList.remove("drop-target");
      if (e.dataTransfer.files && e.dataTransfer.files.length) startUpload(e.dataTransfer.files, (tr._cloudItem || f).path);
    });
  }
  wireRowEvents(tr, f, i);
  return tr;
}

function updateRow(tr, f, i) {
  tr._cloudItem = f;
  tr.dataset.index = String(i);
  tr.classList.toggle("selected", S.selected.has(f.path));
  tr.classList.toggle("focused", i === S.focusedIdx);
  if (i === S.focusedIdx) tr.tabIndex = 0;
  else tr.removeAttribute("tabindex");
  const checkbox = qs(".col-check input", tr);
  if (checkbox) checkbox.checked = S.selected.has(f.path);
  const icon = qs(".file-icon", tr);
  if (icon) {
    icon.className = `file-icon ${f.is_dir ? "folder" : fileIcon(f.name)}`;
    icon.innerHTML = fileIconSVG(fileIcon(f.name, f.is_dir));
  }
  const name = qs(".file-name", tr);
  if (name) {
    name.textContent = f.name;
    name.title = f.name;
    name.setAttribute("aria-label", `Ouvrir ${f.name}`);
  }
  const type = qs(".type-cell", tr);
  if (type) type.textContent = fileTypeLabel(f);
  updateSizeCell(qs(".size-cell", tr), f);
  const modified = qs(".date-cell", tr);
  if (modified) modified.textContent = f.modified ? fmtDate(f.modified) : "—";
  const created = qs(".created-cell", tr);
  if (created) created.textContent = f.created ? fmtDate(f.created) : "—";
  const fav = qs(".fav-btn", tr);
  fav?.classList.toggle("active", S.favs.some((entry) => entry.path === f.path));
  const action = qs(".action-btn", tr);
  action?.setAttribute("aria-label", `Actions pour ${f.name}`);
}

function makeTile(f, i) {
  const tile = document.createElement("div");
  tile._cloudItem = f;
  tile.className = "grid-tile";
  tile.classList.add("file-drag-source");
  tile.dataset.path = f.path;
  tile.dataset.index = String(i);
  tile.tabIndex = 0;
  if (S.selected.has(f.path)) tile.classList.add("selected");
  const isImg = !f.is_dir && ["jpg","jpeg","png","gif","webp","svg","bmp","ico"].includes((f.name.split(".").pop() || "").toLowerCase());
  const preview = document.createElement("div"); preview.className = "grid-preview";
  if (f.is_dir) {
    preview.innerHTML = `<span class="grid-icon folder">${fileIconSVG("folder")}</span>`;
  } else if (isImg) {
    const img = document.createElement("img");
    img.loading = "lazy";
    img.decoding = "async";
    img.alt = f.name;
    // Thumbnails are downscaled and cached server-side; the full image is only
    // fetched when the user opens the preview.
    img.src = canThumbnail(f.name) ? thumbnailUrl(f) : downloadUrl(f.path);
    img.addEventListener("error", () => { preview.innerHTML = `<span class="grid-icon ${fileIcon(f.name)}">${fileIconSVG(fileIcon(f.name))}</span>`; });
    preview.append(img);
  } else {
    preview.innerHTML = `<span class="grid-icon ${fileIcon(f.name)}">${fileIconSVG(fileIcon(f.name))}</span>`;
  }
  const meta = document.createElement("div"); meta.className = "grid-meta";
  const name = document.createElement("span"); name.className = "grid-name"; name.textContent = f.name; name.title = f.name;
  const sub = document.createElement("span"); sub.className = "grid-sub";
  sub.textContent = f.is_dir ? fileTypeLabel(f) : `${fmtSize(f.size_bytes)} · ${fileTypeLabel(f)}`;
  meta.append(name, sub);
  tile.append(preview, meta);
  tile.addEventListener("click", (e) => {
    if (tile.classList.contains("is-busy")) return;
    const item = tile._cloudItem || f;
    const index = Number(tile.dataset.index);
    if (e.ctrlKey || e.metaKey) { toggleSelect(item); S.lastRangeIdx = index; return; }
    if (e.shiftKey) { rangeSelectTo(index); renderFiles(); renderBulkBar(); return; }
    if (S.selectionMode) toggleSelect(item);
    else if (item.is_dir) navigate(item.path);
    else openPreview(item);
  });
  tile.addEventListener("contextmenu", (e) => {
    e.preventDefault();
    if (tile.classList.contains("is-busy")) return;
    const item = tile._cloudItem || f;
    if (!S.selected.has(item.path)) { S.selected = new Set([item.path]); S.selectedItems = new Map([[item.path, item]]); S.selectionMode = true; renderFiles(); }
    openFileActionMenu(item, tile);
  });
  wirePointerDragSource(tile, () => tile._cloudItem || f);
  if (f.is_dir) {
    wirePointerDropTarget(tile, () => (tile._cloudItem || f).path);
    tile.addEventListener("dragover", (e) => {
      if (!hasDesktopFiles(e)) return;
      e.preventDefault();
      e.dataTransfer.dropEffect = "copy";
      tile.classList.add("drop-target");
    });
    tile.addEventListener("dragleave", () => tile.classList.remove("drop-target"));
    tile.addEventListener("drop", (e) => {
      e.preventDefault();
      e.stopPropagation();
      tile.classList.remove("drop-target");
      if (e.dataTransfer.files && e.dataTransfer.files.length) {
        startUpload(e.dataTransfer.files, (tile._cloudItem || f).path);
      }
    });
  }
  return tile;
}

function updateTile(tile, f, i) {
  tile._cloudItem = f;
  tile.dataset.index = String(i);
  tile.classList.toggle("selected", S.selected.has(f.path));
  const name = qs(".grid-name", tile);
  if (name) { name.textContent = f.name; name.title = f.name; }
  const sub = qs(".grid-sub", tile);
  if (sub) sub.textContent = f.is_dir ? fileTypeLabel(f) : `${fmtSize(f.size_bytes)} · ${fileTypeLabel(f)}`;
}

function reconcileList(container, items, createNode, updateNode) {
  const remaining = new Map();
  [...container.children].forEach((node) => {
    if (node.dataset.path) remaining.set(node.dataset.path, node);
  });
  const ordered = items.map((item, index) => {
    let node = remaining.get(item.path);
    remaining.delete(item.path);
    if (!node) node = createNode(item, index);
    updateNode(node, item, index);
    return node;
  });
  let cursor = container.firstElementChild;
  ordered.forEach((node) => {
    if (node !== cursor) container.insertBefore(node, cursor);
    else cursor = cursor.nextElementSibling;
  });
  const wanted = new Set(ordered);
  [...container.children].forEach((node) => {
    if (!wanted.has(node)) node.remove();
  });
}

function renderFiles(options = {}) {
  const organizeButton = $("btnOrganizeSeries");
  if (organizeButton) {
    const qbitOwned = S.path.split("/").filter(Boolean)[0]?.toLowerCase() === "qbittorrent";
    organizeButton.disabled = qbitOwned;
    organizeButton.title = qbitOwned
      ? "Utilisez “Ranger les contenus” dans Torrent Panel afin de conserver le seeding."
      : "Grouper les séries, ranger les films, jeux et livres et signaler les parasites";
  }
  const all = getSortedFiltered();
  const preserveMenu = options.preserveMenu
    && S.actionMenuTarget
    && S.actionMenuInvoker?.isConnected
    && all.some((item) => item.path === S.actionMenuTarget.path);
  if (!preserveMenu) closeFileActionMenu();
  const totalPages = Math.max(1, Math.ceil(S.totalItems / S.pageSize));
  S.page = Math.min(S.page, totalPages);
  const empty = $("emptyState");
  const sentinel = $("scrollSentinel");
  sentinel.hidden = true;
  const pagBar = $("paginationBar");
  const tableWrap = $("filesView").querySelector(".table-wrap");
  const grid = $("fileGrid");
  $("filesView").classList.toggle("selection-mode", S.selectionMode);
  const selectionButton = $("btnSelectionMode");
  if (selectionButton) {
    selectionButton.setAttribute("aria-pressed", S.selectionMode ? "true" : "false");
    selectionButton.classList.toggle("active", S.selectionMode);
    const label = qs("span", selectionButton);
    if (label) label.textContent = S.selectionMode ? "Terminer" : "Sélectionner";
  }
  const viewToggle = $("btnViewToggle");
  if (viewToggle) viewToggle.setAttribute("aria-pressed", S.viewMode === "grid" ? "true" : "false");
  const hiddenToggle = $("btnHiddenToggle");
  if (hiddenToggle) hiddenToggle.setAttribute("aria-pressed", S.showHidden ? "true" : "false");
  markContentLoaded($("fileBody"));
  markContentLoaded(grid);
  if (all.length === 0) {
    if (tableWrap) tableWrap.hidden = false;
    if (grid) grid.hidden = true;
    $("fileBody").replaceChildren();
    empty.hidden = false;
    qs("p", empty).textContent = S.search ? "Aucun résultat." : "Ce dossier est vide.";
    sentinel.classList.remove("loading"); pagBar.hidden = true; renderBreadcrumb(); renderBulkBar(); return;
  }
  empty.hidden = true;

  if (S.viewMode === "grid") {
    if (tableWrap) tableWrap.hidden = true;
    grid.hidden = false;
    reconcileList(grid, all, makeTile, updateTile);
  } else {
    if (tableWrap) tableWrap.hidden = false;
    grid.hidden = true;
    reconcileList($("fileBody"), all, makeRow, updateRow);
  }

  renderBreadcrumb();
  renderBulkBar();

  // Pagination
  if (S.totalItems > S.pageSize) {
    pagBar.hidden = false;
    $("pageInfo").textContent = `Page ${S.page} / ${totalPages} · ${S.totalItems} élément${S.totalItems > 1 ? "s" : ""}`;
    $("prevPageBtn").disabled = S.page <= 1;
    $("nextPageBtn").disabled = S.page >= totalPages;
  } else {
    pagBar.hidden = true;
  }
}

// ── Drag & drop (déplacer) ──
let dragItems = [];
let pointerDrag = null;
let suppressPointerClickUntil = 0;
const pointerDropGetters = new WeakMap();

function draggedItemsFor(f) {
  const selectedPaths = [...S.selected];
  const items = selectedPaths.includes(f.path) && selectedPaths.length
    ? selectedPaths.map(p => S.selectedItems.get(p) || { path: p, name: p.split("/").pop(), is_dir: false })
    : [f];
  return items.map(i => ({ path: i.path, name: i.name, is_dir: Boolean(i.is_dir) }));
}

function hasDesktopFiles(e) {
  const types = e.dataTransfer?.types ? Array.from(e.dataTransfer.types) : [];
  return types.includes("Files");
}

function wirePointerDragSource(el, itemOrGetter) {
  el.classList.add("file-drag-source");
  el.addEventListener("pointerdown", (e) => {
    if (e.button !== 0 || (e.pointerType && e.pointerType !== "mouse")) return;
    if (el.classList.contains("is-busy")) return;
    if (e.target.closest("input, a, .fav-btn, .action-btn, .size-btn, .row-check")) return;
    const f = typeof itemOrGetter === "function" ? itemOrGetter() : itemOrGetter;
    pointerDrag = {
      pointerId: e.pointerId,
      startX: e.clientX,
      startY: e.clientY,
      x: e.clientX,
      y: e.clientY,
      source: el,
      items: draggedItemsFor(f),
      active: false,
      target: null,
      ghost: null,
      copy: false,
    };
  });
}

function wirePointerDropTarget(el, destPathOrGetter) {
  if (!el) return;
  el.dataset.pointerDrop = "1";
  pointerDropGetters.set(el, typeof destPathOrGetter === "function" ? destPathOrGetter : () => destPathOrGetter);
}

function canPointerDrop(items, destPath) {
  const srcDirs = new Set(items.map(i => i.path.split("/").slice(0, -1).join("/")));
  if (srcDirs.size === 1 && [...srcDirs][0] === destPath) return false;
  return !items.some(i => i.is_dir && (destPath === i.path || destPath.startsWith(i.path + "/")));
}

function setPointerDropTarget(target) {
  if (pointerDrag?.target === target) return;
  pointerDrag?.target?.classList.remove("pointer-drop-active");
  if (pointerDrag) pointerDrag.target = target;
  target?.classList.add("pointer-drop-active");
}

function activatePointerDrag(e) {
  if (!pointerDrag || pointerDrag.active) return;
  pointerDrag.active = true;
  dragItems = pointerDrag.items;
  document.body.classList.add("file-drag-active");
  pointerDrag.source.setAttribute("aria-grabbed", "true");
  qsa("#fileBody tr").forEach(tr => {
    if (dragItems.some(i => i.path === tr.dataset.path)) tr.classList.add("dragging");
  });
  qsa(".grid-tile").forEach(tile => {
    if (dragItems.some(i => i.path === tile.dataset.path)) tile.classList.add("dragging");
  });
  const ghost = document.createElement("div");
  ghost.className = "file-drag-ghost";
  ghost.textContent = dragItems.length === 1 ? dragItems[0].name : `${dragItems.length} éléments`;
  document.body.append(ghost);
  pointerDrag.ghost = ghost;
  window.getSelection()?.removeAllRanges();
  updatePointerDrag(e);
}

function updatePointerDrag(e) {
  if (!pointerDrag?.active) return;
  pointerDrag.x = e.clientX;
  pointerDrag.y = e.clientY;
  pointerDrag.copy = Boolean(e.ctrlKey || e.metaKey);
  pointerDrag.ghost.textContent = pointerDrag.items.length === 1
    ? `${pointerDrag.copy ? "Copier" : "Déplacer"} ${pointerDrag.items[0].name}`
    : `${pointerDrag.copy ? "Copier" : "Déplacer"} ${pointerDrag.items.length} éléments`;
  pointerDrag.ghost.style.transform = `translate3d(${e.clientX + 14}px, ${e.clientY + 14}px, 0)`;
  const candidate = document.elementFromPoint(e.clientX, e.clientY)?.closest("[data-pointer-drop]");
  if (!candidate) { setPointerDropTarget(null); return; }
  const dest = pointerDropGetters.get(candidate)?.();
  setPointerDropTarget(canPointerDrop(pointerDrag.items, dest) ? candidate : null);
}

function clearPointerDrag() {
  pointerDrag?.target?.classList.remove("pointer-drop-active");
  pointerDrag?.ghost?.remove();
  qsa("#fileBody tr.dragging, .grid-tile.dragging").forEach(el => {
    el.classList.remove("dragging");
    el.removeAttribute("aria-grabbed");
  });
  document.body.classList.remove("file-drag-active");
  dragItems = [];
  pointerDrag = null;
}

document.addEventListener("pointermove", (e) => {
  if (!pointerDrag || e.pointerId !== pointerDrag.pointerId) return;
  const distance = Math.hypot(e.clientX - pointerDrag.startX, e.clientY - pointerDrag.startY);
  if (!pointerDrag.active && distance < 6) return;
  e.preventDefault();
  activatePointerDrag(e);
  updatePointerDrag(e);
}, { passive: false });

document.addEventListener("pointerup", (e) => {
  if (!pointerDrag || e.pointerId !== pointerDrag.pointerId) return;
  if (!pointerDrag.active) { pointerDrag = null; return; }
  e.preventDefault();
  const { target, items, copy } = pointerDrag;
  const dest = target ? pointerDropGetters.get(target)?.() : null;
  suppressPointerClickUntil = performance.now() + 500;
  clearPointerDrag();
  if (target && dest !== null && dest !== undefined) {
    if (copy) copyItems(items, dest);
    else moveItemsTo(dest, items);
  }
}, { passive: false });

document.addEventListener("pointercancel", clearPointerDrag);
document.addEventListener("click", (e) => {
  if (performance.now() >= suppressPointerClickUntil) return;
  e.preventDefault();
  e.stopImmediatePropagation();
}, true);

function dropLabel(destPath) {
  return destPath ? destPath.split("/").filter(Boolean).pop() : "Racine";
}

async function moveItemsTo(destPath, items) {
  const label = dropLabel(destPath);
  const names = items.map(i => i.name);
  const srcDirs = new Set(items.map(i => i.path.split("/").slice(0, -1).join("/")));
  if (srcDirs.size === 1 && [...srcDirs][0] === destPath) {
    toast(`« ${names.join(", ")} » est déjà dans « ${label} »`);
    return;
  }
  if (items.some(it => it.is_dir && (destPath === it.path || destPath.startsWith(it.path + "/")))) {
    toast("Impossible de déplacer un dossier dans lui-même");
    return;
  }
  let moved = 0;
  setRowBusy(items, true, "Déplacement…");
  try {
    const fd = new FormData();
    fd.append("dest", destPath);
    let result;
    if (items.length === 1) {
      const item = items[0];
      fd.append("path", item.path.split("/").slice(0, -1).join("/"));
      fd.append("name", item.path.split("/").pop());
      result = await api(au("/files/move"), { method: "POST", body: fd });
    } else {
      fd.append("items", JSON.stringify(items.map(it => ({ path: it.path.split("/").slice(0, -1).join("/"), name: it.path.split("/").pop() }))));
      result = await api(au("/files/move-batch"), { method: "POST", body: fd });
    }
    moved = Number(result.moved) || items.length;
    toast(moved === items.length
      ? (items.length === 1 ? `« ${items[0].name} » déplacé vers « ${label} »` : `${moved} éléments déplacés vers « ${label} »`)
      : `${moved}/${items.length} éléments déplacés`);
  } catch (e) {
    toast(`Déplacement refusé : ${e.message}`);
  } finally {
    setRowBusy(items, false);
  }
  S.selected.clear();
  S.selectedItems.clear();
  setSelectionMode(false);
  refreshAfterMutation();
}

function makeDropTarget(el, destPathOrGetter) {
  if (!el || el.dataset.dropTarget) return;
  el.dataset.dropTarget = "1";
  el.classList.add("drop-crumb");
  wirePointerDropTarget(el, destPathOrGetter);
}

function renderSidebarDisk() {
  const el = $("sidebarDisk");
  if (S.diskAvailable && S.diskTotal && S.diskTotal !== "N/A") {
    el.hidden = false;
    const pct = Math.min(100, Math.max(0, S.diskPct));
    qs(".sidebar-disk-fill", el).style.width = `${pct}%`;
    qs(".sidebar-disk-fill", el).style.background = pct > 90 ? "var(--danger)" : pct > 75 ? "var(--warning)" : "var(--success)";
    qs(".sidebar-disk-text", el).textContent = `${S.diskUsed} / ${S.diskTotal}`;
    window.DashboardDOM?.updateDiskRing({ percent: pct, usedLabel: S.diskUsed, totalLabel: S.diskTotal });
  } else if (S.diskAvailable === false) {
    el.hidden = false;
    qs(".sidebar-disk-fill", el).style.width = "0%";
    qs(".sidebar-disk-text", el).textContent = "Indisponible";
    window.DashboardDOM?.hideDiskRing();
  } else {
    el.hidden = true;
    window.DashboardDOM?.hideDiskRing();
  }
}

function renderBulkBar() {
  const el = $("bulkBar"); const n = S.selected.size;
  const hasClip = S.clipboard.items.length > 0;
  if (n === 0 && !hasClip) { el.hidden = true; return; }
  if (n > 0) S.selectionMode = true;
  el.hidden = false;
  qs("#bulkCount", el).textContent = n > 0 ? `${n} sélectionné${n > 1 ? "s" : ""}` : `Presse-papiers (${S.clipboard.items.length})`;
  $("bulkPaste").hidden = !hasClip;
  const selectedFolder = getSingleSelectedFolder();
  $("bulkShareFolder").hidden = !selectedFolder;
  ["bulkMove", "bulkCopy", "bulkShare", "bulkDelete"].forEach(id => { $(id).hidden = n === 0; });
  const clearBtn = $("bulkClear");
  clearBtn.hidden = false;
  clearBtn.textContent = n > 0 ? "Désélectionner" : "Vider le presse-papiers";
  if (n > 0 && !hasClip) $("bulkCopy").hidden = false;
}

function getSingleSelectedFolder() {
  if (S.selected.size !== 1) return null;
  const selectedPath = [...S.selected][0];
  const selectedItem = S.selectedItems.get(selectedPath);
  if (selectedItem?.is_dir) return selectedItem;
  return [...S.files, ...S.allFiles].find(item => item.path === selectedPath && item.is_dir) || null;
}

function toggleSelect(itemOrPath) {
  S.selectionMode = true;
  const item = typeof itemOrPath === "string" ? null : itemOrPath;
  const path = item?.path || itemOrPath;
  if (S.selected.has(path)) S.selected.delete(path); else S.selected.add(path);
  if (S.selected.has(path) && item) S.selectedItems.set(path, item);
  else S.selectedItems.delete(path);
  renderFiles(); renderBulkBar();
}
function selectAll() {
  S.selectionMode = true;
  const items = getSortedFiltered();
  const files = items.filter(f => !f.is_dir);
  if (S.selected.size === files.length) {
    S.selected.clear();
    S.selectedItems.clear();
  } else {
    files.forEach(f => {
      S.selected.add(f.path);
      S.selectedItems.set(f.path, f);
    });
  }
  renderFiles(); renderBulkBar();
}

function setSelectionMode(enabled) {
  S.selectionMode = enabled;
  if (!enabled) {
    S.selected.clear();
    S.selectedItems.clear();
  }
  renderFiles();
  renderBulkBar();
}

function menuItem(label, icon, action, options = {}) {
  const item = document.createElement(options.href ? "a" : "button");
  if (options.danger) item.classList.add("danger");
  item.setAttribute("role", "menuitem");
  if (options.href) item.href = options.href;
  else item.type = "button";
  if (options.download) item.setAttribute("download", options.download);
  const iconNode = window.DashboardDOM?.iconElement?.(icon);
  if (iconNode) {
    item.append(iconNode);
  } else {
    const fallbackIcon = document.createElement("span");
    fallbackIcon.setAttribute("aria-hidden", "true");
    fallbackIcon.innerHTML = cloudIconSvg(icon, { size: 18 });
    item.append(fallbackIcon);
  }
  const labelNode = document.createElement("span");
  labelNode.textContent = label;
  item.append(labelNode);
  if (options.onIntent) {
    // Fire as soon as the user presses the item: the download then starts from
    // an already warmed mount instead of paying the cold open.
    item.addEventListener("pointerdown", () => options.onIntent());
    item.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") options.onIntent();
    });
  }
  item.addEventListener("click", (event) => {
    if (!options.href) event.preventDefault();
    closeFileActionMenu();
    action?.(event);
  });
  return item;
}

function closeFileActionMenu() {
  const menu = $("fileActionMenu");
  if (!menu) return;
  menu.hidden = true;
  menu.replaceChildren();
  if (S.actionMenuInvoker) S.actionMenuInvoker.setAttribute("aria-expanded", "false");
  S.actionMenuTarget = null;
  S.actionMenuInvoker = null;
}

function openFileActionMenu(file, invoker) {
  const menu = $("fileActionMenu");
  if (!menu) return;
  if (S.actionMenuTarget?.path === file.path) { closeFileActionMenu(); return; }
  closeFileActionMenu();
  S.actionMenuTarget = file;
  S.actionMenuInvoker = invoker;
  invoker.setAttribute("aria-expanded", "true");
  const items = [];
  if (!file.is_dir) {
    items.push(menuItem("Télécharger", "download", null, {
      href: downloadUrl(file.path),
      download: file.name,
      onIntent: () => {
        toast("Préparation du téléchargement…");
        warmDownload(file.path);
      },
    }));
    items.push(menuItem("Aperçu", "preview", () => openPreview(file, invoker)));
    if (isEditableText(file.name)) items.push(menuItem("Modifier", "edit", () => openEditor(file, invoker)));
  }
  items.push(menuItem("Partager", "share", () => openShare(file, invoker)));
  items.push(menuItem("Renommer", "edit", () => openRename(file, invoker)));
  items.push(menuItem("Copier", "copy", () => copyToClipboard([file])));
  items.push(menuItem("Dupliquer", "copy", async () => {
    const src = file.path.split("/").slice(0, -1).join("/");
    await copyItems([file], src);
  }));
  items.push(menuItem("Sélectionner", "check-square", () => toggleSelect(file)));
  items.push(menuItem("Propriétés", "info", () => openProperties(file, invoker)));
  if (file.is_dir) {
    items.push(menuItem("Dossier navigable", "folder-share", () => openShare(file, invoker)));
  }
  items.push(menuItem("Supprimer", "trash", () => openDelete(file, invoker), { danger: true }));
  menu.replaceChildren(...items);
  const rect = invoker.getBoundingClientRect();
  menu.hidden = false;
  const width = Math.min(240, window.innerWidth - 24);
  const bottomInset = window.matchMedia("(max-width: 767px)").matches
    ? (document.body.classList.contains("has-job-status") ? 168 : 84)
    : 12;
  menu.style.width = `${width}px`;
  menu.style.left = `${Math.max(12, Math.min(window.innerWidth - width - 12, rect.right - width))}px`;
  menu.style.top = `${Math.max(12, Math.min(window.innerHeight - bottomInset - menu.offsetHeight, rect.bottom + 8))}px`;
  qs("[role='menuitem']", menu)?.focus();
}

// ── Favorites ──
async function loadFavs() {
  try { const d = await api(au("/favorites")); S.favs = d.items || []; renderFavs(); } catch {}
}
async function toggleFav(f) {
  try {
    const exists = S.favs.some(x => x.path === f.path);
    if (exists) await api(au("/favorites/remove"), { method: "POST", body: new URLSearchParams({ path: f.path }) });
    else await api(au("/favorites/add"), { method: "POST", body: new URLSearchParams({ path: f.path, name: f.name, is_dir: f.is_dir ? "true" : "" }) });
    await loadFavs(); renderFiles();
  } catch (e) { toast(e.message); }
}
function renderFavs() {
  const el = $("favoritesList");
  if (!S.favs.length) { el.innerHTML = '<p class="sidebar-empty">Aucun favori</p>'; return; }
  el.replaceChildren(...S.favs.map(f => {
    const b = document.createElement("button"); b.className = "fav-item";
    const s = document.createElement("span"); s.className = "fav-star"; s.textContent = "★";
    const t = document.createElement("span"); t.textContent = f.name; t.title = f.path;
    b.append(s, t);
    b.addEventListener("click", () => navigate(f.path));
    return b;
  }));
}

// ── Share ──
function openShare(f, trigger) {
  S.shareTarget = f;
  qs("#shareItem", $("shareDialog")).textContent = f.name;
  qs("#shareResult", $("shareDialog")).hidden = true;
  qs("#shareMessage", $("shareDialog")).textContent = "";
  const modeSelect = qs("#shareMode", $("shareDialog"));
  qsa("option", modeSelect).forEach(option => {
    option.disabled = f.is_dir ? option.value === "file" : option.value !== "file";
  });
  modeSelect.value = f.is_dir ? "folder" : "file";
  modeSelect.disabled = !f.is_dir;
  qs("#sharePassword", $("shareDialog")).value = "";
  openDialog($("shareDialog"), trigger);
}
function openShareCurrentFolder(trigger) {
  const cleanPath = (S.path || "").replace(/\/+$/, "");
  const folderName = cleanPath ? cleanPath.split("/").filter(Boolean).pop() : "Racine cloud";
  openShare({ name: folderName, path: cleanPath, is_dir: true }, trigger);
}
$("confirmShareBtn").addEventListener("click", async () => {
  const f = S.shareTarget; if (!f) return;
  const mode = qs("#shareMode", $("shareDialog")).value;
  const expiry = parseInt(qs("#shareExpiry", $("shareDialog")).value) || 7;
  const password = qs("#sharePassword", $("shareDialog")).value;
  const msg = qs("#shareMessage", $("shareDialog")); msg.textContent = "";
  setButtonBusy($("confirmShareBtn"), true);
  try {
    const fd = new URLSearchParams({ path: f.path, expiry_days: String(expiry), password });
    let ep = "/share/file";
    if (f.is_dir && mode === "folder") ep = "/share/folder";
    msg.textContent = "Génération en cours…";
    const r = await api(au(ep), { method: "POST", body: fd });
    qs("#shareUrl", $("shareDialog")).value = shareUrl(r.token);
    qs("#shareResult", $("shareDialog")).hidden = false;
    msg.textContent = "Lien généré avec succès.";
    if (r.qrDataUrl) {
      const c = $("qrCanvas"); const img = new Image();
      img.onload = () => { const ctx = c.getContext("2d"); c.width = img.width; c.height = img.height; ctx.drawImage(img, 0, 0); };
      img.src = r.qrDataUrl;
      qs("#shareQR", $("shareDialog")).hidden = false;
    }
  } catch (e) {
    msg.textContent = "Erreur : " + e.message;
    console.error("Share failed", e);
  } finally {
    setButtonBusy($("confirmShareBtn"), false);
  }
});
$("copyLinkBtn").addEventListener("click", () => {
  const inp = qs("#shareUrl", $("shareDialog")); inp.select(); navigator.clipboard?.writeText(inp.value);
  toast("Lien copié.");
});
$("cancelShareBtn").addEventListener("click", () => { $("shareDialog").close(); S.shareTarget = null; });



// ── Preview ──
function openPreview(f, trigger) {
  const ext = (f.name || "").split(".").pop().toLowerCase();
  const imgExts = ["jpg","jpeg","png","gif","webp","svg","bmp","ico"];
  const vidExts = ["mp4","webm","ogg","mov"];
  const audExts = ["mp3","wav","flac","ogg","m4a","aac"];
  const txtExts = ["txt","md","json","xml","csv","log","ini","cfg","yml","yaml","conf","env","sh","bat","ps1","py","js","ts","css","html","htm","sql","rss","atom"];
  const body = $("previewBody"); const title = $("previewTitle");
  title.textContent = f.name;
  const dlUrl = downloadUrl(f.path);
  body.replaceChildren();
  if (imgExts.includes(ext)) {
    const image = document.createElement("img");
    image.src = dlUrl;
    image.alt = f.name;
    image.loading = "lazy";
    body.append(image);
  } else if (vidExts.includes(ext) || audExts.includes(ext)) {
    const media = document.createElement(vidExts.includes(ext) ? "video" : "audio");
    media.controls = true;
    media.autoplay = true;
    const source = document.createElement("source");
    source.src = dlUrl;
    media.append(source);
    body.append(media);
  } else if (txtExts.includes(ext)) {
    const pre = document.createElement("pre");
    pre.textContent = "Chargement…";
    body.append(pre);
    fetch(dlUrl)
      .then(r => {
        if (!r.ok) throw new Error("Lecture impossible");
        return r.text();
      })
      .then(text => { pre.textContent = text; })
      .catch(() => { pre.textContent = "Impossible de lire le fichier."; });
  } else {
    const message = document.createElement("p");
    message.append("Aperçu non disponible pour ce type de fichier. ");
    const download = document.createElement("a");
    download.href = dlUrl;
    download.download = f.name;
    download.rel = "noopener noreferrer";
    download.textContent = "Télécharger";
    download.addEventListener("pointerdown", () => warmDownload(f.path));
    message.append(download);
    body.append(message);
  }
  openDialog($("previewDialog"), trigger);
}
// ── Dialogs ──
function openRename(f, trigger) { S.renameTarget = f; $("renameInput").value = f.name; qs("#renameMessage", $("renameDialog")).textContent = ""; openDialog($("renameDialog"), trigger); }
function openDelete(f, trigger) {
  S.deleteTarget = f;
  qs("#deleteName", $("deleteDialog")).textContent = f.name;
  $("deletePermanent").checked = false;
  openDialog($("deleteDialog"), trigger);
}

// ── Events ──
$("btnUpload").addEventListener("click", (event) => openDialog($("uploadDialog"), event.currentTarget));
$("btnMkdir").addEventListener("click", (event) => { $("mkdirNameInput").value = ""; qs("#mkdirMessage", $("mkdirDialog")).textContent = ""; openDialog($("mkdirDialog"), event.currentTarget); });
$("btnShareFolder").addEventListener("click", (event) => openShareCurrentFolder(event.currentTarget));
$("btnCalcSizes").addEventListener("click", calcAllFolderSizes);
$("btnSync").addEventListener("click", async () => {
  setButtonBusy($("btnSync"), true);
  try { await api(au("/files/refresh"), { method: "POST" }); invalidateFolderSizes(); toast("Cache actualisé."); loadFiles({ reason: "manual" }); } catch (e) { showError(e); }
  finally { setButtonBusy($("btnSync"), false); }
});

$("headerSyncButton")?.addEventListener("click", () => {
  $("btnSync").click();
});

// ── Ranger les contenus ──
$("btnOrganizeSeries").addEventListener("click", async (event) => {
  const btn = event.currentTarget;
  const msg = qs("#organizeMessage", $("organizeDialog"));
  msg.textContent = "";
  resetOrganizeProgress();
  setButtonBusy(btn, true);
  try {
    const d = await runBackgroundJob("organize_preview", { path: S.path });
    renderOrganizePreview(d);
    openDialog($("organizeDialog"), btn);
  } catch (e) {
    msg.textContent = e.message;
  } finally {
    setButtonBusy(btn, false);
  }
});

function organizeRowCell(source, isDir) {
  const ic = document.createElement("span");
  ic.className = `file-icon ${isDir ? "folder" : fileIcon(source, false)}`;
  ic.innerHTML = fileIconSVG(fileIcon(source, isDir));
  const from = document.createElement("span");
  from.className = "organize-from";
  from.textContent = source;
  from.title = source;
  const arrow = document.createElement("span");
  arrow.className = "organize-arrow";
  arrow.setAttribute("aria-hidden", "true");
  arrow.textContent = "→";
  const to = document.createElement("span");
  to.className = "organize-to";
  to.textContent = "";
  const li = document.createElement("li");
  li.append(ic, from, arrow, to);
  return { li, to };
}

function organizeSection(title, items, renderRow) {
  const sec = document.createElement("div");
  sec.className = "organize-section";
  sec.setAttribute("role", "listitem");
  const head = document.createElement("div");
  head.className = "organize-section-head";
  const label = document.createElement("span");
  label.className = "organize-section-title";
  label.textContent = title;
  const count = document.createElement("span");
  count.className = "organize-section-count";
  count.textContent = String(items.length);
  head.append(label, count);
  const ul = document.createElement("ul");
  ul.className = "organize-section-items";
  items.forEach((item) => {
    const row = renderRow(item);
    if (row) ul.append(row);
  });
  sec.append(head, ul);
  return sec;
}

function organizeReadyMediaRow(item) {
  const { li, to } = organizeRowCell(item.name, item.is_dir);
  to.textContent = item.target;
  to.title = item.target;
  return li;
}

function renderOrganizePreview(d) {
  const series = d.series || [];
  const movies = d.movies || [];
  const games = d.games || [];
  const books = d.books || [];
  const readyGames = games.filter((item) => item.status === "ready");
  const readyBooks = books.filter((item) => item.status === "ready");
  const parasites = d.parasites || [];
  const duplicates = d.duplicates || [];
  const conflicts = d.conflicts || [];
  const totals = d.totals || {};
  const summary = $("organizeSummary");
  const sections = $("organizeSections");
  const confirmBtn = $("confirmOrganizeBtn");
  const message = qs("#organizeMessage", $("organizeDialog"));
  sections.replaceChildren();
  const parts = [];
  if (series.length) parts.push(`${series.length} série${series.length > 1 ? "s" : ""}`);
  if (movies.length) parts.push(`${movies.length} film${movies.length > 1 ? "s" : ""}`);
  if (readyGames.length) parts.push(`${readyGames.length} jeu${readyGames.length > 1 ? "x" : ""}`);
  if (readyBooks.length) parts.push(`${readyBooks.length} livre${readyBooks.length > 1 ? "s" : ""}`);
  if (parasites.length) parts.push(`${parasites.length} parasite${parasites.length > 1 ? "s" : ""}`);
  if (duplicates.length) parts.push(`${duplicates.length} doublon${duplicates.length > 1 ? "s" : ""}`);
  if (conflicts.length) parts.push(`${conflicts.length} conflit${conflicts.length > 1 ? "s" : ""}`);
  const inferredReady = series.some((group) => (group.items || []).length)
    || movies.length > 0
    || [...readyGames, ...readyBooks].length > 0;
  const canApply = typeof d.canApply === "boolean" ? d.canApply : inferredReady;
  confirmBtn.disabled = !canApply;
  confirmBtn.title = canApply
    ? "Ranger uniquement les éléments prêts"
    : "Résoudre les conflits avant de lancer le rangement";
  if (!parts.length) {
    summary.textContent = "Aucun contenu détecté dans ce dossier.";
    message.textContent = "";
    return;
  }
  summary.textContent = parts.join(" · ");
  message.textContent = canApply && conflicts.length
    ? "Les éléments en conflit resteront en place tant que leur destination existe."
    : (!canApply ? "Aucun élément ne peut être rangé. Résolvez les conflits indiqués puis relancez l’analyse." : "");

  if (series.length) {
    const sec = organizeSection("Séries", series, (g) => {
      const block = document.createElement("li");
      block.className = "organize-group-block";
      const ghead = document.createElement("div");
      ghead.className = "organize-group-head";
      const name = document.createElement("span");
      name.className = "organize-group-name";
      name.textContent = g.name;
      name.title = g.name;
      const badge = document.createElement("span");
      badge.className = "organize-group-badge";
      badge.textContent = g.folder_exists ? "fusion" : "création";
      ghead.append(name, badge);
      const sub = document.createElement("ul");
      sub.className = "organize-group-items";
      (g.items || []).forEach(entry => {
        const { li, to } = organizeRowCell(entry.name, entry.is_dir);
        to.textContent = entry.target;
        to.title = entry.target;
        sub.append(li);
      });
      block.append(ghead, sub);
      return block;
    });
    qs(".organize-section-count", sec).textContent = String(totals.series_items ?? series.length);
    sections.append(sec);
  }

  if (movies.length) {
    sections.append(organizeSection("Films", movies, (m) => {
      const { li, to } = organizeRowCell(m.name, m.is_dir);
      to.textContent = m.target;
      to.title = m.target;
      return li;
    }));
  }

  if (readyGames.length) {
    sections.append(organizeSection("Jeux", readyGames, organizeReadyMediaRow));
  }

  if (readyBooks.length) {
    sections.append(organizeSection("Livres", readyBooks, organizeReadyMediaRow));
  }

  if (parasites.length) {
    sections.append(organizeSection("Parasites signalés", parasites, (p) => {
      const { li, to } = organizeRowCell(p.path, false);
      li.classList.add("organize-parasite");
      to.classList.add("organize-note");
      to.textContent = `signalé (${p.reason}), non supprimé`;
      to.title = p.path;
      return li;
    }));
  }

  if (duplicates.length) {
    sections.append(organizeSection("Doublons détectés", duplicates, (duplicate) => {
      const { li, to } = organizeRowCell(duplicate.file, false);
      li.classList.add("organize-duplicate");
      to.classList.add("organize-note");
      to.textContent = `${duplicate.status} → ${duplicate.target}`;
      to.title = duplicate.target;
      return li;
    }));
  }

  if (conflicts.length) {
    sections.append(organizeSection("Conflits à résoudre", conflicts, (conflict) => {
      const { li, to } = organizeRowCell(conflict.source || conflict.target || "Élément", false);
      const detail = [conflict.message, conflict.recovery].filter(Boolean).join(" ");
      li.classList.add("organize-conflict");
      to.classList.add("organize-note");
      to.textContent = detail || `Destination existante : ${conflict.target || "inconnue"}`;
      to.title = detail;
      return li;
    }));
  }
}

function resetOrganizeProgress() {
  const panel = $("organizeProgress");
  if (!panel) return;
  panel.hidden = true;
  panel.removeAttribute("data-state");
  const bar = $("organizeProgressBar");
  if (bar) {
    bar.max = 1;
    bar.value = 0;
    bar.removeAttribute("aria-valuetext");
  }
  if ($("organizeProgressLabel")) $("organizeProgressLabel").textContent = "Rangement en cours…";
  if ($("organizeProgressCount")) $("organizeProgressCount").textContent = "0 / 0";
  if ($("organizeProgressDetail")) $("organizeProgressDetail").textContent = "";
}

function renderOrganizeProgress(job) {
  const panel = $("organizeProgress");
  if (!panel || !job) return;
  panel.hidden = false;
  const data = job.data && typeof job.data === "object" ? job.data : {};
  const ratio = jobRatio(job);
  const failed = job.status === "failed" || job.status === "interrupted";
  panel.dataset.state = failed ? "error" : (job.status === "completed" ? "done" : "running");
  const label = $("organizeProgressLabel");
  const count = $("organizeProgressCount");
  const detail = $("organizeProgressDetail");
  const bar = $("organizeProgressBar");
  const category = ORGANIZE_CATEGORY_LABELS[data.category] || "";
  const itemName = typeof data.name === "string" ? data.name : "";
  if (label) {
    if (failed) label.textContent = "Rangement interrompu";
    else if (job.status === "completed") label.textContent = "Rangement terminé";
    else label.textContent = job.message || (data.phase === "scanning" ? "Analyse du dossier…" : "Rangement en cours…");
  }
  if (count) {
    if (ratio) count.textContent = `${ratio.current} / ${ratio.total} · ${ratio.percent} %`;
    else if (job.status === "completed") count.textContent = "Terminé";
    else count.textContent = data.phase === "scanning" ? "Analyse…" : "En cours…";
  }
  if (detail) {
    if (failed) {
      detail.textContent = job.error?.message || job.message || "Le rangement n’a pas pu aboutir.";
    } else if (itemName && !["completed", "failed", "interrupted"].includes(job.status)) {
      detail.textContent = `${category ? `${category} · ` : ""}${itemName}`;
    } else if (job.status === "completed") {
      detail.textContent = "Les éléments prêts ont été rangés.";
    } else {
      detail.textContent = job.message || "";
    }
  }
  setProgressElement(bar, ratio);
  if (bar && !ratio && (job.status === "completed" || failed)) {
    bar.max = 1;
    bar.value = 1;
  }
}

$("organizeForm").addEventListener("submit", (e) => { e.preventDefault(); $("confirmOrganizeBtn").click(); });
$("cancelOrganizeBtn").addEventListener("click", () => $("organizeDialog").close());
$("confirmOrganizeBtn").addEventListener("click", async () => {
  const btn = $("confirmOrganizeBtn");
  const cancelBtn = $("cancelOrganizeBtn");
  resetOrganizeProgress();
  const panel = $("organizeProgress");
  if (panel) {
    panel.hidden = false;
    panel.dataset.state = "running";
  }
  if ($("organizeProgressLabel")) $("organizeProgressLabel").textContent = "Préparation du rangement…";
  if ($("organizeProgressCount")) $("organizeProgressCount").textContent = "En cours…";
  setButtonBusy(btn, true);
  if (cancelBtn) cancelBtn.textContent = "Continuer en arrière-plan";
  try {
    const r = await runBackgroundJob("organize_apply", { path: S.path }, renderOrganizeProgress);
    $("organizeDialog").close();
    const sc = Number(r.series_count) || 0;
    const sm = Number(r.series_moved) || 0;
    const mm = Number(r.movies_moved) || 0;
    const gm = Number(r.games_moved) || 0;
    const bm = Number(r.books_moved) || 0;
    const parts = [];
    if (sm) parts.push(`${sm} saison${sm > 1 ? "s" : ""}`);
    if (mm) parts.push(`${mm} film${mm > 1 ? "s" : ""}`);
    if (gm) parts.push(`${gm} jeu${gm > 1 ? "x" : ""}`);
    if (bm) parts.push(`${bm} livre${bm > 1 ? "s" : ""}`);
    const moved = sm + mm + gm + bm;
    toast(parts.length
      ? `${parts.join(" et ")} rangé${moved > 1 ? "s" : ""}${sc ? ` dans ${sc} série${sc > 1 ? "s" : ""}` : ""}.`
      : "Rien à ranger.");
    if (r.errors && r.errors.length) toast(`Non déplacé${r.errors.length > 1 ? "s" : ""} : ${r.errors.slice(0, 2).join(" · ")}`);
    refreshAfterMutation();
  } catch (e) {
    qs("#organizeMessage", $("organizeDialog")).textContent = e.message;
    if (panel) panel.dataset.state = "error";
    if ($("organizeProgressLabel")) $("organizeProgressLabel").textContent = "Rangement interrompu";
    if ($("organizeProgressDetail")) $("organizeProgressDetail").textContent = e.message;
    toast(e.message);
  } finally {
    setButtonBusy(btn, false);
    if (cancelBtn) cancelBtn.textContent = "Annuler";
  }
});

// ── Import Gofile ──
const GOFILE_STATE = { jobId: "", stagingPath: "" };

function parseGofileLink(value) {
  const raw = String(value || "").trim();
  if (!raw) return null;
  const candidate = raw.includes("://") ? raw : `https://${raw}`;
  let url;
  try { url = new URL(candidate); } catch { return null; }
  if (url.protocol !== "https:") return null;
  const host = url.hostname.toLowerCase();
  if (host !== "gofile.io" && host !== "www.gofile.io") return null;
  const parts = url.pathname.split("/").filter(Boolean);
  if (parts.length !== 2 || !["d", "download"].includes(parts[0])) return null;
  if (!/^[A-Za-z0-9_-]{4,64}$/.test(parts[1])) return null;
  return parts[1];
}

function resetGofileDialog() {
  GOFILE_STATE.jobId = "";
  GOFILE_STATE.stagingPath = "";
  $("gofileUrl").disabled = false;
  $("gofilePassword").disabled = false;
  $("gofileMessage").textContent = "";
  $("gofileProgress").hidden = true;
  $("gofileProgress").removeAttribute("data-state");
  $("gofileOpenBtn").hidden = true;
  $("gofileAbortBtn").hidden = true;
  $("confirmGofileBtn").hidden = false;
  setButtonBusy($("confirmGofileBtn"), false);
  setButtonBusy($("gofileAbortBtn"), false);
  $("cancelGofileBtn").textContent = "Fermer";
}

function renderGofileProgress(job) {
  const panel = $("gofileProgress");
  const bar = $("gofileProgressBar");
  const ratio = jobRatio(job);
  const failed = job.status === "failed" || job.status === "interrupted";
  panel.hidden = false;
  panel.dataset.state = failed ? "error" : (job.status === "completed" ? "done" : "running");
  $("gofileProgressLabel").textContent = job.message || "Import Gofile en cours…";
  const data = job.data || {};
  if (ratio) $("gofileProgressCount").textContent = `${fmtSize(ratio.current)} / ${fmtSize(ratio.total)} · ${ratio.percent} %`;
  else if (data.phase === "resolving") $("gofileProgressCount").textContent = "Analyse du lien…";
  else $("gofileProgressCount").textContent = "En cours…";
  const detail = data.phase === "downloading"
    ? `${data.file || ""}${data.totalBytes ? ` · ${fmtSize(data.doneBytes || 0)} / ${fmtSize(data.totalBytes)}` : ""}`
    : (data.phase === "organizing" && data.name ? data.name : "");
  $("gofileProgressDetail").textContent = detail;
  setProgressElement(bar, ratio);
  if (bar && !ratio && job.status === "completed") { bar.max = 1; bar.value = 1; }
}

function renderGofileResult(result) {
  const panel = $("gofileProgress");
  const bar = $("gofileProgressBar");
  const message = $("gofileMessage");
  const organized = result.outcome === "organized";
  panel.hidden = false;
  panel.dataset.state = organized ? "done" : "idle";
  $("gofileProgressLabel").textContent = organized ? "Import terminé" : "Téléchargé, à vérifier";
  $("gofileProgressCount").textContent = fmtSize(result.bytes || 0);
  $("gofileProgressDetail").textContent = "";
  if (bar) { bar.max = 1; bar.value = 1; bar.setAttribute("aria-valuetext", "Terminé"); }
  $("gofileAbortBtn").hidden = true;
  $("gofileUrl").disabled = false;
  $("gofilePassword").disabled = false;
  $("confirmGofileBtn").hidden = false;
  setButtonBusy($("confirmGofileBtn"), false);
  $("cancelGofileBtn").textContent = "Fermer";
  message.textContent = result.message || "";
  GOFILE_STATE.jobId = "";
  GOFILE_STATE.stagingPath = organized ? "" : (result.stagingPath || "");
  $("gofileOpenBtn").hidden = !GOFILE_STATE.stagingPath;
  toast(result.message || (organized ? "Contenu Gofile rangé." : "Contenu Gofile à vérifier."));
  if (organized) $("gofileDialog").close();
  refreshAfterMutation();
}

if ($("btnGofile")) {
  if (CFG.gofileEnabled === false) $("btnGofile").hidden = true;
  $("btnGofile").addEventListener("click", (event) => {
    resetGofileDialog();
    $("gofileUrl").value = "";
    $("gofilePassword").value = "";
    openDialog($("gofileDialog"), event.currentTarget);
    $("gofileUrl").focus();
  });
  $("cancelGofileBtn").addEventListener("click", () => $("gofileDialog").close());
  $("gofileOpenBtn").addEventListener("click", () => {
    const target = GOFILE_STATE.stagingPath;
    $("gofileDialog").close();
    if (target) navigate(target);
  });
  $("gofileForm").addEventListener("submit", (e) => { e.preventDefault(); $("confirmGofileBtn").click(); });
  $("gofileAbortBtn").addEventListener("click", async () => {
    if (!GOFILE_STATE.jobId) return;
    setButtonBusy($("gofileAbortBtn"), true);
    try { await api(au(`/jobs/${encodeURIComponent(GOFILE_STATE.jobId)}/cancel`), { method: "POST" }); }
    catch (e) { toast(describeError(e, "Annulation impossible.")); setButtonBusy($("gofileAbortBtn"), false); }
  });
  $("confirmGofileBtn").addEventListener("click", async () => {
    const urlInput = $("gofileUrl");
    const passwordInput = $("gofilePassword");
    const message = $("gofileMessage");
    const url = urlInput.value.trim();
    if (!parseGofileLink(url)) {
      message.textContent = "Lien Gofile invalide. Coller un lien https://gofile.io/d/…";
      urlInput.focus();
      return;
    }
    resetGofileDialog();
    const panel = $("gofileProgress");
    panel.hidden = false;
    panel.dataset.state = "running";
    $("gofileProgressLabel").textContent = "Résolution du lien Gofile…";
    $("gofileProgressCount").textContent = "Analyse du lien…";
    $("gofileProgressDetail").textContent = "";
    setProgressElement($("gofileProgressBar"), null);
    urlInput.disabled = true;
    passwordInput.disabled = true;
    $("confirmGofileBtn").hidden = true;
    $("gofileAbortBtn").hidden = false;
    $("cancelGofileBtn").textContent = "Continuer en arrière-plan";
    try {
      const response = await api(au("/jobs"), {
        method: "POST",
        body: JSON.stringify({ type: "gofile_import", params: { url, password: passwordInput.value } }),
        retry: false,
        timeout: 15000,
      });
      GOFILE_STATE.jobId = response.job.id;
      loadDownloads({ silent: true });
      const result = await trackJob(response.job, renderGofileProgress);
      renderGofileResult(result);
      loadDownloads({ silent: true });
    } catch (e) {
      const interrupted = e.code === "job_interrupted" || e.code === "gofile_cancelled";
      GOFILE_STATE.jobId = "";
      const failedPanel = $("gofileProgress");
      failedPanel.hidden = false;
      failedPanel.dataset.state = "error";
      $("gofileProgressLabel").textContent = interrupted ? "Téléchargement annulé" : "Import impossible";
      $("gofileProgressCount").textContent = "";
      $("gofileProgressDetail").textContent = "";
      $("gofileAbortBtn").hidden = true;
      $("gofileAbortBtn").disabled = false;
      $("gofileAbortBtn").classList.remove("is-loading");
      $("gofileUrl").disabled = false;
      $("gofilePassword").disabled = false;
      $("confirmGofileBtn").hidden = false;
      setButtonBusy($("confirmGofileBtn"), false);
      $("cancelGofileBtn").textContent = "Fermer";
      message.textContent = interrupted ? "Import Gofile annulé." : e.message;
      toast(interrupted ? "Import Gofile annulé." : describeError(e, "Import Gofile impossible."));
      loadDownloads({ silent: true });
    }
  });
}

// ── Lien direct HTTP ──
const DIRECT_STATE = { jobId: "", stagingPath: "" };

function parseDirectLink(value) {
  const raw = String(value || "").trim();
  if (!raw || raw.length > 4096) return null;
  let url;
  try { url = new URL(raw); } catch { return null; }
  if (!["http:", "https:"].includes(url.protocol) || !url.hostname) return null;
  if (url.username || url.password) return null;
  return raw;
}

function resetDirectDialog() {
  DIRECT_STATE.jobId = "";
  DIRECT_STATE.stagingPath = "";
  $("directUrl").disabled = false;
  $("directMessage").textContent = "";
  $("directProgress").hidden = true;
  $("directProgress").removeAttribute("data-state");
  $("directOpenBtn").hidden = true;
  $("directAbortBtn").hidden = true;
  $("confirmDirectBtn").hidden = false;
  setButtonBusy($("confirmDirectBtn"), false);
  setButtonBusy($("directAbortBtn"), false);
  $("cancelDirectBtn").textContent = "Fermer";
}

function renderDirectProgress(job) {
  const panel = $("directProgress");
  const bar = $("directProgressBar");
  const ratio = jobRatio(job);
  const failed = job.status === "failed" || job.status === "interrupted";
  panel.hidden = false;
  panel.dataset.state = failed ? "error" : (job.status === "completed" ? "done" : "running");
  $("directProgressLabel").textContent = job.message || "Téléchargement direct en cours…";
  const data = job.data || {};
  if (ratio) $("directProgressCount").textContent = `${fmtSize(ratio.current)} / ${fmtSize(ratio.total)} · ${ratio.percent} %`;
  else if (data.phase === "resolving") $("directProgressCount").textContent = "Analyse du lien…";
  else $("directProgressCount").textContent = "En cours…";
  const detail = data.phase === "downloading"
    ? `${data.file || ""}${data.totalBytes ? ` · ${fmtSize(data.doneBytes || 0)} / ${fmtSize(data.totalBytes)}` : ""}`
    : (data.phase === "assembling" && data.file ? `Assemblage de ${data.file}…` : (data.phase === "organizing" && data.name ? data.name : ""));
  $("directProgressDetail").textContent = detail;
  setProgressElement(bar, ratio);
  if (bar && !ratio && job.status === "completed") { bar.max = 1; bar.value = 1; }
}

function renderDirectResult(result) {
  const panel = $("directProgress");
  const bar = $("directProgressBar");
  const message = $("directMessage");
  const organized = result.outcome === "organized";
  panel.hidden = false;
  panel.dataset.state = organized ? "done" : "idle";
  $("directProgressLabel").textContent = organized ? "Import terminé" : "Téléchargé, à vérifier";
  $("directProgressCount").textContent = fmtSize(result.bytes || 0);
  $("directProgressDetail").textContent = "";
  if (bar) { bar.max = 1; bar.value = 1; bar.setAttribute("aria-valuetext", "Terminé"); }
  $("directAbortBtn").hidden = true;
  $("directUrl").disabled = false;
  $("confirmDirectBtn").hidden = false;
  setButtonBusy($("confirmDirectBtn"), false);
  $("cancelDirectBtn").textContent = "Fermer";
  message.textContent = result.message || "";
  DIRECT_STATE.jobId = "";
  DIRECT_STATE.stagingPath = organized ? "" : (result.stagingPath || "");
  $("directOpenBtn").hidden = !DIRECT_STATE.stagingPath;
  toast(result.message || (organized ? "Contenu direct rangé." : "Contenu direct à vérifier."));
  if (organized) $("directDialog").close();
  refreshAfterMutation();
}

if ($("btnDirect")) {
  if (CFG.directEnabled === false) $("btnDirect").hidden = true;
  $("btnDirect").addEventListener("click", (event) => {
    resetDirectDialog();
    $("directUrl").value = "";
    openDialog($("directDialog"), event.currentTarget);
    $("directUrl").focus();
  });
  $("cancelDirectBtn").addEventListener("click", () => $("directDialog").close());
  $("directOpenBtn").addEventListener("click", () => {
    const target = DIRECT_STATE.stagingPath;
    $("directDialog").close();
    if (target) navigate(target);
  });
  $("directForm").addEventListener("submit", (e) => { e.preventDefault(); $("confirmDirectBtn").click(); });
  $("directAbortBtn").addEventListener("click", async () => {
    if (!DIRECT_STATE.jobId) return;
    setButtonBusy($("directAbortBtn"), true);
    try { await api(au(`/jobs/${encodeURIComponent(DIRECT_STATE.jobId)}/cancel`), { method: "POST" }); }
    catch (e) { toast(describeError(e, "Annulation impossible.")); setButtonBusy($("directAbortBtn"), false); }
  });
  $("confirmDirectBtn").addEventListener("click", async () => {
    const urlInput = $("directUrl");
    const message = $("directMessage");
    const url = urlInput.value.trim();
    if (!parseDirectLink(url)) {
      message.textContent = "Lien direct invalide. Coller une URL http(s) publique.";
      urlInput.focus();
      return;
    }
    resetDirectDialog();
    const panel = $("directProgress");
    panel.hidden = false;
    panel.dataset.state = "running";
    $("directProgressLabel").textContent = "Analyse du lien direct…";
    $("directProgressCount").textContent = "Analyse du lien…";
    $("directProgressDetail").textContent = "";
    setProgressElement($("directProgressBar"), null);
    urlInput.disabled = true;
    $("confirmDirectBtn").hidden = true;
    $("directAbortBtn").hidden = false;
    $("cancelDirectBtn").textContent = "Continuer en arrière-plan";
    try {
      const response = await api(au("/jobs"), {
        method: "POST",
        body: JSON.stringify({ type: "direct_import", params: { url } }),
        retry: false,
        timeout: 15000,
      });
      DIRECT_STATE.jobId = response.job.id;
      loadDownloads({ silent: true });
      const result = await trackJob(response.job, renderDirectProgress);
      renderDirectResult(result);
      loadDownloads({ silent: true });
    } catch (e) {
      const interrupted = e.code === "job_interrupted" || e.code === "download_cancelled" || e.code === "gofile_cancelled";
      DIRECT_STATE.jobId = "";
      const failedPanel = $("directProgress");
      failedPanel.hidden = false;
      failedPanel.dataset.state = "error";
      $("directProgressLabel").textContent = interrupted ? "Téléchargement annulé" : "Import impossible";
      $("directProgressCount").textContent = "";
      $("directProgressDetail").textContent = "";
      $("directAbortBtn").hidden = true;
      $("directAbortBtn").disabled = false;
      $("directAbortBtn").classList.remove("is-loading");
      $("directUrl").disabled = false;
      $("confirmDirectBtn").hidden = false;
      setButtonBusy($("confirmDirectBtn"), false);
      $("cancelDirectBtn").textContent = "Fermer";
      message.textContent = interrupted ? "Téléchargement direct annulé." : e.message;
      toast(interrupted ? "Téléchargement direct annulé." : describeError(e, "Import direct impossible."));
      loadDownloads({ silent: true });
    }
  });
}

// ── Gestionnaire de téléchargements Gofile ──
const DOWNLOAD_ACTIVE_STATUSES = new Set(["queued", "running", "pausing", "cancelling"]);
const DOWNLOAD_VISIBLE_ACTIVE_STATUSES = new Set(["queued", "running", "pausing", "cancelling", "paused"]);
const DOWNLOAD_RESUMABLE_STATUSES = new Set(["paused", "failed", "interrupted", "cancelled"]);
const DOWNLOAD_STATUS_LABELS = {
  queued: "En attente",
  resolving: "Analyse du lien",
  downloading: "Téléchargement",
  assembling: "Assemblage",
  organizing: "Rangement",
  pausing: "Mise en pause…",
  cancelling: "Annulation…",
  paused: "En pause",
  completed: "Terminé",
  failed: "Échec",
  interrupted: "Interrompu",
  cancelled: "Annulé",
};

function downloadStatusKey(d) {
  if (!d) return "queued";
  if (d.status === "running") return d.phase || "downloading";
  return d.status || "queued";
}

function downloadStatusLabel(d) {
  return DOWNLOAD_STATUS_LABELS[downloadStatusKey(d)] || d.status || "Téléchargement";
}

function downloadState(d) {
  if (!d) return "running";
  if (d.status === "running") return "running";
  if (d.status === "paused") return "paused";
  if (d.status === "completed") return "done";
  if (["failed", "interrupted", "cancelled"].includes(d.status)) return "error";
  return "running";
}

function fmtSpeed(bytesPerSecond) {
  const value = Number(bytesPerSecond);
  if (!Number.isFinite(value) || value <= 0) return "0 o/s";
  return `${fmtSize(value)}/s`;
}

function fmtDuration(seconds) {
  const total = Math.max(0, Math.round(Number(seconds) || 0));
  if (total < 60) return `${total} s`;
  const minutes = Math.floor(total / 60);
  const rest = total % 60;
  if (minutes < 60) return rest ? `${minutes} min ${rest} s` : `${minutes} min`;
  const hours = Math.floor(minutes / 60);
  const mins = minutes % 60;
  if (hours < 24) return mins ? `${hours} h ${mins} min` : `${hours} h`;
  return `${Math.floor(hours / 24)} j ${hours % 24} h`;
}

function fmtEta(seconds) {
  const value = Number(seconds);
  if (!Number.isFinite(value) || value <= 0) return "—";
  return fmtDuration(value);
}

function fmtElapsed(download) {
  const start = Date.parse(download?.startedAt || download?.createdAt || "");
  if (!Number.isFinite(start)) return "—";
  const finished = download?.finishedAt ? Date.parse(download.finishedAt) : NaN;
  const end = Number.isFinite(finished) ? finished : Date.now();
  return fmtDuration(Math.max(0, (end - start) / 1000));
}

function createDownloadSparkline(values) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("class", "download-sparkline");
  svg.setAttribute("viewBox", "0 0 120 28");
  svg.setAttribute("preserveAspectRatio", "none");
  svg.setAttribute("aria-hidden", "true");
  const samples = (Array.isArray(values) ? values : [])
    .map((value) => Number(value))
    .filter((value) => Number.isFinite(value) && value >= 0);
  if (!samples.length) samples.push(0);
  const max = Math.max(...samples, 1);
  const points = samples.map((value, index) => {
    const x = samples.length === 1 ? 60 : (index / (samples.length - 1)) * 120;
    const y = 26 - Math.min(1, value / max) * 22;
    return `${x.toFixed(1)},${y.toFixed(1)}`;
  }).join(" ");
  const line = document.createElementNS(ns, "polyline");
  line.setAttribute("points", points);
  line.setAttribute("fill", "none");
  line.setAttribute("stroke", "currentColor");
  line.setAttribute("stroke-width", "1.5");
  line.setAttribute("stroke-linejoin", "round");
  line.setAttribute("stroke-linecap", "round");
  svg.append(line);
  return svg;
}

function downloadSubtitle(download) {
  if (!download) return "";
  if (download.status === "running") {
    if (download.phase === "downloading" && download.file) {
      const index = download.fileCount > 1 && download.fileIndex
        ? ` · fichier ${download.fileIndex}/${download.fileCount}`
        : "";
      return `${download.file}${index}`;
    }
    if (download.phase === "assembling" && download.file) return `Assemblage de ${download.file}…`;
    if (download.phase === "organizing") return "Rangement dans la bibliothèque…";
    if (download.phase === "resolving") {
      return download.provider === "http"
        ? "Analyse du lien direct…"
        : `Lien Gofile ${download.contentId || ""}`.trim();
    }
  }
  if (download.status === "paused") {
    const ratio = jobRatio({ total: download.total, progress: download.progress });
    return download.file
      ? `${download.file}${ratio ? ` · interrompu à ${ratio.percent} %` : ""}`
      : "Téléchargement en pause";
  }
  if (download.error?.message) return download.error.message;
  if (download.message) return download.message;
  return download.provider === "http" ? "Lien direct" : `Gofile ${download.contentId || ""}`.trim();
}

function updateDownloadsBadge() {
  const badge = $("downloadsBadge");
  if (!badge) return;
  const activeCount = Number(S.downloadsSummary?.activeCount) || 0;
  badge.hidden = activeCount <= 0;
  badge.textContent = String(activeCount);
}

function renderDownloadCard(download) {
  const card = document.createElement("article");
  card.className = "download-card";
  card.dataset.state = downloadState(download);
  card.dataset.downloadId = download.id;
  const busy = S.downloadsBusy.has(download.id);

  const head = document.createElement("div");
  head.className = "download-card-head";
  const titleWrap = document.createElement("div");
  titleWrap.className = "download-card-title";
  const title = document.createElement("strong");
  title.className = "download-title";
  const fallbackTitle = download.provider === "http"
    ? "Lien direct"
    : `Gofile ${download.contentId || ""}`.trim();
  title.textContent = download.label || fallbackTitle;
  const subtitle = document.createElement("span");
  subtitle.className = "download-subtitle";
  subtitle.textContent = downloadSubtitle(download);
  titleWrap.append(title, subtitle);
  const status = document.createElement("span");
  status.className = "download-status";
  status.textContent = downloadStatusLabel(download);
  head.append(titleWrap, status);

  const basis = document.createElement("div");
  basis.className = "download-body-row";
  const progress = document.createElement("progress");
  progress.className = "download-progress";
  progress.setAttribute("aria-label", `Progression de ${title.textContent}`);
  const ratio = jobRatio({ total: download.total, progress: download.progress });
  if (ratio) setProgressElement(progress, ratio);
  else if (download.status === "completed") {
    progress.max = 1;
    progress.value = 1;
    progress.setAttribute("aria-valuetext", "Terminé");
  } else {
    setProgressElement(progress, null);
  }
  basis.append(progress);
  if (Array.isArray(download.speedHistory) && download.speedHistory.length > 1) {
    basis.append(createDownloadSparkline(download.speedHistory));
  }

  const meta = document.createElement("div");
  meta.className = "download-meta";
  const appendMeta = (text, strong = false) => {
    if (!text) return;
    const item = document.createElement(strong ? "strong" : "span");
    item.textContent = text;
    meta.append(item);
  };
  if (ratio) appendMeta(`${fmtSize(download.progress || 0)} / ${fmtSize(download.total)} · ${ratio.percent} %`, true);
  else if (Number(download.progress) > 0) appendMeta(fmtSize(download.progress), true);
  if (download.status === "running") {
    appendMeta(fmtSpeed(download.speed), true);
    if (Number(download.averageSpeed) > 0) appendMeta(`Moy. ${fmtSpeed(download.averageSpeed)}`);
    if (download.phase === "downloading") appendMeta(`ETA ${fmtEta(download.etaSeconds)}`);
  }
  appendMeta(`Durée ${fmtElapsed(download)}`);
  if (download.fileCount > 1) appendMeta(`${download.fileCount} fichiers`);

  const actions = document.createElement("div");
  actions.className = "download-actions";
  const addAction = (label, action, { className = "button secondary", body = null, confirmText = "" } = {}) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = className;
    button.textContent = label;
    button.disabled = busy;
    button.addEventListener("click", async () => {
      if (confirmText && !window.confirm(confirmText)) return;
      if (action === "resume" && download.hasPassword) {
        requestDownloadPassword(download);
        return;
      }
      try {
        await runDownloadAction(download.id, action, body, { closePassword: false });
      } catch (e) {
        toast(describeError(e, "Action impossible."));
      }
    });
    actions.append(button);
  };
  if (download.status === "queued" || download.status === "running") {
    addAction("Pause", "pause");
  }
  if (download.resumable && DOWNLOAD_RESUMABLE_STATUSES.has(download.status)) {
    addAction("Reprendre", "resume", { className: "button primary" });
  }
  if (DOWNLOAD_ACTIVE_STATUSES.has(download.status) || download.status === "paused") {
    addAction("Annuler", "cancel", {
      className: "button danger",
      confirmText: "Annuler ce téléchargement et supprimer les blocs temporaires ?",
    });
  }
  if (download.stagingPath) {
    const openButton = document.createElement("button");
    openButton.type = "button";
    openButton.className = "button secondary";
    openButton.textContent = "Ouvrir le dossier";
    openButton.disabled = busy;
    openButton.addEventListener("click", () => navigate(download.stagingPath));
    actions.append(openButton);
  }
  if (!DOWNLOAD_ACTIVE_STATUSES.has(download.status)) {
    addAction("Retirer", "remove", { className: "button tertiary" });
  }

  card.append(head, basis, meta);
  if (download.error?.message) {
    const error = document.createElement("div");
    error.className = "download-error";
    const message = document.createElement("span");
    message.textContent = download.error.message;
    error.append(message);
    if (download.error.recovery) {
      const recovery = document.createElement("small");
      recovery.textContent = download.error.recovery;
      error.append(recovery);
    }
    card.append(error);
  }
  if (actions.childElementCount) card.append(actions);
  return card;
}

function renderDownloads() {
  const downloads = [...(S.downloads instanceof Map ? S.downloads.values() : [])];
  const summary = S.downloadsSummary || {};
  if ($("downloadsActiveCount")) $("downloadsActiveCount").textContent = String(Number(summary.activeCount) || 0);
  if ($("downloadsTotalSpeed")) $("downloadsTotalSpeed").textContent = fmtSpeed(summary.totalSpeed || 0);
  if ($("downloadsRemaining")) $("downloadsRemaining").textContent = fmtSize(summary.remainingBytes || 0);
  updateDownloadsBadge();
  const skeleton = $("downloadsSkeleton");
  const empty = $("downloadsEmpty");
  const activeSection = $("downloadsActiveSection");
  const historySection = $("downloadsHistorySection");
  const activeList = $("downloadsActiveList");
  const historyList = $("downloadsHistoryList");
  if (!skeleton || !empty || !activeSection || !historySection || !activeList || !historyList) return;
  if (!S.downloadsLoaded) {
    skeleton.hidden = false;
    empty.hidden = true;
    activeSection.hidden = true;
    historySection.hidden = true;
    return;
  }
  skeleton.hidden = true;
  const active = downloads.filter((item) => DOWNLOAD_VISIBLE_ACTIVE_STATUSES.has(item.status));
  const history = downloads
    .filter((item) => !DOWNLOAD_VISIBLE_ACTIVE_STATUSES.has(item.status))
    .sort((a, b) => String(b.createdAt || "").localeCompare(String(a.createdAt || "")));
  activeList.replaceChildren(...active.map(renderDownloadCard));
  historyList.replaceChildren(...history.map(renderDownloadCard));
  activeSection.hidden = active.length === 0;
  historySection.hidden = history.length === 0;
  empty.hidden = active.length > 0 || history.length > 0;
}

function updateDownloadsSnapshot(snapshot) {
  const rows = Array.isArray(snapshot?.downloads) ? snapshot.downloads : [];
  S.downloads = new Map(rows.map((row) => [row.id, row]));
  S.downloadsSummary = snapshot?.summary || {};
  S.downloadsLoaded = true;
  renderDownloads();
}

async function loadDownloads({ silent = false } = {}) {
  if (!silent && !S.downloadsLoaded) {
    const skeleton = $("downloadsSkeleton");
    if (skeleton) skeleton.hidden = false;
    renderDownloads();
  }
  try {
    const snapshot = await api(au("/downloads"), { timeout: 7000 });
    updateDownloadsSnapshot(snapshot);
    const message = $("downloadsMessage");
    if (message && S.view === "downloads") message.textContent = "";
    return snapshot;
  } catch (e) {
    if (!silent && S.view === "downloads" && $("downloadsMessage")) {
      $("downloadsMessage").textContent = describeError(e, "Téléchargements indisponibles.");
    }
    return null;
  }
}

function stopDownloadsLive() {
  S.downloadsSubscription?.stop();
  S.downloadsSubscription = null;
}

function startDownloadsLive() {
  if (S.downloadsSubscription?.isStarted()) return;
  if (!window.DashboardLive?.createLiveSubscription) {
    loadDownloads();
    return;
  }
  S.downloadsSubscription = window.DashboardLive.createLiveSubscription({
    document,
    streamUrl: au("/downloads/events"),
    pollIntervalMs: 500,
    poll: async ({ signal }) => ({
      sections: {
        downloads: {
          type: "snapshot",
          topic: "downloads",
          data: await api(au("/downloads"), { signal, timeout: 7000 }),
        },
      },
      jobs: [],
    }),
    handlers: {
      snapshot(frame) {
        if (frame?.topic === "downloads") updateDownloadsSnapshot(frame.data);
      },
      section(frame) {
        if (frame?.topic === "downloads") updateDownloadsSnapshot(frame.data);
      },
      job(frame) {
        if (frame?.job) updateJob(frame.job);
      },
    },
  });
  S.downloadsSubscription.start();
  loadDownloads({ silent: true });
}

function requestDownloadPassword(download) {
  S.downloadPasswordTarget = download.id;
  $("downloadPasswordTarget").textContent = download.label || `Gofile ${download.contentId || ""}`.trim();
  $("downloadPasswordInput").value = "";
  $("downloadPasswordMessage").textContent = "";
  openDialog($("downloadPasswordDialog"), $("btnDownloads") || document.body);
  $("downloadPasswordInput").focus();
}

async function runDownloadAction(downloadId, action, body = null, { closePassword = false } = {}) {
  if (S.downloadsBusy.has(downloadId)) return null;
  S.downloadsBusy.add(downloadId);
  renderDownloads();
  try {
    const options = { method: "POST" };
    if (body) options.body = JSON.stringify(body);
    const result = await api(au(`/downloads/${encodeURIComponent(downloadId)}/${action}`), options);
    if (action === "remove") {
      S.downloads.delete(downloadId);
      toast("Téléchargement retiré de l’historique.");
    } else if (result?.download) {
      S.downloads.set(downloadId, result.download);
      if (action === "pause") toast("Mise en pause demandée.");
      if (action === "resume") toast("Reprise du téléchargement lancée.");
      if (action === "cancel") toast("Téléchargement annulé.");
    }
    if (closePassword) $("downloadPasswordDialog").close();
    renderDownloads();
    loadDownloads({ silent: true });
    return result;
  } finally {
    S.downloadsBusy.delete(downloadId);
    renderDownloads();
  }
}

if ($("btnDownloads")) {
  $("btnDownloads").addEventListener("click", () => switchView("downloads"));
}

if ($("downloadPasswordForm")) {
  $("downloadPasswordForm").addEventListener("submit", (e) => {
    e.preventDefault();
    $("confirmDownloadPasswordBtn").click();
  });
  $("cancelDownloadPasswordBtn").addEventListener("click", () => $("downloadPasswordDialog").close());
  $("confirmDownloadPasswordBtn").addEventListener("click", async () => {
    const downloadId = S.downloadPasswordTarget;
    if (!downloadId) return;
    const password = $("downloadPasswordInput").value;
    const message = $("downloadPasswordMessage");
    if (!password) {
      message.textContent = "Saisir le mot de passe du lien Gofile.";
      $("downloadPasswordInput").focus();
      return;
    }
    message.textContent = "";
    try {
      await runDownloadAction(downloadId, "resume", { password }, { closePassword: true });
      S.downloadPasswordTarget = "";
    } catch (e) {
      message.textContent = describeError(e, "Reprise impossible.");
    }
  });
}

// Sidebar nav
qsa("[data-nav]").forEach(b => b.addEventListener("click", () => {
  const v = b.dataset.nav;
  $("cloudViewsMenu")?.removeAttribute("open");
  if (v === "root") navigate("");
  else if (v === "parent") { const p = S.path.split("/").filter(Boolean).slice(0, -1).join("/"); navigate(p); }
  else if (v === "downloads") switchView("downloads");
  else if (v === "history") switchView("history");
  else if (v === "links") switchView("links");
  else if (v === "stats") switchView("stats");
  else if (v === "trash") switchView("trash");
}));

$("btnEditPath")?.addEventListener("click", enablePathInput);
$("breadcrumb")?.addEventListener("click", (e) => {
  if (e.target === $("breadcrumb") || e.target.classList.contains("sep")) enablePathInput();
});

// Close disclosure menus after choosing an action or tapping outside.
document.addEventListener("click", (event) => {
  qsa("details.toolbar-menu[open], details.cloud-view-more[open], details.crumb-overflow[open]").forEach((details) => {
    if (!details.contains(event.target)) details.removeAttribute("open");
  });
});
qsa(".toolbar-menu-panel button, .cloud-view-more-panel button, .crumb-overflow-panel a").forEach((button) => {
  button.addEventListener("click", () => {
    button.closest("details")?.removeAttribute("open");
  });
});
document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape") return;
  qsa("details.toolbar-menu[open], details.cloud-view-more[open], details.crumb-overflow[open]").forEach((details) => details.removeAttribute("open"));
});

// Browser back/forward must retrace folders and restore the previous scroll.
window.addEventListener("popstate", (event) => {
  applyUrlState();
  renderSortHeaders();
  renderBreadcrumb();
  const result = switchView(S.view, { push: false });
  const target = Number(event.state?.scrollY);
  const restore = () => window.scrollTo({ top: Number.isFinite(target) ? target : 0, behavior: "auto" });
  if (result && typeof result.finally === "function") result.finally(() => requestAnimationFrame(restore));
  else requestAnimationFrame(restore);
});

// Cibles de dépôt : Racine / Parent
makeDropTarget(qs('.cloud-view-nav .nav-btn[data-nav="root"]'), "");
makeDropTarget(qs('.cloud-view-nav .nav-btn[data-nav="parent"]'), () => S.path.split("/").filter(Boolean).slice(0, -1).join("/"));
makeDropTarget($("btnParentFolder"), () => S.path.split("/").filter(Boolean).slice(0, -1).join("/"));

// Dépôt de fichiers du bureau sur toute la vue Fichiers (upload)
(function wireFilesViewUpload() {
  const view = $("filesView");
  if (!view) return;
  let depth = 0;
  const hasFiles = (e) => e.dataTransfer && e.dataTransfer.types && Array.from(e.dataTransfer.types).includes("Files");
  view.addEventListener("dragenter", (e) => {
    if (dragItems.length || !hasFiles(e)) return;
    e.preventDefault();
    depth++;
    view.classList.add("upload-target");
  });
  view.addEventListener("dragleave", () => {
    if (dragItems.length) return;
    depth = Math.max(0, depth - 1);
    if (depth === 0) view.classList.remove("upload-target");
  });
  view.addEventListener("dragover", (e) => {
    if (dragItems.length || !hasFiles(e)) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = "copy";
  });
  view.addEventListener("drop", (e) => {
    if (dragItems.length) return;
    depth = 0;
    view.classList.remove("upload-target");
    if (hasFiles(e) && e.dataTransfer.files.length) {
      e.preventDefault();
      startUpload(e.dataTransfer.files);
    }
  });
})();

function switchView(v, { push = true } = {}) {
  const changed = S.view !== v;
  if (v !== "files") {
    clearTimeout(S.searchTimer);
    S.searchTimer = null;
    S.latestLoadId = ++S.loadSequence;
    dropQueuedFileLoad();
    S.activeLoad?.controller?.abort();
  }
  if (push && changed) rememberScrollPosition();
  S.view = v; updateUrl({ push: push && changed });
  ["files","history","links","stats","trash","downloads"].forEach(x => {
    const el = $(x + "View"); if (el) el.hidden = x !== v;
  });
  qsa(".cloud-view-nav .nav-btn").forEach(b => {
    const isActive = b.dataset.nav === v || (v === "files" && b.dataset.nav === "root");
    b.classList.toggle("active", isActive);
    b.setAttribute("aria-selected", String(isActive));
  });
  const viewMenu = $("cloudViewsMenu");
  const viewLabel = $("cloudViewMoreLabel");
  const secondary = qsa(".cloud-view-more-panel .nav-btn").find((b) => b.dataset.nav === v);
  if (viewLabel) viewLabel.textContent = secondary?.dataset.viewLabel || "Vues";
  viewMenu?.classList.toggle("active", Boolean(secondary));
  if (viewMenu) viewMenu.open = false;
  let result;
  if (v === "history") { stopAutoRefresh(); stopDownloadsLive(); result = loadHistory(); }
  if (v === "links") { stopAutoRefresh(); stopDownloadsLive(); result = loadLinks(); }
  if (v === "stats") { stopAutoRefresh(); stopDownloadsLive(); result = loadStats(); }
  if (v === "trash") { stopAutoRefresh(); stopDownloadsLive(); result = loadTrash(); }
  if (v === "downloads") {
    stopAutoRefresh();
    stopEvents();
    result = loadDownloads();
    startDownloadsLive();
  }
  if (v === "files") { stopObserving(); stopDownloadsLive(); result = loadFiles({ reason: "view" }); connectEvents(); startAutoRefresh(); }
  else if (v !== "downloads") stopEvents();
  return result;
}

// ── Keyboard ──
document.addEventListener("keydown", (e) => {
  if ($("uploadDialog").open || $("moveDialog").open || $("mkdirDialog").open || $("renameDialog").open || $("deleteDialog").open || $("shareDialog").open || $("previewDialog").open || $("organizeDialog").open || $("touchDialog").open || $("editDialog").open || $("propertiesDialog").open || $("bulkDeleteDialog").open || $("downloadPasswordDialog").open || $("directDialog").open) {
    if (e.key === "Escape") { e.preventDefault(); document.querySelector("dialog[open]")?.close(); }
    return;
  }
  const items = getSortedFiltered();
  if (e.key === "ArrowDown" && S.focusedIdx < items.length - 1) { S.focusedIdx++; e.preventDefault(); scrollToRow(); renderFiles(); }
  if (e.key === "ArrowUp" && S.focusedIdx > 0) { S.focusedIdx--; e.preventDefault(); scrollToRow(); renderFiles(); }
  if (e.key === "Enter" && S.focusedIdx >= 0) {
    const f = items[S.focusedIdx]; if (f.is_dir) navigate(f.path);
    else openPreview(f);
  }
  if (e.key === "Delete" && S.focusedIdx >= 0) openDelete(items[S.focusedIdx]);
  if (e.key === "F2" && S.focusedIdx >= 0) { e.preventDefault(); openRename(items[S.focusedIdx]); }
  if (e.key === "a" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); selectAll(); }
  if ((e.key === "c" || e.key === "x") && (e.ctrlKey || e.metaKey) && S.selected.size) {
    e.preventDefault();
    const sel = [...S.selected].map(p => S.selectedItems.get(p) || { path: p, name: p.split("/").pop(), is_dir: false });
    if (e.key === "x") cutToClipboard(sel); else copyToClipboard(sel);
  }
});
function scrollToRow() {
  const row = qs(`#fileBody tr:nth-child(${S.focusedIdx + 1})`);
  if (row) row.scrollIntoView({ block: "nearest" });
}

// ── Dialog form handling ──
// Use form submit for Enter key support on action forms
$("mkdirForm").addEventListener("submit", (e) => { e.preventDefault(); $("confirmMkdirBtn").click(); });
$("renameForm").addEventListener("submit", (e) => { e.preventDefault(); $("confirmRenameBtn").click(); });
$("deleteForm").addEventListener("submit", (e) => { e.preventDefault(); $("confirmDeleteBtn").click(); });
$("shareForm").addEventListener("submit", (e) => { e.preventDefault(); $("confirmShareBtn").click(); });

// ── Confirm buttons ──
$("confirmMkdirBtn").addEventListener("click", async () => {
  const name = $("mkdirNameInput").value.trim(); if (!name) { qs("#mkdirMessage", $("mkdirDialog")).textContent = "Nom requis."; return; }
  setButtonBusy($("confirmMkdirBtn"), true);
  try {
    const fd = new FormData(); fd.append("path", S.path); fd.append("name", name);
    await api(au("/files/mkdir"), { method: "POST", body: fd }); toast(`Dossier « ${name} » créé.`); $("mkdirDialog").close(); refreshAfterMutation();
  } catch (e) { qs("#mkdirMessage", $("mkdirDialog")).textContent = e.message; }
  finally { setButtonBusy($("confirmMkdirBtn"), false); }
});
$("cancelMkdirBtn").addEventListener("click", () => $("mkdirDialog").close());

$("confirmRenameBtn").addEventListener("click", async () => {
  const n = $("renameInput").value.trim(); if (!n || !S.renameTarget) return;
  const target = S.renameTarget;
  setButtonBusy($("confirmRenameBtn"), true);
  setRowBusy([target], true, "Renommage…");
  try {
    const fd = new FormData(); fd.append("path", S.path); fd.append("old_name", target.name); fd.append("new_name", n);
    await api(au("/files/rename"), { method: "POST", body: fd }); toast("Élément renommé."); $("renameDialog").close(); S.renameTarget = null; refreshAfterMutation();
  } catch (e) { qs("#renameMessage", $("renameDialog")).textContent = e.message; }
  finally { setButtonBusy($("confirmRenameBtn"), false); setRowBusy([target], false); }
});
$("cancelRenameBtn").addEventListener("click", () => { $("renameDialog").close(); S.renameTarget = null; });

$("confirmDeleteBtn").addEventListener("click", async () => {
  if (!S.deleteTarget) return;
  const target = S.deleteTarget;
  setButtonBusy($("confirmDeleteBtn"), true);
  setRowBusy([target], true, "Suppression…");
  try {
    const fd = new FormData(); fd.append("path", S.path); fd.append("name", target.name);
    if ($("deletePermanent").checked) fd.append("permanent", "true");
    await api(au("/files/delete"), { method: "POST", body: fd });
    toast($("deletePermanent").checked ? "Élément supprimé définitivement." : "Élément déplacé vers la corbeille.");
    $("deleteDialog").close(); S.deleteTarget = null; refreshAfterMutation();
  } catch (e) { showError(e); }
  finally { setButtonBusy($("confirmDeleteBtn"), false); setRowBusy([target], false); }
});
$("cancelDeleteBtn").addEventListener("click", () => { $("deleteDialog").close(); S.deleteTarget = null; });

// ── Upload ──
$("uploadZone").addEventListener("click", () => $("fileInput").click());
$("uploadZone").addEventListener("keydown", event => {
  if (event.key !== "Enter" && event.key !== " ") return;
  event.preventDefault();
  $("fileInput").click();
});
$("uploadZone").addEventListener("dragover", e => { e.preventDefault(); $("uploadZone").classList.add("dragover"); });
$("uploadZone").addEventListener("dragleave", () => $("uploadZone").classList.remove("dragover"));
$("uploadZone").addEventListener("drop", e => { e.preventDefault(); $("uploadZone").classList.remove("dragover"); if (e.dataTransfer.files.length) startUpload(e.dataTransfer.files); });
$("fileInput").addEventListener("change", () => { if ($("fileInput").files.length) { startUpload($("fileInput").files); $("fileInput").value = ""; } });
$("cancelUploadBtn").addEventListener("click", () => { $("uploadDialog").close(); $("uploadProgress").hidden = true; });

async function startUpload(files, targetPath) {
  const destPath = targetPath || S.path;
  const overwrite = $("uploadRenameConflict").checked ? "rename" : "overwrite";
  $("uploadMessage").textContent = "";
  $("uploadProgress").hidden = false;
  S.uploadRows.clear();
  const list = Array.from(files);
  const jobs = [];
  $("uploadProgress").replaceChildren(...list.map(f => {
    const r = document.createElement("div"); r.className = "progress-row";
    const name = document.createElement("span"); name.className = "pname"; name.textContent = f.name;
    const track = document.createElement("div"); track.className = "ptrack";
    const fill = document.createElement("div"); fill.className = "pfill"; fill.style.width = "0";
    const st = document.createElement("span"); st.className = "pstatus"; st.textContent = "En attente…";
    const controls = document.createElement("span"); controls.className = "pcontrols";
    track.append(fill);
    r.append(name, track, st, controls);
    const job = { row: r, fill, st, controls, done: false, cancelled: false, controller: null, retried: false };
    S.uploadRows.set(f, job);
    jobs.push({ f, job });
    return r;
  }));

  const queue = [...jobs];
  let active = 0, done = 0, ok = 0, errors = 0;
  const CONCURRENCY = 3;

  const finish = () => {
    done++;
    $("uploadProgress").hidden = true;
    toast(errors ? `Téléversement terminé : ${ok} OK, ${errors} erreur(s).` : "Téléversement terminé.");
    refreshAfterMutation();
  };

  const run = (job, f) => {
    job.st.textContent = "0%";
    const cancel = document.createElement("button");
    cancel.className = "mini-btn"; cancel.type = "button"; cancel.textContent = "Annuler";
    cancel.addEventListener("click", () => { job.cancelled = true; job.controller?.abort(); job.st.textContent = "Annulé"; });
    job.controls.replaceChildren(cancel);
    uploadOne(f, destPath, overwrite).then(success => {
      active--;
      done++;
      if (success) ok++; else errors++;
      if (!success) addRetry(job, f, destPath, overwrite);
      if (done === list.length) finish();
      else tick();
    });
  };

  const tick = () => {
    while (active < CONCURRENCY && queue.length) {
      const next = queue.shift();
      if (!next) break;
      active++;
      run(next.job, next.f);
    }
  };
  tick();
}

async function uploadOne(file, destPath, overwrite) {
  const job = S.uploadRows.get(file);
  if (!job) return false;
  const fd = new FormData(); fd.append("path", destPath); fd.append("overwrite", overwrite); fd.append("file", file);
  try {
    const controller = new AbortController();
    job.controller = controller;
    const xhr = new XMLHttpRequest();
    xhr.open("POST", au("/files/upload"));
    xhr.setRequestHeader("X-Cloud-Panel-CSRF", S.csrf);
    xhr.upload.addEventListener("progress", e => {
      if (e.lengthComputable && job.fill && !job.cancelled) {
        const p = Math.round(e.loaded / e.total * 100);
        job.fill.style.width = p + "%";
        job.st.textContent = p + "%";
      }
    });
    xhr.timeout = 900000;
    await new Promise((res, rej) => {
      xhr.onload = () => xhr.status < 300 ? res() : rej(new Error("Échec (HTTP " + xhr.status + ")"));
      xhr.onerror = () => rej(new Error("Erreur réseau"));
      xhr.ontimeout = () => rej(new Error("Timeout (fichier volumineux)"));
      controller.signal.addEventListener("abort", () => xhr.abort());
      xhr.send(fd);
    });
    job.st.textContent = "OK";
    job.fill.style.width = "100%";
    job.controls.replaceChildren();
    return true;
  } catch (e) {
    if (job.cancelled) job.st.textContent = "Annulé";
    else job.st.textContent = "Erreur";
    return false;
  }
}

function addRetry(job, file, destPath, overwrite) {
  const retry = document.createElement("button");
  retry.className = "mini-btn"; retry.type = "button"; retry.textContent = "Réessayer";
  retry.addEventListener("click", () => {
    job.st.textContent = "0%"; job.fill.style.width = "0";
    uploadOne(file, destPath, overwrite).then(s => { if (!s) addRetry(job, file, destPath, overwrite); });
  });
  job.controls.replaceChildren(retry);
}

// ── Select All ──
$("selectAll").addEventListener("change", selectAll);
$("btnSelectionMode").addEventListener("click", () => setSelectionMode(!S.selectionMode));
document.addEventListener("click", (event) => {
  if (event.target.closest("#fileActionMenu") || event.target.closest(".action-btn")) return;
  closeFileActionMenu();
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") closeFileActionMenu();
});

// ── Sort ──
function sortByHeader(th) {
  const key = th.dataset.sort;
  if (S.sortKey === key) S.sortDir = S.sortDir === "asc" ? "desc" : "asc";
  else { S.sortKey = key; S.sortDir = key === "name" ? "asc" : "desc"; }
  S.page = 1;
  renderSortHeaders(); updateUrl();
  loadFiles({ reason: "sort" });
}
qsa(".sortable").forEach(th => {
  th.addEventListener("click", () => sortByHeader(th));
  th.addEventListener("keydown", (event) => {
    if (event.key !== "Enter" && event.key !== " ") return;
    event.preventDefault();
    sortByHeader(th);
  });
});
function renderSortHeaders() {
  qsa(".sortable").forEach(th => {
    const active = th.dataset.sort === S.sortKey;
    th.classList.toggle("asc", active && S.sortDir === "asc");
    th.classList.toggle("desc", active && S.sortDir === "desc");
    th.setAttribute("aria-sort", active ? (S.sortDir === "asc" ? "ascending" : "descending") : "none");
  });
}

// ── Pagination ──
$("prevPageBtn").addEventListener("click", () => changePage(-1));
$("nextPageBtn").addEventListener("click", () => changePage(1));

// ── Search ──
$("searchInput").addEventListener("input", () => {
  S.search = $("searchInput").value.trim();
  S.page = 1;
  clearTimeout(S.searchTimer);
  S.latestLoadId = ++S.loadSequence;
  dropQueuedFileLoad();
  S.activeLoad?.controller?.abort();
  S.searchTimer = setTimeout(() => loadFiles({ reason: "search" }), SEARCH_DEBOUNCE_MS);
  updateUrl();
});
$("globalSearch").addEventListener("change", () => {
  S.globalSearch = $("globalSearch").checked;
  S.page = 1;
  clearTimeout(S.searchTimer);
  S.searchTimer = null;
  loadFiles({ reason: "search" });
  updateUrl();
  toast(S.globalSearch ? "Recherche globale activée." : "Recherche limitée au dossier courant.");
});

// ── Bulk actions ──
$("bulkClear").addEventListener("click", () => setSelectionMode(false));
$("bulkDelete").addEventListener("click", (event) => {
  if (!S.selected.size) return;
  $("bulkDeleteDescription").textContent = `Supprimer ${S.selected.size} élément${S.selected.size > 1 ? "s" : ""} sélectionné${S.selected.size > 1 ? "s" : ""} ?`;
  openDialog($("bulkDeleteDialog"), event.currentTarget);
});
$("cancelBulkDeleteBtn").addEventListener("click", () => $("bulkDeleteDialog").close());
$("bulkDeleteForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  $("bulkDeleteDialog").close();
  const it = [...S.selected]; const ps = $("progressOverlay"); ps.hidden = false; qs("#progressTitle", ps).textContent = "Suppression…";
  qs("#progressBarFill", ps).value = 0;
  let done = 0;
  for (const p of it) {
    try { const fd = new FormData(); const pp = p.split("/").slice(0, -1).join("/"); const nm = p.split("/").pop(); fd.append("path", pp); fd.append("name", nm); await api(au("/files/delete"), { method: "POST", body: fd }); } catch {}
    done++; qs("#progressBarFill", ps).value = done / it.length; qs("#progressStatus", ps).textContent = `${done}/${it.length}`;
  }
  ps.hidden = true; S.selected.clear(); S.selectedItems.clear(); toast("Suppression terminée (élément(s) envoyé(s) à la corbeille)."); refreshAfterMutation();
});
$("bulkShare").addEventListener("click", async () => {
  if (!S.selected.size) return;
  const it = [...S.selected]; const ps = $("progressOverlay"); ps.hidden = false; qs("#progressTitle", ps).textContent = "Génération de liens…";
  qs("#progressBarFill", ps).value = 0;
  let results = []; let errors = 0; let lastErr = "";
  for (const p of it) {
    try { const r = await api(au("/share/file"), { method: "POST", body: new URLSearchParams({ path: p, expiry_days: "7", password: "" }) }); results.push(r); } catch (e) { errors++; lastErr = e.message; console.error("Share failed for", p, e); }
    qs("#progressBarFill", ps).value = (results.length + errors) / it.length;
    qs("#progressStatus", ps).textContent = `${results.length} OK, ${errors} erreur(s)`;
  }
  ps.hidden = true;
  if (results.length) {
    const msg = results.map(r => shareUrl(r.token)).join("\n");
    navigator.clipboard?.writeText(msg);
  }
  const detail = errors && lastErr ? ` — Derniere erreur: ${lastErr}` : "";
  toast(`${results.length} lien${results.length > 1 ? "s" : ""} généré${results.length > 1 ? "s" : ""}${errors ? `, ${errors} erreur${errors > 1 ? "s" : ""}${detail}` : ""}${results.length ? " et copié(s)" : ""}.`);
});
$("bulkShareFolder").addEventListener("click", (event) => {
  const selectedFolder = getSingleSelectedFolder();
  if (!selectedFolder) return;
  openShare(selectedFolder, event.currentTarget);
});

// ── History ──
async function loadHistory() {
  try { const d = await api(au("/history/data")); const items = d.items || [];
    const b = $("historyBody"); if (!items.length) {
      const row = document.createElement("tr");
      const cell = document.createElement("td");
      cell.colSpan = 5;
      cell.className = "table-empty-cell";
      cell.textContent = "Aucun historique.";
      row.append(cell);
      b.replaceChildren(row);
      return;
    }
    b.replaceChildren(...items.map(h => {
      const tr = document.createElement("tr");
      const date = document.createElement("td"); date.className = "date-cell"; date.textContent = fmtDate(h.date);
      const filename = document.createElement("td"); filename.textContent = h.filename || "";
      const size = document.createElement("td"); size.className = "size-cell"; size.textContent = fmtSize(h.size_bytes);
      const action = document.createElement("td"); action.textContent = h.action || "";
      const linkCell = document.createElement("td");
      if (h.token) {
        const link = document.createElement("a");
        link.href = rt(`/download/${encodeURIComponent(h.token)}`);
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        link.textContent = "Lien";
        linkCell.append(link);
      } else {
        linkCell.textContent = "—";
      }
      tr.append(date, filename, size, action, linkCell);
      return tr;
    }));
  } catch (e) { showError(e); }
}

// ── Links ──
async function loadLinks() {
  try { const d = await api(au("/links")); const items = d.items || [];
    const b = $("linksBody"); if (!items.length) {
      const row = document.createElement("tr");
      row.className = "links-empty-row";
      const cell = document.createElement("td");
      cell.colSpan = 6;
      cell.className = "table-empty-cell";
      cell.textContent = "Aucun lien.";
      row.append(cell);
      b.replaceChildren(row);
      return;
    }
    b.replaceChildren(...items.map(l => {
      const tr = document.createElement("tr");
      const expired = l.expires_at && l.expires_at < Date.now() / 1000;
      const status = l.is_revoked ? "Révoqué" : expired ? "Expiré" : "Actif";
      const filename = document.createElement("td");
      filename.className = "link-file-cell"; filename.dataset.label = "Fichier"; filename.textContent = l.filename || "";
      const token = document.createElement("td");
      token.className = "link-token-cell"; token.dataset.label = "Jeton"; token.textContent = `${String(l.token || "").slice(0, 16)}…`;
      const downloads = document.createElement("td");
      downloads.dataset.label = "Téléchargements"; downloads.textContent = String(l.download_count ?? 0);
      const expiry = document.createElement("td");
      expiry.className = "date-cell"; expiry.dataset.label = "Expire"; expiry.textContent = l.expires_at ? fmtDate(l.expires_at) : "Jamais";
      const statusCell = document.createElement("td");
      statusCell.dataset.label = "Statut";
      statusCell.className = `status-text ${l.is_revoked ? "is-error" : expired ? "is-warning" : "is-success"}`;
      statusCell.textContent = status;
      const acts = document.createElement("td");
      acts.className = "action-cell force link-actions-cell"; acts.dataset.label = "Actions";
      tr.append(filename, token, downloads, expiry, statusCell, acts);
      if (!l.is_revoked && !expired) {
        const rv = document.createElement("button"); rv.className = "action-btn danger"; rv.setAttribute("aria-label", "Revoguer");
        rv.innerHTML = cloudIconSvg("trash", { size: 14 });
        rv.addEventListener("click", async () => { await api(au("/links/revoke"), { method: "POST", body: new URLSearchParams({ token: l.token }) }); toast("Lien révoqué."); loadLinks(); });
        acts.append(rv);
        const ex = document.createElement("button"); ex.className = "action-btn"; ex.setAttribute("aria-label", "Prolonger");
        ex.innerHTML = cloudIconSvg("refresh", { size: 14 });
        ex.addEventListener("click", async () => { await api(au("/links/extend"), { method: "POST", body: new URLSearchParams({ token: l.token, days: "7" }) }); toast("Lien prolonge de 7 jours."); loadLinks(); });
        acts.append(ex);
      }
      const cp = document.createElement("button"); cp.className = "action-btn"; cp.setAttribute("aria-label", "Copier lien");
      cp.innerHTML = cloudIconSvg("copy", { size: 14 });
      cp.addEventListener("click", () => { navigator.clipboard?.writeText(shareUrl(l.token)); toast("Lien copié."); });
      acts.append(cp);
      return tr;
    }));
  } catch (e) { showError(e); }
}

// ── Stats ──
async function loadStats() {
  try { const d = await api(au("/stats")); const g = $("statsGrid");
    const cards = [
      ["total_links", "Liens créés"], ["active_links", "Liens actifs"], ["expired_links", "Liens expirés"],
      ["revoked_links", "Liens révoqués"], ["total_downloads", "Téléchargements"], ["total_history", "Téléversements"], ["total_favorites", "Favoris"],
    ];
    g.replaceChildren(...cards.map(([k, l]) => {
      const c = document.createElement("div"); c.className = "stat-card";
      const value = document.createElement("div"); value.className = "stat-value"; value.textContent = String(d[k] ?? "—");
      const label = document.createElement("div"); label.className = "stat-label"; label.textContent = l;
      c.append(value, label);
      return c;
    }));
  } catch (e) { showError(e); }
}

// ── Copier / presse-papiers ──
const EDITABLE_EXTS = ["txt","md","json","xml","csv","log","ini","cfg","yml","yaml","conf","env","sh","bat","ps1","py","js","ts","css","html","htm","sql","rss","atom"];
function isEditableText(name) { return EDITABLE_EXTS.includes((name || "").split(".").pop().toLowerCase()); }

function copyToClipboard(items) {
  S.clipboard = { mode: "copy", items: items.map(i => ({ path: i.path, name: i.name, is_dir: Boolean(i.is_dir) })) };
  toast(`Copié : ${items.length} élément${items.length > 1 ? "s" : ""}. Utilisez « Coller ici ».`);
  renderBulkBar();
}

function cutToClipboard(items) {
  S.clipboard = { mode: "cut", items: items.map(i => ({ path: i.path, name: i.name, is_dir: Boolean(i.is_dir) })) };
  toast(`Coupé : ${items.length} élément${items.length > 1 ? "s" : ""}. Utilisez « Coller ici ».`);
  renderBulkBar();
}

async function copyItems(items, destPath) {
  setRowBusy(items, true, "Copie…");
  try {
    const result = await runBackgroundJob("copy", {
      dest: destPath,
      items: items.map(it => ({
        path: it.path,
        name: it.name || it.path.split("/").pop(),
      })),
    });
    const done = Number(result.copied) || 0;
    const errors = result.errors || [];
    if (errors.length) toast(`Copie refusée : ${errors.slice(0, 2).map(error => error.name).join(" · ")}`);
    toast(done ? (done === 1 ? "Élément copié." : `${done} éléments copiés.`) : "Aucune copie effectuée.");
    refreshAfterMutation();
  } catch (error) {
    toast(describeError(error, "Copie impossible."));
  } finally {
    setRowBusy(items, false);
  }
}

async function pasteItems() {
  const items = S.clipboard.items;
  if (!items.length) return;
  if (S.clipboard.mode === "cut") await moveItemsTo(S.path, items);
  else await copyItems(items, S.path);
  if (S.clipboard.mode === "cut") {
    S.clipboard = { mode: null, items: [] };
    renderBulkBar();
  }
}

$("bulkCopy").addEventListener("click", () => {
  if (!S.selected.size) return;
  const items = [...S.selected].map(p => S.selectedItems.get(p) || { path: p, name: p.split("/").pop(), is_dir: false });
  copyToClipboard(items);
});
$("bulkMove").addEventListener("click", () => {
  if (!S.selected.size) return;
  $("movePathInput").value = S.path;
  $("moveDescription").textContent = `${S.selected.size} élément${S.selected.size > 1 ? "s" : ""} sélectionné${S.selected.size > 1 ? "s" : ""}.`;
  $("moveMessage").textContent = "";
  $("moveDialog").showModal();
  $("movePathInput").focus();
});
$("cancelMoveBtn").addEventListener("click", () => $("moveDialog").close());
$("moveForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const items = [...S.selected].map(p => S.selectedItems.get(p) || { path: p, name: p.split("/").pop(), is_dir: false });
  const dest = $("movePathInput").value.trim().replace(/^\/+|\/+$/g, "");
  setButtonBusy($("confirmMoveBtn"), true);
  try { await moveItemsTo(dest, items); $("moveDialog").close(); }
  catch (e) { $("moveMessage").textContent = e.message; }
  finally { setButtonBusy($("confirmMoveBtn"), false); }
});
$("bulkPaste").addEventListener("click", async () => {
  setButtonBusy($("bulkPaste"), true);
  await pasteItems();
  setButtonBusy($("bulkPaste"), false);
});
$("bulkClear").addEventListener("click", () => {
  if (S.selected.size) setSelectionMode(false);
  else { S.clipboard = { mode: null, items: [] }; toast("Presse-papiers vidé."); renderBulkBar(); }
});

// ── Nouveau fichier / éditeur ──
$("btnTouch").addEventListener("click", (event) => {
  $("touchNameInput").value = "";
  qs("#touchMessage", $("touchDialog")).textContent = "";
  openDialog($("touchDialog"), event.currentTarget);
});
$("touchForm").addEventListener("submit", (e) => { e.preventDefault(); $("confirmTouchBtn").click(); });
$("confirmTouchBtn").addEventListener("click", async () => {
  const name = $("touchNameInput").value.trim();
  if (!name) { qs("#touchMessage", $("touchDialog")).textContent = "Nom requis."; return; }
  setButtonBusy($("confirmTouchBtn"), true);
  try {
    const fd = new FormData(); fd.append("path", S.path); fd.append("name", name);
    await api(au("/files/touch"), { method: "POST", body: fd });
    toast(`Fichier « ${name} » créé.`);
    $("touchDialog").close();
    refreshAfterMutation();
  } catch (e) { qs("#touchMessage", $("touchDialog")).textContent = e.message; }
  finally { setButtonBusy($("confirmTouchBtn"), false); }
});
$("cancelTouchBtn").addEventListener("click", () => $("touchDialog").close());

function openEditor(f, trigger) {
  S.editTarget = f;
  $("editTitle").textContent = f.name;
  $("editContent").value = "Chargement…";
  qs("#editMessage", $("editDialog")).textContent = "";
  openDialog($("editDialog"), trigger);
  loadEditContent(f);
}
async function loadEditContent(f) {
  try {
    const d = await api(au(`/files/content?path=${encodeURIComponent(f.path)}`));
    $("editContent").value = d.content || "";
  } catch (e) {
    qs("#editMessage", $("editDialog")).textContent = e.message;
    $("editContent").value = "";
  }
}
$("saveEditBtn").addEventListener("click", async () => {
  if (!S.editTarget) return;
  const btn = $("saveEditBtn");
  setButtonBusy(btn, true);
  try {
    const fd = new FormData();
    fd.append("path", S.editTarget.path);
    fd.append("content", $("editContent").value);
    await api(au("/files/write"), { method: "POST", body: fd });
    toast("Fichier enregistré.");
    $("editDialog").close();
    refreshAfterMutation();
  } catch (e) { qs("#editMessage", $("editDialog")).textContent = e.message; }
  finally { setButtonBusy(btn, false); }
});

// ── Propriétés ──
function openProperties(f, trigger) {
  const list = $("propertiesList");
  list.replaceChildren();
  const row = (k, v) => {
    const dt = document.createElement("dt"); dt.textContent = k;
    const dd = document.createElement("dd"); dd.textContent = v ?? "—";
    list.append(dt, dd);
  };
  row("Nom", f.name);
  row("Chemin", `/${f.path}`);
  row("Type", fileTypeLabel(f));
  row("Taille", f.is_dir ? (f.size || "—") : fmtSize(f.size_bytes));
  row("Modifié", f.modified ? fmtDate(f.modified) : "—");
  if (f.created) row("Créé", fmtDate(f.created));
  openDialog($("propertiesDialog"), trigger);
  api(au(`/files/properties?path=${encodeURIComponent(f.path)}`))
    .then(d => {
      row("Taille (dossier)", d.size || "—");
      if (d.is_dir) row("Éléments", String(d.file_count));
      if (d.mime) row("Type MIME", d.mime);
      if (d.permissions) row("Permissions", d.permissions);
      if (d.owner != null) row("Owner / Groupe", `${d.owner} / ${d.group}`);
    })
    .catch(() => {});
}
$("closePropertiesBtn").addEventListener("click", () => $("propertiesDialog").close());

// ── Corbeille ──
async function loadTrash() {
  try {
    const d = await api(au("/files/trash"));
    S.trash = d.items || [];
    renderTrash();
  } catch (e) { showError(e); }
}
function renderTrash() {
  const b = $("trashBody");
  if (!S.trash.length) {
    const row = document.createElement("tr");
    const cell = document.createElement("td"); cell.colSpan = 5; cell.className = "table-empty-cell";
    cell.textContent = "La corbeille est vide.";
    row.append(cell);
    b.replaceChildren(row);
    return;
  }
  b.replaceChildren(...S.trash.map(t => {
    const tr = document.createElement("tr");
    const name = document.createElement("td"); name.textContent = t.name || "";
    const orig = document.createElement("td"); orig.className = "trash-origin"; orig.textContent = `/${t.original_path}`; orig.title = t.original_path;
    const size = document.createElement("td"); size.className = "size-cell"; size.textContent = t.size_bytes ? fmtSize(t.size_bytes) : (t.is_dir ? "Dossier" : "—");
    const date = document.createElement("td"); date.className = "date-cell"; date.textContent = fmtDate(t.deleted_at);
    const acts = document.createElement("td"); acts.className = "action-cell";
    const restore = document.createElement("button"); restore.className = "action-btn"; restore.setAttribute("aria-label", "Restaurer");
    restore.innerHTML = cloudIconSvg("undo", { size: 14 });
    restore.addEventListener("click", async () => {
      setButtonBusy(restore, true);
      try {
        const fd = new FormData(); fd.append("path", t.trashed_rel);
        await api(au("/files/trash/restore"), { method: "POST", body: fd });
        invalidateFolderSizes();
        toast("Élément restauré.");
        loadTrash();
      } catch (e) { toast(e.message); }
      finally { setButtonBusy(restore, false); }
    });
    acts.append(restore);
    tr.append(name, orig, size, date, acts);
    return tr;
  }));
}
$("btnEmptyTrash").addEventListener("click", async () => {
  if (!S.trash.length) { toast("La corbeille est déjà vide."); return; }
  setButtonBusy($("btnEmptyTrash"), true);
  try {
    const r = await api(au("/files/trash/empty"), { method: "POST" });
    invalidateFolderSizes();
    toast(`Corbeille vidée (${r.removed} élément${r.removed > 1 ? "s" : ""}).`);
    loadTrash();
  } catch (e) { toast(e.message); }
  finally { setButtonBusy($("btnEmptyTrash"), false); }
});

// ── Chemin éditable ──
function enablePathInput() {
  const input = $("pathInput");
  const breadcrumb = $("breadcrumb");
  input.value = S.path;
  input.hidden = false;
  breadcrumb.hidden = true;
  input.focus();
  input.select();
  input.onkeydown = (e) => {
    if (e.key === "Enter") {
      const p = input.value.trim().replace(/^\/+/, "");
      input.hidden = true;
      breadcrumb.hidden = false;
      navigate(p);
    } else if (e.key === "Escape") {
      input.hidden = true;
      breadcrumb.hidden = false;
    }
  };
  input.onblur = () => { input.hidden = true; breadcrumb.hidden = false; };
}

function crumbLink(label, path) {
  const link = document.createElement("a");
  link.href = "#";
  link.textContent = label;
  link.addEventListener("click", (e) => { e.preventDefault(); navigate(path); });
  makeDropTarget(link, path);
  return link;
}

function renderBreadcrumb() {
  const parts = S.path ? S.path.replace(/\\/g, "/").split("/").filter(Boolean) : [];
  const el = $("breadcrumb"); el.replaceChildren();
  el.hidden = false;
  el.append(crumbLink("Cloud", ""));
  const parentButton = $("btnParentFolder");
  if (parentButton) parentButton.disabled = parts.length === 0;
  if (parts.length) {
    const appendSeparator = () => {
      const sep = document.createElement("span");
      sep.className = "sep";
      sep.textContent = "/";
      el.append(sep);
    };
    const appendPathLink = (index) => {
      const path = parts.slice(0, index + 1).join("/");
      const link = crumbLink(parts[index], path);
      if (index === parts.length - 1) link.classList.add("current");
      el.append(link);
    };
    if (parts.length > 3) {
      appendSeparator();
      const overflow = document.createElement("details");
      overflow.className = "crumb-overflow";
      const summary = document.createElement("summary");
      summary.setAttribute("aria-label", "Afficher les dossiers intermédiaires");
      summary.textContent = "…";
      const panel = document.createElement("div");
      panel.className = "crumb-overflow-panel";
      parts.slice(0, -2).forEach((part, index) => {
        panel.append(crumbLink(part, parts.slice(0, index + 1).join("/")));
      });
      overflow.append(summary, panel);
      el.append(overflow);
      for (let index = parts.length - 2; index < parts.length; index += 1) {
        appendSeparator();
        appendPathLink(index);
      }
    } else {
      for (let index = 0; index < parts.length; index += 1) {
        appendSeparator();
        appendPathLink(index);
      }
    }
  } else {
    el.querySelector("a")?.classList.add("current");
  }
  const sidebarPath = qs("#sidebarPath");
  if (sidebarPath) sidebarPath.textContent = `/mnt/ultra-media/${S.path ? S.path + "/" : ""}`;
}

// ── Vues liste / grille, fichiers cachés ──
$("btnViewToggle").addEventListener("click", () => {
  S.viewMode = S.viewMode === "grid" ? "list" : "grid";
  updateUrl();
  renderFiles();
});
$("btnHiddenToggle").addEventListener("click", () => {
  S.showHidden = !S.showHidden;
  renderFiles();
});

// ── Auto-refresh ──
function startAutoRefresh(interval = 5000) {
  if (S.liveSubscription || S.autoRefreshTimer || document.hidden || S.view !== "files") return;
  stopAutoRefresh();
  S.autoRefreshTimer = setInterval(() => {
    if (document.hidden || S.view !== "files" || S.loading || S.activeLoad || S.queuedLoad) return;
    if (document.querySelector("dialog[open]")) return;
    const active = document.activeElement;
    if (active && (active.id === "pathInput" || active.id === "searchInput")) return;
    loadFiles({ reason: "poll" });
  }, interval);
}
function stopAutoRefresh() { if (S.autoRefreshTimer) { clearInterval(S.autoRefreshTimer); S.autoRefreshTimer = null; } }

function stopEvents() {
  S.liveSubscription?.stop();
  S.liveSubscription = null;
  S.eventPath = null;
  S.eventConnected = false;
  S.liveMode = null;
}

function updateSourceAge(sourceScannedAt) {
  if (sourceScannedAt) S.sourceScannedAt = sourceScannedAt;
  const parsed = Date.parse(S.sourceScannedAt || "");
  const ageMs = Number.isFinite(parsed) ? Math.max(0, Date.now() - parsed) : null;
  const detail = $("sidebarStatusDetail");
  if (detail && ageMs !== null) detail.title = `Donnée source âgée de ${ageMs} ms (cache max ${S.sourceMaxAgeMs} ms)`;
}

function handleDirectoryPayload(payload, changedHint = false) {
  const evaluation = window.DashboardLive?.evaluateDirectoryPayload?.(
    payload,
    S.path,
    S.directoryFingerprint,
    changedHint,
  );
  if (!evaluation?.accepted) return;
  S.lastFreshnessAt = Date.now();
  S.sourceMaxAgeMs = Math.max(0, Number(payload.source_max_age_ms) || 500);
  updateSourceAge(evaluation.sourceScannedAt);
  S.directoryFingerprint = evaluation.fingerprint;
  if (evaluation.changed && !document.querySelector("dialog[open]")) loadFiles({ reason: "event" });
}

function connectEvents() {
  if (document.hidden || S.view !== "files") return;
  if (S.liveSubscription?.isStarted() && S.eventPath === S.path) return;
  stopEvents();
  if (!window.DashboardLive?.createLiveSubscription) {
    startAutoRefresh(5000);
    return;
  }
  S.eventPath = S.path;
  S.liveSubscription = window.DashboardLive.createLiveSubscription({
    document,
    streamUrl: au(`/events?path=${encodeURIComponent(S.path)}`),
    pollIntervalMs: 500,
    poll: ({ signal }) => api(au(`/live?path=${encodeURIComponent(S.path)}`), { signal, timeout: 7000 }),
    handlers: {
      snapshot(frame) {
        const reconnected = S.directoryFingerprint !== null && Date.now() - S.lastFreshnessAt > 5000;
        handleDirectoryPayload(frame?.data, reconnected);
      },
      section(frame) { handleDirectoryPayload(frame?.data, false); },
      freshness(frame) {
        // The directory fingerprint and file list are unchanged. Update only
        // the source age indicator; never pass a freshness frame to the full
        // directory payload handler.
        S.lastFreshnessAt = Date.now();
        updateSourceAge(frame?.sourceUpdatedAt);
      },
      job(frame) { if (frame?.job) updateJob(frame.job); },
      status(next) {
        const previousMode = S.liveMode || null;
        S.eventConnected = Boolean(next.connected);
        S.liveMode = next.mode;
        if (next.mode === "polling") startAutoRefresh(5000);
        if (next.mode === "sse") stopAutoRefresh();
        if (next.mode !== previousMode) reconcileJobs();
      },
    },
  });
  S.liveSubscription.start();
  reconcileJobs();
}

// ── Retry ──
$("retryButton").addEventListener("click", () => { clearError(); loadFiles({ reason: "retry" }); });

// ── Init ──
async function init() {
  if ("scrollRestoration" in window.history) window.history.scrollRestoration = "manual";
  applyUrlState();
  readPersistedFolderSizes();
  renderSortHeaders();
  renderBreadcrumb();
  await refreshSession();
  await loadFavs();
  loadDownloads({ silent: true });
  setInterval(() => {
    if (!document.hidden && S.view !== "downloads") loadDownloads({ silent: true });
  }, 5000);
  switchView(S.view, { push: false });
}
init();
