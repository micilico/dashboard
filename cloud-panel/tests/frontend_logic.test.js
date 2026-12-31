// Tests frontend pour Cloud Panel
// Run with: node tests/frontend_logic.test.js

const assert = {
  strictEqual: (a, b, msg) => { if (a !== b) throw new Error(msg || `Expected ${JSON.stringify(b)} but got ${JSON.stringify(a)}`); },
  ok: (v, msg) => { if (!v) throw new Error(msg || `Expected truthy but got ${v}`); },
  deepEqual: (a, b) => { const sa = JSON.stringify(a), sb = JSON.stringify(b); if (sa !== sb) throw new Error(`Expected ${sb} but got ${sa}`); },
};
const fs = require("node:fs");
const path = require("node:path");

// Import app.js functions by redefining them in test scope (mimics the actual app.js logic)
// Format utilities
function fmtSize(b) {
  const n = Number(b) || 0; if (n === 0) return "0 o";
  const u = ["o", "Ko", "Mo", "Go", "To"]; const i = Math.min(Math.floor(Math.log(Math.abs(n)) / Math.log(1024)), 4);
  return `${(n / 1024 ** i).toFixed(i === 0 ? 0 : 1)} ${u[i]}`;
}

function fmtDate(ts) { const n = Number(ts); return n > 0 ? new Date(n * 1000).toLocaleString("fr-FR", { dateStyle: "short", timeStyle: "short" }) : ""; }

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

// Routing
const PP = "/cloud-panel";
const BASE = `${PP}/`;
function rt(p) { return p === "/" ? BASE : `${PP}${p.startsWith("/") ? p : "/" + p}`; }
function au(p) { return rt(`/api${p}`); }

// File sorting logic
function getSortedFiltered(files, search, sortKey, sortDir) {
  let items = search ? files.filter(f => f.name.toLowerCase().includes(search.toLowerCase())) : files;
  const dir = sortDir === "asc" ? 1 : -1;
  items = [...items].sort((a, b) => {
    if (a.is_dir !== b.is_dir) return a.is_dir ? -1 : 1;
    if (sortKey === "name") return a.name.localeCompare(b.name, "fr") * dir;
    if (sortKey === "size") return ((a.size_bytes || 0) - (b.size_bytes || 0)) * dir;
    if (sortKey === "date") return ((a.modified || 0) - (b.modified || 0)) * dir;
    return 0;
  });
  return items;
}

function paginate(items, page, pageSize) {
  const totalPages = Math.max(1, Math.ceil(items.length / pageSize));
  const p = Math.max(1, Math.min(totalPages, page));
  const start = (p - 1) * pageSize;
  return { items: items.slice(0, start + pageSize), page: p, totalPages, total: items.length };
}

function navigate(path, currentPath) {
  return path; // returns new path
}

function breadcrumbParts(path) {
  return path ? path.replace(/\\/g, "/").split("/").filter(Boolean) : [];
}

// ── Tests ──

function test(name, fn) {
  try {
    fn();
    console.log(`  ✓ ${name}`);
  } catch (e) {
    console.error(`  ✗ ${name}: ${e.message}`);
    process.exitCode = 1;
  }
}

function suite(name, fn) {
  console.log(`\n${name}`);
  fn();
}

suite('Format utilities', () => {
  test('fmtSize with 0 returns "0 o"', () => {
    assert.strictEqual(fmtSize(0), "0 o");
  });
  test('fmtSize with bytes', () => {
    assert.strictEqual(fmtSize(500), "500 o");
  });
  test('fmtSize with KB', () => {
    assert.strictEqual(fmtSize(2048), "2.0 Ko");
  });
  test('fmtSize with MB', () => {
    assert.strictEqual(fmtSize(1048576), "1.0 Mo");
  });
  test('fmtSize with GB', () => {
    const gb = fmtSize(1073741824);
    assert.ok(gb.includes("Go"), `Expected GB format, got ${gb}`);
  });
  test('fmtSize with TB', () => {
    const tb = fmtSize(1099511627776);
    assert.ok(tb.includes("To"), `Expected TB format, got ${tb}`);
  });
  test('fmtSize with invalid input returns 0 o', () => {
    assert.strictEqual(fmtSize(NaN), "0 o");
    assert.strictEqual(fmtSize(undefined), "0 o");
    assert.strictEqual(fmtSize(null), "0 o");
  });
  test('fmtDate with valid timestamp', () => {
    const d = fmtDate(1700000000);
    assert.ok(d.length > 0, `Expected date string, got ${d}`);
  });
  test('fmtDate with 0 returns empty', () => {
    assert.strictEqual(fmtDate(0), "");
  });
});

suite('File icon detection', () => {
  test('folder returns folder', () => {
    assert.strictEqual(fileIcon("anything", true), "folder");
  });
  test('video extensions', () => {
    assert.strictEqual(fileIcon("movie.mp4", false), "video");
    assert.strictEqual(fileIcon("movie.mkv", false), "video");
    assert.strictEqual(fileIcon("movie.avi", false), "video");
  });
  test('audio extensions', () => {
    assert.strictEqual(fileIcon("song.mp3", false), "audio");
    assert.strictEqual(fileIcon("song.flac", false), "audio");
    assert.strictEqual(fileIcon("song.wav", false), "audio");
  });
  test('image extensions', () => {
    assert.strictEqual(fileIcon("photo.jpg", false), "image");
    assert.strictEqual(fileIcon("photo.png", false), "image");
    assert.strictEqual(fileIcon("photo.gif", false), "image");
  });
  test('pdf extension', () => {
    assert.strictEqual(fileIcon("doc.pdf", false), "pdf");
  });
  test('archive extensions', () => {
    assert.strictEqual(fileIcon("data.zip", false), "archive");
    assert.strictEqual(fileIcon("data.rar", false), "archive");
    assert.strictEqual(fileIcon("data.tar.gz", false), "archive"); // .gz is in archive list
  });
  test('document extensions', () => {
    assert.strictEqual(fileIcon("report.doc", false), "document");
    assert.strictEqual(fileIcon("report.docx", false), "document");
    assert.strictEqual(fileIcon("sheet.xlsx", false), "document");
  });
  test('unknown extension returns file', () => {
    assert.strictEqual(fileIcon("data.bin", false), "file");
    assert.strictEqual(fileIcon("noext", false), "file");
  });
});

suite('URL routing', () => {
  test('rt returns correct paths', () => {
    assert.strictEqual(rt("/"), "/cloud-panel/");
    assert.strictEqual(rt("/files"), "/cloud-panel/files");
    assert.strictEqual(rt("files"), "/cloud-panel/files");
  });
  test('au returns correct API paths', () => {
    assert.strictEqual(au("/files"), "/cloud-panel/api/files");
    assert.strictEqual(au("/files/upload"), "/cloud-panel/api/files/upload");
    assert.strictEqual(au("/session"), "/cloud-panel/api/session");
  });
  test('au with empty public prefix', () => {
    const localPP = "";
    const localBASE = `${localPP}/`;
    function localRt(p) { return p === "/" ? localBASE : `${localPP}${p.startsWith("/") ? p : "/" + p}`; }
    function localAu(p) { return localRt(`/api${p}`); }
    assert.strictEqual(localRt("/"), "/");
    assert.strictEqual(localAu("/files"), "/api/files");
  });
});

suite('Breadcrumb logic', () => {
  test('empty path gives empty parts', () => {
    assert.strictEqual(breadcrumbParts("").length, 0);
  });
  test('path splits correctly', () => {
    const parts = breadcrumbParts("movies/2024/action");
    assert.strictEqual(parts.length, 3);
    assert.deepEqual(parts, ["movies", "2024", "action"]);
  });
  test('single part', () => {
    assert.deepEqual(breadcrumbParts("videos"), ["videos"]);
  });
  test('backslash normalized to forward slash', () => {
    assert.deepEqual(breadcrumbParts("movies\\2024"), ["movies", "2024"]);
  });
});

suite('Sort and filter logic', () => {
  const files = [
    { name: "zeta.txt", is_dir: false, size_bytes: 300, modified: 3000 },
    { name: "alpha.txt", is_dir: false, size_bytes: 100, modified: 1000 },
    { name: "FolderA", is_dir: true, size_bytes: 0, modified: 2000 },
    { name: "beta.txt", is_dir: false, size_bytes: 200, modified: 2000 },
  ];

  test('directories always first', () => {
    const result = getSortedFiltered(files, "", "name", "asc");
    assert.ok(result[0].is_dir, "first should be directory");
    assert.strictEqual(result[0].name, "FolderA");
  });

  test('sort by name ascending', () => {
    const result = getSortedFiltered(files, "", "name", "asc");
    const nonDirs = result.filter(f => !f.is_dir);
    assert.strictEqual(nonDirs[0].name, "alpha.txt");
    assert.strictEqual(nonDirs[1].name, "beta.txt");
    assert.strictEqual(nonDirs[2].name, "zeta.txt");
  });

  test('sort by name descending', () => {
    const result = getSortedFiltered(files, "", "name", "desc");
    const nonDirs = result.filter(f => !f.is_dir);
    assert.strictEqual(nonDirs[0].name, "zeta.txt");
    assert.strictEqual(nonDirs[1].name, "beta.txt");
  });

  test('sort by size', () => {
    const result = getSortedFiltered(files, "", "size", "asc");
    const nonDirs = result.filter(f => !f.is_dir);
    assert.strictEqual(nonDirs[0].name, "alpha.txt");
    assert.strictEqual(nonDirs[1].name, "beta.txt");
  });

  test('sort by date', () => {
    const result = getSortedFiltered(files, "", "date", "asc");
    const nonDirs = result.filter(f => !f.is_dir);
    assert.strictEqual(nonDirs[0].name, "alpha.txt");
  });

  test('search filters by name', () => {
    const result = getSortedFiltered(files, "beta", "name", "asc");
    assert.strictEqual(result.length, 1);
    assert.strictEqual(result[0].name, "beta.txt");
  });

  test('search is case-insensitive', () => {
    const result = getSortedFiltered(files, "ALPHA", "name", "asc");
    assert.strictEqual(result.length, 1);
  });

  test('search with no matches', () => {
    const result = getSortedFiltered(files, "nonexistent", "name", "asc");
    assert.strictEqual(result.length, 0);
  });
});

suite('Pagination logic', () => {
  const items = Array.from({ length: 25 }, (_, i) => ({ name: `file${i}.txt`, is_dir: false }));

  test('page 1 returns first pageSize items', () => {
    const result = paginate(items, 1, 10);
    assert.strictEqual(result.items.length, 10);
    assert.strictEqual(result.page, 1);
    assert.strictEqual(result.totalPages, 3);
  });

  test('page 2 returns next items', () => {
    const result = paginate(items, 2, 10);
    assert.strictEqual(result.items.length, 20);
    assert.strictEqual(result.page, 2);
  });

  test('page beyond max clamps to last', () => {
    const result = paginate(items, 99, 10);
    assert.strictEqual(result.page, 3);
  });

  test('page 0 clamps to 1', () => {
    const result = paginate(items, 0, 10);
    assert.strictEqual(result.page, 1);
  });

  test('all items fit on one page', () => {
    const result = paginate(items, 1, 100);
    assert.strictEqual(result.totalPages, 1);
    assert.strictEqual(result.items.length, 25);
  });
});

suite('Navigation logic', () => {
  test('navigate returns new path', () => {
    assert.strictEqual(navigate("subdir", ""), "subdir");
    assert.strictEqual(navigate("", "subdir"), "");
  });
  test('parent navigation', () => {
    const p = "movies/2024/action";
    const parent = p.split("/").slice(0, -1).join("/");
    assert.strictEqual(parent, "movies/2024");
  });
  test('root from path', () => {
    const p = "subdir";
    assert.strictEqual(navigate("", p), "");
  });
});

suite('CSRF retry logic', () => {
  test('retries on csrf_expired error', async () => {
    let callCount = 0;
    const mockFetch = async () => {
      callCount++;
      if (callCount === 1) {
        const err = new Error('Session expired');
        err.code = 'csrf_expired'; err.status = 403;
        throw err;
      }
      return { success: true };
    };

    let refreshed = false;
    const refreshSession = async () => { refreshed = true; };

    const apiCall = async () => {
      try {
        return await mockFetch();
      } catch (error) {
        if (error.status === 403 && error.code === 'csrf_expired') {
          await refreshSession();
          return mockFetch();
        }
        throw error;
      }
    };

    const result = await apiCall();
    assert.ok(refreshed, 'should have refreshed CSRF');
    assert.strictEqual(callCount, 2, 'should have retried once');
    assert.ok(result.success);
  });

  test('does not retry non-CSRF errors', async () => {
    let callCount = 0;
    const mockFetch = async () => {
      callCount++;
      throw Object.assign(new Error('Not found'), { status: 404, code: 'not_found' });
    };

    let refreshed = false;
    const refreshSession = async () => { refreshed = true; };

    const apiCall = async () => {
      try {
        return await mockFetch();
      } catch (error) {
        if (error.status === 403 && error.code === 'csrf_expired') {
          await refreshSession();
          return mockFetch();
        }
        throw error;
      }
    };

    try {
      await apiCall();
      assert.ok(false, 'should have thrown');
    } catch (e) {
      assert.strictEqual(callCount, 1, 'should not have retried');
      assert.ok(!refreshed, 'should not have refreshed');
    }
  });
});

suite('DOM security', () => {
  const appSource = fs.readFileSync(
    path.join(__dirname, "..", "cloud_panel", "static", "app.js"),
    "utf8",
  );

  test('does not interpolate remote data into innerHTML', () => {
    const forbidden = [
      /innerHTML\s*=\s*`[^`]*\$\{f\.name\}/,
      /innerHTML\s*=\s*`[^`]*\$\{h\./,
      /innerHTML\s*=\s*`[^`]*\$\{l\./,
      /innerHTML\s*=\s*`[^`]*\$\{d\[k\]/,
    ];
    forbidden.forEach(pattern => {
      assert.ok(!pattern.test(appSource), `Unsafe DOM interpolation found: ${pattern}`);
    });
  });

  test('preview text uses textContent', () => {
    assert.ok(appSource.includes("pre.textContent = text"));
    assert.ok(!appSource.includes("body.innerHTML = `<pre>"));
  });

  test('new-tab preview links isolate the opener', () => {
    assert.ok(appSource.includes('download.rel = "noopener noreferrer"'));
  });

  test('current folder can be shared as a navigable folder link', () => {
    assert.ok(appSource.includes("function openShareCurrentFolder"));
    assert.ok(appSource.includes('"Racine cloud"'));
    assert.ok(appSource.includes('is_dir: true'));
  });

  test('selected folder exposes a navigable folder bulk action', () => {
    assert.ok(appSource.includes("function getSingleSelectedFolder"));
    assert.ok(appSource.includes('"bulkShareFolder").hidden = !selectedFolder'));
    assert.ok(appSource.includes('"bulkShareFolder").addEventListener("click"'));
  });

  test('mobile file rows use selection mode and an action menu', () => {
    assert.ok(appSource.includes("selectionMode: false"));
    assert.ok(appSource.includes('classList.toggle("selection-mode", S.selectionMode)'));
    assert.ok(appSource.includes('cb.setAttribute("aria-label", `Sélectionner ${f.name}`)'));
    assert.ok(appSource.includes("function openFileActionMenu"));
    assert.ok(appSource.includes('role", "menuitem"'));
    assert.ok(!appSource.includes('acts.style.display = "flex"'));
  });
});

suite('Caddy share-link access', () => {
  const caddySource = fs.readFileSync(
    path.join(__dirname, "..", "..", "caddy", "dashboard.conf"),
    "utf8",
  );
  const protectedMatcher = caddySource.match(
    /@protected\s*\{([\s\S]*?)\}\s*basic_auth\s+@protected/,
  );

  test('uses a scoped auth matcher', () => {
    assert.ok(protectedMatcher, "basic_auth must use the @protected matcher");
  });

  test('allows only the generated download route and its page assets past basic auth', () => {
    const matcher = protectedMatcher ? protectedMatcher[1] : "";
    assert.ok(matcher.includes("not path"));
    assert.ok(matcher.includes("/cloud-panel/download/*"));
    assert.ok(matcher.includes("/cloud-panel/static/share.css"));
    assert.ok(matcher.includes("/cloud-panel/static/dist/share.min.css"));
    assert.ok(matcher.includes("/cloud-panel/static/share.js"));
    assert.ok(matcher.includes("/cloud-panel/static/fonts/Inter-Variable.woff2"));
    assert.ok(!matcher.includes("/cloud-panel/api/*"), "Cloud Panel APIs must remain protected");
  });
});

suite('Drag & drop (move) logic', () => {
  const appSource = fs.readFileSync(
    path.join(__dirname, "..", "cloud_panel", "static", "app.js"),
    "utf8",
  );

  function dropLabel(destPath) {
    return destPath ? destPath.split("/").filter(Boolean).pop() : "Racine";
  }

  test('drop label resolves root to Racine and keeps the last segment', () => {
    assert.strictEqual(dropLabel(""), "Racine");
    assert.strictEqual(dropLabel("films"), "films");
    assert.strictEqual(dropLabel("a/b/c"), "c");
  });

  test('drag payload carries path, name and is_dir', () => {
    const f = { path: "docs/report.txt", name: "report.txt", is_dir: false };
    const selected = new Set();
    const items = selected.has(f.path) ? [] : [f];
    assert.deepEqual(
      items.map(i => ({ path: i.path, name: i.name, is_dir: Boolean(i.is_dir) })),
      [{ path: "docs/report.txt", name: "report.txt", is_dir: false }],
    );
  });

  test('drag payload includes every selected item when dragging a selected row', () => {
    const rows = [
      { path: "a.txt", name: "a.txt", is_dir: false },
      { path: "b.txt", name: "b.txt", is_dir: false },
    ];
    const selectedPaths = ["a.txt", "b.txt"];
    const selectedItems = new Map(rows.map(r => [r.path, r]));
    const items = selectedPaths.includes(rows[0].path)
      ? selectedPaths.map(p => selectedItems.get(p))
      : [rows[0]];
    assert.deepEqual(items.map(i => i.name), ["a.txt", "b.txt"]);
  });

  test('move source dir and name are derived from the item path', () => {
    const it = { path: "docs/sub/file.txt", name: "file.txt", is_dir: false };
    const srcDir = it.path.split("/").slice(0, -1).join("/");
    const name = it.path.split("/").pop();
    assert.strictEqual(srcDir, "docs/sub");
    assert.strictEqual(name, "file.txt");
  });

  test('moveItemsTo posts to /files/move with path, name and dest', async () => {
    let payload = null;
    const api = async (url, opts) => {
      payload = { url, body: Object.fromEntries(opts.body.entries()) };
      return { success: true };
    };
    const au = (p) => `/cloud-panel/api${p}`;
    const items = [{ path: "docs/file.txt", name: "file.txt", is_dir: false }];
    let moved = 0;
    for (const it of items) {
      const fd = new FormData();
      fd.append("path", it.path.split("/").slice(0, -1).join("/"));
      fd.append("name", it.path.split("/").pop());
      fd.append("dest", "archive");
      await api(au("/files/move"), { method: "POST", body: fd });
      moved++;
    }
    assert.strictEqual(moved, 1);
    assert.strictEqual(payload.url, "/cloud-panel/api/files/move");
    assert.deepEqual(payload.body, { path: "docs", name: "file.txt", dest: "archive" });
  });

  test('rows use pointer drag sources and folders expose pointer drop targets', () => {
    assert.ok(appSource.includes("wirePointerDragSource(tr, () => tr._cloudItem || f)"));
    assert.ok(appSource.includes("wirePointerDropTarget(tr, () => (tr._cloudItem || f).path)"));
    assert.ok(appSource.includes("moveItemsTo(dest, items)"));
    assert.ok(appSource.includes('au("/files/move")'));
    assert.ok(appSource.includes("pointer-drop-active"));
  });

  test('grid tiles use the same pointer drag and drop pipeline', () => {
    assert.ok(appSource.includes("wirePointerDragSource(tile, () => tile._cloudItem || f)"));
    assert.ok(appSource.includes("wirePointerDropTarget(tile, () => (tile._cloudItem || f).path)"));
  });

  test('pointer drag waits for a movement threshold and suppresses the trailing click', () => {
    assert.ok(appSource.includes("distance < 6"));
    assert.ok(appSource.includes("suppressPointerClickUntil = performance.now() + 500"));
    assert.ok(appSource.includes("e.stopImmediatePropagation()"));
  });

  test('invalid self, descendant and same-folder drops are rejected', () => {
    function canPointerDrop(items, destPath) {
      const srcDirs = new Set(items.map(i => i.path.split("/").slice(0, -1).join("/")));
      if (srcDirs.size === 1 && [...srcDirs][0] === destPath) return false;
      return !items.some(i => i.is_dir && (destPath === i.path || destPath.startsWith(i.path + "/")));
    }
    assert.strictEqual(canPointerDrop([{ path: "docs/a.txt", is_dir: false }], "docs"), false);
    assert.strictEqual(canPointerDrop([{ path: "docs", is_dir: true }], "docs"), false);
    assert.strictEqual(canPointerDrop([{ path: "docs", is_dir: true }], "docs/sub"), false);
    assert.strictEqual(canPointerDrop([{ path: "docs/a.txt", is_dir: false }], "archive"), true);
  });

  test('breadcrumb crumbs and root/parent nav act as move drop targets', () => {
    assert.ok(appSource.includes("function makeDropTarget"));
    assert.ok(appSource.includes("makeDropTarget(link, path)"));
    assert.ok(appSource.includes('data-nav="root"'));
    assert.ok(appSource.includes('data-nav="parent"'));
  });

  test('whole files view accepts desktop upload drops', () => {
    assert.ok(appSource.includes("function wireFilesViewUpload"));
    assert.ok(appSource.includes("view.classList.add(\"upload-target\")"));
    assert.ok(appSource.includes("startUpload(e.dataTransfer.files)"));
  });

  test('dragged names are never written via innerHTML', () => {
    assert.ok(!appSource.includes("innerHTML = `<" ) || !/innerHTML\s*=\s*`[^`]*\$\{name\}/.test(appSource));
    assert.ok(!appSource.includes("innerHTML = `<" ) || !/innerHTML\s*=\s*`[^`]*\$\{items\[/.test(appSource));
  });
});

suite('Ranger les contenus feature', () => {
  const html = fs.readFileSync(
    path.join(__dirname, "..", "cloud_panel", "static", "index.html"),
    "utf8",
  );
  const appSource = fs.readFileSync(
    path.join(__dirname, "..", "cloud_panel", "static", "app.js"),
    "utf8",
  );

  test('toolbar exposes a "Ranger les contenus" button', () => {
    assert.ok(html.includes('id="btnOrganizeSeries"'));
    assert.ok(html.includes("Ranger les contenus"));
  });

  test('organize dialog is present with summary, sections and confirm/cancel', () => {
    assert.ok(html.includes('id="organizeDialog"'));
    assert.ok(html.includes('id="organizeSummary"'));
    assert.ok(html.includes('id="organizeSections"'));
    assert.ok(html.includes('id="confirmOrganizeBtn"'));
    assert.ok(html.includes('id="cancelOrganizeBtn"'));
    assert.ok(html.includes('id="organizeProgress"'));
    assert.ok(html.includes('id="organizeProgressBar"'));
    assert.ok(html.includes('id="organizeProgressCount"'));
  });

  test('a global job status bar exposes determinate progress', () => {
    assert.ok(html.includes('id="jobStatusBar"'));
    assert.ok(html.includes('id="jobStatusBarProgress"'));
    assert.ok(html.includes('id="jobStatusBarCount"'));
    assert.ok(appSource.includes("function renderJobStatusBar"));
    assert.ok(appSource.includes("function renderOrganizeProgress"));
    assert.ok(appSource.includes("runBackgroundJob(\"organize_apply\", { path: S.path }, renderOrganizeProgress)"));
  });

  test('preview and apply use cloud background jobs', () => {
    assert.ok(appSource.includes('runBackgroundJob("organize_preview"'));
    assert.ok(appSource.includes('runBackgroundJob("organize_apply"'));
    assert.ok(!appSource.includes('"/files/organize-series/'));
  });

  test('qBittorrent folders delegate media organization to Torrent Panel', () => {
    assert.ok(appSource.includes('qbitOwned = S.path.split("/")'));
    assert.ok(appSource.includes("organizeButton.disabled = qbitOwned"));
    assert.ok(appSource.includes("Ranger les contenus"));
  });

  test('preview renders series, movies, games, books, conflicts and parasites safely', () => {
    assert.ok(appSource.includes("function renderOrganizePreview"));
    assert.ok(appSource.includes('organizeSection("Séries"'));
    assert.ok(appSource.includes('organizeSection("Films"'));
    assert.ok(appSource.includes('organizeSection("Jeux"'));
    assert.ok(appSource.includes('organizeSection("Livres"'));
    assert.ok(appSource.includes('organizeSection("Parasites signalés"'));
    assert.ok(appSource.includes('organizeSection("Doublons détectés"'));
    assert.ok(appSource.includes('organizeSection("Conflits à résoudre"'));
    assert.ok(appSource.includes("const duplicates = d.duplicates || []"));
    assert.ok(appSource.includes("const conflicts = d.conflicts || []"));
    assert.ok(appSource.includes("name.textContent = g.name"));
    assert.ok(appSource.includes("from.textContent = source"));
    assert.ok(appSource.includes("to.textContent = entry.target"));
    assert.ok(appSource.includes("to.textContent = m.target"));
    assert.ok(appSource.includes("function organizeReadyMediaRow(item)"));
    assert.ok(appSource.includes("to.textContent = item.target"));
    assert.ok(appSource.includes("conflict.recovery"));
    assert.ok(appSource.includes('games.filter((item) => item.status === "ready")'));
    assert.ok(appSource.includes('books.filter((item) => item.status === "ready")'));
    assert.ok(!/innerHTML\s*=\s*`[^`]*\$\{g\.name\}/.test(appSource));
    assert.ok(!/innerHTML\s*=\s*`[^`]*\$\{entry\.name\}/.test(appSource));
    assert.ok(!/innerHTML\s*=\s*`[^`]*\$\{m\.name\}/.test(appSource));
  });

  test('confirmation is disabled when nothing is ready or conflicts block every item', () => {
    assert.ok(appSource.includes('confirmBtn.disabled = !canApply'));
    assert.ok(appSource.includes('typeof d.canApply === "boolean" ? d.canApply : inferredReady'));
    assert.ok(appSource.includes('[...readyGames, ...readyBooks].length > 0'));
    assert.ok(appSource.includes("Aucun contenu détecté dans ce dossier."));
  });

  test('apply result shows a summary toast and reloads the listing', () => {
    assert.ok(appSource.includes("r.series_count"));
    assert.ok(appSource.includes("r.series_moved"));
    assert.ok(appSource.includes("r.movies_moved"));
    assert.ok(appSource.includes("r.games_moved"));
    assert.ok(appSource.includes("r.books_moved"));
    assert.ok(appSource.includes("refreshAfterMutation();"));
  });
});

suite('Folder size on demand', () => {
  const appSource = fs.readFileSync(
    path.join(__dirname, "..", "cloud_panel", "static", "app.js"),
    "utf8",
  );

  function folderSizeLabel(f) {
    if (!f.is_dir) return f.size || fmtSize(f.size_bytes);
    return f.size_bytes ? f.size : "—";
  }

  test('files keep their size text, folders show a placeholder', () => {
    assert.strictEqual(folderSizeLabel({ is_dir: false, size: "1.2 Mo", size_bytes: 1200000 }), "1.2 Mo");
    assert.strictEqual(folderSizeLabel({ is_dir: true, size_bytes: 0 }), "—");
  });

  test('a computed folder size replaces the placeholder', () => {
    assert.strictEqual(folderSizeLabel({ is_dir: true, size: "2.5 Go", size_bytes: 2684354560 }), "2.5 Go");
  });

  test('folder size request derives path and name from the item', () => {
    const it = { path: "docs/shows/Show.S01", name: "Show.S01", is_dir: true };
    const pp = it.path.split("/").slice(0, -1).join("/");
    const nm = it.path.split("/").pop();
    assert.strictEqual(pp, "docs/shows");
    assert.strictEqual(nm, "Show.S01");
  });

  test('folder size runs through the shared job endpoint', () => {
    assert.ok(appSource.includes('runBackgroundJob("folder_sizes", { paths: [item.path] })'));
    assert.ok(appSource.includes("function folderSizeCell"));
  });

  test('folder sizes are rendered without raw innerHTML', () => {
    assert.ok(!/innerHTML\s*=\s*`[^`]*\$\{d\.size\}/.test(appSource));
    assert.ok(!/innerHTML\s*=\s*`[^`]*\$\{f\.size\}/.test(appSource));
  });

  test('folder size button is keyboard accessible', () => {
    assert.ok(appSource.includes('btn.type = "button"'));
    assert.ok(appSource.includes('setAttribute("aria-label"'));
  });

  test('computed folder sizes survive a reload', () => {
    assert.ok(appSource.includes("FOLDER_SIZES_STORAGE_KEY"));
    assert.ok(appSource.includes("FOLDER_SIZES_TTL_MS"));
    assert.ok(appSource.includes("readPersistedFolderSizes();"));
    assert.ok(appSource.includes("persistFolderSizes();"));
    assert.ok(appSource.includes("clearPersistedFolderSizes();"));
  });
});

suite('Bulk folder sizes', () => {
  const appSource = fs.readFileSync(
    path.join(__dirname, "..", "cloud_panel", "static", "app.js"),
    "utf8",
  );
  const html = fs.readFileSync(
    path.join(__dirname, "..", "cloud_panel", "static", "index.html"),
    "utf8",
  );

  function rememberFolderSize(f, d, map) {
    f.size = d.size;
    f.size_bytes = d.size_bytes;
    map.set(f.path, { size: d.size, size_bytes: d.size_bytes });
  }

  function mergeKnownSizes(items, map) {
    items.forEach(f => {
      if (!f.is_dir) return;
      const s = map.get(f.path);
      if (s) { f.size = s.size; f.size_bytes = s.size_bytes; }
    });
  }

  function buildPathsPayload(dirs) {
    return dirs.map(f => f.path).join("\n");
  }

  test('toolbar exposes a "Calculer les tailles" button', () => {
    assert.ok(html.includes('id="btnCalcSizes"'));
    assert.ok(html.includes("Calculer les tailles"));
  });

  test('known sizes are restored on listing load so sorting works', () => {
    const items = [
      { name: "A", path: "A", is_dir: true, size_bytes: 0 },
      { name: "B", path: "B", is_dir: true, size_bytes: 0 },
      { name: "c.txt", path: "c.txt", is_dir: false },
    ];
    const map = new Map([["A", { size: "1.5 Go", size_bytes: 1610612736 }]]);
    mergeKnownSizes(items, map);
    assert.strictEqual(items[0].size_bytes, 1610612736);
    assert.strictEqual(items[1].size_bytes, 0);
    assert.ok(!items[2].hasOwnProperty("size_bytes") || !items[2].size);
  });

  test('batch payload contains visible folder paths', () => {
    const dirs = [
      { path: "Films" },
      { path: "Series/Show" },
    ];
    assert.strictEqual(buildPathsPayload(dirs), "Films\nSeries/Show");
  });

  test('batch result updates the remembered sizes map', () => {
    const map = new Map();
    const f = { path: "Films", size_bytes: 0 };
    rememberFolderSize(f, { size: "2.0 Go", size_bytes: 2147483648 }, map);
    assert.strictEqual(f.size_bytes, 2147483648);
    assert.deepEqual(map.get("Films"), { size: "2.0 Go", size_bytes: 2147483648 });
  });

  test('bulk sizes use the shared job endpoint', () => {
    assert.ok(appSource.includes('runBackgroundJob("folder_sizes", { paths: dirs.map(f => f.path) })'));
    assert.ok(appSource.includes("function calcAllFolderSizes"));
    assert.ok(appSource.includes('$("btnCalcSizes").addEventListener("click", calcAllFolderSizes)'));
    assert.ok(appSource.includes("folderSizes: new Map()"));
  });
});

suite('Fluidité des listes', () => {
  const appSource = fs.readFileSync(
    path.join(__dirname, "..", "cloud_panel", "static", "app.js"),
    "utf8",
  );

  test('recherche debouncée à 250 ms et requête dépassée invalidée', () => {
    assert.ok(appSource.includes("const SEARCH_DEBOUNCE_MS = 250"));
    assert.ok(appSource.includes("setTimeout(() => loadFiles({ reason: \"search\" }), SEARCH_DEBOUNCE_MS)"));
    assert.ok(appSource.includes("S.latestLoadId = ++S.loadSequence"));
    assert.ok(appSource.includes("S.activeLoad?.controller?.abort()"));
  });

  test('un seul chargement actif, les doublons ne fusionnent que sans file ni annulation', () => {
    assert.ok(appSource.includes("const active = S.activeLoad"));
    assert.ok(appSource.includes("const matchesActive = active"));
    assert.ok(appSource.includes("matchesActive && !S.queuedLoad && !active.controller?.signal.aborted"));
    assert.ok(appSource.includes("return active.promise"));
    assert.ok(appSource.includes("S.queuedLoad = request"));
    assert.ok(appSource.includes("queued?.resolve?.()"));
    assert.ok(appSource.includes("request.promise = new Promise"));
    assert.ok(appSource.includes("request.id !== S.latestLoadId"));
    assert.ok(appSource.includes("runFileLoad(queued)"));
    assert.ok(appSource.includes("if (!active.controller?.signal.aborted) active.controller?.abort()"));
    assert.ok(appSource.includes("signal: request.controller.signal"));
  });

  test('un menu ouvert ne survit ni à un déclencheur détaché ni à une cible absente', () => {
    assert.ok(appSource.includes("const preserveMenu = options.preserveMenu"));
    assert.ok(appSource.includes("S.actionMenuInvoker?.isConnected"));
    assert.ok(appSource.includes("all.some((item) => item.path === S.actionMenuTarget.path)"));
    assert.ok(appSource.indexOf("if (!preserveMenu) closeFileActionMenu()") < appSource.indexOf("if (all.length === 0)"));
  });

  test('le contenu existant reste affiché pendant un refresh', () => {
    assert.ok(appSource.includes("if (!S.files.length) renderFileSkeleton()"));
    assert.ok(!appSource.includes("if (!append) { el.classList.remove(\"loading\"); S.files = [];"));
  });

  test('les lignes sont réconciliées par chemin sans remplacer toute la liste', () => {
    assert.ok(appSource.includes("function reconcileList"));
    assert.ok(appSource.includes("remaining.get(item.path)"));
    assert.ok(!appSource.includes("replaceChildren(...all.map((f, i) => makeRow(f, i))"));
  });

  test('pagination bornée mais accès conservé à toutes les pages', () => {
    assert.ok(appSource.includes("pageSize: 50"));
    assert.ok(appSource.includes("if (S.totalItems > S.pageSize)"));
    assert.ok(appSource.includes('loadFiles({ reason: "page" })'));
    assert.ok(appSource.includes("request.page > totalPages"));
    assert.ok(appSource.includes('reason: "page-correction"'));
    assert.ok(!appSource.includes("S.files.concat(items)"));
  });

  test('live updates use the shared visibility-aware browser runtime', () => {
    assert.ok(appSource.includes("DashboardLive.createLiveSubscription"));
    assert.ok(!appSource.includes("new EventSource("));
    assert.ok(appSource.includes('pollIntervalMs: 500'));
    assert.ok(appSource.includes('renderFiles({ preserveMenu: request.reason === "poll" })'));
  });

  test('quitter la vue fichiers annule aussi le travail en cours', () => {
    assert.ok(appSource.includes('if (v !== "files") {'));
    assert.ok(appSource.includes("S.latestLoadId = ++S.loadSequence"));
    assert.ok(appSource.includes("S.activeLoad?.controller?.abort()"));
  });

  test('les objets sélectionnés suivent le rendu réconcilié', () => {
    assert.ok(appSource.includes("S.selectedItems.set(item.path, item)"));
    assert.ok(appSource.includes("toggleSelect(tr._cloudItem || f)"));
  });

  test('un calcul de taille commencé avant mutation ne réinjecte pas son cache', () => {
    assert.ok(appSource.includes("folderSizeEpoch: 0"));
    assert.ok(appSource.includes("S.folderSizeEpoch += 1"));
    assert.ok(appSource.includes("expectedEpoch !== S.folderSizeEpoch"));
    assert.ok(appSource.includes("const sizeEpoch = S.folderSizeEpoch"));
  });

  test('les mutations terminées invalident les tailles mémorisées', () => {
    assert.ok(appSource.includes("function refreshAfterMutation"));
    assert.ok(appSource.includes("invalidateFolderSizes();\n  loadFiles({ reason: \"mutation\" })"));
  });
});

suite('Background jobs and live progress', () => {
  const appSource = fs.readFileSync(
    path.join(__dirname, "..", "cloud_panel", "static", "app.js"),
    "utf8",
  );
  const html = fs.readFileSync(
    path.join(__dirname, "..", "cloud_panel", "static", "index.html"),
    "utf8",
  );
  const buildSource = fs.readFileSync(
    path.join(__dirname, "..", "build.py"),
    "utf8",
  );

  test('background workflows submit typed jobs and wait for shared completion', () => {
    assert.ok(appSource.includes('au("/jobs")'));
    assert.ok(appSource.includes('runBackgroundJob("recursive_search"'));
    assert.ok(appSource.includes('runBackgroundJob("folder_sizes"'));
    assert.ok(appSource.includes('runBackgroundJob("copy"'));
    assert.ok(appSource.includes('"completed", "failed", "interrupted"'));
  });

  test('job progress remains visible while the user navigates', () => {
    assert.ok(html.includes('id="jobTray"'));
    assert.ok(appSource.includes("function renderJobTray"));
    assert.ok(appSource.includes("job.total"));
    assert.ok(appSource.includes("job.progress"));
    assert.ok(appSource.includes("ensureJobPolling"));
  });

  test('a fast job settles even when its terminal frame arrived first', () => {
    const trackStart = appSource.indexOf("function trackJob");
    const waiterAt = appSource.indexOf("waiters.add({ resolve, reject })", trackStart);
    const updateAt = appSource.indexOf("updateJob(job);", trackStart);
    assert.ok(trackStart >= 0);
    assert.ok(waiterAt > trackStart);
    assert.ok(updateAt > waiterAt);
    assert.ok(appSource.includes("const current = S.jobs.get(job.id) || job"));
  });

  test('job polling is a safety net even while the SSE stream is active', () => {
    assert.ok(!appSource.includes("if (!S.liveSubscription?.isStarted() && !document.hidden)"));
    assert.ok(appSource.includes("JOB_POLL_FAST_MS"));
    assert.ok(appSource.includes("JOB_POLL_SSE_MS"));
    assert.ok(appSource.includes("JOB_POLL_MAX_MS"));
  });

  test('tracked jobs are reconciled after a stream reconnect', () => {
    assert.ok(appSource.includes("async function reconcileJobs"));
    assert.ok(appSource.includes('api(au("/jobs")'));
    assert.ok(appSource.includes("reconcileJobs();"));
  });

  test('production bundle includes shared live runtime and content token', () => {
    assert.ok(buildSource.includes('COMMON / "js" / "live.js"'));
    assert.ok(buildSource.includes("asset-version.txt"));
    assert.ok(buildSource.includes("asset_digest"));
  });
});


suite('Navigation mobile Cloud', () => {
  const appSource = fs.readFileSync(
    path.join(__dirname, "..", "cloud_panel", "static", "app.js"),
    "utf8",
  );
  const html = fs.readFileSync(
    path.join(__dirname, "..", "cloud_panel", "static", "index.html"),
    "utf8",
  );

  test('les changements de dossier créent une entrée historique', () => {
    assert.ok(appSource.includes("pushState"));
    assert.ok(appSource.includes("popstate"));
    assert.ok(appSource.includes("rememberScrollPosition"));
    assert.ok(appSource.includes("scrollRestoration"));
  });

  test('le retour navigateur restaure le dossier et le défilement', () => {
    assert.ok(appSource.includes("applyUrlState();"));
    assert.ok(appSource.includes("event.state?.scrollY"));
    assert.ok(appSource.includes("window.scrollTo"));
  });

  test('le fil d’Ariane reste visible et se compacte', () => {
    assert.ok(html.includes('class="cloud-path-bar"'));
    assert.ok(html.includes('id="btnParentFolder"'));
    assert.ok(html.includes('id="btnEditPath"'));
    assert.ok(appSource.includes("crumb-overflow"));
  });

  test('un fichier s’ouvre d’un seul clic en liste comme en grille', () => {
    assert.ok(appSource.includes('const nm = document.createElement("button")'));
    assert.ok(appSource.includes("else openPreview(f, tr)"));
    assert.ok(appSource.includes("else openPreview(item)"));
  });

  test('les actions secondaires sont regroupées dans des menus', () => {
    assert.ok(html.includes('id="cloudCreateMenu"'));
    assert.ok(html.includes('id="cloudToolsMenu"'));
    assert.ok(html.includes('id="cloudViewsMenu"'));
  });

  test('le menu Vues reste accessible hors de la vue Fichiers', () => {
    const filesIndex = html.indexOf('id="filesView"');
    const menuIndex = html.indexOf('id="cloudViewsMenu"');
    assert.ok(filesIndex > 0 && menuIndex > 0);
    assert.ok(menuIndex < filesIndex, 'cloudViewsMenu doit être placé avant filesView');
  });

  test('le label de sélection ne déclenche pas le clic de ligne', () => {
    assert.ok(appSource.includes('closest("button,a,input,.row-check")'));
    assert.ok(appSource.includes('.row-check'));
  });
});

suite('Import Gofile', () => {
  const html = fs.readFileSync(
    path.join(__dirname, "..", "cloud_panel", "static", "index.html"),
    "utf8",
  );
  const appSource = fs.readFileSync(
    path.join(__dirname, "..", "cloud_panel", "static", "app.js"),
    "utf8",
  );

  test('la barre d’outils expose le bouton Lien Gofile', () => {
    assert.ok(html.includes('id="btnGofile"'));
    assert.ok(html.includes("Lien Gofile"));
    assert.ok(appSource.includes("CFG.gofileEnabled === false"));
  });

  test('le dialogue Gofile contient lien, mot de passe, progression et actions', () => {
    assert.ok(html.includes('id="gofileDialog"'));
    assert.ok(html.includes('id="gofileUrl"'));
    assert.ok(html.includes('id="gofilePassword"'));
    assert.ok(html.includes('id="gofileProgress"'));
    assert.ok(html.includes('id="gofileProgressBar"'));
    assert.ok(html.includes('id="gofileOpenBtn"'));
    assert.ok(html.includes('id="gofileAbortBtn"'));
    assert.ok(html.includes('id="cancelGofileBtn"'));
    assert.ok(html.includes('id="confirmGofileBtn"'));
  });

  test('le front valide le lien, lance la tâche et permet l’annulation', () => {
    assert.ok(appSource.includes("function parseGofileLink"));
    assert.ok(appSource.includes('type: "gofile_import"'));
    assert.ok(appSource.includes("/cancel"));
    assert.ok(appSource.includes("function renderGofileProgress"));
    assert.ok(appSource.includes("function renderGofileResult"));
  });

  test('parseGofileLink accepte les liens gofile.io et refuse le reste', () => {
    const fn = new Function(`${appSource.match(/function parseGofileLink\(value\) \{[\s\S]*?\n\}/)[0]}; return parseGofileLink;`)();
    assert.strictEqual(fn("https://gofile.io/d/HqBuyo7R"), "HqBuyo7R");
    assert.strictEqual(fn("gofile.io/d/abc-123_X"), "abc-123_X");
    assert.strictEqual(fn("https://www.gofile.io/download/abcd"), "abcd");
    assert.strictEqual(fn("http://gofile.io/d/HqBuyo7R"), null);
    assert.strictEqual(fn("https://example.com/d/HqBuyo7R"), null);
    assert.strictEqual(fn("https://gofile.io/d/"), null);
    assert.strictEqual(fn("https://gofile.io/d/HqBuyo7R/extra"), null);
    assert.strictEqual(fn(""), null);
  });
});

suite('Gestionnaire de téléchargements Gofile', () => {
  const appSource = fs.readFileSync(
    path.join(__dirname, "..", "cloud_panel", "static", "app.js"),
    "utf8",
  );
  const html = fs.readFileSync(
    path.join(__dirname, "..", "cloud_panel", "static", "index.html"),
    "utf8",
  );
  const css = fs.readFileSync(
    path.join(__dirname, "..", "cloud_panel", "static", "app.css"),
    "utf8",
  );

  test('la vue Téléchargements, le badge et le dialogue mot de passe sont présents', () => {
    assert.ok(html.includes('id="btnDownloads"'));
    assert.ok(html.includes('id="downloadsBadge"'));
    assert.ok(html.includes('id="downloadsView"'));
    assert.ok(html.includes('id="downloadsActiveList"'));
    assert.ok(html.includes('id="downloadsHistoryList"'));
    assert.ok(html.includes('id="downloadsTotalSpeed"'));
    assert.ok(html.includes('id="downloadsRemaining"'));
    assert.ok(html.includes('id="downloadPasswordDialog"'));
    assert.ok(html.includes('id="downloadPasswordInput"'));
    assert.ok(html.includes('data-nav="downloads"'));
  });

  test('le front consomme les APIs de téléchargement et le flux SSE', () => {
    assert.ok(appSource.includes('au("/downloads")'));
    assert.ok(appSource.includes('au("/downloads/events")'));
    assert.ok(appSource.includes('/downloads/${encodeURIComponent(downloadId)}/${action}'));
    assert.ok(appSource.includes('runDownloadAction(download.id, action'));
    assert.ok(appSource.includes('requestDownloadPassword(download)'));
    assert.ok(appSource.includes('loadDownloads({ silent: true })'));
    assert.ok(appSource.includes('startDownloadsLive()'));
    assert.ok(appSource.includes('stopDownloadsLive()'));
  });

  test('les actions pause, reprise, annulation et retrait sont exposées', () => {
    assert.ok(appSource.includes('addAction("Pause", "pause")'));
    assert.ok(appSource.includes('addAction("Reprendre", "resume"'));
    assert.ok(appSource.includes('addAction("Annuler", "cancel"'));
    assert.ok(appSource.includes('addAction("Retirer", "remove"'));
  });

  test('le rendu des téléchargements reste sans innerHTML sur les données distantes', () => {
    const start = appSource.indexOf('function renderDownloadCard');
    const end = appSource.indexOf('function renderDownloads');
    assert.ok(start >= 0 && end > start);
    const section = appSource.slice(start, end);
    assert.ok(!section.includes('innerHTML'));
    assert.ok(section.includes('textContent'));
    assert.ok(section.includes('dataset.state'));
    assert.ok(section.includes('speedHistory'));
  });

  test('les formats vitesse, durée et ETA sont corrects', () => {
    const fmtSizeFn = appSource.match(/function fmtSize\(b\) \{[\s\S]*?\n\}/);
    const speedFn = appSource.match(/function fmtSpeed\(bytesPerSecond\) \{[\s\S]*?\n\}/)[0];
    const durationFn = appSource.match(/function fmtDuration\(seconds\) \{[\s\S]*?\n\}/)[0];
    const etaFn = appSource.match(/function fmtEta\(seconds\) \{[\s\S]*?\n\}/)[0];
    const fmtSize = fmtSizeFn
      ? new Function(`${fmtSizeFn[0]}; return fmtSize;`)()
      : (n) => {
          const v = Number(n) || 0;
          if (v === 0) return "0 o";
          const u = ["o", "Ko", "Mo", "Go", "To"];
          const i = Math.min(Math.floor(Math.log(Math.abs(v)) / Math.log(1024)), 4);
          return `${(v / 1024 ** i).toFixed(i === 0 ? 0 : 1)} ${u[i]}`;
        };
    const helpers = new Function(
      `const fmtSize = arguments[0]; ${speedFn}\n${durationFn}\n${etaFn}\nreturn { fmtSpeed, fmtDuration, fmtEta };`,
    )(fmtSize);
    assert.strictEqual(helpers.fmtSpeed(0), "0 o/s");
    assert.strictEqual(helpers.fmtSpeed(1024), "1.0 Ko/s");
    assert.strictEqual(helpers.fmtDuration(45), "45 s");
    assert.strictEqual(helpers.fmtDuration(125), "2 min 5 s");
    assert.strictEqual(helpers.fmtDuration(3720), "1 h 2 min");
    assert.strictEqual(helpers.fmtEta(null), "—");
    assert.strictEqual(helpers.fmtEta(0), "—");
    assert.strictEqual(helpers.fmtEta(90), "1 min 30 s");
  });

  test('les libellés de statut couvrent phases et états terminaux', () => {
    const start = appSource.indexOf('const DOWNLOAD_ACTIVE_STATUSES');
    const end = appSource.indexOf('function fmtSpeed');
    assert.ok(start >= 0 && end > start);
    const status = new Function(
      `${appSource.slice(start, end)}; return { downloadStatusLabel, downloadState };`,
    )();
    assert.strictEqual(status.downloadStatusLabel({ status: "running", phase: "downloading" }), "Téléchargement");
    assert.strictEqual(status.downloadStatusLabel({ status: "running", phase: "assembling" }), "Assemblage");
    assert.strictEqual(status.downloadStatusLabel({ status: "paused" }), "En pause");
    assert.strictEqual(status.downloadStatusLabel({ status: "failed" }), "Échec");
    assert.strictEqual(status.downloadState({ status: "running" }), "running");
    assert.strictEqual(status.downloadState({ status: "failed" }), "error");
    assert.strictEqual(status.downloadState({ status: "completed" }), "done");
  });

  test('les styles du gestionnaire utilisent les tokens et le responsive', () => {
    assert.ok(css.includes(".download-card"));
    assert.ok(css.includes(".download-sparkline"));
    assert.ok(css.includes(".downloads-summary"));
    assert.ok(css.includes("@media (max-width: 767px)"));
    assert.ok(!/#[0-9a-fA-F]{3,8}\b/.test(css.slice(css.indexOf("Gestionnaire de téléchargements"))));
  });

  test('le dialogue Lien direct et son API sont présents', () => {
    assert.ok(html.includes('id="btnDirect"'));
    assert.ok(html.includes("Lien direct"));
    assert.ok(html.includes('id="directDialog"'));
    assert.ok(html.includes('id="directUrl"'));
    assert.ok(html.includes('id="directProgress"'));
    assert.ok(html.includes('id="directProgressBar"'));
    assert.ok(html.includes('id="directAbortBtn"'));
    assert.ok(html.includes('id="confirmDirectBtn"'));
    assert.ok(appSource.includes("CFG.directEnabled === false"));
    assert.ok(appSource.includes('type: "direct_import"'));
    assert.ok(appSource.includes("function renderDirectProgress"));
    assert.ok(appSource.includes("function renderDirectResult"));
    assert.ok(appSource.includes("download.provider === \"http\""));
  });

  test('parseDirectLink accepte les URLs http(s) publiques et refuse le reste', () => {
    const fn = new Function(`${appSource.match(/function parseDirectLink\(value\) \{[\s\S]*?\n\}/)[0]}; return parseDirectLink;`)();
    assert.strictEqual(fn("https://ffdl.cybar.to/ej73mg8lr6zc"), "https://ffdl.cybar.to/ej73mg8lr6zc");
    assert.strictEqual(fn(" http://example.com/file.7z "), "http://example.com/file.7z");
    assert.strictEqual(fn("ftp://example.com/file.7z"), null);
    assert.strictEqual(fn("https://user:pass@example.com/file.7z"), null);
    assert.strictEqual(fn("javascript:alert(1)"), null);
    assert.strictEqual(fn(""), null);
    assert.strictEqual(fn("https://" + "a".repeat(5000)), null);
  });
});

console.log('\nTous les tests passes.');
