function dashboardElement(tag, options = {}) {
  const node = document.createElement(tag);
  if (options.className) node.className = options.className;
  if (options.text !== undefined) node.textContent = String(options.text);
  if (options.attrs) {
    for (const [name, value] of Object.entries(options.attrs)) {
      if (value !== undefined && value !== null) node.setAttribute(name, String(value));
    }
  }
  if (options.dataset) {
    for (const [name, value] of Object.entries(options.dataset)) {
      node.dataset[name] = String(value);
    }
  }
  if (options.children) node.append(...options.children);
  return node;
}

function dashboardButton(label, className, dataset = {}) {
  return dashboardElement("button", {
    className,
    text: label,
    attrs: { type: "button" },
    dataset,
  });
}

// Catalogue central des icônes (tracés copiés des sources existantes).
// Aligné avec _ICONS (cloud-panel/cloud_panel/routes/share.py) — garder les tracés synchronisés.
const DASHBOARD_ICON_PATHS = Object.freeze({
  home: '<path d="M3.75 10.5 12 4l8.25 6.5v8.25a1.5 1.5 0 0 1-1.5 1.5h-3.75V13.5h-6v6.75H5.25a1.5 1.5 0 0 1-1.5-1.5z"/>',
  download: '<path d="M12 4v10m0 0 3.5-3.5M12 14l-3.5-3.5M5 18.25h14"/>',
  upload: '<path d="M12 20V10m0 0 3.5 3.5M12 10l-3.5 3.5M5 5.75h14"/>',
  search: '<circle cx="11" cy="11" r="6.5"/><path d="m16 16 4.25 4.25"/>',
  cloud: '<path d="M8.5 18.25h8.25a3.25 3.25 0 0 0 .6-6.44A4.75 4.75 0 0 0 8 10.5a3.5 3.5 0 0 0 .5 6.94Z"/>',
  dots: '<path d="M5 12h.01M12 12h.01M19 12h.01"/>',
  refresh: '<path d="M20 12a8 8 0 1 1-2.34-5.66M20 4v5h-5"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  media: '<rect x="4" y="4" width="16" height="16" rx="3"/><path d="M8 9h8M8 12h5M8 15h8"/>',
  storage: '<rect x="4" y="5" width="16" height="5" rx="1.5"/><rect x="4" y="14" width="16" height="5" rx="1.5"/><path d="M8 7.5h.01M8 16.5h.01"/>',
  "shield-plus": '<path d="M12 4.75 18.5 7v5.25c0 4.2-2.6 6.8-6.5 7.99-3.9-1.19-6.5-3.79-6.5-7.99V7z"/><path d="M9 12h6M12 9v6"/>',
  "shield-x": '<path d="M12 4.75 18.5 7v5.25c0 4.2-2.6 6.8-6.5 7.99-3.9-1.19-6.5-3.79-6.5-7.99V7z"/><path d="m9 9 6 6M15 9l-6 6"/>',
  activity: '<path d="M4 13.5h3l2.25-6 4.5 10 2.25-4H20"/>',
  stats: '<path d="M5 19V9M12 19V5M19 19v-7"/>',
  list: '<path d="M4 6h16M4 12h10M4 18h13"/>',
  clock: '<circle cx="12" cy="12" r="8.25"/><path d="M12 7.5V12l3 3"/>',
  "chart-line": '<path d="M4 20h16M6 16l4-6 4 4 4-8"/>',
  "alert-triangle": '<path d="M12 8v5"/><path d="M12 17h.01"/><path d="M10.3 4.7 3.5 17a2 2 0 0 0 1.75 3h13.5a2 2 0 0 0 1.75-3L13.7 4.7a1.95 1.95 0 0 0-3.4 0z"/>',
  info: '<circle cx="12" cy="12" r="8.25"/><path d="M12 11v5M12 8h.01"/>',
  speed: '<path d="M4 15.5 9 10.5l3.5 3.5L20 6.5"/><path d="M14 6.5h6v6"/>',
  torrents: '<circle cx="12" cy="12" r="8.25"/><path d="M12 7v8m0 0 3-3m-3 3-3-3"/>',
  indexers: '<circle cx="12" cy="12" r="8.25"/><path d="M3.75 12h16.5M12 3.75c2.5 2.6 3.75 5.35 3.75 8.25S14.5 17.65 12 20.25M12 3.75c-2.5 2.6-3.75 5.35-3.75 8.25S9.5 17.65 12 20.25"/>',
  jellyfin: '<path d="m12 4 7 14H5z"/><path d="m12 9 2.75 5.5h-5.5z"/>',
  qBittorrent: '<circle cx="12" cy="12" r="8.25"/><path d="M8.5 8.5v7M15.5 8.5v7M8.5 12c0-1.93 1.57-3.5 3.5-3.5 1.8 0 3.28 1.36 3.47 3.11"/>',
  prowlarr: '<path d="m12 4 6.75 3.9v8.2L12 20l-6.75-3.9V7.9z"/><path d="m12 4 6.75 12.1M12 4 5.25 16.1M5.25 7.9 12 12l6.75-4.1M12 12v8"/>',
  play: '<path d="m9 7 8 5-8 5z"/>',
  folder: '<path d="M3.75 6.75a2 2 0 0 1 2-2H10l2 2.5h6.25a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5.75a2 2 0 0 1-2-2z"/>',
  "folder-plus": '<path d="M3.75 6.75a2 2 0 0 1 2-2H10l2 2.5h6.25a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5.75a2 2 0 0 1-2-2z"/><path d="M12 11v4m0 0 1.5-1.5M12 15l-1.5-1.5"/>',
  "folder-share": '<path d="M3.75 6.75a2 2 0 0 1 2-2H10l2 2.5h6.25a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5.75a2 2 0 0 1-2-2z"/><path d="M13.5 10.5 10.5 13.5M8.5 15.5l-1.5 1.5a3 3 0 0 0 4.25 4.25l3-3a3 3 0 0 0 0-4.24"/>',
  video: '<circle cx="12" cy="12" r="8.25"/><path d="M10 9.5v5l5-2.5z"/>',
  audio: '<circle cx="12" cy="12" r="8.25"/><path d="M12 8v8M8 10.5v3M16 10.5v3"/>',
  image: '<rect x="4" y="4" width="16" height="16" rx="3"/><circle cx="9" cy="9" r="2"/><path d="M4 16l4-4 3 3 3-4 6 5"/>',
  pdf: '<rect x="5" y="3" width="14" height="18" rx="2"/><path d="M8 9h8M8 13h5M8 17h8"/><path d="M15 3v4h4"/>',
  archive: '<path d="M5 8.5h14M5 8.5A2 2 0 0 1 3 6.5v-2A2 2 0 0 1 5 2.5h14a2 2 0 0 1 2 2v2a2 2 0 0 1-2 2M5 8.5v9a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2v-9"/>',
  document: '<rect x="5" y="3" width="14" height="18" rx="2"/><path d="M8 9h8M8 13h5M8 17h8"/><path d="M15 3v4h4"/>',
  file: '<path d="M7.75 3.75h4.5l6 6v10.5a1 1 0 0 1-1 1H7.75a1 1 0 0 1-1-1V4.75a1 1 0 0 1 1-1z"/><path d="M12.25 3.75v6h6"/>',
  preview: '<circle cx="12" cy="12" r="8.25"/><path d="M12 8v4l3 3"/>',
  edit: '<path d="M15.25 5.25 18.75 8.75M7.75 16.25l-1 2 2-1L16 10 14 8Z"/>',
  share: '<path d="M13.5 10.5 10.5 13.5M8.5 15.5l-1.5 1.5a3 3 0 0 0 4.25 4.25l3-3a3 3 0 0 0 0-4.24M15.5 8.5l1.5-1.5a3 3 0 0 0-4.25-4.25l-3 3a3 3 0 0 0 0 4.24"/>',
  copy: '<path d="M9 9h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H9a2 2 0 0 1-2-2v-8a2 2 0 0 1 2-2zM15 4a2 2 0 0 0-2-2H7a2 2 0 0 0-2 2v10"/>',
  "check-square": '<path d="M9 11.5 11 13.5 15.5 8.5"/><rect x="4" y="4" width="16" height="16" rx="3"/>',
  trash: '<path d="M5 7.75h14M9 7.75V5.5a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2.25M19 7.75v11a1.5 1.5 0 0 1-1.5 1.5H6.5A1.5 1.5 0 0 1 5 18.75V7.75"/>',
  star: '<path d="M12 2l3.09 6.26L22 9.27l-5 4.87 1.18 6.88L12 17.77l-6.18 3.25L7 14.14 2 9.27l6.91-1.01z"/>',
  lock: '<rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/>',
  eye: '<path d="M12 6.5c4 0 7.25 2.75 9 5.5-1.75 2.75-5 5.5-9 5.5S4.75 14.75 3 12c1.75-2.75 5-5.5 9-5.5Z"/><circle cx="12" cy="12" r="2.25"/>',
  grid: '<rect x="4" y="4" width="7" height="7" rx="1.5"/><rect x="13" y="4" width="7" height="7" rx="1.5"/><rect x="4" y="13" width="7" height="7" rx="1.5"/><rect x="13" y="13" width="7" height="7" rx="1.5"/>',
  crosshair: '<path d="M12 3v4M12 17v4M3 12h4M17 12h4"/><circle cx="12" cy="12" r="2.5"/>',
  "arrow-left": '<path d="M19 12H5M11 5 4 12l7 7"/>',
  "arrow-right": '<path d="M4 12h16M13 5l7 7-7 7"/>',
  undo: '<path d="M4 10h8m-4-4 4 4-4 4"/>',
  "empty-state": '<path d="M4.75 6.75h14.5v10.5H4.75z"/><path d="M8 10h8M8 14h5"/>',
  scan: '<circle cx="11" cy="11" r="6.5"/><path d="m16 16 4.25 4.25"/>',
  rclone: '<path d="M8.5 18.25h8.25a3.25 3.25 0 0 0 .6-6.44A4.75 4.75 0 0 0 8 10.5a3.5 3.5 0 0 0 .5 6.94Z"/>',
});

function dashboardIconSvg(name, { filled = false } = {}) {
  const body = typeof name === "string" && Object.prototype.hasOwnProperty.call(DASHBOARD_ICON_PATHS, name)
    ? DASHBOARD_ICON_PATHS[name]
    : DASHBOARD_ICON_PATHS.info;
  const fill = filled ? "currentColor" : "none";
  const strokeWidth = filled ? "1" : "1.75";
  return `<svg viewBox="0 0 24 24" fill="${fill}" stroke="currentColor" stroke-width="${strokeWidth}" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">${body}</svg>`;
}

function dashboardIconElement(name, className = "") {
  const node = dashboardElement("span", {
    className: className ? `dashboard-icon ${className}` : "dashboard-icon",
    attrs: { "aria-hidden": "true" },
  });
  node.innerHTML = dashboardIconSvg(name);
  return node;
}

const dashboardStateIcons = {
  loading: DASHBOARD_ICON_PATHS.refresh,
  empty: DASHBOARD_ICON_PATHS["empty-state"],
  error: DASHBOARD_ICON_PATHS["alert-triangle"],
  unavailable: DASHBOARD_ICON_PATHS["shield-x"],
};

function dashboardState({ type = "empty", title = "", message = "", compact = false } = {}) {
  const icon = dashboardElement("span", {
    className: "system-state-icon",
    attrs: { "aria-hidden": "true" },
  });
  icon.innerHTML = `<svg viewBox="0 0 24 24">${dashboardStateIcons[type] || dashboardStateIcons.empty}</svg>`;
  const children = [icon];
  if (title) children.push(dashboardElement("p", { className: "system-state-title", text: title }));
  if (message) children.push(dashboardElement("p", { className: "system-state-message", text: message }));
  return dashboardElement("div", {
    className: `system-state ${type}${compact ? " compact" : ""}`,
    attrs: { role: type === "error" || type === "unavailable" ? "alert" : "status" },
    children,
  });
}

function dashboardSkeletonLine(className = "skeleton-line") {
  return dashboardElement("span", { className });
}

function dashboardSkeletonNode(variant = "line", columns = 1) {
  if (variant === "metric-card") {
    return dashboardElement("article", {
      className: "overview-card metric-card skeleton-card",
      attrs: { "aria-hidden": "true" },
      children: [
        dashboardSkeletonLine("skeleton-line skeleton-line--xs"),
        dashboardSkeletonLine(),
        dashboardSkeletonLine(),
      ],
    });
  }
  if (variant === "stat-card") {
    return dashboardElement("article", {
      className: "stat stat-console skeleton-card",
      attrs: { "aria-hidden": "true" },
      children: [dashboardSkeletonLine(), dashboardSkeletonLine()],
    });
  }
  if (variant === "list-item") {
    return dashboardElement("article", {
      className: "list-item skeleton-card",
      attrs: { "aria-hidden": "true" },
      children: [dashboardSkeletonLine(), dashboardSkeletonLine()],
    });
  }
  if (variant === "row") {
    return dashboardElement("tr", {
      className: "skeleton-row",
      attrs: { "aria-hidden": "true" },
      children: [
        dashboardElement("td", {
          attrs: { colspan: String(columns || 1) },
          children: [dashboardSkeletonLine()],
        }),
      ],
    });
  }
  if (variant === "tile") {
    return dashboardElement("div", {
      className: "grid-tile skeleton-tile",
      attrs: { "aria-hidden": "true" },
      children: [dashboardSkeletonLine()],
    });
  }
  return dashboardElement("div", {
    className: "skeleton skeleton-line",
    attrs: { "aria-hidden": "true" },
  });
}

function dashboardSkeletonStatus(label = "Chargement en cours") {
  return dashboardElement("span", {
    className: "sr-only",
    text: label,
    attrs: { role: "status" },
  });
}

function dashboardSkeleton({ variant = "line", count = 3, columns = 1, label = "Chargement en cours" } = {}) {
  const total = Math.max(0, Math.floor(Number(count) || 0));
  const nodes = [dashboardSkeletonStatus(label)];
  for (let index = 0; index < total; index += 1) {
    nodes.push(dashboardSkeletonNode(variant, columns));
  }
  if (typeof document !== "undefined" && typeof document.createDocumentFragment === "function") {
    const fragment = document.createDocumentFragment();
    fragment.append(...nodes);
    return fragment;
  }
  return dashboardElement("div", { children: nodes });
}

function markDashboardContentLoaded(container, options = {}) {
  if (!container) return false;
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
  } catch { /* attribut en lecture seule : on ignore */ }
  if (!wasBusy) return false;
  let targets = [container];
  if (opts.children) {
    try { targets = Array.from(container.children || []); } catch { targets = []; }
  }
  targets.forEach((target) => {
    try {
      if (target && target.classList && typeof target.classList.add === "function") {
        target.classList.add("content-in");
      } else if (target && typeof target.className === "string" && !target.className.split(/\s+/).includes("content-in")) {
        target.className = `${target.className} content-in`.trim();
      }
    } catch { /* cible sans classList exploitable : on ignore */ }
  });
  return true;
}

function renderDashboardSkeleton(container, variant, count = 3, options = {}) {
  if (!container) return;
  const opts = options && typeof options === "object" ? options : {};
  container.setAttribute("aria-busy", "true");
  const total = Math.max(0, Math.floor(Number(count) || 0));
  const nodes = [dashboardSkeletonStatus(opts.label || "Chargement en cours")];
  for (let index = 0; index < total; index += 1) {
    nodes.push(dashboardSkeletonNode(variant, opts.columns || 1));
  }
  if (typeof container.replaceChildren === "function") {
    container.replaceChildren(...nodes);
  } else {
    container.textContent = "";
    container.append(...nodes);
  }
}

const DASHBOARD_RING_CIRCUMFERENCE = 113.1;

function dashboardFormatBytes(value) {
  const n = Number(value) || 0;
  if (n <= 0) return "0 o";
  const units = ["o", "Ko", "Mo", "Go", "To", "Po"];
  let i = 0;
  let size = n;
  while (size >= 1024 && i < units.length - 1) {
    size /= 1024;
    i += 1;
  }
  return `${size.toFixed(i === 0 ? 0 : 1)} ${units[i]}`;
}

function updateDashboardDiskRing({ percent = 0, usedLabel = "", totalLabel = "", usedBytes = 0, totalBytes = 0 } = {}) {
  const ring = document.getElementById("shellDiskRing");
  const fill = document.getElementById("shellDiskFill");
  const text = document.getElementById("shellDiskText");
  const sub = document.getElementById("shellDiskSub");
  if (!ring || !fill) return;
  const pct = Math.min(100, Math.max(0, Number(percent) || 0));
  const used = usedLabel || (usedBytes ? dashboardFormatBytes(usedBytes) : "");
  const total = totalLabel || (totalBytes ? dashboardFormatBytes(totalBytes) : "");
  fill.style.strokeDashoffset = String(DASHBOARD_RING_CIRCUMFERENCE * (1 - pct / 100));
  fill.classList.toggle("is-warning", pct >= 70 && pct < 85);
  fill.classList.toggle("is-danger", pct >= 85);
  if (text) text.textContent = `${pct} %`;
  if (sub) sub.textContent = used && total ? `${used} · ${total}` : "Stockage";
  ring.hidden = false;
}

function hideDashboardDiskRing() {
  const ring = document.getElementById("shellDiskRing");
  if (ring) ring.hidden = true;
}

if (typeof window !== "undefined") {
  window.DashboardDOM = Object.freeze({
    element: dashboardElement,
    button: dashboardButton,
    state: dashboardState,
    skeleton: dashboardSkeleton,
    renderSkeleton: renderDashboardSkeleton,
    markContentLoaded: markDashboardContentLoaded,
    updateDiskRing: updateDashboardDiskRing,
    hideDiskRing: hideDashboardDiskRing,
    formatBytes: dashboardFormatBytes,
    icons: DASHBOARD_ICON_PATHS,
    iconSvg: dashboardIconSvg,
    iconElement: dashboardIconElement,
  });
}
