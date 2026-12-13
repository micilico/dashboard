// Real pages (index.html home + stats.html) and production bundles
// (dist/app.min.js, dist/console.min.js), synthetic API data only.
// Lots 4-5: home processing card + automation performance charts
// (24h / 7d / 30d). Never contacts qBittorrent, rclone or Jellyfin.
//
// Default mode drives headless Chrome at 375/768/1024/1440/1600 px through
// iframe wrappers, asserts the visible in-page report for every width.
//
// Fixtures mode (headless Chrome may SIGABRT under a sandbox):
//   PROCESSING_VISIBILITY_FIXTURES=1 node common/tests/processing_visibility_browser.test.js
// generates a self-contained file:// gallery. Its top lists the 10 results
// (home + stats at every width) collected by postMessage from one active
// preview at a time; scaled previews are below. No HTTP server needed:
//   open file:///Users/corentinkern/DashboardVerificationLocal/index.html
// Overrides: PROCESSING_VISIBILITY_OUTPUT=<dir>,
// PROCESSING_VISIBILITY_WIDTHS=375,768,...,
// PROCESSING_VISIBILITY_SCREENSHOTS=0.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { spawnSync } = require("node:child_process");
const { pathToFileURL } = require("node:url");

const root = path.resolve(__dirname, "../..");
const staticDir = path.join(root, "torrent-panel/torrent_panel/static");
const widths = process.env.PROCESSING_VISIBILITY_WIDTHS
  ? process.env.PROCESSING_VISIBILITY_WIDTHS.split(",").map(Number).filter(Number.isFinite)
  : [375, 768, 1024, 1440, 1600];
const fixturesOnly = process.env.PROCESSING_VISIBILITY_FIXTURES === "1";
const screenshots = process.env.PROCESSING_VISIBILITY_SCREENSHOTS !== "0";
const output = process.env.PROCESSING_VISIBILITY_OUTPUT
  ? path.resolve(process.env.PROCESSING_VISIBILITY_OUTPUT)
  : fs.mkdtempSync(path.join(os.tmpdir(), "dashboard-visibility-"));
const chrome = [
  process.env.CHROME_PATH,
  "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
  "/usr/bin/google-chrome",
  "/usr/bin/chromium",
  "/usr/bin/chromium-browser",
].filter(Boolean).find((candidate) => fs.existsSync(candidate));

function metric(count, median, p95, max) {
  return count ? { count, medianSeconds: median, p95Seconds: p95, maxSeconds: max } : null;
}
function windowFixture(key, daysAgo, sampleCount, overrides) {
  const now = Date.now();
  const series = [];
  const stepCount = Math.max(1, Math.min(30, daysAgo * 2));
  for (let i = 0; i < stepCount; i += 1) {
    const at = new Date(now - (stepCount - i) * (daysAgo * 86400000 / stepCount)).toISOString();
    series.push({
      at, total: 2, successful: 2, failed: 0, partial: 0, interrupted: 0, skipped: 0,
      beforeSeedSeconds: 3.5 + i * 0.1, totalSeconds: 4.87 + i * 0.05,
    });
  }
  const base = {
    key,
    since: new Date(now - daysAgo * 86400000).toISOString(),
    until: new Date(now).toISOString(),
    sampleCount,
    successful: sampleCount,
    failed: 0, partial: 0, interrupted: 0, skipped: 0,
    successRate: sampleCount ? 1 : null,
    attempts: { count: sampleCount, totalAttempts: sampleCount * 2, averageAttempts: sampleCount ? 2 : null, maxAttempts: sampleCount ? 4 : null, definition: "maximum recorded attempt count per treatment" },
    metrics: {
      beforeSeedSeconds: metric(9, 4.2, 6.1, 7.5),
      timeToSeedSeconds: metric(9, 4.2, 6.1, 7.5),
      pausedSeconds: metric(9, 1.5, 2.25, 3),
      organizeSeconds: metric(9, 3.1, 4.4, 5),
      refreshSeconds: metric(9, 0.85, 1.2, 1.61),
      totalSeconds: metric(9, 4.87, 7.2, 8.3),
      renameSeconds: metric(9, 0.9, 1.4, 1.8),
      pauseSeconds: metric(9, 0.4, 0.7, 0.9),
    },
    steps: [
      { key: "beforeSeed", label: "Temps avant partage", metricKey: "beforeSeedSeconds", count: 9, medianSeconds: 4.2, p95Seconds: 6.1, maxSeconds: 7.5 },
      { key: "timeToSeed", label: "Temps avant partage confirmé", metricKey: "timeToSeedSeconds", count: 9, medianSeconds: 4.2, p95Seconds: 6.1, maxSeconds: 7.5 },
      { key: "paused", label: "Pause", metricKey: "pausedSeconds", count: 9, medianSeconds: 1.5, p95Seconds: 2.25, maxSeconds: 3 },
      { key: "pause", label: "Mise en pause", metricKey: "pauseSeconds", count: 9, medianSeconds: 0.4, p95Seconds: 0.7, maxSeconds: 0.9 },
      { key: "rename", label: "Renommage", metricKey: "renameSeconds", count: 9, medianSeconds: 0.9, p95Seconds: 1.4, maxSeconds: 1.8 },
      { key: "organize", label: "Rangement", metricKey: "organizeSeconds", count: 9, medianSeconds: 3.1, p95Seconds: 4.4, maxSeconds: 5 },
      { key: "rclone", label: "rclone", metricKey: "refreshSeconds", count: 9, medianSeconds: 0.85, p95Seconds: 1.2, maxSeconds: 1.61 },
      { key: "total", label: "Total", metricKey: "totalSeconds", count: 9, medianSeconds: 4.87, p95Seconds: 7.2, maxSeconds: 8.3 },
    ],
    series,
  };
  return Object.assign(base, overrides || {});
}

function homeSetup() {
  window.__TORRENT_PANEL_CONFIG__ = {
    publicPrefix: "/custom-torrent",
    torrentPanelPrefix: "/custom-torrent",
    prowlarrPanelPrefix: "/custom-prowlarr",
    cloudPanelPrefix: "/custom-cloud",
    activityPrefix: "/custom-activity",
    storagePrefix: "/custom-storage",
    mediaPrefix: "/custom-media",
    healthPrefix: "/custom-health",
    statsPrefix: "/custom-stats",
    processingPrefix: "/custom-processing",
  };
  window.__visibilityErrors = [];
  window.addEventListener("error", (event) => window.__visibilityErrors.push(event.message));
  window.addEventListener("unhandledrejection", (event) => window.__visibilityErrors.push(String(event.reason)));
  window.EventSource = class { addEventListener() {} close() {} };
  const now = new Date().toISOString();
  window.__processingSummary = {
    enabled: true,
    activeCount: 1, completedCount: 12, verifyCount: 1, skippedCount: 2, totalCount: 16,
    historyRevision: "rev-1", generatedAt: now,
    items: [
      {
        id: "entry-err", entryId: "entry-err", runId: "run-err", hash: "c".repeat(40),
        name: "Série à vérifier <img src=x onerror=alert(1)>", category: "verify",
        statusLabel: "Intervention nécessaire", stage: "partial_failure",
        stageLabel: "Intervention nécessaire", reason: "Destination introuvable",
        durationSeconds: 8.3, startedAt: now, finishedAt: "", updatedAt: now,
        attempt: 2, maxAttempts: 3, failedStage: "moving", url: "",
      },
      {
        id: "entry-run", entryId: "entry-run", runId: "run-run", hash: "a".repeat(40),
        name: "Archive complete avec un nom extremement long destine aux petits ecrans " + "x".repeat(140),
        category: "active", statusLabel: "Déplacement", stage: "moving",
        stageLabel: "Déplacement", reason: "", durationSeconds: null,
        startedAt: new Date(Date.now() - 42000).toISOString(), finishedAt: "", updatedAt: now,
        attempt: null, maxAttempts: null, failedStage: null, url: "",
      },
      {
        id: "run-done", entryId: null, runId: "run-done", hash: "b".repeat(40),
        name: "Film terminé sans entrée", category: "completed",
        statusLabel: "Terminé", stage: "completed", stageLabel: "Rangement terminé",
        reason: "", durationSeconds: 0, startedAt: now, finishedAt: now, updatedAt: now,
        attempt: null, maxAttempts: null, failedStage: null, url: "",
      },
    ],
  };
  window.__dashboardFixture = {
    alerts: [], criticalCount: 0,
    overview: { downloadSpeedBytes: 1024, uploadSpeedBytes: 512, activeTorrents: 1 },
    services: [], recentActivity: [], storage: { disk: {}, rclone: {} },
    quickActions: [], mediaAutomation: { enabled: true, entries: [], notification: null },
    processingSummary: window.__processingSummary,
  };
  window.fetch = async (url) => {
    const route = String(url);
    let body = {};
    if (route.split("?")[0].endsWith("/session")) body = { csrfToken: "synthetic-token" };
    else if (route.includes("/api/dashboard")) body = window.__dashboardFixture;
    else if (route.includes("/api/torrents/stats/trackers")) body = { stats: { total: [], totals: [], daily: [], observedDays: 0 } };
    else if (route.includes("/api/torrents")) body = { torrents: [] };
    else if (route.includes("/api/storage")) body = { disk: {}, rclone: {} };
    else if (route.includes("/api/activity")) body = { summary: {}, timeline: [] };
    return new Response(JSON.stringify(body), { headers: { "Content-Type": "application/json" } });
  };
}

function statsSetup() {
  window.__fetchLog = [];
  window.__DASHBOARD_CONSOLE_CONFIG__ = {
    section: "stats", publicPrefix: "/custom-stats", apiPrefix: "custom/api",
    torrentPanelPrefix: "/custom-torrent", prowlarrPanelPrefix: "/custom-prowlarr",
    cloudPanelPrefix: "/custom-cloud", activityPrefix: "/custom-activity",
    storagePrefix: "/custom-storage", mediaPrefix: "/custom-media",
    healthPrefix: "/custom-health", statsPrefix: "/custom-stats",
    processingPrefix: "/custom-processing",
  };
  window.__visibilityErrors = [];
  window.addEventListener("error", (event) => window.__visibilityErrors.push(event.message));
  window.addEventListener("unhandledrejection", (event) => window.__visibilityErrors.push(String(event.reason)));
  window.EventSource = class { addEventListener() {} close() {} };
  const now = new Date().toISOString();
  window.__automationPerformance = {
    generatedAt: now, timezone: "UTC", retentionDays: 90,
    coverage: {
      retentionDays: 90, startedAt: "2026-09-01T00:00:00.000Z",
      firstObservedAt: "2026-09-01T00:00:00.000Z", earliestAt: "2026-09-01T00:00:00.000Z",
      latestAt: now, observedDays: 42, totalRecords: 137, seededFromHistory: true,
    },
    windows: {
      "24h": windowFixture("24h", 1, 9),
      "7d": windowFixture("7d", 7, 42),
      "30d": windowFixture("30d", 30, 137),
    },
  };
  window.__statsFixture = {
    stats: {
      totals: { downloaded: 0, uploaded: 0, observedDays: 0 }, daily: [],
      torrentUploads: { startedAt: "2026-12-01T10:00:00.000Z", today: "2026-12-06", timeZone: "UTC", historyDays: 60, daily: [] },
    },
    automationPerformance: window.__automationPerformance,
    ratioThreshold: { threshold: 10 }, ratioAlerts: [],
  };
  const statsMockFetch = async (url) => {
    const route = String(url);
    let body = {};
    let status = 200;
    window.__fetchLog = window.__fetchLog || [];
    window.__fetchLog.push(route);
    const pathOnly = route.split("#")[0].split("?")[0];
    if (pathOnly.endsWith("/session")) body = { csrfToken: "synthetic-token" };
    else if (pathOnly.endsWith("/stats")) body = window.__statsFixture;
    else if (pathOnly.endsWith("/data")) body = {};
    else if (pathOnly.includes("/stats")) body = window.__statsFixture;
    else if (pathOnly.includes("/data")) body = {};
    else { status = 404; body = { detail: { code: "not_found", message: "Route absente du mock", recovery: "Réessayer" } }; }
    return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
  };
  window.__fetchInstall = "pending";
  try { window.fetch = statsMockFetch; globalThis.fetch = statsMockFetch; window.__fetchInstall = (typeof fetch === "function" && fetch === statsMockFetch) ? "ok" : "mismatch:" + typeof fetch; } catch (e) { window.__fetchInstall = "err:" + e.message; }
}

async function homeChecks() {
  const checks = [];
  const out = { ok: false, mode: "home", checks, viewportWidth: window.innerWidth, errors: window.__visibilityErrors || [] };
  const check = (condition, message) => { if (!condition) throw new Error(message); checks.push(message); };
  const waitFor = async (fn, label) => {
    for (let i = 0; i < 200; i += 1) { if (fn()) return; await new Promise((r) => setTimeout(r, 10)); }
    throw new Error("timeout waiting for " + label);
  };
  try {
    await waitFor(() => document.querySelectorAll("[data-processing-card-item]").length === 3, "three processing card items");
    check(true, "processing card renders three items");
    const card = document.querySelector("#processingCard");
    check(Boolean(card), "processing card exists");
    check(!card.hidden, "processing card is visible");
    const counts = document.querySelector("#processingCardCounts").textContent;
    check(counts.includes("1 en cours"), "count chip shows active treatments");
    check(counts.includes("12 terminés"), "count chip shows completed treatments");
    check(counts.includes("1 à vérifier"), "count chip shows treatments to verify");
    const items = [...document.querySelectorAll("[data-processing-card-item]")];
    check(items.length === 3, "card lists at most three items");
    check(!card.querySelector("img"), "remote names render as text, never markup");
    check(items[0].textContent.includes("<img"), "verify item is first and shows its hostile name literally");
    check(items[0].textContent.includes("Destination introuvable"), "verify item shows its short reason");
    check(items[0].textContent.includes("8 s"), "verify item shows its measured duration");
    check(items[1].textContent.includes("Non mesurée"), "active item without duration shows Non mesurée");
    check(!/NaN/.test(card.textContent), "processing card contains no NaN");
    check(items[2].textContent.includes("0 s"), "zero duration stays a measured value");
    const links = [...card.querySelectorAll("a.processing-card-link[data-processing-id]")];
    check(links.length === 3, "each card item links to its detail");
    check(links[0].href.includes("/custom-processing/?id=entry-err"), "entry item links by entry id");
    check(links[0].dataset.processingId === "entry-err", "entry item carries its processing id");
    check(links[2].href.includes("/custom-processing/?id=run-done"), "run-only item links by id");
    check(document.querySelector("#processingCardAllLink").href.includes("/custom-processing/"), "see-all link uses the configured processing prefix");
    items[1].querySelector("a").scrollIntoView({ block: "center", inline: "nearest" });
    await Promise.race([
      new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))),
      new Promise((resolve) => setTimeout(resolve, 250)),
    ]);
    const longLink = links[1];
    longLink.focus();
    const focusDeadline = Date.now() + 1000;
    while (document.activeElement !== longLink && Date.now() < focusDeadline) {
      await new Promise((resolve) => setTimeout(resolve, 10));
      longLink.focus();
    }
    if (document.activeElement !== longLink) {
      const rect = longLink.getBoundingClientRect();
      const active = document.activeElement;
      throw new Error("card link takes keyboard focus (active="
        + (active ? active.tagName + "." + String(active.className || "") : "null")
        + " link=" + Math.round(rect.left) + "," + Math.round(rect.top) + " " + Math.round(rect.width) + "x" + Math.round(rect.height)
        + " visible=" + (rect.width > 0 && rect.height > 0 && rect.bottom > 0 && rect.top < window.innerHeight && rect.right > 0 && rect.left < window.innerWidth) + ")");
    }
    check(document.activeElement === longLink, "card link takes keyboard focus");
    longLink.scrollIntoView({ block: "center", inline: "nearest" });
    const rootElement = document.documentElement;
    out.viewportWidth = window.innerWidth;
    out.scrollWidth = rootElement.scrollWidth;
    out.clientWidth = rootElement.clientWidth;
    check(rootElement.scrollWidth <= rootElement.clientWidth + 1, "no horizontal page overflow");
    check((window.__visibilityErrors || []).length === 0, "no browser errors");
    out.ok = true;
  } catch (error) {
    out.error = String((error && error.message) || error);
    out.firstError = out.error.split("\n")[0];
  }
  const report = document.createElement("pre");
  report.id = "visibility-report";
  report.style.cssText = "display:none;white-space:pre-wrap;overflow-wrap:anywhere;max-width:100%;box-sizing:border-box;padding:12px;background:#101217;color:#e6e8ee;border:1px solid #2a2f3d";
  report.textContent = JSON.stringify(out);
  document.body.appendChild(report);
  try {
    const payload = {
      type: "processing-visibility-report",
      mode: "home",
      viewportWidth: window.innerWidth,
      ok: out.ok,
      checks: out.checks.length,
      firstError: out.ok ? null : (out.firstError || String(out.error || "unknown error").split("\n")[0]),
      error: out.ok ? null : out.error,
      scrollWidth: out.scrollWidth,
      clientWidth: out.clientWidth,
    };
    if (window.parent && window.parent !== window) window.parent.postMessage(payload, "*");
    else window.postMessage(payload, "*");
  } catch (ignored) {}
}

async function statsChecks() {
  const checks = [];
  const out = { ok: false, mode: "stats", checks, viewportWidth: window.innerWidth, errors: window.__visibilityErrors || [], fetchLog: window.__fetchLog || [] };
  const check = (condition, message) => { if (!condition) throw new Error(message); checks.push(message); };
  const waitFor = async (fn, label) => {
    for (let i = 0; i < 200; i += 1) { if (fn()) return; await new Promise((r) => setTimeout(r, 10)); }
    throw new Error("timeout waiting for " + label);
  };
  try {
    await waitFor(() => document.querySelector("#automationPerfWindow"), "automation performance controls");
    check(true, "automation performance panel renders");
    const host = document.querySelector("#automationPerformance");
    check(Boolean(host), "automation performance host exists");
    check(!document.querySelector("#automationPerfEmpty")?.hidden === false || document.querySelector("#automationPerfEmpty")?.hidden === true, "empty state stays hidden when data exists");
    const select = document.querySelector("#automationPerfWindow");
    check(select.value === "7d", "default performance window is 7 days");
    check([...select.options].map((o) => o.value).join(",") === "24h,7d,30d", "performance windows are 24h, 7d and 30d");
    const expectWindow = (value, medianText, label) => {
      select.value = value;
      select.dispatchEvent(new Event("change", { bubbles: true }));
      const summary = document.querySelector("#automationPerfSummary").textContent;
      check(summary.includes(medianText), label + " summary shows its median");
      check(summary.includes("de réussite"), label + " summary shows the success rate");
      check(!/NaN/.test(summary), label + " summary contains no NaN");
      check(summary.includes("Médiane"), label + " summary table has a median column");
      check(summary.includes("Durée totale"), label + " summary table lists total duration");
      const series = document.querySelector("#automationPerfSeriesChart");
      check(series.querySelector("[data-automation-time-chart]"), label + " time chart container is present");
      check(series.querySelector("svg"), label + " series chart renders an SVG");
      check(series.querySelector("svg")?.getAttribute("aria-label")?.includes("Temps avant partage"), label + " series chart is labelled");
      check(series.querySelectorAll("circle").length > 0, label + " time chart draws isolated points");
      const steps = document.querySelector("#automationPerfStepsChart").textContent;
      check(document.querySelector("#automationPerfStepsChart [data-automation-step-chart]"), label + " step chart container is present");
      check(steps.includes("Par étape"), label + " steps chart has a title");
      check(steps.includes("Rangement"), label + " steps chart includes organize");
      check(steps.includes("Temps avant partage"), label + " steps chart includes before-seed");
      check(steps.includes("Barre pleine : médiane"), label + " step chart explains median bars");
      check(steps.includes("Médiane"), label + " steps table has a median column");
      check(document.querySelector("#automationPerfCoverage").textContent.includes("Rétention 90 jours"), label + " coverage mentions 90 days");
      check(!document.querySelector("#automationPerfCoverage").textContent.includes("NaN"), label + " coverage contains no NaN");
    };
    expectWindow("7d", "4,87 s", "7d");
    expectWindow("24h", "4,87 s", "24h");
    expectWindow("30d", "4,87 s", "30d");
    select.value = "7d";
    select.dispatchEvent(new Event("change", { bubbles: true }));
    select.scrollIntoView({ block: "center", inline: "nearest" });
    await Promise.race([
      new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))),
      new Promise((resolve) => setTimeout(resolve, 250)),
    ]);
    select.focus();
    const focusDeadline = Date.now() + 1000;
    while (document.activeElement !== select && Date.now() < focusDeadline) {
      await new Promise((resolve) => setTimeout(resolve, 10));
      select.focus();
    }
    if (document.activeElement !== select) {
      const rect = select.getBoundingClientRect();
      const active = document.activeElement;
      throw new Error("performance window select takes keyboard focus (active="
        + (active ? active.tagName + "." + String(active.className || "") : "null")
        + " select=" + Math.round(rect.left) + "," + Math.round(rect.top) + " " + Math.round(rect.width) + "x" + Math.round(rect.height)
        + " visible=" + (rect.width > 0 && rect.height > 0 && rect.bottom > 0 && rect.top < window.innerHeight && rect.right > 0 && rect.left < window.innerWidth) + ")");
    }
    check(document.activeElement === select, "performance window select takes keyboard focus");
    const rootElement = document.documentElement;
    out.viewportWidth = window.innerWidth;
    out.scrollWidth = rootElement.scrollWidth;
    out.clientWidth = rootElement.clientWidth;
    check(rootElement.scrollWidth <= rootElement.clientWidth + 1, "no horizontal page overflow");
    check((window.__visibilityErrors || []).length === 0, "no browser errors");
    out.ok = true;
  } catch (error) {
    out.error = String((error && error.message) || error);
    out.firstError = out.error.split("\n")[0];
  }
  const report = document.createElement("pre");
  report.id = "visibility-report";
  report.style.cssText = "display:none;white-space:pre-wrap;overflow-wrap:anywhere;max-width:100%;box-sizing:border-box;padding:12px;background:#101217;color:#e6e8ee;border:1px solid #2a2f3d";
  report.textContent = JSON.stringify(out);
  const dbg = document.createElement("pre");
  dbg.id = "fetch-log";
  dbg.textContent = "FETCHINSTALL:" + String(window.__fetchInstall || "") + " FETCHLOG:" + JSON.stringify(window.__fetchLog || []) + " ERRORS:" + JSON.stringify(window.__visibilityErrors || []);
  document.body.appendChild(report);
  document.body.appendChild(dbg);
  try {
    const payload = {
      type: "processing-visibility-report",
      mode: "stats",
      viewportWidth: window.innerWidth,
      ok: out.ok,
      checks: out.checks.length,
      firstError: out.ok ? null : (out.firstError || String(out.error || "unknown error").split("\n")[0]),
      error: out.ok ? null : out.error,
      scrollWidth: out.scrollWidth,
      clientWidth: out.clientWidth,
    };
    if (window.parent && window.parent !== window) window.parent.postMessage(payload, "*");
    else window.postMessage(payload, "*");
  } catch (ignored) {}
}

function finishReport(out, mode) {
  const report = document.createElement("pre");
  report.id = "visibility-report";
  report.style.cssText = "display:none;white-space:pre-wrap;overflow-wrap:anywhere;max-width:100%;box-sizing:border-box;padding:12px;background:#101217;color:#e6e8ee;border:1px solid #2a2f3d";
  report.textContent = JSON.stringify(out);
  document.body.appendChild(report);
  try {
    const payload = {
      type: "processing-visibility-report",
      mode,
      viewportWidth: window.innerWidth,
      ok: out.ok,
      checks: out.checks.length,
      firstError: out.ok ? null : (out.firstError || String(out.error || "unknown error").split("\n")[0]),
      error: out.ok ? null : out.error,
      scrollWidth: out.scrollWidth,
      clientWidth: out.clientWidth,
    };
    if (window.parent && window.parent !== window) window.parent.postMessage(payload, "*");
    else window.postMessage(payload, "*");
  } catch (ignored) {
    // Standalone fixture: the hidden report above is enough.
  }
}

function buildFixture(page, mode) {
  const sourcePage = page === "home" ? "index.html" : "stats.html";
  const bundle = page === "home" ? "app.min.js" : "console.min.js";
  const css = page === "home" ? "app.min.css" : "console.min.css";
  let html = fs.readFileSync(path.join(staticDir, sourcePage), "utf8");
  html = html.replace(/<script\b[^>]*src=["'][^"']+["'][^>]*><\/script>/g, "");
  html = html.replace(new RegExp('href="\\./static/dist/' + css + '(?:\\?[^"]*)?"'), 'href="./dist/' + css + '"');
  const setup = page === "home" ? homeSetup : statsSetup;
  const checks = page === "home" ? homeChecks : statsChecks;
  const helpers = page === "stats" ? "<script>" + metric.toString() + ";" + windowFixture.toString() + ";</script>" : "";
  const boot = helpers + "<script>(" + setup.toString() + ")();</script>"
    + '<script src="./dist/' + bundle + '"></script>'
    + "<script>window.addEventListener(\"load\", () => (" + checks.toString() + ")());</script>";
  return html.replace("</body>", boot + "</body>");
}

function wrapperHtml(fixtureName, width) {
  return "<!doctype html><meta charset=\"utf-8\"><style>html,body{margin:0;background:#07080b}iframe{display:block;width:"
    + width + "px;height:1100px;border:0}pre{white-space:pre-wrap;overflow-wrap:anywhere;padding:12px;background:#101217;color:#e6e8ee;border-top:1px solid #2a2f3d}</style>"
    + '<iframe src="./' + fixtureName + '"></iframe>'
    + '<script>(() => { window.addEventListener("message", (event) => { const data = event.data; if (!data || data.type !== "processing-visibility-report") return; const pre = document.createElement("pre"); pre.id = "visibility-report"; pre.hidden = true; pre.textContent = JSON.stringify(data); document.body.appendChild(pre); if (window.parent && window.parent !== window) window.parent.postMessage(data, "*"); }); })();</script>';
}

function previewScale(width) {
  if (width <= 400) return 0.9;
  if (width <= 800) return 0.45;
  if (width <= 1100) return 0.34;
  if (width <= 1500) return 0.24;
  return 0.21;
}

function galleryHtml() {
  const results = [];
  const previews = [];
  const queue = [];
  for (const width of widths) {
    for (const mode of ["home", "stats"]) {
      const label = (mode === "home" ? "Accueil" : "Statistiques") + " " + width + " px";
      results.push('<li id="result-' + mode + "-" + width + '" data-mode="' + mode + '" data-width="' + width + '">En attente — ' + label + "</li>");
      const scale = previewScale(width);
      const fixture = "visibility-" + mode + ".html";
      const wrapper = "wrapper-" + mode + "-" + width + ".html";
      queue.push({ mode, width });
      previews.push(
        '<section id="preview-' + mode + "-" + width + '"><h3>' + label + '</h3><p><a href="./' + wrapper + '">Ouvrir en pleine taille (' + width + " px)</a></p>"
        + '<div class="preview" style="width:' + Math.round(width * scale) + "px;height:" + Math.round(1100 * scale) + 'px">'
        + '<iframe data-src="./' + fixture + '" width="' + width + '" height="1100" title="' + label + '" style="transform:scale(' + scale + ')"></iframe></div></section>',
      );
    }
  }
  const listener = "<script>(() => {"
    + "const list = document.querySelector('#processing-results-list');"
    + "const summary = document.querySelector('#processing-results-summary');"
    + "const seen = new Map();"
    + "const queue = " + JSON.stringify(queue) + ";"
    + "let index = 0; let timer = null;"
    + "function refresh() { const lines = [...list.children]; const okCount = lines.filter((li) => li.className === 'ok').length; const koCount = lines.filter((li) => li.className === 'ko').length; summary.textContent = seen.size + ' / ' + lines.length + ' résultats reçus — ' + okCount + ' succès, ' + koCount + ' échec(s).'; }"
    + "function retire() { const done = queue[index - 1]; if (!done) return; const section = document.querySelector('#preview-' + done.mode + '-' + done.width); if (!section) return; const frame = section.querySelector('iframe'); if (frame) { frame.removeAttribute('src'); frame.src = 'about:blank'; } section.querySelectorAll('.preview').forEach((node) => { node.style.visibility = 'hidden'; }); }"
    + "function advance() { if (timer) { clearTimeout(timer); timer = null; } retire(); index += 1; loadNext(); }"
    + "function timeoutCurrent() { const item = queue[index]; if (!item) return; const key = item.mode + '-' + item.width; const result = document.querySelector('#result-' + key); if (result && !seen.has(key)) { seen.set(key, { ok: false }); result.className = 'ko'; result.textContent = '✗ ' + (item.mode === 'home' ? 'Accueil' : 'Statistiques') + ' ' + item.width + ' px — aucun résultat sous 15 s'; } refresh(); advance(); }"
    + "function loadNext() { if (index >= queue.length) { summary.textContent = seen.size + ' / ' + queue.length + ' résultats reçus — série terminée.'; return; } const item = queue[index]; const section = document.querySelector('#preview-' + item.mode + '-' + item.width); if (!section) { advance(); return; } section.scrollIntoView({ block: 'start' }); const frame = section.querySelector('iframe'); if (!frame) { advance(); return; } if (!frame.getAttribute('src')) frame.setAttribute('src', frame.getAttribute('data-src')); timer = setTimeout(timeoutCurrent, 15000); }"
    + "window.addEventListener('message', (event) => {"
    + "const data = event.data;"
    + "if (!data || data.type !== 'processing-visibility-report') return;"
    + "if (seen.has(data.mode + '-' + data.viewportWidth)) return;"
    + "const key = data.mode + '-' + data.viewportWidth;"
    + "const item = document.querySelector('#result-' + data.mode + '-' + data.viewportWidth);"
    + "if (!item) return;"
    + "seen.set(key, data);"
    + "if (data.ok) { item.className = 'ok'; item.textContent = '✓ ' + (data.mode === 'home' ? 'Accueil' : 'Statistiques') + ' ' + data.viewportWidth + ' px — succès (' + data.checks + ' vérifications)'; }"
    + "else { item.className = 'ko'; item.textContent = '✗ ' + (data.mode === 'home' ? 'Accueil' : 'Statistiques') + ' ' + data.viewportWidth + ' px — ' + (data.firstError || 'erreur inconnue'); }"
    + "refresh();"
    + "advance();"
    + "});"
    + "refresh();"
    + "loadNext();"
    + "})();</script>";
  return "<!doctype html><html lang=\"fr\"><head><meta charset=\"utf-8\"><title>Traitements et performances — fixtures navigateur</title><style>"
    + "body{margin:0;background:#07080b;color:#e6e8ee;font-family:system-ui,sans-serif;padding:24px}"
    + "a{color:#9db4ff}iframe{border:1px solid #2a2f3d;background:#07080b;transform-origin:top left;display:block}"
    + ".preview{overflow:hidden;border:1px solid #2a2f3d;background:#07080b}section{margin:0 0 40px}"
    + "#processing-results{border:1px solid #2a2f3d;background:#101217;padding:16px 20px;margin-bottom:40px}"
    + "#processing-results-list{line-height:1.7}#processing-results-list .ok{color:#5ee6a8}#processing-results-list .ko{color:#ff6b72}"
    + "</style></head><body>"
    + "<h1>Carte Traitements et performances — fixtures synthétiques</h1>"
    + "<p>Données fictives injectées dans la vraie page d’accueil et la vraie page Statistiques, ouvertes en file://. Aucun accès cross-frame au DOM : chaque aperçu envoie son résultat par postMessage.</p>"
    + '<section id="processing-results"><h2>Résultats des vérifications</h2>'
    + '<p id="processing-results-summary">En attente des aperçus…</p>'
    + '<ul id="processing-results-list">' + results.join("") + "</ul></section>"
    + previews.join("\n")
    + listener
    + "</body></html>";
}

function generateFixtures() {
  fs.mkdirSync(path.join(output, "dist"), { recursive: true });
  fs.mkdirSync(path.join(output, "fonts"), { recursive: true });
  for (const name of ["app.min.css", "console.min.css", "app.min.js", "console.min.js"]) {
    const source = path.join(staticDir, "dist", name);
    assert.ok(fs.existsSync(source), "missing " + source + "; run torrent-panel/build.py first");
    fs.copyFileSync(source, path.join(output, "dist", name));
  }
  const font = path.join(staticDir, "fonts", "Inter-Variable.woff2");
  assert.ok(fs.existsSync(font), "missing " + font + "; run torrent-panel/build.py first");
  fs.copyFileSync(font, path.join(output, "fonts", "Inter-Variable.woff2"));
  fs.writeFileSync(path.join(output, "visibility-home.html"), buildFixture("home", "home"), "utf8");
  fs.writeFileSync(path.join(output, "visibility-stats.html"), buildFixture("stats", "stats"), "utf8");
  for (const width of widths) {
    fs.writeFileSync(path.join(output, "wrapper-home-" + width + ".html"), wrapperHtml("visibility-home.html", width), "utf8");
    fs.writeFileSync(path.join(output, "wrapper-stats-" + width + ".html"), wrapperHtml("visibility-stats.html", width), "utf8");
  }
  fs.writeFileSync(path.join(output, "index.html"), galleryHtml(), "utf8");
  fs.writeFileSync(path.join(output, "README.md"), [
    "# Fixtures navigateur — lots 4 et 5",
    "",
    "Ouvrir directement le fichier index.html en file:// (Safari suffit, aucun serveur HTTP) :",
    "",
    "    open " + pathToFileURL(path.join(output, "index.html")).href,
    "",
    "En haut de la page, les résultats (accueil et statistiques à " + widths.join(", ") + " px) se remplissent au fur et à mesure que chaque aperçu affiche le sien par postMessage : succès avec le nombre de vérifications, ou première erreur avec la largeur concernée. Les aperçus réduits sont en dessous, un seul cadre actif à la fois. Les liens pleine taille ouvrent un wrapper d'une seule largeur.",
    "",
    "Tous les assets sont relatifs (dist/, fonts/), donc compatibles file://.",
    "",
  ].join("\n"), "utf8");
}

function printFixtureInstructions() {
  console.log("Visibility fixtures: " + output);
  console.log("Open this file:// gallery in a browser (no HTTP server needed):");
  console.log(pathToFileURL(path.join(output, "index.html")).href);
  console.log("The home/stats results appear at the top via postMessage; scaled previews are below.");
}

function runChrome(args, label) {
  const result = spawnSync(chrome, args, { encoding: "utf8", maxBuffer: 16 * 1024 * 1024, timeout: 30000 });
  if (result.error || result.signal || result.status !== 0) {
    const tail = String(result.stderr || "").split("\n").slice(-2).join(" ");
    const failure = new Error(label + ": Chrome failed (status " + result.status + ", signal " + result.signal + ", error " + (result.error || "none") + ") " + tail);
    failure.chromeFailure = true;
    throw failure;
  }
  return result;
}

function screenshot(wrapperName, width, kind) {
  const shot = path.join(output, "visibility-" + kind + "-" + width + ".png");
  runChrome([
    "--headless=new", "--no-sandbox", "--disable-gpu", "--allow-file-access-from-files",
    "--user-data-dir=" + path.join(output, "profile-" + kind + "-" + width),
    "--hide-scrollbars", "--run-all-compositor-stages-before-draw", "--virtual-time-budget=6000",
    "--window-size=" + Math.max(500, width) + ",1100", "--screenshot=" + shot, pathToFileURL(path.join(output, wrapperName)).href,
  ], "screenshot " + kind + " " + width + "px");
  if (width < 500 && fs.existsSync("/usr/bin/sips")) {
    const cropped = shot.replace(/\.png$/, "-cropped.png");
    const crop = spawnSync("/usr/bin/sips", ["--cropToHeightWidth", "1100", String(width), "--cropOffset", "0", "1", shot, "--out", cropped], { encoding: "utf8" });
    assert.equal(crop.status, 0, crop.stderr || String(crop.error));
    fs.renameSync(cropped, shot);
  }
  return shot;
}

generateFixtures();

if (fixturesOnly) {
  printFixtureInstructions();
  process.exit(0);
}

try {
  assert.ok(chrome, "no Chrome/Chromium executable found (set CHROME_PATH)");
  for (const width of widths) {
    if (screenshots) {
      console.log("visibility home " + width + "px screenshot: " + screenshot("wrapper-home-" + width + ".html", width, "home"));
      console.log("visibility stats " + width + "px screenshot: " + screenshot("wrapper-stats-" + width + ".html", width, "stats"));
    }
    const assertWrapper = (wrapperName, label) => {
      const result = runChrome([
        "--headless=new", "--no-sandbox", "--disable-gpu", "--allow-file-access-from-files",
        "--user-data-dir=" + path.join(output, "profile-assert-" + label + "-" + width),
        "--hide-scrollbars", "--virtual-time-budget=6000", "--window-size=" + Math.max(500, width) + ",1100",
        "--dump-dom", pathToFileURL(path.join(output, wrapperName)).href,
      ], "assert " + label + " " + width + "px");
      const match = result.stdout.match(/<pre id="visibility-report"[^>]*>([\s\S]*?)<\/pre>/);
      assert.ok(match, label + " " + width + ": browser report missing");
      const report = JSON.parse(match[1].replace(/&quot;/g, '"').replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&amp;/g, "&"));
      assert.equal(report.ok, true, label + " " + width + "px report: " + JSON.stringify(report, null, 2));
      assert.equal(report.viewportWidth, width, label + " " + width + "px: actual browser viewport must match");
      assert.ok(report.scrollWidth <= report.clientWidth + 1, label + " " + width + "px: horizontal overflow");
      const checkCount = typeof report.checks === "number" ? report.checks : report.checks.length;
      console.log("visibility " + label + " " + width + "px: " + checkCount + " browser checks passed");
    };
    assertWrapper("wrapper-home-" + width + ".html", "home");
    assertWrapper("wrapper-stats-" + width + ".html", "stats");
  }
  console.log("Visibility browser artifacts: " + output);
} catch (error) {
  printFixtureInstructions();
  if (error && error.chromeFailure) {
    console.error(error.message);
    console.error("Headless Chrome could not run in this environment; rerun with PROCESSING_VISIBILITY_FIXTURES=1 and open the generated file:// gallery, whose top lists the results via postMessage.");
  }
  throw error;
}

