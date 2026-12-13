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

const dashboardStateIcons = {
  loading: '<path d="M20 12a8 8 0 1 1-2.34-5.66M20 4v5h-5"></path>',
  empty: '<path d="M4.75 6.75h14.5v10.5H4.75z"></path><path d="M8 10h8M8 14h5"></path>',
  error: '<path d="M12 8v5"></path><path d="M12 17h.01"></path><path d="M10.3 4.7 3.5 17a2 2 0 0 0 1.75 3h13.5a2 2 0 0 0 1.75-3L13.7 4.7a1.95 1.95 0 0 0-3.4 0z"></path>',
  unavailable: '<path d="M12 4.75 18.5 7v5.25c0 4.2-2.6 6.8-6.5 7.99-3.9-1.19-6.5-3.79-6.5-7.99V7z"></path><path d="m9 9 6 6M15 9l-6 6"></path>',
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
      className: "stat panel skeleton-card",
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
  });
}
