(function installProcessingPage(root) {
  "use strict";

  var FILTERS = ["all", "active", "completed", "verify", "skipped"];
  var CATEGORY_LABELS = {
    active: "En cours",
    completed: "Terminé",
    verify: "À vérifier",
    skipped: "Ignoré",
  };
  var STAGE_LABELS = {
    queued: "En attente de traitement",
    preparing: "Préparation du traitement",
    waiting_lock: "En attente du rangement précédent",
    refreshing_source: "Actualisation du stockage",
    inventory: "Recherche des fichiers",
    analyzing: "Identification du contenu",
    pausing: "Mise en pause",
    renaming: "Renommage des fichiers",
    moving: "Déplacement",
    verifying: "Vérification du déplacement",
    rechecking: "Revérification des fichiers",
    resuming: "Activation du partage forcé",
    refreshing_destination: "Actualisation de la bibliothèque",
    jellyfin: "Lancement du scan Jellyfin",
    completed: "Rangement terminé",
    skipped: "Rangement ignoré",
    partial_failure: "Intervention nécessaire",
    failed: "Échec du traitement",
  };
  var CRITICAL_STAGES = new Set([
    "pausing",
    "renaming",
    "moving",
    "verifying",
    "rechecking",
    "resuming",
  ]);

  var ctx = null;
  var els = {};
  var pageState = {
    items: [],
    enabled: null,
    historyLimit: 0,
    filter: "all",
    search: "",
    selectedId: null,
    selectedKey: null,
    detailTrigger: null,
    detailTriggerKey: "",
    detailTriggerHash: "",
    lastGeneratedAt: "",
    lastSignature: "",
    lastSyncAt: null,
    historyRevision: null,
    lastLiveGeneratedAt: "",
    lastCompleteGeneratedAt: "",
    activeItems: [],
    activeSignature: "",
    fullLoaded: false,
    fullLoading: false,
    fullQueued: false,
    fullRequestSeq: 0,
    liveNeedsResync: true,
    liveStale: false,
    stale: false,
    loaded: false,
    loadFailed: false,
    timer: null,
    bound: false,
    closingDialog: false,
    urlSelectionPending: false,
  };

  function doc() {
    return root.document;
  }

  function formatDurationFallback(seconds) {
    var value = Number(seconds);
    if (!Number.isFinite(value) || value < 0) return "Non mesurée";
    if (value < 1) return String(Math.round(value * 1000)) + " ms";
    if (value < 60) {
      var rounded = Math.round(value * 100) / 100;
      var text = String(rounded).replace(".", ",");
      if (text.indexOf(",") !== -1) text = text.replace(/0+$/, "").replace(/,$/, "");
      return text + " s";
    }
    var total = Math.round(value);
    var minutes = Math.floor(total / 60);
    var rest = total % 60;
    if (minutes < 60) return rest ? minutes + " min " + rest + " s" : minutes + " min";
    var hours = Math.floor(minutes / 60);
    var remaining = minutes % 60;
    return remaining ? hours + " h " + remaining + " min" : hours + " h";
  }

  function formatDuration(seconds) {
    // Traitements formats its own durations here. The shared console
    // formatter still rounds to whole seconds for the other pages.
    return formatDurationFallback(seconds);
  }

  function plural(count, singular, pluralForm) {
    return count === 1 ? singular : pluralForm;
  }

  function countLabel(count, singular, pluralForm) {
    return count + " " + plural(count, singular, pluralForm);
  }
  function formatTorrentHashLabel(hash) {
    var clean = String(hash || "").trim().toLowerCase();
    if (!clean) return "";
    return clean.length > 14 ? clean.slice(0, 12) + "…" : clean;
  }

  function torrentLinkHref(item) {
    var torrentPrefix = (ctx && ctx.state && ctx.state.torrentPanelPrefix) || "/torrent-panel";
    var clean = String((item && item.hash) || "").trim().toLowerCase();
    var query = "view=torrents";
    if (clean) query += "&hash=" + encodeURIComponent(clean);
    return torrentPrefix + "/?" + query;
  }

  function formatDurationOrMissing(value) {
    if (value === null || value === undefined || value === "" || !Number.isFinite(Number(value))) {
      return "Non mesurée";
    }
    return formatDuration(Number(value));
  }

  function formatLocalDate(value) {
    if (ctx && typeof ctx.formatDate === "function") return ctx.formatDate(value);
    return value ? String(value) : "—";
  }

  function formatLocalTime(value) {
    var parsed = value ? new Date(value) : null;
    if (!parsed || Number.isNaN(parsed.getTime())) return "—";
    return parsed.toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  }

  function itemKey(item) {
    if (!item) return "";
    if (item.entryId) return "entry:" + item.entryId;
    if (item.runId) return "run:" + item.runId;
    return String(item.id || "");
  }

  function matchesSelection(item, selection) {
    if (!item || !selection) return false;
    return item.entryId === selection || item.runId === selection || item.id === selection || itemKey(item) === selection;
  }

  function sameRun(a, b) {
    if (!a || !b) return false;
    if (a.entryId && b.entryId) return String(a.entryId) === String(b.entryId);
    if (a.runId && b.runId) return String(a.runId) === String(b.runId);
    if (a.entryId && b.runId && a.entryId === b.runId) return true;
    if (b.entryId && a.runId && b.entryId === a.runId) return true;
    if (a.id && b.id) return String(a.id) === String(b.id);
    return false;
  }

  function mergeActiveWithTerminal(terminalItems, activeItems) {
    var terminal = Array.isArray(terminalItems) ? terminalItems : [];
    var active = (Array.isArray(activeItems) ? activeItems : []).filter(function (item) {
      return item && item.category === "active";
    });
    var consumedTerminal = new Set();
    var result = [];
    active.forEach(function (live) {
      // A live row without an entryId may still be the same execution as a
      // retained active entry for the same hash. Only consume that retained
      // row when it is the unique active candidate for the hash.
      var hash = String(live.hash || "").trim().toLowerCase();
      var hashCandidates = hash ? terminal.filter(function (item) {
        return item && item.category === "active" && String(item.hash || "").trim().toLowerCase() === hash;
      }) : [];
      var matchIndex = terminal.findIndex(function (item) { return sameRun(item, live); });
      if (matchIndex < 0 && hashCandidates.length === 1 && !live.entryId) {
        matchIndex = terminal.indexOf(hashCandidates[0]);
      }
      if (matchIndex >= 0) consumedTerminal.add(matchIndex);
      result.push(live);
    });
    terminal.forEach(function (item, index) {
      if (!consumedTerminal.has(index)) result.push(item);
    });
    return result;
  }

  function isLivePayload(payload) {
    return !!payload && !Array.isArray(payload.items) && Array.isArray(payload.activeItems);
  }

  function isCompletePayload(payload) {
    return !!payload && Array.isArray(payload.items);
  }

  function medianDuration(items) {
    // durationSeconds may legitimately be 0; only null/undefined/non-finite
    // measured values are excluded from the success measurements.
    var values = (items || [])
      .filter(function (item) {
        return item && item.category === "completed"
          && item.durationSeconds !== null && item.durationSeconds !== undefined
          && Number.isFinite(Number(item.durationSeconds));
      })
      .map(function (item) { return Number(item.durationSeconds); })
      .sort(function (a, b) { return a - b; });
    if (!values.length) return { value: null, count: 0 };
    var middle = Math.floor(values.length / 2);
    var value = values.length % 2
      ? values[middle]
      : (values[middle - 1] + values[middle]) / 2;
    return { value: value, count: values.length };
  }

  function elapsedSeconds(item, now) {
    if (!item) return null;
    if (item.category === "active") {
      var started = Date.parse(item.startedAt || "");
      if (!Number.isFinite(started)) return null;
      return Math.max(0, ((now || Date.now()) - started) / 1000);
    }
    var duration = item.durationSeconds;
    if (duration === null || duration === undefined || !Number.isFinite(Number(duration))) return null;
    return Math.max(0, Number(duration));
  }

  function shortReason(item) {
    var textValue = String((item && (item.reason || item.stageLabel)) || "").trim();
    textValue = textValue.split(" — ")[0].split(" ; ")[0].trim();
    if (textValue.length > 90) textValue = textValue.slice(0, 87) + "…";
    return textValue;
  }

  function stageMotif(item) {
    if (!item) return "";
    if (item.category === "verify" || item.category === "skipped") {
      return shortReason(item) || item.statusLabel || CATEGORY_LABELS[item.category] || "";
    }
    return String(item.stageLabel || item.statusLabel || CATEGORY_LABELS[item.category] || "");
  }

  function nextActionHint(item) {
    if (!item) return "";
    if (item.category === "skipped") {
      return "Aucun rangement automatique n’a été effectué sur ce torrent. Vous pouvez le ranger manuellement depuis la liste des torrents.";
    }
    if (item.category === "active") {
      return "Traitement en cours — il se poursuit sans intervention depuis cette page.";
    }
    if (item.category === "completed") {
      return "Traitement terminé. Aucune action n’est requise.";
    }
    if (item.state === "interrupted") {
      return "Traitement interrompu par un redémarrage du service. Vérifiez l’état du torrent avant toute reprise manuelle.";
    }
    if (item.failedStage && CRITICAL_STAGES.has(String(item.failedStage))) {
      return "Le torrent doit rester en pause — vérifiez son état avant de le reprendre manuellement.";
    }
    return "Vérifiez le montage et le stockage, corrigez le problème, puis relancez le traitement depuis la page Médias ou la liste des torrents.";
  }

  function visibleItems(items, filter, search) {
    var needle = String(search || "").trim().toLowerCase();
    var source = Array.isArray(items) ? items : [];
    var filtered = source.filter(function (item) {
      if (!item) return false;
      if (filter && filter !== "all" && item.category !== filter) return false;
      if (needle && !String(item.name || "").toLowerCase().includes(needle)) return false;
      return true;
    });
    var active = filtered.filter(function (item) { return item.category === "active"; });
    var rest = filtered.filter(function (item) { return item.category !== "active"; });
    active.sort(function (a, b) {
      return String(a.startedAt || "").localeCompare(String(b.startedAt || ""));
    });
    return active.concat(rest);
  }

  function isNewerPayload(payload, lastGeneratedAt) {
    if (!payload || !payload.generatedAt || !lastGeneratedAt) return true;
    return String(payload.generatedAt) >= String(lastGeneratedAt);
  }

  function makeElement(tag, className, textValue) {
    var node = doc().createElement(tag);
    if (className) node.className = className;
    if (textValue !== undefined) node.textContent = String(textValue);
    return node;
  }

  function syncUrlParams() {
    try {
      var url = new URL(root.location.href);
      if (pageState.filter && pageState.filter !== "all") url.searchParams.set("status", pageState.filter);
      else url.searchParams.delete("status");
      if (pageState.selectedId) url.searchParams.set("id", pageState.selectedId);
      else url.searchParams.delete("id");
      root.history.replaceState({}, "", url.toString());
    } catch (error) {
      /* URL sync is best-effort */
    }
  }

  function readUrlParams() {
    try {
      var url = new URL(root.location.href);
      var status = url.searchParams.get("status") || "";
      if (FILTERS.includes(status)) pageState.filter = status;
      pageState.selectedId = url.searchParams.get("id") || null;
      pageState.urlSelectionPending = Boolean(pageState.selectedId);
    } catch (error) {
      /* keep defaults */
    }
  }

  function selectedItem() {
    if (!pageState.selectedId) return null;
    return pageState.items.find(function (item) { return matchesSelection(item, pageState.selectedId); }) || null;
  }

  function stopTimer() {
    if (pageState.timer !== null && typeof root.clearInterval === "function") {
      root.clearInterval(pageState.timer);
    }
    pageState.timer = null;
  }

  function ensureTimer() {
    if (pageState.timer !== null || typeof root.setInterval !== "function") return;
    if (doc() && doc().hidden) return;
    if (!pageState.items.some(function (item) { return item && item.category === "active"; })) return;
    pageState.timer = root.setInterval(tick, 1000);
  }

  function tick() {
    var now = Date.now();
    var documentNode = doc();
    if (documentNode && typeof documentNode.querySelectorAll === "function") {
      documentNode.querySelectorAll("[data-processing-elapsed]").forEach(function (node) {
        var started = Date.parse(node.dataset.startedAt || "");
        var fixed = node.dataset.durationSeconds;
        var seconds = null;
        if (node.dataset.category === "active" && Number.isFinite(started)) {
          seconds = Math.max(0, (now - started) / 1000);
        } else if (fixed !== undefined && fixed !== "" && Number.isFinite(Number(fixed))) {
          seconds = Number(fixed);
        }
        node.textContent = seconds === null ? "Non mesurée" : formatDuration(seconds);
      });
    }
    if (!pageState.items.some(function (item) { return item && item.category === "active"; })) {
      stopTimer();
    }
  }

  function setStale(stale) {
    pageState.stale = Boolean(stale);
    if (!els.stale) return;
    els.stale.hidden = !pageState.stale;
    if (pageState.stale) {
      var since = pageState.lastSyncAt ? formatLocalTime(pageState.lastSyncAt.toISOString()) : "";
      els.stale.textContent = since
        ? "Données non actualisées — dernière synchronisation à " + since + ". Les dernières données valides restent affichées."
        : "Données non actualisées. Les dernières données valides restent affichées.";
    }
  }

  function renderRow(item) {
    var row = makeElement("article", "processing-row is-" + (item.category || "unknown"));
    row.dataset.itemKey = itemKey(item);
    var main = makeElement("div", "processing-row-main");
    var name = makeElement("strong", "processing-row-name", item.name || "Torrent");
    var badge = makeElement("span", "badge " + badgeClass(item), item.statusLabel || CATEGORY_LABELS[item.category] || "");
    main.append(name, badge);
    var motif = makeElement("span", "processing-row-motif", stageMotif(item));
    var meta = makeElement("div", "meta processing-row-meta");
    var duration = makeElement("span", "processing-elapsed");
    duration.dataset.processingElapsed = "";
    duration.dataset.category = item.category || "";
    var elapsed = elapsedSeconds(item);
    if (item.startedAt) duration.dataset.startedAt = item.startedAt;
    if (item.durationSeconds !== null && item.durationSeconds !== undefined) {
      duration.dataset.durationSeconds = String(item.durationSeconds);
    }
    duration.textContent = elapsed === null ? "Non mesurée" : formatDuration(elapsed);
    var dateText = item.startedAt ? formatLocalDate(item.startedAt) : "—";
    meta.append(duration, makeElement("span", "", " · " + dateText));
    var details = makeElement("button", "button secondary processing-row-button", "Détails");
    details.type = "button";
    details.dataset.focusKey = "details";
    details.setAttribute("aria-label", "Voir le détail de " + (item.name || "ce traitement"));
    details.addEventListener("click", function () { openDetail(item, details); });
    row.append(main, motif, meta, details);
    return row;
  }

  function badgeClass(item) {
    if (item.category === "completed") return "ok";
    if (item.category === "verify") return "error";
    if (item.category === "skipped") return "warn";
    return "checking";
  }

  function stateNode(type, title, message) {
    if (ctx && typeof ctx.systemState === "function") {
      return ctx.systemState({ type: type, title: title, message: message || "", compact: true });
    }
    var wrap = makeElement("div", "system-state " + type + " compact");
    wrap.append(makeElement("p", "system-state-title", title));
    if (message) wrap.append(makeElement("p", "muted", message));
    return wrap;
  }

  function markContentLoaded(container, options) {
    try {
      if (ctx && typeof ctx.markContentLoaded === "function") {
        ctx.markContentLoaded(container, options);
        return;
      }
      var dashboardDom = null;
      try { dashboardDom = root && root.DashboardDOM ? root.DashboardDOM : null; } catch (e) { dashboardDom = null; }
      if (!dashboardDom && typeof window !== "undefined") dashboardDom = window.DashboardDOM || null;
      if (dashboardDom && typeof dashboardDom.markContentLoaded === "function") {
        dashboardDom.markContentLoaded(container, options);
        return;
      }
    } catch (e) { /* repli manuel ci-dessous */ }
    try {
      if (!container) return;
      var wasBusy = options && typeof options.wasBusy === "boolean"
        ? options.wasBusy
        : (typeof container.getAttribute === "function" ? container.getAttribute("aria-busy") === "true" : container["aria-busy"] === "true");
      if (typeof container.setAttribute === "function") container.setAttribute("aria-busy", "false");
      if (wasBusy && container.classList && typeof container.classList.add === "function") {
        container.classList.add("content-in");
      }
    } catch (e) { /* conteneur non décorable : on ignore */ }
  }

  function renderList() {
    if (!els.list) return;
    var listWasBusy = typeof els.list.getAttribute === "function"
      ? els.list.getAttribute("aria-busy") === "true"
      : els.list["aria-busy"] === "true";
    els.list.setAttribute("aria-busy", String(!pageState.loaded && !pageState.loadFailed));
    if (!pageState.loaded && pageState.loadFailed) {
      var retry = makeElement("button", "button secondary", "Réessayer");
      retry.type = "button";
      retry.addEventListener("click", function () {
        if (ctx && typeof ctx.reload === "function") ctx.reload();
      });
      var errorNode = stateNode("error", "Impossible de charger les traitements.", "Vérifiez la connexion puis réessayez.");
      var wrap = makeElement("div", "");
      wrap.append(errorNode, retry);
      els.list.replaceChildren(wrap);
      markContentLoaded(els.list, { wasBusy: listWasBusy });
      return;
    }
    if (!pageState.loaded) {
      if (ctx && typeof ctx.renderSkeleton === "function") {
        ctx.renderSkeleton(els.list, "list-item", 5);
      } else {
        els.list.replaceChildren(makeElement("p", "muted", "Chargement des traitements…"));
      }
      return;
    }
    if (!pageState.items.length) {
      if (pageState.enabled === false) {
        els.list.replaceChildren(stateNode(
          "empty",
          "Automatisation désactivée",
          "Aucun historique n’est disponible et aucun nouveau traitement n’est lancé."
        ));
      } else {
        els.list.replaceChildren(stateNode(
          "empty",
          "Aucun traitement dans l’historique",
          "Les nouveaux traitements apparaîtront ici dès leur détection."
        ));
      }
      markContentLoaded(els.list, { wasBusy: listWasBusy });
      return;
    }
    var visible = visibleItems(pageState.items, pageState.filter, pageState.search);
    if (!visible.length) {
      els.list.replaceChildren(stateNode(
        "empty",
        pageState.search ? "Aucun résultat pour cette recherche" : "Aucun traitement pour ce filtre",
        pageState.search ? "Essayez un autre nom de torrent." : "Choisissez un autre filtre ci-dessus."
      ));
      markContentLoaded(els.list, { wasBusy: listWasBusy });
      return;
    }
    els.list.replaceChildren(...visible.map(renderRow));
    markContentLoaded(els.list, { wasBusy: listWasBusy });
  }

  function renderSummary() {
    if (!els.summary || !ctx) return;
    if (typeof ctx.configureSummaryGrid === "function") ctx.configureSummaryGrid("summary-grid-processing");
    if (!pageState.loaded && !pageState.loadFailed && typeof ctx.renderSkeleton === "function") {
      ctx.renderSkeleton(els.summary, "stat-card", 4);
      return;
    }
    var active = 0;
    var completed = 0;
    var verify = 0;
    pageState.items.forEach(function (item) {
      if (item.category === "active") active += 1;
      else if (item.category === "completed") completed += 1;
      else if (item.category === "verify") verify += 1;
    });
    var median = medianDuration(pageState.items);
    var card = ctx.card || function (label, value, hint) {
      var node = makeElement("article", "stat panel");
      node.append(makeElement("span", "", label), makeElement("strong", "", value));
      if (hint) node.append(makeElement("p", "muted", hint));
      return node;
    };
    els.summary.replaceChildren(
      card("En cours", String(active), active ? countLabel(active, "traitement actif ou en attente", "traitements actifs ou en attente") : "rien en cours"),
      card("Terminés", String(completed), "dans la fenêtre chargée"),
      card("À vérifier", String(verify), verify ? "intervention recommandée" : "aucune intervention"),
      card(
        "Durée médiane",
        median.value === null ? "—" : formatDuration(median.value),
        median.count ? countLabel(median.count, "mesure de succès", "mesures de succès") : "aucune mesure disponible"
      )
    );
    markContentLoaded(els.summary);
    if (els.window) {
      var limitText = pageState.historyLimit ? " (historique limité à " + pageState.historyLimit + " entrées)" : "";
      els.window.textContent = countLabel(pageState.items.length, "traitement chargé", "traitements chargés") + limitText + ". Les plus récents d’abord, après les traitements en cours."
        + (pageState.enabled === false ? " Automatisation désactivée : historique consultable en lecture seule." : "");
    }
    if (typeof ctx.setSidebarStatus === "function") {
      if (pageState.loadFailed && !pageState.loaded) {
        ctx.setSidebarStatus("Erreur de synchronisation", "Impossible de charger les traitements.", "unavailable");
      } else if (verify) {
        ctx.setSidebarStatus(countLabel(verify, "traitement à vérifier", "traitements à vérifier"), countLabel(pageState.items.length, "traitement chargé.", "traitements chargés."), "degraded");
      } else if (active) {
        ctx.setSidebarStatus(countLabel(active, "traitement en cours", "traitements en cours"), countLabel(pageState.items.length, "traitement chargé.", "traitements chargés."), "checking");
      } else {
        ctx.setSidebarStatus("Aucun traitement en cours", countLabel(pageState.items.length, "traitement dans l’historique.", "traitements dans l’historique."), "operational");
      }
    }
    if (typeof ctx.setPageStatus === "function") {
      if (pageState.stale) {
        ctx.setPageStatus("Données non actualisées — les dernières données valides sont conservées.", "warn");
      } else if (pageState.loadFailed && !pageState.loaded) {
        ctx.setPageStatus("Impossible de charger les traitements.", "error");
      } else if (verify) {
        ctx.setPageStatus(countLabel(verify, "traitement nécessite une vérification.", "traitements nécessitent une vérification."), "warn");
      } else if (pageState.loaded) {
        ctx.setPageStatus("Aucune intervention requise sur les traitements chargés.", "ok");
      }
    }
  }

  function syncFilterButtons() {
    if (!els.filters) return;
    els.filters.querySelectorAll("[data-filter]").forEach(function (button) {
      button.setAttribute("aria-pressed", String(button.dataset.filter === pageState.filter));
    });
  }

  function durationRows(item) {
    var durations = item.durations || {};
    var rows = [];
    var total = elapsedSeconds(item);
    var totalLabel = item.category === "active" ? "Durée totale (estimation en cours)" : "Durée totale mesurée";
    rows.push([totalLabel, total === null ? "Non mesurée" : formatDuration(total)]);
    rows.push(["Temps avant partage", formatDurationOrMissing(
      durations.beforeSeedSeconds !== null && durations.beforeSeedSeconds !== undefined
        ? durations.beforeSeedSeconds
        : durations.timeToSeedSeconds
    )]);
    var paused = formatDurationOrMissing(durations.pausedSeconds);
    if (durations.pausedSeconds !== null && durations.pausedSeconds !== undefined && durations.pausedComplete === false) {
      paused += " (mesure incomplète)";
    }
    rows.push(["Temps en pause", paused]);
    rows.push(["Durée du rangement", formatDurationOrMissing(durations.organizeSeconds)]);
    if (durations.lockWaitSeconds !== null && durations.lockWaitSeconds !== undefined) {
      rows.push(["Attente du rangement précédent", formatDurationOrMissing(durations.lockWaitSeconds)]);
    }
    if (item.stageDurations && Object.keys(item.stageDurations).length) {
      rows.push(["Parallèle", "Durée totale mesurée globalement — les étapes simultanées ne s’additionnent pas."]);
    }
    return rows;
  }

  function definitionList(rows) {
    var dl = makeElement("dl", "processing-definition-list");
    rows.forEach(function (row) {
      dl.append(makeElement("dt", "", row[0]), makeElement("dd", "", row[1]));
    });
    return dl;
  }

  function renderDetailBody(item) {
    var body = els.detailBody;
    if (!body) return;
    var previousScroll = body.scrollTop || 0;
    var activeKey = doc() && doc().activeElement && doc().activeElement.dataset
      ? doc().activeElement.dataset.focusKey
      : null;
    if (els.detailTitle) els.detailTitle.textContent = item.name || "Détail du traitement";

    var sections = [];
    var intro = makeElement("div", "processing-detail-intro");
    intro.append(
      makeElement("span", "badge " + badgeClass(item), item.statusLabel || CATEGORY_LABELS[item.category] || ""),
      makeElement("p", "processing-detail-motif", stageMotif(item))
    );
    if (item.reason && (item.category === "verify" || item.category === "skipped")) {
      intro.append(makeElement("p", "processing-reason", item.reason));
    }
    if (item.failedStage) {
      intro.append(makeElement("p", "processing-reason", "Étape en échec : " + (STAGE_LABELS[item.failedStage] || item.failedStage)));
    }
    var attemptText = "";
    if (item.attempt && item.maxAttempts) attemptText = "Essai " + item.attempt + "/" + item.maxAttempts + " sur l’étape en cours.";
    else if (item.attempt) attemptText = "Essai " + item.attempt + ".";
    if (attemptText) intro.append(makeElement("p", "processing-reason", attemptText));
    sections.push(intro);

    sections.push(makeElement("h3", "", "Durées"));
    var durationSection = makeElement("div", "");
    var totalElapsed = makeElement("span", "processing-elapsed");
    totalElapsed.dataset.processingElapsed = "";
    totalElapsed.dataset.category = item.category || "";
    if (item.startedAt) totalElapsed.dataset.startedAt = item.startedAt;
    if (item.durationSeconds !== null && item.durationSeconds !== undefined) {
      totalElapsed.dataset.durationSeconds = String(item.durationSeconds);
    }
    var elapsedNow = elapsedSeconds(item);
    totalElapsed.textContent = elapsedNow === null ? "Non mesurée" : formatDuration(elapsedNow);
    var durationsList = definitionList(durationRows(item));
    // The ticking total lives in the first row's value cell.
    var totalCell = durationsList.children[1];
    if (totalCell && typeof totalCell.replaceChildren === "function") {
      totalCell.replaceChildren(totalElapsed);
    } else {
      durationSection.append(totalElapsed);
    }
    durationSection.append(durationsList);
    sections.push(durationSection);

    sections.push(makeElement("h3", "", "Chronologie"));
    var events = Array.isArray(item.events) ? item.events : [];
    var stages = Array.isArray(item.stages) ? item.stages : [];
    var stageDurations = item.stageDurations || {};
    if (events.length) {
      var list = makeElement("ol", "processing-steps");
      events.forEach(function (event) {
        var entry = makeElement("li", "");
        var label = String(event.label || event.stage || "");
        var parts = [label];
        if (event.at) parts.push(formatLocalTime(event.at));
        if (event.endedAt) parts.push("fin " + formatLocalTime(event.endedAt));
        if (event.attempt) parts.push("essai " + event.attempt + (event.maxAttempts ? "/" + event.maxAttempts : ""));
        if (Array.isArray(event.activeStages) && event.activeStages.length > 1) {
          parts.push("simultané : " + event.activeStages.map(function (stage) { return STAGE_LABELS[stage] || stage; }).join(", "));
        }
        // Prefer the per-segment duration from the backend. The aggregate
        // stageDurations value repeats the same cumulative total for every
        // attempt of a stage, so it must never be reused per event. When a
        // segment duration is absent, show no per-attempt duration at all;
        // aggregates remain available in the per-stage section below.
        var segmentDuration = event.durationSeconds;
        if (segmentDuration !== null && segmentDuration !== undefined && segmentDuration !== "" && Number.isFinite(Number(segmentDuration))) {
          parts.push(formatDuration(Number(segmentDuration)));
        }
        entry.append(makeElement("span", "", parts.join(" · ")));
        list.append(entry);
      });
      sections.push(list);
    } else if (stages.length) {
      var legacyList = makeElement("ol", "processing-steps");
      stages.forEach(function (stage) {
        var entry = makeElement("li", "");
        var value = stageDurations[stage];
        var textValue = (STAGE_LABELS[stage] || String(stage)) + " · " + formatDurationOrMissing(value);
        entry.append(makeElement("span", "", textValue));
        legacyList.append(entry);
      });
      sections.push(legacyList);
      sections.push(makeElement(
        "p",
        "muted",
        "Ancien traitement : seules les étapes et durées disponibles sont présentées, sans horaires reconstruits."
      ));
    } else {
      sections.push(makeElement("p", "muted", "Aucune étape détaillée disponible pour ce traitement."));
    }
    var stageEntries = Object.entries(stageDurations);
    if (stageEntries.length && events.length) {
      sections.push(makeElement("h3", "", "Durées par étape"));
      sections.push(definitionList(stageEntries.map(function (entry) {
        var suffix = (item.category === "active" && Array.isArray(item.activeStages) && item.activeStages.includes(entry[0]))
          ? " (en cours)"
          : "";
        return [STAGE_LABELS[entry[0]] || String(entry[0]), formatDurationOrMissing(entry[1]) + suffix];
      })));
    }
    if (item.eventsTruncated) {
      sections.push(makeElement("p", "muted", "Chronologie tronquée : seuls les événements récents sont conservés."));
    }

    sections.push(makeElement("h3", "", "Étapes du workflow"));
    var steps = item.steps || {};
    var stepLabels = { organize: "Rangement", rclone: "Stockage", mount: "Montage", jellyfin: "Scan Jellyfin" };
    var stepRows = [];
    Object.keys(stepLabels).forEach(function (key) {
      var step = steps[key];
      if (!step) return;
      var textValue = step.result || step.status || "—";
      if (key === "organize" && step.organizeStatus === "skipped") {
        textValue += " — Rangement ignoré : aucun déplacement automatique n’a été effectué.";
      }
      stepRows.push([stepLabels[key], textValue]);
    });
    if (stepRows.length) sections.push(definitionList(stepRows));
    if (steps.jellyfin && steps.jellyfin.status === "success") {
      sections.push(makeElement(
        "p",
        "muted",
        "Le scan Jellyfin a été accepté ; la disponibilité du média dans Jellyfin n’est pas confirmée par cette page."
      ));
    }

    sections.push(makeElement("h3", "", "Prochaine action possible"));
    sections.push(makeElement("p", "", nextActionHint(item)));

    var actions = makeElement("div", "processing-detail-actions");
    var torrentPrefix = (ctx && ctx.state && ctx.state.torrentPanelPrefix) || "/torrent-panel";
    var cloudPrefix = (ctx && ctx.state && ctx.state.cloudPanelPrefix) || "/cloud-panel";
    if (item.hash) {
      var torrentLink = makeElement("a", "button secondary", "Voir le torrent");
      torrentLink.href = torrentLinkHref(item);
      torrentLink.dataset.focusKey = "torrent";
      torrentLink.setAttribute("aria-label", "Voir le torrent " + formatTorrentHashLabel(item.hash));
      actions.append(torrentLink);
    }
    if (item.destinationPath) {
      var folderLink = makeElement("a", "button secondary", "Ouvrir le dossier");
      folderLink.href = cloudPrefix + "/?path=" + encodeURIComponent(item.destinationPath);
      folderLink.dataset.focusKey = "folder";
      actions.append(folderLink);
    }
    if (actions.children.length) sections.push(actions);

    body.replaceChildren(...sections);
    body.scrollTop = previousScroll;
    if (activeKey && els.dialog && els.dialog.open && typeof body.querySelector === "function") {
      var focused = body.querySelector('[data-focus-key="' + activeKey + '"]');
      if (focused && typeof focused.focus === "function") focused.focus();
    }
  }

  function findItemBySelection(selection) {
    return pageState.items.find(function (item) { return matchesSelection(item, selection); }) || null;
  }

  function openDetail(item, trigger) {
    if (!item || !els.dialog) return;
    pageState.selectedId = item.entryId || item.runId || item.id;
    pageState.selectedKey = itemKey(item);
    pageState.detailTrigger = trigger || null;
    pageState.detailTriggerKey = pageState.selectedKey;
    pageState.detailTriggerHash = String(item.hash || "").trim().toLowerCase();
    renderDetailBody(item);
    syncUrlParams();
    if (typeof root.openDialog === "function") {
      var capturedKey = pageState.detailTriggerKey;
      var capturedHash = pageState.detailTriggerHash;
      root.openDialog(els.dialog, trigger || null);
      if (els.dialog) {
        els.dialog._lastFocus = {
          focus: function () { restoreDetailFocus(capturedKey, capturedHash); },
        };
      }
    } else if (typeof els.dialog.showModal === "function" && !els.dialog.open) {
      els.dialog.showModal();
      var closeButton = els.dialog.querySelector('[data-focus-key="close"]');
      if (closeButton && typeof closeButton.focus === "function") closeButton.focus();
    }
  }

  function restoreDetailFocus(capturedKey, capturedHash) {
    var savedKey = pageState.detailTriggerKey;
    var savedHash = pageState.detailTriggerHash;
    if (capturedKey !== undefined) pageState.detailTriggerKey = capturedKey;
    if (capturedHash !== undefined) pageState.detailTriggerHash = capturedHash;
    try { return restoreDetailFocusInner(); } finally {
      pageState.detailTriggerKey = savedKey;
      pageState.detailTriggerHash = savedHash;
    }
  }

  function restoreDetailFocusInner() {
    var byKey = null;
    var key = pageState.detailTriggerKey || pageState.selectedKey || "";
    if (key && els.list && typeof els.list.querySelectorAll === "function") {
      els.list.querySelectorAll("[data-item-key]").forEach(function (row) {
        if (!byKey && row.dataset && row.dataset.itemKey === key) byKey = row;
      });
      if (byKey) {
        var btn = null;
        if (typeof byKey.querySelectorAll === "function") {
          byKey.querySelectorAll("[data-focus-key]").forEach(function (node) {
            if (!btn && node.dataset && node.dataset.focusKey === "details") btn = node;
          });
        }
        if (btn && typeof btn.focus === "function") { btn.focus(); return; }
      }
    }
    if (!byKey && pageState.detailTriggerHash) {
      var byHashItem = pageState.items.find(function (it) {
        return it && String(it.hash || "").trim().toLowerCase() === pageState.detailTriggerHash;
      });
      if (byHashItem) {
        var altKey = itemKey(byHashItem);
        if (altKey && els.list && typeof els.list.querySelectorAll === "function") {
          els.list.querySelectorAll("[data-item-key]").forEach(function (row) {
            if (!byKey && row.dataset && row.dataset.itemKey === altKey) byKey = row;
          });
          if (byKey) {
            var altBtn = null;
            if (typeof byKey.querySelectorAll === "function") {
              byKey.querySelectorAll("[data-focus-key]").forEach(function (node) {
                if (!altBtn && node.dataset && node.dataset.focusKey === "details") altBtn = node;
              });
            }
            if (altBtn && typeof altBtn.focus === "function") { altBtn.focus(); return; }
          }
        }
      }
    }
    var trigger = pageState.detailTrigger;
    if (trigger && typeof trigger.focus === "function" && trigger.isConnected !== false) {
      try { trigger.focus(); return; } catch (e) {}
    }
    if (els.list && typeof els.list.querySelectorAll === "function") {
      var found = null;
      els.list.querySelectorAll("[data-focus-key]").forEach(function (node) {
        if (!found && node.dataset && node.dataset.focusKey === "details") found = node;
      });
      if (found && typeof found.focus === "function") found.focus();
    }
  }

  function closeDetail(expired) {
    var wasOpen = !!(els.dialog && els.dialog.open);
    var triggerKey = pageState.detailTriggerKey || pageState.selectedKey || "";
    var triggerHash = pageState.detailTriggerHash || "";
    pageState.selectedId = null;
    pageState.selectedKey = null;
    if (els.dialog && els.dialog.open && typeof els.dialog.close === "function") {
      pageState.closingDialog = true;
      els.dialog.close();
      pageState.closingDialog = false;
    }
    if (wasOpen) {
      pageState.detailTriggerKey = triggerKey;
      pageState.detailTriggerHash = triggerHash;
      restoreDetailFocus();
    }
    pageState.detailTrigger = null;
    pageState.detailTriggerKey = "";
pageState.detailTriggerHash = "";
    syncUrlParams();
    if (expired && typeof ctx.setPageStatus === "function") {
      ctx.setPageStatus("Ce traitement n’est plus dans l’historique chargé.", "warn");
    }
  }

  function syncDetail() {
    if (!pageState.selectedId) return;
    var item = selectedItem();
    if (!item) {
      // While a history resync is pending or in flight, the selected
      // treatment may only be missing from the interim live merge. Keep
      // the dialog (and URL selection) until the complete GET lands.
      if (pageState.liveNeedsResync || pageState.fullLoading || pageState.fullQueued) return;
      if (pageState.loaded) {
        pageState.urlSelectionPending = false;
        closeDetail(true);
      }
      return;
    }
    if (pageState.urlSelectionPending) {
      // Deep-linked or refreshed selection: reopen its detail once found.
      pageState.urlSelectionPending = false;
      openDetail(item, null);
      return;
    }
    // Binding transition: provisional run id now carries an entry id.
    var canonical = item.entryId || item.runId || item.id;
    if (canonical && canonical !== pageState.selectedId) {
      pageState.selectedId = canonical;
      syncUrlParams();
    }
    pageState.selectedKey = itemKey(item);
    if (els.dialog && els.dialog.open) renderDetailBody(item);
  }

  function commitItems(nextItems, payload) {
    pageState.items = nextItems;
    if (payload && payload.enabled !== undefined) pageState.enabled = payload.enabled !== false;
    if (payload && payload.historyLimit !== undefined) pageState.historyLimit = Number(payload.historyLimit) || 0;
    if (payload && payload.historyRevision !== undefined && payload.historyRevision !== null) {
      pageState.historyRevision = String(payload.historyRevision);
    }
    pageState.loaded = true;
    pageState.fullLoaded = true;
    pageState.loadFailed = false;
    if (ctx && ctx.state) ctx.state.pageLoaded = true;
    renderSummary();
    syncFilterButtons();
    renderList();
    syncDetail();
    ensureTimer();
    tick();
  }

  function applyPayload(payload) {
    if (!isCompletePayload(payload)) {
      pageState.loadFailed = true;
      renderSummary();
      renderList();
      return false;
    }
    if (!isNewerPayload(payload, pageState.lastGeneratedAt)) return false;
    var signature = JSON.stringify(payload.items) + "|" + String(payload.enabled) + "|" + String(payload.historyRevision || "");
    pageState.lastGeneratedAt = payload.generatedAt || pageState.lastGeneratedAt;
    pageState.lastAcceptedGeneratedAt = pageState.lastGeneratedAt;
    pageState.lastSyncAt = new Date();
    pageState.loadFailed = false;
    setStale(false);
    if (signature === pageState.lastSignature && pageState.loaded) return true;
    pageState.lastSignature = signature;
    pageState.lastCompleteGeneratedAt = pageState.lastGeneratedAt;
    // A complete GET newer than the last live frame is authoritative for
    // actives too, so stale SSE rows cannot resurrect as ghosts in
    // polling/reconnect flows. Only live rows generated after this GET
    // (strictly newer) are merged back on top.
    var fresherLive = [];
    if (pageState.lastLiveGeneratedAt && String(pageState.lastLiveGeneratedAt) > String(pageState.lastGeneratedAt)) {
      fresherLive = pageState.activeItems;
    } else {
      pageState.activeItems = [];
      pageState.activeSignature = "";
    }
    var merged = mergeActiveWithTerminal(payload.items, fresherLive);
    pageState.liveNeedsResync = false;
    commitItems(merged, payload);
    // A live frame accepted after this GET started will resync when its
    // revision differs; do not clear liveNeedsResync blindly here.
    return true;
  }

  function applyLivePayload(payload) {
    if (!isLivePayload(payload)) {
      pageState.loadFailed = true;
      if (pageState.loaded) setStale(true);
      renderSummary();
      renderList();
      return Promise.resolve(false);
    }
    if (!isNewerPayload(payload, pageState.lastGeneratedAt)) return Promise.resolve(false);
    var revision = payload.historyRevision === undefined || payload.historyRevision === null ? null : String(payload.historyRevision);
    var activeSignature = JSON.stringify(payload.activeItems) + "|" + String(payload.enabled);
    var revisionChanged = revision !== null && pageState.historyRevision !== null && revision !== pageState.historyRevision;
    var firstLive = !pageState.loaded || pageState.fullLoaded === false;
    pageState.lastGeneratedAt = payload.generatedAt || pageState.lastGeneratedAt;
    pageState.lastLiveGeneratedAt = pageState.lastGeneratedAt;
    pageState.lastSyncAt = new Date();
    pageState.loadFailed = false;
    setStale(false);
    if (payload.enabled !== undefined) pageState.enabled = payload.enabled !== false;

    var changed = activeSignature !== pageState.activeSignature || revisionChanged || firstLive;
    if (changed) pageState.lastSignature = "";
    if (revisionChanged) pageState.liveNeedsResync = true;
    pageState.activeSignature = activeSignature;
    pageState.activeItems = payload.activeItems.filter(function (item) { return item && item.category === "active"; });
    if (!revisionChanged) pageState.liveNeedsResync = false;

    if (!pageState.fullLoaded) {
      // No terminal history yet. Show live rows immediately, then fetch GET.
      if (changed) {
        pageState.items = mergeActiveWithTerminal([], pageState.activeItems);
        pageState.loaded = true;
        if (ctx && ctx.state) ctx.state.pageLoaded = true;
        renderSummary();
        syncFilterButtons();
        renderList();
        syncDetail();
        ensureTimer();
        tick();
      }
      return loadFullPayload({ reason: "live-first" });
    }

    if (changed) {
      pageState.items = mergeActiveWithTerminal(
        pageState.items.filter(function (item) { return item && item.category !== "active"; }),
        pageState.activeItems
      );
      renderSummary();
      syncFilterButtons();
      renderList();
      syncDetail();
      ensureTimer();
      tick();
    }

    if (revisionChanged) {
      return loadFullPayload({ reason: "history-revision" });
    }
    return Promise.resolve(true);
  }

  function loadFullPayload(options) {
    options = options || {};
    if (!ctx || typeof ctx.api !== "function") return Promise.resolve(false);
    if (pageState.fullLoading) {
      pageState.fullQueued = true;
      return pageState.fullPromise || Promise.resolve(false);
    }
    pageState.fullLoading = true;
    pageState.fullQueued = false;
    var seq = ++pageState.fullRequestSeq;
    var startedAt = pageState.lastGeneratedAt || "";
    var request = (async function () {
      try {
        var payload = await ctx.api(ctx.state.apiPrefix + "/media-workflows/processing", { cache: "no-store" });
        if (seq !== pageState.fullRequestSeq) return false;
        if (!isCompletePayload(payload)) {
          pageState.loadFailed = true;
          if (pageState.loaded) setStale(true);
          renderSummary();
          renderList();
          return false;
        }
        // Ignore stale GET responses older than data already accepted live.
        if (startedAt && payload.generatedAt && String(payload.generatedAt) < String(startedAt)) {
          // Still merge its terminal history if it is otherwise complete and
          // no newer complete payload has been applied.
          if (!pageState.fullLoaded) {
            applyPayload(payload);
            return true;
          }
          return false;
        }
        return applyPayload(payload);
      } catch (error) {
        if (seq !== pageState.fullRequestSeq) return false;
        pageState.loadFailed = true;
        pageState.liveNeedsResync = true;
        if (pageState.loaded) setStale(true);
        renderSummary();
        renderList();
        return false;
      } finally {
        if (seq === pageState.fullRequestSeq) {
          pageState.fullLoading = false;
          pageState.fullPromise = null;
          if (pageState.fullQueued) {
            pageState.fullQueued = false;
            loadFullPayload({ reason: "queued" });
          }
        }
      }
    })();
    pageState.fullPromise = request;
    return request;
  }

  function noteLiveReconnect() {
    if (!pageState.loaded) return loadFullPayload({ reason: "reconnect" });
    pageState.liveNeedsResync = true;
    return loadFullPayload({ reason: "reconnect" });
  }

  async function render(payloadOverride) {
    if (payloadOverride) {
      if (isLivePayload(payloadOverride)) {
        await applyLivePayload(payloadOverride);
        return;
      }
      applyPayload(payloadOverride);
      return;
    }
    if (!ctx || typeof ctx.api !== "function") return;
    try {
      await loadFullPayload({ reason: "render" });
    } catch (error) {
      pageState.loadFailed = true;
      if (pageState.loaded) setStale(true);
      renderSummary();
      renderList();
    }
  }

  function bindEvents() {
    if (pageState.bound || !doc()) return;
    pageState.bound = true;
    if (els.filters && typeof els.filters.querySelectorAll === "function") {
      els.filters.querySelectorAll("[data-filter]").forEach(function (button) {
        button.addEventListener("click", function () {
          pageState.filter = button.dataset.filter || "all";
          syncFilterButtons();
          syncUrlParams();
          renderList();
        });
      });
    }
    var searchInput = doc().querySelector("#processingSearch");
    if (searchInput && typeof searchInput.addEventListener === "function") {
      searchInput.addEventListener("input", function () {
        pageState.search = String(searchInput.value || "");
        renderList();
      });
    }
    if (els.dialog && typeof els.dialog.addEventListener === "function") {
      els.dialog.addEventListener("close", function () {
        if (!pageState.closingDialog) restoreDetailFocus();
        pageState.detailTrigger = null;
        pageState.detailTriggerKey = "";
pageState.detailTriggerHash = "";
        if (pageState.closingDialog) return;
        pageState.selectedId = null;
        pageState.selectedKey = null;
        syncUrlParams();
      });
    }
    if (typeof doc().addEventListener === "function") {
      doc().addEventListener("visibilitychange", function () {
        if (doc().hidden) {
          stopTimer();
        } else {
          tick();
          ensureTimer();
        }
      });
    }
    if (typeof root.addEventListener === "function") {
      root.addEventListener("pagehide", stopTimer);
    }
  }

  function configure(context) {
    ctx = context || {};
    var documentNode = doc();
    if (!documentNode || typeof documentNode.querySelector !== "function") return;
    els.summary = (ctx.els && ctx.els.summaryGrid) || documentNode.querySelector("#summaryGrid");
    els.list = documentNode.querySelector("#processingList");
    els.filters = documentNode.querySelector("#processingFilters");
    els.stale = documentNode.querySelector("#processingStale");
    els.window = documentNode.querySelector("#processingWindow");
    els.dialog = documentNode.querySelector("#processingDetail");
    els.detailTitle = documentNode.querySelector("#processingDetailTitle");
    els.detailBody = documentNode.querySelector("#processingDetailBody");
    readUrlParams();
    bindEvents();
    syncFilterButtons();
    if (els.list) els.list.setAttribute("aria-busy", "true");
    renderSummary();
    renderList();
  }

  var api = {
    configure: configure,
    render: render,
    applyPayload: applyPayload,
    setStale: setStale,
    visibleItems: visibleItems,
    medianDuration: medianDuration,
    elapsedSeconds: elapsedSeconds,
    formatDurationOrMissing: formatDurationOrMissing,
    plural: plural,
    countLabel: countLabel,
    matchesSelection: matchesSelection,
    itemKey: itemKey,
    shortReason: shortReason,
    nextActionHint: nextActionHint,
    isNewerPayload: isNewerPayload,
    mergeActiveWithTerminal: mergeActiveWithTerminal,
    sameRun: sameRun,
    applyLivePayload: applyLivePayload,
    loadFullPayload: loadFullPayload,
    noteLiveReconnect: noteLiveReconnect,
    state: pageState,
  };
  root.ProcessingPage = api;
  if (root.window && root.window !== root) root.window.ProcessingPage = api;
})(typeof window !== "undefined" ? window : globalThis);
