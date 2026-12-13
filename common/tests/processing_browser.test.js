// Real page (processing.html) and production bundle (dist/), synthetic API
// data only. This never contacts qBittorrent, rclone or Jellyfin.
//
// Default mode drives headless Chrome at 375/768/1024/1440/1600 px through
// iframe wrappers, asserts the visible in-page report for every width and
// captures list + detail screenshots.
//
// Fallback mode (headless Chrome cannot start, e.g. SIGABRT under a sandbox):
//   PROCESSING_BROWSER_FIXTURES=1 node common/tests/processing_browser.test.js
// generates a self-contained fixture folder (page copies, dist assets,
// fonts, per-width iframe wrappers and an index gallery). The gallery is
// plain file:// : its top lists the 10 list/detail results collected by
// postMessage from every preview iframe (no cross-frame DOM access, no
// local HTTP server needed), and each size preview is shown scaled below.
//   open file://<fixtures folder>/index.html
// Overrides: PROCESSING_BROWSER_OUTPUT=<dir>,
// PROCESSING_BROWSER_SCREENSHOTS=0, PROCESSING_BROWSER_WIDTHS=375,768,...
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { spawnSync } = require("node:child_process");
const { pathToFileURL } = require("node:url");

const root = path.resolve(__dirname, "../..");
const staticDir = path.join(root, "torrent-panel/torrent_panel/static");
const widths = process.env.PROCESSING_BROWSER_WIDTHS
  ? process.env.PROCESSING_BROWSER_WIDTHS.split(",").map(Number).filter(Number.isFinite)
  : [375, 768, 1024, 1440, 1600];
const fixturesOnly = process.env.PROCESSING_BROWSER_FIXTURES === "1";
const screenshots = process.env.PROCESSING_BROWSER_SCREENSHOTS !== "0";
const output = process.env.PROCESSING_BROWSER_OUTPUT
  ? path.resolve(process.env.PROCESSING_BROWSER_OUTPUT)
  : fs.mkdtempSync(path.join(os.tmpdir(), "dashboard-processing-"));
const chrome = [
  process.env.CHROME_PATH,
  "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
  "/usr/bin/google-chrome",
  "/usr/bin/chromium",
  "/usr/bin/chromium-browser",
].filter(Boolean).find((candidate) => fs.existsSync(candidate));

function fixtureSetup() {
  window.__DASHBOARD_CONSOLE_CONFIG__ = {
    section: "processing",
    publicPrefix: "/custom-processing",
    apiPrefix: "/custom/api",
    processingPrefix: "/custom-processing",
  };
  window.__processingErrors = [];
  window.addEventListener("error", (event) => window.__processingErrors.push(event.message));
  window.addEventListener("unhandledrejection", (event) => window.__processingErrors.push(String(event.reason)));
  window.EventSource = class { addEventListener() {} close() {} };
  const longName = "Archive complete avec un nom extremement long destine aux petits ecrans " + "x".repeat(140);
  window.__processingFixture = {
    enabled: true,
    historyLimit: 60,
    generatedAt: new Date().toISOString(),
    items: [
      {
        id: "id-active", entryId: "id-active", runId: "run-active", hash: "aaa111",
        name: longName, category: "active", statusLabel: "Déplacement",
        stage: "moving", stageLabel: "Déplacement",
        startedAt: new Date(Date.now() - 42000).toISOString(), durationSeconds: null,
        stageDurations: { moving: 4.87 }, stages: ["queued", "moving"],
        events: [{ stage: "moving", label: "Déplacement", at: new Date().toISOString(), activeStages: ["moving"] }],
        steps: { organize: { status: "success", result: "En cours" } }, durations: {},
      },
      {
        id: "id-done", entryId: "id-done", runId: "run-done", hash: "bbb222bbb222bbb222",
        name: "Film termine <img src=x onerror=alert(1)>", category: "completed",
        statusLabel: "Terminé", stage: "completed", stageLabel: "Rangement terminé",
        startedAt: "2026-12-01T10:00:00.000Z", finishedAt: "2026-12-01T10:00:05.000Z",
        durationSeconds: 4.87, stageDurations: { moving: 3, verifying: 1.42 },
        stages: ["queued", "moving", "verifying", "completed"],
        events: [
          { stage: "queued", label: "En attente", at: "2026-12-01T10:00:00.000Z", activeStages: ["queued"] },
          { stage: "moving", label: "Déplacement", at: "2026-12-01T10:00:01.000Z", activeStages: ["moving", "verifying"] },
        ],
        steps: {
          organize: { status: "success", result: "Déplacé" },
          jellyfin: { status: "success", result: "Scan accepté" },
        },
        durations: { beforeSeedSeconds: 4.2, pausedSeconds: 1.5, organizeSeconds: 3.1 },
        destinationPath: "qbittorrent/Films/Film termine",
      },
      {
        id: "id-error", entryId: "id-error", runId: "run-error", hash: "ccc333",
        name: "Série en erreur partielle", category: "verify",
        statusLabel: "Intervention nécessaire", stage: "partial_failure",
        stageLabel: "Intervention nécessaire", failedStage: "moving",
        reason: "Destination introuvable", startedAt: "2026-12-01T11:00:00.000Z",
        durationSeconds: 8.3, stageDurations: { moving: 2 }, stages: ["moving"],
        events: [], steps: { organize: { status: "failed", result: "Échec" } }, durations: {},
      },
      {
        id: "id-skip", entryId: "id-skip", runId: "run-skip", hash: "ddd444",
        name: "Livre ignore volontairement", category: "skipped",
        statusLabel: "Ignoré", stage: "skipped", stageLabel: "Rangement ignoré",
        startedAt: "2026-12-01T12:00:00.000Z", durationSeconds: 0,
        stageDurations: {}, stages: [], events: [],
        steps: { organize: { status: "skipped", organizeStatus: "skipped", result: "Ignoré" } },
        durations: {},
      },
    ],
  };
  window.fetch = async (url) => {
    const route = String(url);
    const body = route.endsWith("/session")
      ? { csrfToken: "synthetic-token" }
      : route.includes("media-workflows/processing")
        ? window.__processingFixture
        : {};
    return new Response(JSON.stringify(body), { headers: { "Content-Type": "application/json" } });
  };
}

async function browserChecks(mode) {
  const checks = [];
  const out = { ok: false, mode, checks, viewportWidth: window.innerWidth, errors: window.__processingErrors || [] };
  const check = (condition, message) => { if (!condition) throw new Error(message); checks.push(message); };
  const waitFor = async (fn, label) => {
    for (let i = 0; i < 150; i += 1) { if (fn()) return; await new Promise((r) => setTimeout(r, 10)); }
    throw new Error("timeout waiting for " + label);
  };
  const rows = () => [...document.querySelectorAll(".processing-row")];
  const rowByText = (needle) => rows().find((row) => row.textContent.includes(needle));
  const detailButton = (row) => row.querySelector(".processing-row-button");
  try {
    await waitFor(() => rows().length === 4, "four synthetic rows");
    check(true, "four synthetic rows rendered");
    const list = document.querySelector("#processingList");
    check(list.getAttribute("aria-busy") === "false", "list leaves the busy state after loading");
    check(!list.querySelector("img"), "remote names render as text, never markup");
    check(list.textContent.includes("<img"), "hostile name is shown literally as text");
    const longRow = rowByText("extremement long");
    check(Boolean(longRow), "very long name row is present");
    const longName = longRow.querySelector(".processing-row-name");
    check(longName.textContent.length > 100, "long name is rendered in full");
    check(longName.getBoundingClientRect().width <= list.getBoundingClientRect().width + 1, "long name wraps inside its row");

    const summary = document.querySelector("#summaryGrid").textContent;
    for (const label of ["En cours", "Terminés", "À vérifier", "Durée médiane"]) {
      check(summary.includes(label), "summary shows " + label);
    }

    const clickFilter = (name) => document.querySelector('[data-filter="' + name + '"]').click();
    clickFilter("completed");
    check(rows().length === 1 && rowByText("Film termine"), "completed filter shows only the finished row");
    check(document.querySelector('[data-filter="completed"]').getAttribute("aria-pressed") === "true", "active filter is pressed");
    check(document.querySelector('[data-filter="all"]').getAttribute("aria-pressed") === "false", "inactive filters are not pressed");
    clickFilter("verify");
    check(rows().length === 1 && rowByText("Série en erreur"), "verify filter shows only the partial failure");
    clickFilter("skipped");
    check(rows().length === 1 && rowByText("ignore"), "skipped filter shows only the ignored row");
    clickFilter("active");
    check(rows().length === 1 && rowByText("extremement long"), "active filter shows only the running row");
    clickFilter("all");
    check(rows().length === 4, "all filter restores every row");

    const search = document.querySelector("#processingSearch");
    search.value = "TERMINE";
    search.dispatchEvent(new Event("input", { bubbles: true }));
    check(rows().length === 1 && rowByText("Film termine"), "search matches names case-insensitively");
    search.value = "zzz-introuvable";
    search.dispatchEvent(new Event("input", { bubbles: true }));
    check(rows().length === 0 && list.textContent.includes("Aucun résultat"), "empty search explains itself");
    search.value = "";
    search.dispatchEvent(new Event("input", { bubbles: true }));
    check(rows().length === 4, "clearing the search restores every row");

    const touchTargets = [...document.querySelectorAll(".processing-filter, .processing-row-button, #processingSearch")]
      .filter((node) => node.getClientRects().length > 0);
    check(touchTargets.every((node) => node.getBoundingClientRect().height >= 44), "filters, search and row buttons are at least 44px high");
    check(detailButton(rowByText("Film termine")).getBoundingClientRect().width >= 44, "row detail button is at least 44px wide");

    const doneRow = rowByText("Film termine");
    const button = detailButton(doneRow);
    button.scrollIntoView({ block: "center", inline: "nearest" });
    await Promise.race([
      new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))),
      new Promise((resolve) => setTimeout(resolve, 250)),
    ]);
    button.focus();
    const focusDeadline = Date.now() + 1000;
    while (document.activeElement !== button && Date.now() < focusDeadline) {
      await new Promise((resolve) => setTimeout(resolve, 10));
      button.focus();
    }
    if (document.activeElement !== button) {
      const rect = button.getBoundingClientRect();
      const active = document.activeElement;
      const diag = "active=" + (active ? active.tagName + "." + String(active.className || "") : "null")
        + " button=" + Math.round(rect.left) + "," + Math.round(rect.top) + " " + Math.round(rect.width) + "x" + Math.round(rect.height)
        + " viewport=" + window.innerWidth + "x" + window.innerHeight
        + " visible=" + (rect.width > 0 && rect.height > 0 && rect.bottom > 0 && rect.top < window.innerHeight && rect.right > 0 && rect.left < window.innerWidth);
      throw new Error("row button takes keyboard focus (" + diag + ")");
    }
    check(document.activeElement === button, "row button takes keyboard focus");
    check(!/NaN/.test(document.querySelector("#processingList").textContent), "row labels contain no NaN");
    button.click();
    const dialog = document.querySelector("#processingDetail");
    check(dialog.open, "detail dialog opens from the row button");
    check(dialog.contains(document.activeElement), "focus moves inside the dialog");
    check(document.querySelector("#processingDetailTitle").textContent === doneRow.querySelector(".processing-row-name").textContent, "detail title matches the selected row");
    const body = document.querySelector("#processingDetailBody");
    check(body.textContent.includes("Chronologie"), "detail shows the chronology");
    check(body.textContent.includes("Durées"), "detail shows durations");
    check(body.textContent.includes("simultané"), "detail notes simultaneous stages");
    const torrentLink = dialog.querySelector('a[data-focus-key="torrent"]');
    check(torrentLink?.href.includes("view=torrents"), "detail links back to the torrent list");
    check(torrentLink?.href.includes("hash=bbb222bbb222bbb222"), "detail torrent link targets the exact hash");
    check(!torrentLink?.href.includes("search="), "detail torrent link does not fall back to a name search");
    check(torrentLink?.getAttribute("aria-label") === "Voir le torrent bbb222bbb222…", "detail torrent label truncates the hash");
    check(body.textContent.includes("4,87 s"), "detail total duration uses a comma decimal");
    check(body.textContent.includes("1,42 s"), "detail stage duration uses a comma decimal");
    check(document.querySelector("#summaryGrid").textContent.includes("4,87 s"), "summary median duration uses a comma decimal");
    check(dialog.querySelector('a[data-focus-key="folder"]')?.href.includes("Films"), "detail links to the validated destination folder");
    check(body.scrollWidth <= body.clientWidth + 1, "detail body does not overflow horizontally");

    const first = dialog.querySelector('[data-focus-key="close"]');
    const focusables = [...dialog.querySelectorAll('button:not(:disabled), [href]')].filter((node) => !node.hidden);
    const last = focusables[focusables.length - 1];
    last.focus();
    check(document.activeElement === last, "last dialog control can be focused");
    last.dispatchEvent(new KeyboardEvent("keydown", { key: "Tab", bubbles: true, cancelable: true }));
    check(document.activeElement === first, "Tab wraps from the last to the first dialog control");
    const closed = new Promise((resolve) => dialog.addEventListener("close", resolve, { once: true }));
    dialog.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }));
    out.escapeClosedNative = !dialog.open;
    if (dialog.open) first.click();
    await Promise.race([closed, new Promise((resolve) => setTimeout(resolve, 1000))]);
    check(!dialog.open, "dialog closes");
    const restoreDeadline = Date.now() + 1000;
    while (document.activeElement !== button && Date.now() < restoreDeadline) {
      await new Promise((resolve) => setTimeout(resolve, 10));
    }
    check(document.activeElement === button, "focus returns to the invoking row button");
    check(!new URL(window.location.href).searchParams.has("id"), "closing the dialog clears the selection from the URL");

    const rootElement = document.documentElement;
    out.viewportWidth = window.innerWidth;
    out.scrollWidth = rootElement.scrollWidth;
    out.clientWidth = rootElement.clientWidth;
    out.overflowElements = [...document.querySelectorAll("main *")]
      .map((node) => ({ node, rect: node.getBoundingClientRect() }))
      .filter(({ rect }) => rect.width > 0 && rect.height > 0 && rect.right > rootElement.clientWidth + 1)
      .map(({ node, rect }) => node.tagName.toLowerCase() + "." + String(node.className || "").split(" ").join(".") + "@" + Math.round(rect.right))
      .slice(0, 20);
    check(rootElement.scrollWidth <= rootElement.clientWidth + 1, "no horizontal page overflow");
    check(out.overflowElements.length === 0, "no main content overflows the viewport (" + out.overflowElements.join(", ") + ")");
    check((window.__processingErrors || []).length === 0, "no browser errors");

    if (mode === "detail") {
      detailButton(rowByText("Film termine")).click();
      const reopenDeadline = Date.now() + 1000;
      while (!dialog.open && Date.now() < reopenDeadline) {
        await new Promise((resolve) => setTimeout(resolve, 10));
      }
      check(dialog.open, "detail reopened for capture");
    }
    out.ok = true;
  } catch (error) {
    out.error = String((error && error.message) || error);
    out.firstError = out.error.split("\n")[0];
  }
  const report = document.createElement("pre");
  report.id = "processing-report";
  report.style.cssText = "display:none;white-space:pre-wrap;overflow-wrap:anywhere;max-width:100%;box-sizing:border-box;padding:12px;background:#101217;color:#e6e8ee;border:1px solid #2a2f3d";
  report.textContent = JSON.stringify(out);
  document.body.appendChild(report);
  try {
    const payload = {
      type: "processing-browser-report",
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
    // Standalone fixture: the visible report above is enough.
  }
}

function buildFixture(mode) {
  let html = fs.readFileSync(path.join(staticDir, "processing.html"), "utf8");
  html = html.replace(/<script\b[^>]*src=["'][^"']+["'][^>]*><\/script>/g, "");
  html = html.replace(/href="\.\/static\/dist\/console\.min\.css(?:\?[^"]*)?"/, 'href="./dist/console.min.css"');
  const boot = "<script>(" + fixtureSetup.toString() + ")();</script>"
    + '<script src="./dist/console.min.js"></script>'
    + "<script>window.addEventListener(\"load\", () => (" + browserChecks.toString() + ")(" + JSON.stringify(mode) + "));</script>";
  return html.replace("</body>", boot + "</body>");
}

function wrapperHtml(fixtureName, width) {
  return "<!doctype html><meta charset=\"utf-8\"><style>html,body{margin:0;background:#07080b}iframe{display:block;width:"
    + width + "px;height:1100px;border:0}pre{white-space:pre-wrap;overflow-wrap:anywhere;padding:12px;background:#101217;color:#e6e8ee;border-top:1px solid #2a2f3d}</style>"
    + '<iframe src="./' + fixtureName + '"></iframe>'
    + '<script>(() => { window.addEventListener("message", (event) => { const data = event.data; if (!data || data.type !== "processing-browser-report") return; const pre = document.createElement("pre"); pre.id = "processing-report"; pre.hidden = true; pre.textContent = JSON.stringify(data); document.body.appendChild(pre); if (window.parent && window.parent !== window) window.parent.postMessage(data, "*"); }); })();</script>';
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
    for (const mode of ["list", "detail"]) {
      const label = (mode === "list" ? "Liste" : "Détail") + " " + width + " px";
      results.push('<li id="result-' + mode + "-" + width + '" data-mode="' + mode + '" data-width="' + width + '">En attente — ' + label + "</li>");
      const scale = previewScale(width);
      const fixture = "processing-" + mode + ".html";
      const wrapper = "wrapper-" + mode + "-" + width + ".html";
      queue.push({ mode, width });
      previews.push(
        '<section id="preview-' + mode + "-" + width + '"><h3>' + label + '</h3><p><a href="./' + wrapper + '">Ouvrir en pleine taille (' + width + " px)</a></p>"
        + '<div class="preview" style="width:' + Math.round(width * scale) + "px;height:" + Math.round(1100 * scale) + 'px">'
        + '<iframe data-src="./' + fixture + '" width="' + width + '" height="1100" title="Traitements — ' + label + '" style="transform:scale(' + scale + ')"></iframe></div></section>',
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
    + "function timeoutCurrent() { const item = queue[index]; if (!item) return; const key = item.mode + '-' + item.width; const result = document.querySelector('#result-' + key); if (result && !seen.has(key)) { seen.set(key, { ok: false }); result.className = 'ko'; result.textContent = '✗ ' + (item.mode === 'list' ? 'Liste' : 'Détail') + ' ' + item.width + ' px — aucun résultat sous 15 s'; } refresh(); advance(); }"
    + "function loadNext() { if (index >= queue.length) { summary.textContent = seen.size + ' / ' + queue.length + ' résultats reçus — série terminée.'; return; } const item = queue[index]; const section = document.querySelector('#preview-' + item.mode + '-' + item.width); if (!section) { advance(); return; } section.scrollIntoView({ block: 'start' }); const frame = section.querySelector('iframe'); if (!frame) { advance(); return; } if (!frame.getAttribute('src')) frame.setAttribute('src', frame.getAttribute('data-src')); timer = setTimeout(timeoutCurrent, 15000); }"
    + "window.addEventListener('message', (event) => {"
    + "const data = event.data;"
    + "if (!data || data.type !== 'processing-browser-report') return;"
    + "if (seen.has(data.mode + '-' + data.viewportWidth)) return;"
    + "const key = data.mode + '-' + data.viewportWidth;"
    + "const item = document.querySelector('#result-' + data.mode + '-' + data.viewportWidth);"
    + "if (!item) return;"
    + "seen.set(key, data);"
    + "if (data.ok) { item.className = 'ok'; item.textContent = '✓ ' + (data.mode === 'list' ? 'Liste' : 'Détail') + ' ' + data.viewportWidth + ' px — succès (' + data.checks + ' vérifications)'; }"
    + "else { item.className = 'ko'; item.textContent = '✗ ' + (data.mode === 'list' ? 'Liste' : 'Détail') + ' ' + data.viewportWidth + ' px — ' + (data.firstError || 'erreur inconnue'); }"
    + "refresh();"
    + "advance();"
    + "});"
    + "refresh();"
    + "loadNext();"
    + "})();</script>";
  return "<!doctype html><html lang=\"fr\"><head><meta charset=\"utf-8\"><title>Traitements — fixtures navigateur</title><style>"
    + "body{margin:0;background:#07080b;color:#e6e8ee;font-family:system-ui,sans-serif;padding:24px}"
    + "a{color:#9db4ff}iframe{border:1px solid #2a2f3d;background:#07080b;transform-origin:top left;display:block}"
    + ".preview{overflow:hidden;border:1px solid #2a2f3d;background:#07080b}section{margin:0 0 40px}"
    + "#processing-results{border:1px solid #2a2f3d;background:#101217;padding:16px 20px;margin-bottom:40px}"
    + "#processing-results-list{line-height:1.7}#processing-results-list .ok{color:#5ee6a8}#processing-results-list .ko{color:#ff6b72}"
    + "</style></head><body>"
    + "<h1>Page Traitements — fixtures synthétiques</h1>"
    + "<p>Données fictives injectées dans la vraie page et le bundle de production, ouvertes en file://. Aucun accès cross-frame au DOM : chaque aperçu envoie son résultat par postMessage.</p>"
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
  for (const name of ["console.min.css", "console.min.js"]) {
    const source = path.join(staticDir, "dist", name);
    assert.ok(fs.existsSync(source), "missing " + source + "; run torrent-panel/build.py first");
    fs.copyFileSync(source, path.join(output, "dist", name));
  }
  const font = path.join(staticDir, "fonts", "Inter-Variable.woff2");
  assert.ok(fs.existsSync(font), "missing " + font + "; run torrent-panel/build.py first");
  fs.copyFileSync(font, path.join(output, "fonts", "Inter-Variable.woff2"));
  fs.writeFileSync(path.join(output, "processing-list.html"), buildFixture("list"), "utf8");
  fs.writeFileSync(path.join(output, "processing-detail.html"), buildFixture("detail"), "utf8");
  for (const width of widths) {
    fs.writeFileSync(path.join(output, "wrapper-list-" + width + ".html"), wrapperHtml("processing-list.html", width), "utf8");
    fs.writeFileSync(path.join(output, "wrapper-detail-" + width + ".html"), wrapperHtml("processing-detail.html", width), "utf8");
  }
  fs.writeFileSync(path.join(output, "index.html"), galleryHtml(), "utf8");
  fs.writeFileSync(path.join(output, "README.md"), [
    "# Fixtures navigateur — page Traitements",
    "",
    "Ouvrir directement le fichier index.html en file:// (Safari suffit, aucun serveur HTTP) :",
    "",
    "    open " + pathToFileURL(path.join(output, "index.html")).href,
    "",
    "En haut de la page, les 10 résultats (liste et détail à 375, 768, 1024, 1440 et 1600 px) se remplissent au fur et à mesure que chaque aperçu affiche le sien par postMessage : succès avec le nombre de vérifications, ou première erreur avec la largeur concernée. Les aperçus réduits de chaque taille sont en dessous. Les liens pleine taille ouvrent un wrapper d'une seule largeur.",
    "",
    "Chaque fixture exécute aussi ses vérifications au chargement et affiche son rapport JSON dans un bloc processing-report visible sous la page. Tous les assets sont relatifs (dist/, fonts/), donc compatibles file://.",
    "",
  ].join("\n"), "utf8");
}

function printFixtureInstructions() {
  console.log("Processing fixtures: " + output);
  console.log("Open this file:// gallery in a browser (no HTTP server needed):");
  console.log(pathToFileURL(path.join(output, "index.html")).href);
  console.log("The 10 list/detail results appear at the top via postMessage; scaled previews are below.");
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
  const shot = path.join(output, "processing-" + kind + "-" + width + ".png");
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
      console.log("processing " + width + "px list screenshot: " + screenshot("wrapper-list-" + width + ".html", width, "list"));
      console.log("processing " + width + "px detail screenshot: " + screenshot("wrapper-detail-" + width + ".html", width, "detail"));
    }
    const result = runChrome([
      "--headless=new", "--no-sandbox", "--disable-gpu", "--allow-file-access-from-files",
      "--user-data-dir=" + path.join(output, "profile-assert-" + width),
      "--hide-scrollbars", "--virtual-time-budget=6000", "--window-size=" + Math.max(500, width) + ",1100",
      "--dump-dom", pathToFileURL(path.join(output, "wrapper-detail-" + width + ".html")).href,
    ], "assert " + width + "px");
    const match = result.stdout.match(/<pre id="processing-report"[^>]*>([\s\S]*?)<\/pre>/);
    assert.ok(match, width + ": browser report missing");
    const report = JSON.parse(match[1].replace(/&quot;/g, '"').replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&amp;/g, "&"));
    assert.equal(report.ok, true, width + "px report: " + JSON.stringify(report, null, 2));
    assert.equal(report.viewportWidth, width, width + "px: actual browser viewport must match");
    assert.ok(report.scrollWidth <= report.clientWidth + 1, width + "px: horizontal overflow");
    console.log("processing " + width + "px: " + report.checks.length + " browser checks passed");
  }
  console.log("Processing browser artifacts: " + output);
} catch (error) {
  printFixtureInstructions();
  if (error && error.chromeFailure) {
    console.error(error.message);
    console.error("Headless Chrome could not run in this environment; rerun with PROCESSING_BROWSER_FIXTURES=1 and open the generated file:// gallery, whose top lists the 10 results via postMessage.");
  }
  throw error;
}
