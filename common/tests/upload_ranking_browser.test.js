// Real page and production bundle, synthetic API data only.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { spawnSync } = require("node:child_process");
const { pathToFileURL } = require("node:url");
const root = path.resolve(__dirname, "../..");
const chrome = process.env.CHROME_PATH || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
const output = fs.mkdtempSync(path.join(os.tmpdir(), "dashboard-upload-ranking-"));
const staticDir = path.join(root, "torrent-panel/torrent_panel/static");

function setup() {
  window.__DASHBOARD_CONSOLE_CONFIG__ = { section: "stats", publicPrefix: "/custom-stats", apiPrefix: "/custom-torrents/api" };
  window.EventSource = class { addEventListener() {} close() {} };
  const gib = 1024 ** 3;
  window.rankingFixture = {
    startedAt: "2026-12-01T10:00:00+00:00", today: "2026-12-06", timeZone: "UTC", historyDays: 60,
    daily: [
      { date: "2026-12-01", torrents: [
        { hash: "a", name: "Archive avec un nom très long pour vérifier la lisibilité sur iPhone et les petits écrans", uploaded: 12 * gib },
        { hash: "b", name: "<img src=x onerror=alert(1)>", uploaded: 4 * gib },
        { hash: "c", name: "Collection documentaire", uploaded: 2 * gib },
      ] },
      { date: "2026-12-06", torrents: [{ hash: "b", name: "<img src=x onerror=alert(1)>", uploaded: 3 * gib }] },
    ],
  };
  window.fetch = async (url) => new Response(JSON.stringify(String(url).endsWith("/session")
    ? { csrfToken: "synthetic-token" }
    : String(url).endsWith("/stats") ? { stats: { daily: [], torrentUploads: window.rankingFixture } } : {}),
  { headers: { "Content-Type": "application/json" } });
}

async function checks() {
  const check = (condition, message) => { if (!condition) throw new Error(message); };
  const report = document.createElement("pre");
  report.id = "ranking-report";
  report.hidden = true;
  try {
    for (let i = 0; i < 100 && !document.querySelector(".upload-ranking-row"); i++) {
      await new Promise((resolve) => setTimeout(resolve, 10));
    }
    const host = document.querySelector("#uploadRankingGrid");
    check(host.querySelectorAll("li").length === 3, "initial top ranking missing");
    check(!host.querySelector("img"), "torrent names must render as text");
    const period = document.querySelector("#uploadRankingPeriod");
    const setPeriod = (value) => { period.value = value; period.dispatchEvent(new Event("change")); };
    setPeriod("1");
    check(host.querySelectorAll("li").length === 1, "today filter should include only today's uploads");
    setPeriod("custom");
    const start = document.querySelector("#uploadRankingStart");
    const end = document.querySelector("#uploadRankingEnd");
    start.value = "2026-12-01";
    end.value = "2026-12-01";
    end.dispatchEvent(new Event("change"));
    check(host.querySelectorAll("li").length === 3, "custom inclusive date range failed");
    start.value = "2026-12-02";
    end.value = "2026-12-03";
    end.dispatchEvent(new Event("change"));
    check(host.querySelectorAll("li").length === 0, "empty period should have no bars");
    check(host.querySelector("[role=status]").textContent.includes("Aucun volume"), "empty period needs an explanation");
    start.value = "2026-12-05";
    end.dispatchEvent(new Event("change"));
    check(host.querySelector("[role=status]").textContent.includes("Choisis"), "invalid range should be explained");
    renderTorrentUploadRanking(window.rankingFixture);
    check(period === document.querySelector("#uploadRankingPeriod") && period.value === "custom", "live updates must preserve controls and selected period");
    setPeriod("7");
    for (const control of host.querySelectorAll("input,select")) {
      if (!control.getClientRects().length) continue;
      const box = control.getBoundingClientRect();
      check(box.height >= 44 && box.width >= 44, "ranking controls must have 44px touch targets");
    }
    check(host.querySelector("meter").getAttribute("aria-label").includes("envoyés"), "bars need readable volume labels");
    check(document.documentElement.scrollWidth <= window.innerWidth + 1, "page must not overflow horizontally");
    report.textContent = JSON.stringify({ ok: true, width: window.innerWidth });
    host.scrollIntoView({ block: "start" });
  } catch (error) {
    report.textContent = JSON.stringify({ ok: false, error: error.stack });
  }
  document.body.append(report);
}

let html = fs.readFileSync(path.join(staticDir, "stats.html"), "utf8")
  .replace(/<script\b[^>]*src=["'][^"']+["'][^>]*><\/script>/g, "")
  .replace(/(href|src)="\.\/static\/([^"?]+)(?:\?[^" ]*)?"/g,
    (_, attr, relative) => `${attr}="${pathToFileURL(path.join(staticDir, relative)).href}"`);
html = html.replace("</body>", `<script>(${setup})();</script><script src="${pathToFileURL(path.join(staticDir, "dist/console.min.js"))}"></script><script>window.addEventListener('load', ${checks});</script></body>`);
const fixture = path.join(output, "stats.html");
fs.writeFileSync(fixture, html);
for (const width of [375, 402, 768, 1024, 1440, 1600]) {
  const wrapper = path.join(output, `stats-${width}.html`);
  fs.writeFileSync(wrapper, `<!doctype html><style>body{margin:0}iframe{width:${width}px;height:1000px;border:0}</style><iframe src="${pathToFileURL(fixture)}"></iframe><script>
    const copy = () => { const source = document.querySelector('iframe').contentDocument?.querySelector('#ranking-report');
      if (!source) return setTimeout(copy, 20); const report = source.cloneNode(true); document.body.append(report); }; copy();
    </script>`);
  const result = spawnSync(chrome, ["--headless=new", "--no-sandbox", "--disable-gpu", "--allow-file-access-from-files",
    `--user-data-dir=${path.join(output, `profile-${width}`)}`, "--hide-scrollbars", "--virtual-time-budget=5000",
    `--window-size=${Math.max(width, 500)},1000`, `--screenshot=${path.join(output, `stats-${width}.png`)}`, "--dump-dom", pathToFileURL(wrapper).href,
  ], { encoding: "utf8", maxBuffer: 8 * 1024 * 1024, timeout: 30000 });
  assert.equal(result.status, 0, result.stderr);
  const match = result.stdout.match(/<pre id="ranking-report"[^>]*>([\s\S]*?)<\/pre>/);
  assert.ok(match, `${width}: browser report missing`);
  const report = JSON.parse(match[1].replace(/&quot;/g, '"').replace(/&amp;/g, "&"));
  assert.equal(report.ok, true, JSON.stringify(report));
  assert.equal(report.width, width);
  console.log(`upload ranking ${width}px: filters, refresh, empty state, touch targets and overflow passed`);
}
console.log(`Ranking screenshots: ${output}`);
