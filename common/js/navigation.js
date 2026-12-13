const DASHBOARD_NAV_DEFAULT_PREFIXES = {
  torrent: "/torrent-panel",
  prowlarr: "/prowlarr-panel",
  cloud: "/cloud-panel",
  activity: "/activity",
  storage: "/storage-panel",
  media: "/media-panel",
  health: "/health",
  stats: "/stats-panel",
  processing: "/processing-panel",
};

function normalizeDashboardPrefix(value, fallback = "") {
  const prefix = String(value || fallback || "").replace(/\/$/, "");
  return prefix === "/" ? "" : prefix;
}

function dashboardPrefixConfig(config = {}) {
  return {
    torrent: normalizeDashboardPrefix(config.torrentPanelPrefix, DASHBOARD_NAV_DEFAULT_PREFIXES.torrent),
    prowlarr: normalizeDashboardPrefix(config.prowlarrPanelPrefix, DASHBOARD_NAV_DEFAULT_PREFIXES.prowlarr),
    cloud: normalizeDashboardPrefix(config.cloudPanelPrefix, DASHBOARD_NAV_DEFAULT_PREFIXES.cloud),
    activity: normalizeDashboardPrefix(config.activityPrefix, DASHBOARD_NAV_DEFAULT_PREFIXES.activity),
    storage: normalizeDashboardPrefix(config.storagePrefix, DASHBOARD_NAV_DEFAULT_PREFIXES.storage),
    media: normalizeDashboardPrefix(config.mediaPrefix, DASHBOARD_NAV_DEFAULT_PREFIXES.media),
    health: normalizeDashboardPrefix(config.healthPrefix, DASHBOARD_NAV_DEFAULT_PREFIXES.health),
    stats: normalizeDashboardPrefix(config.statsPrefix, DASHBOARD_NAV_DEFAULT_PREFIXES.stats),
    processing: normalizeDashboardPrefix(config.processingPrefix, DASHBOARD_NAV_DEFAULT_PREFIXES.processing),
  };
}

function dashboardNavHref(key, prefixes) {
  const withSlash = (prefix) => `${prefix || ""}/`;
  if (key === "home") return `${withSlash(prefixes.torrent)}?view=home`;
  if (key === "torrent") return `${withSlash(prefixes.torrent)}?view=torrents`;
  if (key === "prowlarr") return withSlash(prefixes.prowlarr);
  if (key === "cloud") return withSlash(prefixes.cloud);
  if (key === "media") return withSlash(prefixes.media);
  if (key === "storage") return withSlash(prefixes.storage);
  if (key === "health") return withSlash(prefixes.health);
  if (key === "activity") return withSlash(prefixes.activity);
  if (key === "stats") return withSlash(prefixes.stats);
  if (key === "processing") return withSlash(prefixes.processing);
  return "";
}

function dashboardBottomHref(key, prefixes) {
  if (key === "home") return `${normalizeDashboardPrefix(prefixes.torrent)}/?view=home`;
  if (key === "torrent") return `${normalizeDashboardPrefix(prefixes.torrent)}/?view=torrents`;
  if (key === "prowlarr") return `${normalizeDashboardPrefix(prefixes.prowlarr)}/?view=search`;
  return dashboardNavHref(key, prefixes);
}

function configureDashboardNavigation(config = {}, current = "") {
  const prefixes = dashboardPrefixConfig(config);
  const links = document.querySelectorAll(".nav [data-shell-nav], .bottom-nav [data-shell-nav]");
  links.forEach((link) => {
    const key = link.dataset.shellNav;
    const bottom = link.closest(".bottom-nav");
    const href = bottom ? dashboardBottomHref(key, prefixes) : dashboardNavHref(key, prefixes);
    if (href) link.href = href;
    if (current) {
      const bottomPrimary = ["home", "torrent", "prowlarr", "cloud"].includes(key);
      if (key === current && (!bottom || bottomPrimary)) link.setAttribute("aria-current", "page");
      else link.removeAttribute("aria-current");
    }
  });
  const bottomToggle = document.querySelector(".bottom-nav .nav-more-toggle");
  const secondaryKeys = ["media", "storage", "health", "activity", "stats", "processing"];
  if (bottomToggle) {
    if (secondaryKeys.includes(current)) bottomToggle.setAttribute("aria-current", "page");
    else bottomToggle.removeAttribute("aria-current");
  }
  return prefixes;
}

function configureMoreNavigation() {
  document.querySelectorAll(".nav-more-toggle").forEach((toggle) => {
    if (toggle.dataset.bound === "true") return;
    toggle.dataset.bound = "true";
    const panel = document.getElementById(toggle.getAttribute("aria-controls"));
    if (!panel) return;
    const setOpen = (open) => {
      toggle.setAttribute("aria-expanded", open ? "true" : "false");
      toggle.closest(".nav-more")?.classList.toggle("is-open", open);
      panel.setAttribute("aria-hidden", open ? "false" : "true");
      if (open) window.requestAnimationFrame?.(() => panel.querySelector("a")?.focus?.());
    };
    toggle.addEventListener("click", () => setOpen(!toggle.closest(".nav-more")?.classList.contains("is-open")));
    document.addEventListener("click", (event) => {
      if (!toggle.closest(".nav-more")?.contains(event.target)) setOpen(false);
    });
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && toggle.getAttribute("aria-expanded") === "true") {
        setOpen(false);
        toggle.focus?.();
      }
    });
    panel.addEventListener("click", () => setOpen(false));
  });
}

const DASHBOARD_PREFETCHED = new Set();

function dashboardPrefetch(href) {
  if (!href || !/^https?:/.test(href) || DASHBOARD_PREFETCHED.has(href)) return;
  DASHBOARD_PREFETCHED.add(href);
  try {
    const link = document.createElement("link");
    link.rel = "prefetch";
    link.href = href;
    document.head.appendChild(link);
  } catch {
    /* prefetch is best-effort */
  }
}

function configurePrefetchOnHover() {
  if (document.body?.dataset?.dashboardPrefetchBound === "true") return;
  if (!document.body) return;
  document.body.dataset.dashboardPrefetchBound = "true";
  document.addEventListener("mouseover", (event) => {
    const link = event.target && typeof event.target.closest === "function"
      ? event.target.closest(".nav a[data-shell-nav], .bottom-nav a[data-shell-nav]")
      : null;
    if (link && link.href && link.getAttribute("aria-current") !== "page") {
      dashboardPrefetch(link.href);
    }
  }, { passive: true });
}

function configureViewportHeight() {
  if (typeof window === "undefined") return;
  const root = document.documentElement;
  const viewport = window.visualViewport;
  const sync = () => {
    const height = viewport?.height || window.innerHeight;
    root.style.setProperty("--app-viewport-height", `${Math.max(240, Math.round(height))}px`);
  };
  sync();
  viewport?.addEventListener?.("resize", sync);
  viewport?.addEventListener?.("scroll", sync);
  window.addEventListener?.("orientationchange", sync);
  document.addEventListener("focusin", (event) => {
    if (!event.target?.matches?.("input, textarea, select")) return;
    window.setTimeout(() => {
      event.target.scrollIntoView?.({ block: "nearest", behavior: "auto" });
    }, 120);
  });
}

if (typeof window !== "undefined") {
  window.DashboardNavigation = {
    configure: configureDashboardNavigation,
    configureMore: configureMoreNavigation,
    prefetch: dashboardPrefetch,
    configurePrefetch: configurePrefetchOnHover,
    href: dashboardNavHref,
    normalizePrefix: normalizeDashboardPrefix,
    prefixes: dashboardPrefixConfig,
  };
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", () => {
      configureViewportHeight();
      configureMoreNavigation();
      configurePrefetchOnHover();
    }, { once: true });
  } else {
    configureViewportHeight();
    configureMoreNavigation();
    configurePrefetchOnHover();
  }
}
