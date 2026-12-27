/* MCPTube dashboard — vanilla ES2022, no build step. */
(() => {
  "use strict";

  const state = {
    overview: null,
    overviewPromise: null,
    wikiCache: null,
    videosCache: null,
    renderToken: 0,
    authStatus: null,
    authUser: null,
    csrfToken: null,
    accountError: null,
    authNotice: null,
  };

  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));
  const main = $("#main-content");

  const icon = {
    play: "▷",
    plus: "＋",
    search: "⌕",
  };

  // --- Utilities ---

  function esc(value) {
    return String(value ?? "").replace(/[&<>"']/g, (char) => ({
      "&": "&amp;",
      "<": "&lt;",
      ">": "&gt;",
      '"': "&quot;",
      "'": "&#39;",
    }[char]));
  }

  function fmtNumber(value) {
    return Number(value || 0).toLocaleString("en-US");
  }

  function fmtDuration(seconds) {
    const total = Math.max(0, Math.round(Number(seconds) || 0));
    const hours = Math.floor(total / 3600);
    const minutes = Math.floor((total % 3600) / 60);
    const secs = total % 60;
    const mm = String(minutes).padStart(2, "0");
    const ss = String(secs).padStart(2, "0");
    return hours > 0 ? `${hours}:${mm}:${ss}` : `${mm}:${ss}`;
  }

  function parseDate(value) {
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? null : date;
  }

  function fmtDate(value) {
    const date = parseDate(value);
    if (!date) return "—";
    return date.toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" });
  }

  function fmtShortDate(value) {
    const date = parseDate(value);
    if (!date) return "—";
    return date.toLocaleDateString("en-US", { month: "short", day: "numeric" });
  }

  function fmtRelative(value) {
    const date = parseDate(value);
    if (!date) return "—";
    const seconds = Math.round((Date.now() - date.getTime()) / 1000);
    if (seconds < 60) return "just now";
    const minutes = Math.round(seconds / 60);
    if (minutes < 60) return `${minutes}m ago`;
    const hours = Math.round(minutes / 60);
    if (hours < 24) return `${hours}h ago`;
    const days = Math.round(hours / 24);
    if (days < 30) return `${days}d ago`;
    return fmtDate(value);
  }

  function fmtBytes(bytes) {
    const value = Number(bytes) || 0;
    if (value <= 0) return "0 B";
    const units = ["B", "KB", "MB", "GB", "TB"];
    const index = Math.min(units.length - 1, Math.floor(Math.log(value) / Math.log(1024)));
    const amount = value / (1024 ** index);
    return `${amount >= 10 || index === 0 ? amount.toFixed(0) : amount.toFixed(1)} ${units[index]}`;
  }

  function fmtMs(ms) {
    const value = Number(ms);
    if (!Number.isFinite(value)) return "—";
    return value >= 1000 ? `${(value / 1000).toFixed(1)} s` : `${Math.round(value)} ms`;
  }

  function friendlyModel(model) {
    const value = String(model || "");
    const short = value.split("/").pop() || value;
    return short
      .replace(/embeddinggemma-2/i, "EmbeddingGemma 2")
      .replace(/embeddinggemma/i, "EmbeddingGemma");
  }

  function pageTypeLabel(type) {
    return { video: "Video", entity: "Entity", topic: "Topic", concept: "Concept" }[type] || type;
  }

  function kindLabel(kind) {
    return {
      single: "Single video",
      "cross-video": "Cross-video",
      synthesis: "Theme synthesis",
    }[kind] || kind;
  }

  function kindCoverClass(kind) {
    if (kind === "cross-video") return "";
    if (kind === "single") return "is-amber";
    if (kind === "synthesis") return "is-sky";
    return "is-emerald";
  }

  function discoveryCoverClass(index, videoId) {
    const classes = ["", "is-sky", "is-amber", "is-emerald", "is-rose", "is-violet"];
    let sum = index + 3;
    for (const char of String(videoId || "")) sum += char.charCodeAt(0);
    return classes[sum % classes.length];
  }

  function truncate(text, max = 90) {
    const value = String(text || "");
    return value.length > max ? `${value.slice(0, max - 1).trimEnd()}…` : value;
  }

  function badge(type, text) {
    const label = text || pageTypeLabel(type);
    return `<span class="badge badge-${esc(type)}">${esc(label)}</span>`;
  }

  function tagsHtml(tags) {
    if (!Array.isArray(tags) || tags.length === 0) return "";
    return `<ul class="tag-list" aria-label="Tags">${tags.map((tag) => `<li class="tag">${esc(tag)}</li>`).join("")}</ul>`;
  }

  function pageHeader({ title, subtitle, actions = "" }) {
    return `
      <div class="page-header">
        <div>
          <h1 class="page-title" id="page-title" tabindex="-1">${esc(title)}</h1>
          ${subtitle ? `<p class="page-subtitle">${esc(subtitle)}</p>` : ""}
        </div>
        ${actions ? `<div class="page-actions">${actions}</div>` : ""}
      </div>`;
  }

  function loadingHtml(label = "Loading…") {
    return `<div class="loading-state" role="status"><span class="spinner" aria-hidden="true"></span><span>${esc(label)}</span></div>`;
  }

  function errorPanel(message) {
    return `
      <div class="panel panel-pad empty-state" role="alert">
        <strong>Something went wrong</strong>
        <p>${esc(message)}</p>
        <button type="button" class="btn btn-secondary" data-action="retry-page">Try again</button>
      </div>`;
  }

  function setBusy(button, busy, busyLabel) {
    if (!button) return;
    if (busy) {
      button.dataset.originalLabel = button.innerHTML;
      button.disabled = true;
      button.innerHTML = `<span class="spinner inline" aria-hidden="true"></span>${esc(busyLabel || "Working…")}`;
    } else {
      button.disabled = false;
      if (button.dataset.originalLabel) button.innerHTML = button.dataset.originalLabel;
    }
  }

  // --- API ---

  async function api(path, options = {}) {
    const method = String(options.method || "GET").toUpperCase();
    const headers = { Accept: "application/json", ...(options.headers || {}) };
    if (options.body && !headers["Content-Type"]) headers["Content-Type"] = "application/json";
    if (!["GET", "HEAD", "OPTIONS"].includes(method) && state.csrfToken && !headers["X-CSRF-Token"]) {
      headers["X-CSRF-Token"] = state.csrfToken;
    }
    let response;
    try {
      response = await fetch(path, { credentials: "same-origin", ...options, headers });
    } catch (err) {
      throw new Error("Could not reach the mcptube server. Check that it is running.");
    }
    const contentType = response.headers.get("content-type") || "";
    let data = null;
    if (contentType.includes("application/json")) {
      data = await response.json().catch(() => null);
    } else {
      data = await response.text().catch(() => "");
    }
    if (!response.ok) {
      const message = data && typeof data === "object" && data.error
        ? data.error
        : `Request failed (${response.status})`;
      const error = new Error(message);
      error.status = response.status;
      error.code = data && typeof data === "object" ? data.code : null;
      if (response.status === 401 && !options.skipAuthRedirect && state.authStatus && state.authStatus.enabled) {
        handleUnauthenticated();
      }
      throw error;
    }
    return data;
  }

  function authErrorMessage(code) {
    const messages = {
      oidc_unlinked: "That OIDC identity is not linked to a local account. Sign in with your local username and password, then link it from Account.",
      oidc_already_linked: "That OIDC identity is already linked to another local account.",
      oidc_conflict: "This account already has a different OIDC identity linked. Unlink it first.",
      oidc_invalid_state: "The OIDC login request expired or was invalid. Please try again.",
      oidc_denied: "OIDC sign-in was cancelled or denied.",
      oidc_failed: "OIDC sign-in could not be completed. Please try again.",
      provider_unavailable: "The OIDC provider is currently unavailable. Local sign-in still works.",
      login_required: "Please sign in locally before linking an OIDC identity.",
      oidc_unavailable: "OIDC is not configured on this server.",
    };
    return messages[code] || "Authentication failed. Please try again.";
  }

  function initialsFor(label) {
    const words = String(label || "MC").trim().split(/\s+/).filter(Boolean);
    if (!words.length) return "MC";
    if (words.length === 1) return words[0].slice(0, 2).toUpperCase();
    return (words[0][0] + words[words.length - 1][0]).toUpperCase();
  }

  function invalidateCaches() {
    state.overview = null;
    state.overviewPromise = null;
    state.wikiCache = null;
    state.videosCache = null;
  }

  async function fetchOverview(force = false) {
    if (!force && state.overview) return state.overview;
    if (!force && state.overviewPromise) return state.overviewPromise;
    state.overviewPromise = api("/api/overview")
      .then((data) => {
        state.overview = data;
        updateChrome(data);
        return data;
      })
      .finally(() => { state.overviewPromise = null; });
    return state.overviewPromise;
  }

  async function getWikiData(force = false) {
    if (!force && state.wikiCache) return state.wikiCache;
    const data = await api("/api/wiki");
    state.wikiCache = data;
    return data;
  }

  async function getVideosData(force = false) {
    if (!force && state.videosCache) return state.videosCache;
    const data = await api("/api/videos");
    state.videosCache = data;
    return data;
  }

  // --- Toast & dialogs ---

  let toastTimer = null;
  function toast(message, kind = "ok") {
    const node = $("#toast");
    node.textContent = message;
    node.classList.toggle("is-error", kind === "error");
    node.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { node.hidden = true; }, 4200);
  }

  function openAddVideoDialog() {
    const dialog = $("#add-video-dialog");
    const form = $("#add-video-form");
    const error = $("#add-video-error");
    form.reset();
    error.hidden = true;
    error.textContent = "";
    if (typeof dialog.showModal === "function") dialog.showModal();
    else dialog.setAttribute("open", "");
    setTimeout(() => $("#add-video-url")?.focus(), 0);
  }

  function confirmAction({ title, message, confirmLabel = "Confirm", danger = true }) {
    return new Promise((resolve) => {
      const dialog = $("#confirm-dialog");
      const titleNode = $("#confirm-title");
      const textNode = $("#confirm-text");
      const cancelButton = $("#confirm-cancel");
      const acceptButton = $("#confirm-accept");
      let settled = false;
      titleNode.textContent = title;
      textNode.textContent = message;
      acceptButton.textContent = confirmLabel;
      acceptButton.className = `btn ${danger ? "btn-danger" : "btn-primary"}`;
      const onClose = () => {
        if (!settled) {
          settled = true;
          resolve(false);
        }
      };
      const finish = (value) => {
        if (settled) return;
        settled = true;
        dialog.close();
        resolve(value);
      };
      dialog.addEventListener("close", onClose, { once: true });
      cancelButton.onclick = () => finish(false);
      acceptButton.onclick = () => finish(true);
      if (typeof dialog.showModal === "function") dialog.showModal();
      else dialog.setAttribute("open", "");
      cancelButton.focus();
    });
  }

  // --- Chrome (sidebar, topbar, nav) ---

  function updateChrome(data) {
    const emb = data.embeddings || {};
    const stats = data.stats || {};
    const statusLabel = $("#sidebar-status-label");
    const statusMeta = $("#sidebar-status-meta");
    const statusDot = $("#sidebar-status-dot");
    const progress = $("#sidebar-progress");
    const syncText = $("#sync-text");
    const syncStatus = $("#sync-status");

    if (statusLabel && statusMeta && statusDot && progress) {
      const status = emb.status || (emb.enabled ? "unavailable" : "disabled");
      let label = "Index healthy";
      let meta = `${fmtNumber(emb.chunks)} chunks · ${fmtNumber(emb.wiki_pages)} pages`;
      let dotClass = "";
      let progressClass = "";
      let ratio = emb.wiki_pages ? Math.min(1, (emb.indexed_pages || 0) / emb.wiki_pages) : 0;
      if (status === "disabled") {
        label = "Index disabled";
        meta = "Embeddings off · keyword search";
        dotClass = "is-off";
        progressClass = "is-off";
        ratio = 0;
      } else if (status === "unavailable") {
        label = "Index unavailable";
        meta = "Embedding backend not ready";
        dotClass = "is-bad";
        progressClass = "is-off";
        ratio = 0;
      } else if (status === "stale") {
        label = "Index stale";
        meta = "Reindex to refresh vectors";
        dotClass = "is-warn";
        progressClass = "is-warn";
      } else if (status === "empty") {
        label = "Index empty";
        meta = `${fmtNumber(emb.chunks)} chunks · ${fmtNumber(emb.wiki_pages)} pages`;
        dotClass = "is-warn";
        progressClass = "is-warn";
        ratio = 0;
      }
      statusLabel.textContent = label;
      statusMeta.textContent = meta;
      statusDot.className = `status-dot ${dotClass}`.trim();
      progress.className = `progress-value ${progressClass}`.trim();
      progress.style.inlineSize = `${Math.round(ratio * 100)}%`;
    }

    if (syncText && syncStatus) {
      if (data.last_indexed_at) {
        syncText.textContent = `Updated ${fmtRelative(data.last_indexed_at)}`;
        syncStatus.classList.remove("is-muted");
      } else {
        syncText.textContent = "No wiki pages yet";
        syncStatus.classList.add("is-muted");
      }
    }

    updateAuthChrome(data.auth || state.authStatus || {});
  }

  function updateAuthChrome(auth) {
    const user = state.authUser;
    let note = "No authentication";
    if (auth.enabled) {
      note = user ? `Signed in as ${user.username}` : "Authentication enabled";
    }
    const sidebarNote = $("#sidebar-auth-note");
    const menuNote = $("#menu-auth-note");
    if (sidebarNote) sidebarNote.textContent = note;
    if (menuNote) menuNote.textContent = note;
    const displayName = user ? (user.label || user.username) : "Local workspace";
    const initials = initialsFor(displayName);
    ["#sidebar-user-name", "#menu-user-name"].forEach((selector) => {
      const node = $(selector);
      if (node) node.textContent = displayName;
    });
    ["#sidebar-avatar", "#mobile-avatar", "#menu-avatar"].forEach((selector) => {
      const node = $(selector);
      if (node) node.textContent = initials;
    });
    const accountAuth = $("#account-menu-auth");
    if (accountAuth) accountAuth.hidden = !(auth.enabled && user);
  }

  function parseHash() {
    const raw = window.location.hash.replace(/^#/, "") || "/overview";
    const [pathPart, queryPart = ""] = raw.split("?");
    const segments = pathPart.split("/").filter(Boolean).map((segment) => {
      try { return decodeURIComponent(segment); } catch { return segment; }
    });
    return { path: pathPart, segments, params: new URLSearchParams(queryPart) };
  }

  function hashFor(path, params = {}) {
    const search = new URLSearchParams();
    Object.entries(params).forEach(([key, value]) => {
      if (value !== undefined && value !== null && String(value).trim() !== "") {
        search.set(key, String(value));
      }
    });
    const query = search.toString();
    return `#/${path.replace(/^\/+/, "")}${query ? `?${query}` : ""}`;
  }

  function navigate(hash) {
    if (window.location.hash === hash) render();
    else window.location.hash = hash;
  }

  function activeSection(route) {
    const first = route.segments[0] || "overview";
    if (first === "videos") return "library";
    if (first === "wiki") return "wiki";
    if (first === "reports") return "reports";
    return first;
  }

  function showLogin(message = "") {
    const gate = $("#auth-gate");
    const shell = $("#app-shell");
    const bottom = $("#bottom-nav");
    if (gate) gate.hidden = false;
    if (shell) shell.hidden = true;
    if (bottom) bottom.hidden = true;
    const status = state.authStatus || {};
    const oidcLink = $("#oidc-login-link");
    const divider = $("#auth-divider");
    const oidcAvailable = Boolean(status.enabled && status.oidc_enabled);
    const localEnabled = Boolean(status.enabled && status.local_enabled);
    if (oidcLink) {
      oidcLink.hidden = !oidcAvailable;
      if (oidcAvailable) oidcLink.textContent = `Continue with ${status.oidc_display_name || "OIDC"}`;
    }
    if (divider) divider.hidden = !oidcAvailable || !localEnabled;
    const errorNode = $("#login-error");
    if (errorNode) {
      errorNode.textContent = message || "";
      errorNode.hidden = !message;
    }
    const registrationAvailable = Boolean(status.enabled && status.registration_enabled);
    const registerSwitch = $("#auth-register-switch");
    if (registerSwitch) registerSwitch.hidden = !registrationAvailable;
    setRegisterMode(false);
    const footnote = $("#auth-footnote");
    if (footnote) {
      const parts = [];
      if (!localEnabled) parts.push("Username/password sign-in is disabled by the administrator.");
      else if (registrationAvailable) parts.push("New local accounts can be registered from this page.");
      else parts.push("Local accounts are managed by the server administrator.");
      if (oidcAvailable) parts.push("OIDC identities must be linked from Account after sign-in.");
      if (!localEnabled && !oidcAvailable) {
        parts.push("No sign-in method is available. An operator can re-enable local sign-in with the CLI.");
      }
      footnote.textContent = parts.join(" ");
    }
  }

  function setRegisterMode(active) {
    const registerForm = $("#register-form");
    const loginForm = $("#login-form");
    const toggle = $("#register-toggle");
    const oidcLink = $("#oidc-login-link");
    const divider = $("#auth-divider");
    if (!registerForm) return;
    const localEnabled = Boolean(state.authStatus && state.authStatus.local_enabled);
    const oidcAvailable = Boolean(state.authStatus && state.authStatus.oidc_enabled);
    registerForm.hidden = !active;
    if (loginForm) loginForm.hidden = active || !localEnabled;
    if (oidcLink) oidcLink.hidden = active || !oidcAvailable;
    if (divider) divider.hidden = active || !oidcAvailable || !localEnabled;
    if (toggle) toggle.textContent = active ? "Back to sign in" : "Create a local account";
    const errorNode = active ? $("#login-error") : $("#register-error");
    if (errorNode) errorNode.hidden = true;
    if (active) setTimeout(() => $("#register-username")?.focus(), 0);
    else if (loginForm && !loginForm.hidden) setTimeout(() => $("#login-username")?.focus(), 0);
  }

  function showApp() {
    const gate = $("#auth-gate");
    const shell = $("#app-shell");
    const bottom = $("#bottom-nav");
    if (gate) gate.hidden = true;
    if (shell) shell.hidden = false;
    if (bottom) bottom.hidden = false;
  }

  function handleUnauthenticated() {
    state.authUser = null;
    state.csrfToken = null;
    state.overview = null;
    state.overviewPromise = null;
    state.wikiCache = null;
    state.videosCache = null;
    showLogin("Your session has expired. Please sign in again.");
  }

  async function logout() {
    try {
      await api("/api/auth/logout", { method: "POST", skipAuthRedirect: true });
    } catch (error) {
      if (error.status !== 401) toast(error.message, "error");
    }
    state.authUser = null;
    state.csrfToken = null;
    window.location.assign("/");
  }

  function openTokenDialog(token) {
    const dialog = $("#token-dialog");
    const input = $("#token-dialog-value");
    if (!dialog || !input) return;
    input.value = token;
    if (typeof dialog.showModal === "function") dialog.showModal();
    else dialog.setAttribute("open", "");
    setTimeout(() => input.focus(), 0);
  }

  function consumeAuthQuery() {
    const params = new URLSearchParams(window.location.search);
    const error = params.get("auth_error");
    const notice = params.get("auth_notice");
    if (error || notice) {
      const clean = window.location.pathname + window.location.hash;
      window.history.replaceState(null, "", clean);
    }
    return { error, notice };
  }

  function updateNavigation(route) {
    const active = activeSection(route);
    const labels = {
      overview: "Overview",
      search: "Search",
      library: "Video Library",
      wiki: "Wiki Pages",
      ask: "Ask Wiki",
      embeddings: "Embeddings",
      reports: "Reports",
      discovery: "Discovery",
      account: "Account",
      settings: "Settings",
      usage: "Usage & Cost",
    };
    $$(".nav-link").forEach((link) => {
      if (link.dataset.route === active) link.setAttribute("aria-current", "page");
      else link.removeAttribute("aria-current");
    });
    $$(".bottom-link").forEach((link) => {
      if (link.dataset.bottomRoute === active) link.setAttribute("aria-current", "page");
      else link.removeAttribute("aria-current");
    });
    const breadcrumb = $("#breadcrumb-current");
    if (breadcrumb) breadcrumb.textContent = labels[active] || "Overview";
    document.title = `${labels[active] || "Overview"} · MCPTube`;
  }

  // --- Router ---

  async function render() {
    if (state.authStatus && state.authStatus.enabled && !state.authUser) {
      showLogin();
      return;
    }
    const route = parseHash();
    updateNavigation(route);
    const token = ++state.renderToken;
    main.innerHTML = loadingHtml("Loading…");
    window.scrollTo({ top: 0, behavior: "instant" });
    const first = route.segments[0] || "overview";
    try {
      if (first === "account") await renderAccount(token);
      else if (first === "usage") await renderUsage(token, route);
      else if (first === "settings") await renderSettings(token);
      else if (first === "overview") await renderOverview(token);
      else if (first === "search") await renderSearch(token, route);
      else if (first === "library") await renderLibrary(token);
      else if (first === "videos" && route.segments[1]) await renderVideoDetail(token, route.segments[1]);
      else if (first === "wiki" && route.segments[1]) await renderWikiDetail(token, route.segments[1]);
      else if (first === "wiki") await renderWiki(token);
      else if (first === "ask") await renderAsk(token, route);
      else if (first === "embeddings") await renderEmbeddings(token);
      else if (first === "reports" && route.segments[1]) await renderReportDetail(token, route.segments[1]);
      else if (first === "reports") await renderReports(token, route);
      else if (first === "discovery") await renderDiscovery(token, route);
      else {
        window.location.hash = "#/overview";
      }
    } catch (error) {
      if (token !== state.renderToken) return;
      main.innerHTML = errorPanel(error.message || "Unexpected error");
    }
  }

  // --- Overview ---

  async function renderOverview(token) {
    const data = await fetchOverview(true);
    if (token !== state.renderToken) return;
    const stats = data.stats || {};
    const emb = data.embeddings || {};
    const healthy = emb.status === "healthy";
    const modelInfo = emb.enabled
      ? `Local ${friendlyModel(emb.model)} · ${emb.dimensions} dims`
      : "Embeddings disabled · keyword search";
    const recentWiki = (data.recent_wiki || []).length
      ? `<ul class="item-list">${data.recent_wiki.map((page) => `
          <li class="list-row">
            <div class="list-main">
              <div>${badge(page.page_type)}</div>
              <p class="list-title" style="margin-top:6px"><a href="#/wiki/${encodeURIComponent(page.slug)}">${esc(page.title)}</a></p>
              <p class="list-snippet">${esc(page.summary || "No summary yet.")}</p>
            </div>
            <a class="link-inline" href="#/wiki/${encodeURIComponent(page.slug)}" aria-label="Open ${esc(page.title)}">↗</a>
          </li>`).join("")}</ul>`
      : `<div class="empty-state"><strong>No wiki pages yet</strong><p>Add a video to start building the knowledge base.</p></div>`;

    const recentVideosHtml = (data.recent_videos || []).length
      ? `<div class="table-wrapper responsive-table" role="region" aria-labelledby="overview-videos-caption" tabindex="0">
          <table>
            <caption id="overview-videos-caption" class="sr-only">Recent videos</caption>
            <thead><tr><th scope="col">Video</th><th scope="col">Channel</th><th scope="col">Duration</th><th scope="col">Transcript</th><th scope="col">Embeddings</th></tr></thead>
            <tbody>
              ${data.recent_videos.map((video, index) => `
                <tr>
                  <th scope="row" data-label="Video">
                    <div class="row-video">
                      <span class="play-dot ${index === 1 ? "is-sky" : index === 2 ? "is-amber" : ""}" aria-hidden="true">${icon.play}</span>
                      <span>
                        <a class="cell-title row-video-title" href="#/videos/${encodeURIComponent(video.video_id)}">${esc(truncate(video.title, 72))}</a>
                        <span class="cell-sub">${esc(video.video_id)} · ${esc(video.channel || "Unknown channel")}</span>
                      </span>
                    </div>
                  </th>
                  <td data-label="Channel" class="cell-muted">${esc(video.channel || "—")}</td>
                  <td data-label="Duration" class="cell-muted">${esc(fmtDuration(video.duration))}</td>
                  <td data-label="Transcript">${video.has_transcript ? `<span class="badge badge-emerald">${fmtNumber(video.segments)} segs</span>` : `<span class="badge badge-amber">No transcript</span>`}</td>
                  <td data-label="Embeddings" class="cell-muted">${video.chunks ? `${fmtNumber(video.chunks)} chunks` : "—"}</td>
                </tr>`).join("")}
            </tbody>
          </table>
        </div>`
      : `<div class="empty-state"><strong>Your library is empty</strong><p>Add your first YouTube video to extract a transcript and build wiki pages.</p><button type="button" class="btn btn-primary" data-action="open-add-video">${icon.plus} Add video</button></div>`;

    const pipelineHtml = (data.pipeline || []).map((item) => `
      <li class="pipeline-item">
        <div>
          <p class="pipeline-name">${esc(item.label)}</p>
          <p class="pipeline-desc">${esc(item.detail)}</p>
        </div>
        <span class="pipeline-state is-${esc(item.status)}">${esc(item.status)}</span>
      </li>`).join("");

    main.innerHTML = `
      ${pageHeader({
        title: "Explore your knowledge",
        subtitle: "Search across transcripts, wiki pages and extracted concepts.",
        actions: `<button type="button" class="btn btn-primary" data-action="open-add-video">${icon.plus} Add video</button>`,
      })}
      <section class="panel hero-search" aria-labelledby="overview-search-label">
        <label class="hero-search-label" id="overview-search-label" for="overview-search-input">ASK YOUR LIBRARY</label>
        <form id="overview-search-form" role="search">
          <div class="hero-search-row">
            <div class="search-field">
              <span class="search-field-icon" aria-hidden="true">${icon.search}</span>
              <input id="overview-search-input" name="q" type="search" placeholder="Ask across transcripts, wiki pages and entities…" autocomplete="off">
            </div>
            <div class="segmented" role="group" aria-label="Search mode">
              <button type="button" class="segment" data-mode="hybrid" aria-pressed="true">Hybrid</button>
              <button type="button" class="segment" data-mode="semantic" aria-pressed="false">Semantic</button>
              <button type="button" class="segment" data-mode="keyword" aria-pressed="false">Keyword</button>
            </div>
            <button type="submit" class="btn btn-primary">Search</button>
          </div>
          <div class="hero-meta">
            <div class="try-row">
              <span class="try-label">Try:</span>
              ${["Anthropic IPO", "Energy-based models", "AI cybersecurity", "Hybrid retrieval"].map((term) => `<button type="button" class="chip-button" data-try="${esc(term)}">${esc(term)}</button>`).join("")}
            </div>
            <p class="model-info">${esc(modelInfo)}</p>
          </div>
        </form>
      </section>

      <section class="grid grid-stats" aria-label="Library statistics">
        <article class="panel stat-card">
          <span class="stat-glyph" aria-hidden="true">▷</span>
          <p class="stat-label">VIDEOS</p>
          <p class="stat-value">${fmtNumber(stats.videos)}</p>
          <p class="stat-hint ${stats.transcript_coverage === 100 ? "is-good" : ""}">${stats.transcript_coverage === 100 ? "100% transcribed" : `${fmtNumber(stats.transcribed_videos)} of ${fmtNumber(stats.videos)} transcribed`}</p>
        </article>
        <article class="panel stat-card">
          <span class="stat-glyph is-violet" aria-hidden="true">▤</span>
          <p class="stat-label">WIKI PAGES</p>
          <p class="stat-value">${fmtNumber(stats.wiki_pages)}</p>
          <p class="stat-hint">Entities, topics &amp; concepts</p>
        </article>
        <article class="panel stat-card">
          <span class="stat-glyph is-sky" aria-hidden="true">◈</span>
          <p class="stat-label">EMBEDDED CHUNKS</p>
          <p class="stat-value">${fmtNumber(stats.chunks)}</p>
          <p class="stat-hint">${healthy ? "Semantic index up to date" : "Semantic index not active"}</p>
        </article>
        <article class="panel stat-card">
          <span class="stat-glyph is-emerald" aria-hidden="true">✓</span>
          <p class="stat-label">TRANSCRIPT COVERAGE</p>
          <p class="stat-value">${fmtNumber(stats.transcript_coverage)}%</p>
          <p class="stat-hint ${stats.transcript_coverage === 100 ? "is-good" : ""}">${fmtNumber(stats.transcribed_videos)} of ${fmtNumber(stats.videos)} videos</p>
        </article>
      </section>

      <div class="grid overview-grid">
        <section class="panel panel-pad" aria-labelledby="recent-pages-title">
          <div class="panel-header">
            <div>
              <h2 class="panel-title" id="recent-pages-title">Recently updated pages</h2>
              <p class="panel-subtitle">${fmtNumber(stats.wiki_pages)} pages · ${fmtNumber(stats.chunks)} chunks</p>
            </div>
            <a class="link-inline" href="#/wiki">View all ${fmtNumber(stats.wiki_pages)} pages →</a>
          </div>
          ${recentWiki}
        </section>
        <aside class="panel panel-pad" aria-labelledby="pipeline-title">
          <div class="panel-header">
            <h2 class="panel-title" id="pipeline-title">Search pipeline</h2>
            <span class="pipeline-state ${healthy ? "is-ready" : "is-fallback"}">● ${healthy ? "Healthy" : emb.enabled ? "Degraded" : "Keyword only"}</span>
          </div>
          <ul class="pipeline-list">${pipelineHtml}</ul>
          <div class="panel-footer">
            <span class="panel-subtitle">${fmtNumber(emb.chunks)} chunks · ${fmtNumber(emb.wiki_pages)} pages</span>
            <a class="link-inline" href="#/embeddings">Open embeddings →</a>
          </div>
        </aside>
      </div>

      <section class="panel panel-pad" aria-labelledby="recent-videos-title">
        <div class="panel-header">
          <h2 class="panel-title" id="recent-videos-title">Recent videos</h2>
          <a class="link-inline" href="#/library">View all →</a>
        </div>
        ${recentVideosHtml}
      </section>`;

    let selectedMode = "hybrid";
    const form = $("#overview-search-form");
    const input = $("#overview-search-input");
    form.querySelectorAll("[data-mode]").forEach((button) => {
      button.addEventListener("click", () => {
        selectedMode = button.dataset.mode;
        form.querySelectorAll("[data-mode]").forEach((inner) => inner.setAttribute("aria-pressed", String(inner === button)));
      });
    });
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      const query = input.value.trim();
      if (!query) { input.focus(); return; }
      navigate(hashFor("search", { q: query, mode: selectedMode }));
    });
    form.querySelectorAll("[data-try]").forEach((button) => {
      button.addEventListener("click", () => {
        input.value = button.dataset.try;
        navigate(hashFor("search", { q: button.dataset.try, mode: selectedMode }));
      });
    });
  }

  // --- Search ---

  async function renderSearch(token, route) {
    const params = route.params;
    const query = (params.get("q") || "").trim();
    const mode = params.get("mode") || "";
    const pageType = params.get("page_type") || "all";
    const tag = params.get("tag") || "";
    const limit = Math.min(100, Math.max(1, parseInt(params.get("limit") || "20", 10) || 20));

    const [wikiData, overview] = await Promise.all([getWikiData(true), fetchOverview()]);
    let searchData = null;
    let searchError = null;
    if (query) {
      const searchParams = new URLSearchParams({ q: query, limit: String(limit) });
      if (mode) searchParams.set("mode", mode);
      if (pageType && pageType !== "all") searchParams.set("page_type", pageType);
      if (tag) searchParams.set("tag", tag);
      try {
        searchData = await api(`/api/search?${searchParams.toString()}`);
      } catch (error) {
        searchError = error.message;
      }
    }
    if (token !== state.renderToken) return;

    const counts = wikiData.counts || {};
    const stats = overview.stats || {};
    const modeOptions = [
      ["", "Hybrid"],
      ["semantic", "Semantic"],
      ["keyword", "Keyword"],
    ];
    const selectedMode = mode || "";
    const resultsHtml = searchError
      ? `<div class="panel panel-pad empty-state" role="alert"><strong>Search failed</strong><p>${esc(searchError)}</p></div>`
      : searchData
        ? (searchData.results.length
          ? `<ul class="result-list">${searchData.results.map((page) => `
              <li class="panel result-card">
                <div class="result-head">
                  <div>${badge(page.page_type)}</div>
                  <span class="panel-subtitle">${page.references ? `${page.references} ref${page.references === 1 ? "" : "s"}` : ""}</span>
                </div>
                <h2 class="result-title"><a href="#/wiki/${encodeURIComponent(page.slug)}">${esc(page.title)}</a></h2>
                <p class="result-snippet">${esc(page.summary || "No summary available.")}</p>
                <p class="result-meta"><span class="cell-mono">${esc(page.slug)}</span>${page.channel ? ` · ${esc(page.channel)}` : ""}${page.tags && page.tags.length ? ` · ${esc(page.tags.join(", "))}` : ""}</p>
                ${tagsHtml(page.tags)}
              </li>`).join("")}</ul>`
          : `<div class="panel panel-pad empty-state"><strong>No results</strong><p>No wiki pages matched “${esc(query)}”. Try a different mode or broader query.</p></div>`)
        : `<div class="panel panel-pad empty-state"><strong>Search the knowledge base</strong><p>Run hybrid, semantic or keyword queries across ${fmtNumber(stats.videos)} videos and ${fmtNumber(stats.wiki_pages)} wiki pages.</p></div>`;

    const fallbackNote = searchData && searchData.requested_mode === "hybrid" && searchData.mode === "keyword"
      ? `<p class="model-info" role="status">Semantic index is not active — showing keyword results.</p>`
      : "";
    const loadMore = searchData && searchData.results.length >= limit && limit < 100 && query
      ? `<div class="pagination"><span></span><a class="btn btn-secondary btn-small" href="${esc(hashFor("search", { q: query, mode, page_type: pageType === "all" ? "" : pageType, tag, limit: String(Math.min(100, limit + 20)) }))}">Load more →</a></div>`
      : "";

    const typeRadios = [["all", "All types", counts.all || 0], ["video", "Video", counts.video || 0], ["entity", "Entity", counts.entity || 0], ["topic", "Topic", counts.topic || 0], ["concept", "Concept", counts.concept || 0]]
      .map(([value, label, count]) => `
        <div class="radio-row">
          <label><input type="radio" name="page_type" value="${value}" ${pageType === value ? "checked" : ""}> ${label}</label>
          <span class="filter-count">${fmtNumber(count)}</span>
        </div>`).join("");
    const tagOptions = [`<option value="">All tags</option>`, ...(wikiData.tags || []).map((item) => `<option value="${esc(item)}" ${tag === item ? "selected" : ""}>${esc(item)}</option>`)].join("");

    main.innerHTML = `
      ${pageHeader({
        title: "Search",
        subtitle: "Run hybrid, semantic or keyword queries across the library.",
      })}
      <search>
        <form id="search-form" class="panel hero-search" role="search">
          <label class="hero-search-label" for="search-query">QUERY</label>
          <input type="hidden" name="page_type" value="${esc(pageType === "all" ? "" : pageType)}">
          <input type="hidden" name="tag" value="${esc(tag)}">
          <input type="hidden" name="mode" value="${esc(selectedMode)}">
          <div class="hero-search-row">
            <div class="search-field">
              <span class="search-field-icon" aria-hidden="true">${icon.search}</span>
              <input id="search-query" name="q" type="search" value="${esc(query)}" placeholder="Search transcripts, wiki pages and extracted concepts…" autocomplete="off">
            </div>
            <div class="segmented" role="group" aria-label="Search mode">
              ${modeOptions.map(([value, label]) => `<button type="button" class="segment" data-mode="${value}" aria-pressed="${String(selectedMode === value)}">${label}</button>`).join("")}
            </div>
            <button type="submit" class="btn btn-primary">Search</button>
          </div>
        </form>
      </search>
      <div class="hero-meta" style="margin-block: -6px 18px">
        <p class="panel-subtitle">Searching ${fmtNumber(stats.videos)} videos · ${fmtNumber(stats.wiki_pages)} wiki pages · ${fmtNumber(stats.chunks)} chunks</p>
        <p class="model-info">${selectedMode === "keyword" ? "Keyword search · SQLite FTS5" : selectedMode === "semantic" ? "Semantic search · local embeddings" : "Hybrid search · RRF fusion"}</p>
      </div>
      <div class="search-layout">
        <section aria-labelledby="search-results-heading">
          ${query ? `
            <div class="panel-header" style="margin-bottom:12px">
              <div>
                <h2 class="panel-title" id="search-results-heading">${searchData ? `${fmtNumber(searchData.total)} result${searchData.total === 1 ? "" : "s"}` : "Results"}</h2>
                <p class="panel-subtitle">“${esc(query)}”${pageType !== "all" ? ` in ${esc(pageTypeLabel(pageType))} pages` : " in all pages"}${tag ? ` · tag ${esc(tag)}` : ""}</p>
              </div>
              ${searchData ? `<span class="badge badge-indigo">${esc(searchData.mode)}${searchData.mode === "hybrid" ? " · RRF" : ""}</span>` : ""}
            </div>
            ${fallbackNote}
            ${resultsHtml}
            ${loadMore}`
          : `<div class="panel panel-pad empty-state"><strong>Start with a question or keyword</strong><p>Search across transcripts, wiki pages and extracted concepts.</p></div>`}
        </section>
        <aside class="panel filter-panel" aria-labelledby="filters-heading">
          <div class="panel-header" style="margin-bottom:16px">
            <h2 class="panel-title" id="filters-heading">Refine results</h2>
            <a class="link-inline" href="${esc(hashFor("search", { q: query, mode }))}">Reset</a>
          </div>
          <form id="search-filters">
            <input type="hidden" name="q" value="${esc(query)}">
            <input type="hidden" name="mode" value="${esc(selectedMode)}">
            <fieldset class="filter-group">
              <legend>Page type</legend>
              ${typeRadios}
            </fieldset>
            <fieldset class="filter-group">
              <legend>Tag</legend>
              <label class="sr-only" for="search-tag">Filter by tag</label>
              <select class="select-input" id="search-tag" name="tag" style="inline-size:100%">${tagOptions}</select>
            </fieldset>
            <div class="filter-actions">
              <button type="submit" class="btn btn-primary">Apply filters</button>
            </div>
          </form>
          <p class="panel-subtitle" style="margin-top:14px">Hybrid search fuses semantic similarity and keyword ranks with Reciprocal Rank Fusion.</p>
        </aside>
      </div>`;

    const form = $("#search-form");
    form.querySelectorAll("[data-mode]").forEach((button) => {
      button.addEventListener("click", () => {
        form.querySelector('input[name="mode"]').value = button.dataset.mode;
        form.querySelectorAll("[data-mode]").forEach((inner) => inner.setAttribute("aria-pressed", String(inner === button)));
      });
    });
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      const data = new FormData(form);
      navigate(hashFor("search", {
        q: (data.get("q") || "").trim(),
        mode: data.get("mode"),
        page_type: data.get("page_type"),
        tag: data.get("tag"),
      }));
    });
    const filters = $("#search-filters");
    filters.addEventListener("submit", (event) => {
      event.preventDefault();
      const data = new FormData(filters);
      const selected = filters.querySelector('input[name="q"]').value;
      navigate(hashFor("search", {
        q: selected,
        mode: data.get("mode"),
        page_type: data.get("page_type"),
        tag: data.get("tag"),
      }));
    });
  }

  // --- Video Library ---

  async function renderLibrary(token) {
    const data = await getVideosData(true);
    if (token !== state.renderToken) return;
    const items = data.items || [];
    const transcribed = items.filter((video) => video.has_transcript).length;
    const coverage = items.length ? Math.round((100 * transcribed) / items.length) : 0;
    const chunks = items.reduce((sum, video) => sum + (video.chunks || 0), 0);
    const pageSize = 20;
    let activeFilter = "all";
    let searchText = "";
    let sortOrder = "newest";
    let page = 1;

    main.innerHTML = `
      ${pageHeader({
        title: "Video Library",
        subtitle: `${fmtNumber(items.length)} videos · ${coverage}% transcribed · ${fmtNumber(chunks)} embedded chunks.`,
        actions: `<button type="button" class="btn btn-primary" data-action="open-add-video">${icon.plus} Add video</button>`,
      })}
      <section class="panel toolbar" aria-label="Filter and sort videos">
        <div class="toolbar-search">
          <label class="sr-only" for="library-filter">Filter videos, channels or tags</label>
          <span aria-hidden="true">${icon.search}</span>
          <input id="library-filter" type="search" placeholder="Filter videos, channels or tags…" autocomplete="off">
        </div>
        <div class="chip-row" role="group" aria-label="Quick filters">
          <button type="button" class="filter-chip" data-library-filter="all" aria-pressed="true">All ${fmtNumber(items.length)}</button>
          <button type="button" class="filter-chip" data-library-filter="transcribed" aria-pressed="false">Transcribed ${fmtNumber(transcribed)}</button>
          <button type="button" class="filter-chip" data-library-filter="recent" aria-pressed="false">Recent</button>
          <button type="button" class="filter-chip" data-library-filter="long" aria-pressed="false">Long-form</button>
        </div>
        <label class="sr-only" for="library-sort">Sort videos</label>
        <select id="library-sort" class="select-input">
          <option value="newest">Newest</option>
          <option value="oldest">Oldest</option>
          <option value="longest">Longest</option>
          <option value="title">Title A–Z</option>
        </select>
      </section>
      <section class="panel panel-pad" id="library-table-panel">
        <div id="library-table-host"></div>
        <div class="pagination" id="library-pagination"></div>
      </section>`;

    const tableHost = $("#library-table-host");
    const paginationHost = $("#library-pagination");

    function filteredItems() {
      const now = Date.now();
      const query = searchText.trim().toLowerCase();
      let list = items.filter((video) => {
        if (activeFilter === "transcribed" && !video.has_transcript) return false;
        if (activeFilter === "recent") {
          const added = parseDate(video.added_at);
          if (!added || now - added.getTime() > 30 * 24 * 60 * 60 * 1000) return false;
        }
        if (activeFilter === "long" && (Number(video.duration) || 0) < 1200) return false;
        if (!query) return true;
        const haystack = [video.title, video.video_id, video.channel, ...(video.tags || [])].join(" ").toLowerCase();
        return haystack.includes(query);
      });
      list = list.slice();
      if (sortOrder === "oldest") list.sort((a, b) => String(a.added_at).localeCompare(String(b.added_at)));
      else if (sortOrder === "longest") list.sort((a, b) => (b.duration || 0) - (a.duration || 0));
      else if (sortOrder === "title") list.sort((a, b) => String(a.title).localeCompare(String(b.title)));
      else list.sort((a, b) => String(b.added_at).localeCompare(String(a.added_at)));
      return list;
    }

    function renderTable() {
      const list = filteredItems();
      const totalPages = Math.max(1, Math.ceil(list.length / pageSize));
      if (page > totalPages) page = totalPages;
      const start = (page - 1) * pageSize;
      const visible = list.slice(start, start + pageSize);

      if (!items.length) {
        tableHost.innerHTML = `<div class="empty-state"><strong>No videos yet</strong><p>Add a YouTube video to extract its transcript and build wiki pages.</p><button type="button" class="btn btn-primary" data-action="open-add-video">${icon.plus} Add video</button></div>`;
        paginationHost.innerHTML = "";
        return;
      }
      if (!visible.length) {
        tableHost.innerHTML = `<div class="empty-state"><strong>No matching videos</strong><p>Try changing the filter or search text.</p></div>`;
        paginationHost.innerHTML = "";
        return;
      }

      tableHost.innerHTML = `
        <div class="table-wrapper responsive-table" role="region" aria-labelledby="library-caption" tabindex="0">
          <table>
            <caption id="library-caption" class="sr-only">Video library</caption>
            <thead>
              <tr>
                <th scope="col">Video</th>
                <th scope="col">Channel</th>
                <th scope="col">Duration</th>
                <th scope="col">Added</th>
                <th scope="col">Transcript</th>
                <th scope="col">Embeddings</th>
                <th scope="col"><span class="sr-only">Actions</span></th>
              </tr>
            </thead>
            <tbody>
              ${visible.map((video, index) => `
                <tr>
                  <th scope="row" data-label="Video">
                    <div class="row-video">
                      <a class="play-dot ${index % 3 === 1 ? "is-sky" : index % 3 === 2 ? "is-amber" : ""}" href="#/videos/${encodeURIComponent(video.video_id)}" aria-label="Open details for ${esc(video.title)}">${icon.play}</a>
                      <span>
                        <a class="cell-title row-video-title" href="#/videos/${encodeURIComponent(video.video_id)}">${esc(truncate(video.title, 66))}</a>
                        <span class="cell-sub">${esc(video.video_id)} · ${esc(video.channel || "Unknown channel")}</span>
                      </span>
                    </div>
                  </th>
                  <td data-label="Channel" class="cell-muted">${esc(video.channel || "—")}</td>
                  <td data-label="Duration" class="cell-muted">${esc(fmtDuration(video.duration))}</td>
                  <td data-label="Added" class="cell-muted">${esc(fmtDate(video.added_at))}</td>
                  <td data-label="Transcript">${video.has_transcript ? `<span class="badge badge-emerald">${fmtNumber(video.segments)} segs</span>` : `<span class="badge badge-amber">Missing</span>`}</td>
                  <td data-label="Embeddings" class="cell-muted">${video.chunks ? `${fmtNumber(video.chunks)} chunks` : "—"}</td>
                  <td data-label="Actions">
                    <div class="row-actions">
                      <a class="btn btn-ghost btn-small" href="#/videos/${encodeURIComponent(video.video_id)}">Open</a>
                      <button type="button" class="btn btn-ghost btn-small" data-remove-video="${esc(video.video_id)}" data-video-title="${esc(video.title)}" aria-label="Remove ${esc(video.title)}">Remove</button>
                    </div>
                  </td>
                </tr>`).join("")}
            </tbody>
          </table>
        </div>`;

      const end = Math.min(list.length, start + pageSize);
      paginationHost.innerHTML = `
        <p class="panel-subtitle">Showing ${start + 1}–${end} of ${list.length} videos${list.length !== items.length ? ` (filtered from ${items.length})` : ""}</p>
        <div style="display:flex;align-items:center;gap:8px">
          <button type="button" class="btn btn-secondary btn-small" data-library-page="prev" ${page <= 1 ? "disabled" : ""} aria-label="Previous page">‹</button>
          <span class="panel-subtitle" aria-live="polite">Page ${page} of ${totalPages}</span>
          <button type="button" class="btn btn-secondary btn-small" data-library-page="next" ${page >= totalPages ? "disabled" : ""} aria-label="Next page">›</button>
        </div>`;
    }

    const filterInput = $("#library-filter");
    filterInput.addEventListener("input", () => {
      searchText = filterInput.value;
      page = 1;
      renderTable();
    });
    const sortSelect = $("#library-sort");
    sortSelect.addEventListener("change", () => {
      sortOrder = sortSelect.value;
      page = 1;
      renderTable();
    });
    document.querySelectorAll("[data-library-filter]").forEach((button) => {
      button.addEventListener("click", () => {
        activeFilter = button.dataset.libraryFilter;
        page = 1;
        document.querySelectorAll("[data-library-filter]").forEach((inner) => inner.setAttribute("aria-pressed", String(inner === button)));
        renderTable();
      });
    });
    paginationHost.addEventListener("click", (event) => {
      const button = event.target.closest("[data-library-page]");
      if (!button) return;
      page += button.dataset.libraryPage === "next" ? 1 : -1;
      renderTable();
    });
    tableHost.addEventListener("click", async (event) => {
      const removeButton = event.target.closest("[data-remove-video]");
      if (!removeButton) return;
      const videoId = removeButton.dataset.removeVideo;
      const title = removeButton.dataset.videoTitle || videoId;
      const agreed = await confirmAction({
        title: "Remove video?",
        message: `Remove “${title}” from the library and clean its wiki references? This cannot be undone.`,
        confirmLabel: "Remove video",
      });
      if (!agreed) return;
      setBusy(removeButton, true, "Removing…");
      try {
        await api(`/api/videos/${encodeURIComponent(videoId)}`, { method: "DELETE" });
        invalidateCaches();
        toast("Video removed.");
        await render();
      } catch (error) {
        setBusy(removeButton, false);
        toast(error.message, "error");
      }
    });
    renderTable();
  }

  // --- Video detail ---

  async function renderVideoDetail(token, videoId) {
    const data = await api(`/api/videos/${encodeURIComponent(videoId)}`);
    if (token !== state.renderToken) return;
    const video = data;
    const segments = Array.isArray(video.transcript) ? video.transcript : [];
    const chapters = Array.isArray(video.chapters) ? video.chapters : [];
    const wiki = video.wiki;
    let transcriptLimit = 200;
    let showingAll = false;

    const transcriptHtml = segments.slice(0, transcriptLimit).map((segment) => {
      const start = Number(segment.start) || 0;
      return `<li class="transcript-line"><span class="timestamp">${esc(fmtDuration(start))}</span><span>${esc(segment.text)}</span></li>`;
    }).join("");

    main.innerHTML = `
      <div class="page-actions" style="margin-bottom:12px">
        <a class="link-inline" href="#/library">← Back to library</a>
      </div>
      ${pageHeader({
        title: video.title,
        subtitle: `${video.channel || "Unknown channel"} · ${fmtDuration(video.duration)} · Added ${fmtDate(video.added_at)} · ${video.video_id}`,
        actions: `
          <a class="btn btn-secondary" href="${esc(video.url)}" target="_blank" rel="noopener noreferrer">Open on YouTube ↗</a>
          <a class="btn btn-secondary" href="${esc(hashFor("reports", { video: video.video_id }))}">Generate report</a>
          <button type="button" class="btn btn-ghost" id="remove-video-detail">Remove</button>`,
      })}
      <div class="detail-layout">
        <div>
          ${video.description ? `<section class="panel panel-pad detail-section" aria-labelledby="description-heading"><h2 class="prose-heading" id="description-heading">Description</h2><p class="prose">${esc(video.description)}</p></section>` : ""}
          ${video.tags && video.tags.length ? `<section class="panel panel-pad detail-section" aria-labelledby="video-tags-heading"><h2 class="prose-heading" id="video-tags-heading">Tags</h2>${tagsHtml(video.tags)}</section>` : ""}
          ${chapters.length ? `<section class="panel panel-pad detail-section" aria-labelledby="chapters-heading"><h2 class="prose-heading" id="chapters-heading">Chapters</h2><ul class="key-moment-list">${chapters.map((chapter) => `<li class="key-moment"><a class="timestamp" href="${esc(video.url)}&t=${Math.floor(Number(chapter.start) || 0)}s" target="_blank" rel="noopener noreferrer">${esc(fmtDuration(chapter.start))}</a><span>${esc(chapter.title)}</span></li>`).join("")}</ul></section>` : ""}
          <section class="panel panel-pad detail-section" aria-labelledby="transcript-heading">
            <div class="panel-header">
              <div>
                <h2 class="prose-heading" id="transcript-heading" style="margin-bottom:2px">Transcript</h2>
                <p class="panel-subtitle">${fmtNumber(segments.length)} segments</p>
              </div>
              ${segments.length > transcriptLimit ? `<button type="button" class="btn btn-secondary btn-small" id="toggle-transcript">Show all ${fmtNumber(segments.length)} segments</button>` : ""}
            </div>
            <ol class="transcript-list" id="transcript-list">${segments.length ? transcriptHtml : ""}</ol>
            ${segments.length ? "" : `<div class="empty-state"><strong>No transcript</strong><p>No transcript segments were extracted for this video.</p></div>`}
          </section>
        </div>
        <aside>
          ${wiki ? `<section class="panel panel-pad detail-section" aria-labelledby="wiki-card-heading"><h2 class="prose-heading" id="wiki-card-heading">Wiki page</h2><p class="list-title"><a href="#/wiki/${encodeURIComponent(wiki.slug)}">${esc(wiki.title)}</a></p><p class="list-snippet">${esc(wiki.summary || "")}</p><p style="margin-top:10px"><a class="link-inline" href="#/wiki/${encodeURIComponent(wiki.slug)}">Open wiki page →</a></p></section>` : ""}
          <section class="panel panel-pad detail-section" aria-labelledby="video-meta-heading">
            <h2 class="prose-heading" id="video-meta-heading">Details</h2>
            <dl class="detail-rows">
              <div class="detail-row"><dt>Segments</dt><dd>${fmtNumber(segments.length)}</dd></div>
              <div class="detail-row"><dt>Embedded chunks</dt><dd>${fmtNumber(video.chunks || 0)}</dd></div>
              <div class="detail-row"><dt>Chapters</dt><dd>${fmtNumber(chapters.length)}</dd></div>
              <div class="detail-row"><dt>Duration</dt><dd>${esc(fmtDuration(video.duration))}</dd></div>
              <div class="detail-row"><dt>Video ID</dt><dd class="cell-mono">${esc(video.video_id)}</dd></div>
            </dl>
          </section>
          <section class="panel panel-pad detail-section" aria-labelledby="frame-heading">
            <h2 class="prose-heading" id="frame-heading">Extract frame</h2>
            <form id="frame-form" class="field">
              <label for="frame-timestamp">Timestamp (seconds)</label>
              <div style="display:flex;gap:8px">
                <input id="frame-timestamp" name="timestamp" type="number" min="0" step="1" value="0" required style="min-width:0;flex:1">
                <button type="submit" class="btn btn-secondary">Get frame</button>
              </div>
              <p class="form-error" id="frame-error" role="alert" hidden></p>
            </form>
            <div id="frame-preview" style="margin-top:12px"></div>
          </section>
        </aside>
      </div>`;

    const removeButton = $("#remove-video-detail");
    removeButton.addEventListener("click", async () => {
      const agreed = await confirmAction({
        title: "Remove video?",
        message: `Remove “${video.title}” from the library and clean its wiki references? This cannot be undone.`,
        confirmLabel: "Remove video",
      });
      if (!agreed) return;
      setBusy(removeButton, true, "Removing…");
      try {
        await api(`/api/videos/${encodeURIComponent(video.video_id)}`, { method: "DELETE" });
        invalidateCaches();
        toast("Video removed.");
        navigate("#/library");
      } catch (error) {
        setBusy(removeButton, false);
        toast(error.message, "error");
      }
    });

    const toggleButton = $("#toggle-transcript");
    if (toggleButton) {
      toggleButton.addEventListener("click", () => {
        showingAll = !showingAll;
        transcriptLimit = showingAll ? segments.length : 200;
        const list = $("#transcript-list");
        list.innerHTML = segments.slice(0, transcriptLimit).map((segment) => `<li class="transcript-line"><span class="timestamp">${esc(fmtDuration(Number(segment.start) || 0))}</span><span>${esc(segment.text)}</span></li>`).join("");
        toggleButton.textContent = showingAll ? "Show first 200 segments" : `Show all ${fmtNumber(segments.length)} segments`;
      });
    }

    const frameForm = $("#frame-form");
    frameForm.addEventListener("submit", async (event) => {
      event.preventDefault();
      const errorNode = $("#frame-error");
      errorNode.hidden = true;
      const timestamp = Number($("#frame-timestamp").value);
      if (!Number.isFinite(timestamp) || timestamp < 0) {
        errorNode.textContent = "Enter a timestamp of 0 seconds or more.";
        errorNode.hidden = false;
        return;
      }
      const button = frameForm.querySelector('button[type="submit"]');
      setBusy(button, true, "Extracting…");
      const preview = $("#frame-preview");
      preview.innerHTML = `<div class="loading-state"><span class="spinner" aria-hidden="true"></span><span>Extracting frame…</span></div>`;
      try {
        const response = await fetch(`/api/videos/${encodeURIComponent(video.video_id)}/frame?timestamp=${encodeURIComponent(timestamp)}`);
        if (!response.ok) {
          const payload = await response.json().catch(() => null);
          throw new Error(payload?.error || `Frame extraction failed (${response.status})`);
        }
        const blob = await response.blob();
        const url = URL.createObjectURL(blob);
        preview.innerHTML = `<figure class="frame-card"><img src="${url}" alt="Frame from ${esc(video.title)} at ${esc(fmtDuration(timestamp))}" loading="lazy"><figcaption>${esc(fmtDuration(timestamp))}</figcaption></figure>`;
      } catch (error) {
        preview.innerHTML = "";
        errorNode.textContent = error.message;
        errorNode.hidden = false;
      } finally {
        setBusy(button, false);
      }
    });
  }

  // --- Wiki Pages ---

  async function renderWiki(token) {
    const [wikiData, overview] = await Promise.all([getWikiData(true), fetchOverview()]);
    if (token !== state.renderToken) return;
    const counts = wikiData.counts || {};
    const pages = wikiData.pages || [];
    const pageSize = 60;
    let activeType = "all";
    let searchText = "";
    let visibleCount = pageSize;

    const embedEnabled = Boolean(overview.embeddings?.enabled);

    main.innerHTML = `
      ${pageHeader({
        title: "Wiki Pages",
        subtitle: `${fmtNumber(counts.all || 0)} pages generated from ${fmtNumber(wikiData.video_count || 0)} videos — entities, topics, concepts and video notes.`,
        actions: `
          ${embedEnabled ? `<button type="button" class="btn btn-secondary" id="reindex-wiki">↻ Rebuild index</button>` : ""}
          <button type="button" class="btn btn-primary" data-action="open-add-video">${icon.plus} Add video</button>`,
      })}
      <section class="panel toolbar" aria-label="Filter wiki pages">
        <div class="chip-row" role="group" aria-label="Page type">
          ${[["all", "All", counts.all], ["video", "Videos", counts.video], ["entity", "Entities", counts.entity], ["topic", "Topics", counts.topic], ["concept", "Concepts", counts.concept]]
            .map(([value, label, count]) => `<button type="button" class="filter-chip" data-wiki-type="${value}" aria-pressed="${String(value === "all")}">${label} ${fmtNumber(count || 0)}</button>`).join("")}
        </div>
        <div class="toolbar-search">
          <label class="sr-only" for="wiki-filter">Search wiki pages</label>
          <span aria-hidden="true">${icon.search}</span>
          <input id="wiki-filter" type="search" placeholder="Search wiki pages…" autocomplete="off">
        </div>
      </section>
      <div id="wiki-grid-host"></div>`;

    const gridHost = $("#wiki-grid-host");

    function filteredPages() {
      const query = searchText.trim().toLowerCase();
      return pages.filter((page) => {
        if (activeType !== "all" && page.page_type !== activeType) return false;
        if (!query) return true;
        const haystack = [page.title, page.slug, page.summary, ...(page.tags || [])].join(" ").toLowerCase();
        return haystack.includes(query);
      });
    }

    function renderGrid() {
      const list = filteredPages();
      if (!pages.length) {
        gridHost.innerHTML = `<div class="panel panel-pad empty-state"><strong>Wiki is empty</strong><p>Add videos to build entities, topics, concepts and video notes.</p><button type="button" class="btn btn-primary" data-action="open-add-video">${icon.plus} Add video</button></div>`;
        return;
      }
      if (!list.length) {
        gridHost.innerHTML = `<div class="panel panel-pad empty-state"><strong>No matching pages</strong><p>Try a different search or page type.</p></div>`;
        return;
      }
      const visible = list.slice(0, visibleCount);
      gridHost.innerHTML = `
        <p class="panel-subtitle" style="margin-bottom:12px" aria-live="polite">Showing ${visible.length} of ${list.length} pages</p>
        <ul class="wiki-grid" style="list-style:none;padding:0;margin:0">
          ${visible.map((page) => `
            <li class="panel wiki-card">
              <div class="wiki-card-head">
                ${badge(page.page_type)}
                <span class="panel-subtitle">${page.references ? `${page.references} ref${page.references === 1 ? "" : "s"}` : fmtRelative(page.updated_at)}</span>
              </div>
              <h2 class="wiki-card-title"><a href="#/wiki/${encodeURIComponent(page.slug)}">${esc(page.title)}</a></h2>
              <p class="wiki-card-meta"><span class="cell-mono">${esc(page.slug)}</span> · Updated ${esc(fmtRelative(page.updated_at))}</p>
              <p class="wiki-card-summary">${esc(page.summary || "No summary available.")}</p>
              ${tagsHtml(page.tags)}
              <div class="wiki-card-footer">
                <a class="link-inline" href="#/wiki/${encodeURIComponent(page.slug)}">Open page →</a>
                <span class="panel-subtitle">${page.references ? `${page.references} ref${page.references === 1 ? "" : "s"}` : ""}</span>
              </div>
            </li>`).join("")}
        </ul>
        ${list.length > visible.length ? `<div class="pagination"><span></span><button type="button" class="btn btn-secondary btn-small" id="wiki-load-more">Load more pages →</button></div>` : ""}`;
      $("#wiki-load-more")?.addEventListener("click", () => {
        visibleCount += pageSize;
        renderGrid();
      });
    }

    const filterInput = $("#wiki-filter");
    filterInput.addEventListener("input", () => {
      searchText = filterInput.value;
      visibleCount = pageSize;
      renderGrid();
    });
    document.querySelectorAll("[data-wiki-type]").forEach((button) => {
      button.addEventListener("click", () => {
        activeType = button.dataset.wikiType;
        visibleCount = pageSize;
        document.querySelectorAll("[data-wiki-type]").forEach((inner) => inner.setAttribute("aria-pressed", String(inner === button)));
        renderGrid();
      });
    });
    const reindexButton = $("#reindex-wiki");
    if (reindexButton) {
      reindexButton.addEventListener("click", async () => {
        const agreed = await confirmAction({
          title: "Rebuild embedding index?",
          message: "Re-encode every wiki page with the configured embedding model. This can take several minutes.",
          confirmLabel: "Rebuild index",
          danger: false,
        });
        if (!agreed) return;
        setBusy(reindexButton, true, "Reindexing…");
        try {
          const result = await api("/api/wiki/reindex", { method: "POST" });
          invalidateCaches();
          toast(`Reindexed ${fmtNumber(result.stats.pages)} pages, ${fmtNumber(result.stats.chunks)} chunks.`);
          await render();
        } catch (error) {
          setBusy(reindexButton, false);
          toast(error.message, "error");
        }
      });
    }
    renderGrid();
  }

  // --- Wiki detail ---

  async function renderWikiDetail(token, slug) {
    const page = await api(`/api/wiki/${encodeURIComponent(slug)}`);
    if (token !== state.renderToken) return;
    const type = page.page_type;
    let mainContent = "";
    if (type === "video") {
      const timestamps = Object.entries(page.key_timestamps || {});
      const frames = page.key_frames || [];
      mainContent = `
        <section class="panel panel-pad detail-section" aria-labelledby="wiki-summary-heading">
          <h2 class="prose-heading" id="wiki-summary-heading">Summary</h2>
          <p class="prose">${esc(page.summary || "No summary available.")}</p>
        </section>
        ${timestamps.length ? `<section class="panel panel-pad detail-section" aria-labelledby="wiki-timestamps-heading"><h2 class="prose-heading" id="wiki-timestamps-heading">Key timestamps</h2><ul class="key-moment-list">${timestamps.map(([timestamp, description]) => `<li class="key-moment"><span class="timestamp">${esc(timestamp)}</span><span>${esc(description)}</span></li>`).join("")}</ul></section>` : ""}
        ${frames.length ? `<section class="panel panel-pad detail-section" aria-labelledby="wiki-frames-heading"><h2 class="prose-heading" id="wiki-frames-heading">Key frames</h2><ul class="key-moment-list">${frames.map((frame) => `<li class="key-moment"><span class="timestamp">${esc(fmtDuration(frame.timestamp))}</span><span>${esc(frame.description)}</span></li>`).join("")}</ul></section>` : ""}`;
    } else if (type === "entity") {
      const refs = page.video_references || [];
      mainContent = `
        <section class="panel panel-pad detail-section" aria-labelledby="wiki-overview-heading">
          <h2 class="prose-heading" id="wiki-overview-heading">Overview</h2>
          <p class="prose">${esc(page.overview || page.summary || "No overview available.")}</p>
        </section>
        <section class="panel panel-pad detail-section" aria-labelledby="wiki-references-heading">
          <h2 class="prose-heading" id="wiki-references-heading">Video references (${refs.length})</h2>
          ${refs.length ? refs.map((ref) => `
            <article class="contribution">
              <h3 class="contribution-title"><a href="#/videos/${encodeURIComponent(ref.video_id)}">${esc(ref.title || ref.video_id)}</a></h3>
              ${ref.timestamps && ref.timestamps.length ? `<p class="wiki-card-meta">${esc(ref.timestamps.join(" · "))}</p>` : ""}
              <p class="contribution-content">${esc(ref.content)}</p>
            </article>`).join("") : `<p class="prose">No video references yet.</p>`}
        </section>`;
    } else {
      const contributions = page.contributions || [];
      mainContent = `
        <section class="panel panel-pad detail-section" aria-labelledby="wiki-synthesis-heading">
          <h2 class="prose-heading" id="wiki-synthesis-heading">Synthesis</h2>
          <p class="prose">${esc(page.synthesis || page.summary || "No synthesis available.")}</p>
        </section>
        <section class="panel panel-pad detail-section" aria-labelledby="wiki-contributions-heading">
          <h2 class="prose-heading" id="wiki-contributions-heading">Per-video contributions (${contributions.length})</h2>
          ${contributions.length ? contributions.map((contribution) => `
            <article class="contribution">
              <h3 class="contribution-title"><a href="#/videos/${encodeURIComponent(contribution.video_id)}">${esc(contribution.title || contribution.video_id)}</a></h3>
              ${contribution.timestamps && contribution.timestamps.length ? `<p class="wiki-card-meta">${esc(contribution.timestamps.join(" · "))}</p>` : ""}
              <p class="contribution-content">${esc(contribution.content)}</p>
            </article>`).join("") : `<p class="prose">No contributions yet.</p>`}
        </section>`;
    }

    const history = page.history || [];
    const related = page.related_pages || [];

    main.innerHTML = `
      <div class="page-actions" style="margin-bottom:12px">
        <a class="link-inline" href="#/wiki">← Back to wiki pages</a>
      </div>
      ${pageHeader({
        title: page.title,
        subtitle: `${pageTypeLabel(type)} · ${page.slug} · Updated ${fmtRelative(page.updated_at)}`,
        actions: page.video_id ? `<a class="btn btn-secondary" href="#/videos/${encodeURIComponent(page.video_id)}">Open video</a>` : "",
      })}
      <div class="detail-layout">
        <div>${mainContent}</div>
        <aside>
          <section class="panel panel-pad detail-section" aria-labelledby="wiki-meta-heading">
            <h2 class="prose-heading" id="wiki-meta-heading">Details</h2>
            <dl class="detail-rows">
              <div class="detail-row"><dt>Type</dt><dd>${esc(pageTypeLabel(type))}</dd></div>
              <div class="detail-row"><dt>Slug</dt><dd class="cell-mono">${esc(page.slug)}</dd></div>
              <div class="detail-row"><dt>Created</dt><dd>${esc(fmtDate(page.created_at))}</dd></div>
              <div class="detail-row"><dt>Updated</dt><dd>${esc(fmtDate(page.updated_at))}</dd></div>
              ${page.video_id ? `<div class="detail-row"><dt>Video ID</dt><dd class="cell-mono">${esc(page.video_id)}</dd></div>` : ""}
              ${page.channel ? `<div class="detail-row"><dt>Channel</dt><dd>${esc(page.channel)}</dd></div>` : ""}
              ${page.category ? `<div class="detail-row"><dt>Category</dt><dd>${esc(page.category)}</dd></div>` : ""}
            </dl>
          </section>
          ${related.length ? `<section class="panel panel-pad detail-section" aria-labelledby="wiki-related-heading"><h2 class="prose-heading" id="wiki-related-heading">Related pages</h2><ul class="plain-list">${related.map((relatedSlug) => `<li><a class="link-inline" href="#/wiki/${encodeURIComponent(relatedSlug)}">${esc(relatedSlug)}</a></li>`).join("")}</ul></section>` : ""}
          <section class="panel panel-pad detail-section" aria-labelledby="wiki-tags-heading">
            <h2 class="prose-heading" id="wiki-tags-heading">Tags</h2>
            ${page.tags && page.tags.length ? tagsHtml(page.tags) : `<p class="panel-subtitle">No tags.</p>`}
          </section>
          <section class="panel panel-pad detail-section">
            <details class="details">
              <summary>Version history (${history.length})</summary>
              ${history.length ? `<ul>${history.map((version) => `<li>${esc(fmtDate(version.updated_at))} · ${esc(version.title)}</li>`).join("")}</ul>` : `<p class="panel-subtitle" style="margin-top:8px">No previous versions.</p>`}
            </details>
          </section>
        </aside>
      </div>`;
  }

  // --- Ask Wiki ---

  async function renderAsk(token, route) {
    let chatId = route.segments[1] || null;
    const [overview, embeddings, chatList, chat] = await Promise.all([
      fetchOverview(),
      api("/api/embeddings"),
      api("/api/chats"),
      chatId ? api(`/api/chats/${encodeURIComponent(chatId)}`) : null,
    ]);
    if (token !== state.renderToken) return;
    let chats = chatList.items || [];
    let messages = chat ? chat.messages : [];
    const stats = overview.stats || {};

    main.innerHTML = `
      ${pageHeader({
        title: "Ask Wiki",
        subtitle: "Conversational answers grounded in transcripts, wiki pages and timestamps.",
        actions: `<button type="button" class="btn btn-primary" id="new-chat">${icon.plus} New chat</button>`,
      })}
      <div class="ask-layout">
        <nav class="panel chat-history" aria-labelledby="chat-history-heading">
          <h2 class="panel-title" id="chat-history-heading">Conversations</h2>
          <div id="chat-history"></div>
        </nav>
        <section class="panel chat-panel" aria-labelledby="chat-heading">
          <div class="chat-header">
            <div class="chat-agent">
              <span class="avatar" aria-hidden="true">M</span>
              <div>
                <h2 class="chat-agent-name" id="chat-heading">Wiki Assistant</h2>
                <p class="chat-agent-mode" id="ask-mode-line">● Hybrid retrieval · ${fmtNumber(stats.wiki_pages)} pages indexed</p>
              </div>
            </div>
          </div>
          <div class="chat-messages" id="chat-messages" aria-live="polite"></div>
          <form id="ask-form" class="chat-form">
            <div class="chat-input-wrap">
              <label for="ask-input">Ask a question about your library</label>
              <textarea id="ask-input" name="question" rows="1" placeholder="Ask a follow-up about the library…" required></textarea>
              <p class="chat-hint">Answers cite wiki pages and transcript timestamps. Requires a configured LLM provider.</p>
            </div>
            <button type="submit" class="btn btn-primary" id="ask-submit">Send</button>
          </form>
        </section>
        <aside class="ask-aside">
          <section class="panel panel-pad detail-section" aria-labelledby="ask-sources-heading">
            <div class="panel-header">
              <h2 class="panel-title" id="ask-sources-heading">Sources</h2>
              <span class="panel-subtitle" id="ask-source-count">0 cited</span>
            </div>
            <div id="ask-sources"></div>
          </section>
          <section class="panel panel-pad detail-section" aria-labelledby="ask-details-heading">
            <h2 class="panel-title" id="ask-details-heading" style="margin-bottom:12px">Retrieval details</h2>
            <dl class="detail-rows">
              <div class="detail-row"><dt>Mode</dt><dd>${esc(overview.pipeline?.find((item) => item.id === "hybrid")?.status === "active" ? "Hybrid (RRF)" : "Keyword (FTS5)")}</dd></div>
              <div class="detail-row"><dt>Pages searched</dt><dd>${fmtNumber(stats.wiki_pages)}</dd></div>
              <div class="detail-row"><dt>Chunks</dt><dd>${fmtNumber(stats.chunks)}</dd></div>
              <div class="detail-row"><dt>Model</dt><dd>${esc(friendlyModel(embeddings.model))}</dd></div>
              <div class="detail-row"><dt>Dimensions</dt><dd>${fmtNumber(embeddings.dimensions)}</dd></div>
              <div class="detail-row"><dt>Latency</dt><dd id="ask-latency">—</dd></div>
            </dl>
          </section>
        </aside>
      </div>`;

    const messagesHost = $("#chat-messages");
    const sourcesHost = $("#ask-sources");
    const sourceCount = $("#ask-source-count");
    const form = $("#ask-form");
    const input = $("#ask-input");
    const submitButton = $("#ask-submit");
    let busy = false;

    const latestAnswer = () => messages.findLast((message) => message.role === "assistant" && !message.error && !message.pending);

    function paintHistory() {
      $("#chat-history").innerHTML = chats.length
        ? `<ul class="chat-history-list">${chats.map((item) => `
          <li class="chat-history-item">
            <a href="#/ask/${encodeURIComponent(item.id)}" ${item.id === chatId ? 'aria-current="page"' : ""}>
              <span class="chat-history-title">${esc(item.title)}</span>
              <span class="chat-history-date">${esc(fmtRelative(item.updated_at))}</span>
            </a>
            <button type="button" class="chat-history-delete" data-delete-chat="${esc(item.id)}" aria-label="Delete conversation: ${esc(item.title)}">×</button>
          </li>`).join("")}</ul>`
        : `<p class="panel-subtitle">Your conversations will appear here.</p>`;
    }

    function paint() {
      if (!messages.length) {
        messagesHost.innerHTML = `
          <div class="chat-empty">
            <div class="chat-bubble" style="max-width:620px">Ask a question and I will search the wiki and transcripts. Answers include source pages you can open.</div>
            <p class="panel-subtitle">Suggested questions</p>
            <div class="chip-row">
              ${["Summarize the latest videos in my library", "What are the main themes across these videos?", "Compare how different videos cover a topic"].map((question) => `<button type="button" class="chip-button" data-suggestion="${esc(question)}">${esc(question)}</button>`).join("")}
            </div>
          </div>`;
      } else {
        messagesHost.innerHTML = messages.map((message) => {
          if (message.role === "user") {
            return `<div class="chat-message is-user"><p class="chat-meta" style="text-align:end">You</p><div class="chat-bubble">${esc(message.text)}</div></div>`;
          }
          if (message.pending) {
            return `<div class="chat-message is-assistant"><p class="chat-meta">MCPTube Wiki</p><div class="chat-bubble"><span class="spinner inline" aria-hidden="true"></span>Searching the wiki…</div></div>`;
          }
          if (message.error) {
            return `<div class="chat-message is-assistant is-error"><p class="chat-meta">MCPTube Wiki</p><div class="chat-bubble" role="alert">${esc(message.text)}</div></div>`;
          }
          const sources = message.sources || [];
          const citations = sources.length
            ? `<div class="chat-sources">${sources.map((source, index) => `<a class="source-chip" href="#/wiki/${encodeURIComponent(source.slug)}">[${index + 1}] ${esc(truncate(source.title, 42))}</a>`).join("")}</div>`
            : "";
          return `
            <div class="chat-message is-assistant">
              <p class="chat-meta">MCPTube Wiki${sources.length ? ` · ${sources.length} source${sources.length === 1 ? "" : "s"}` : ""}</p>
              <div class="chat-bubble markdown">${renderMarkdown(message.text)}</div>
              ${citations}
            </div>`;
        }).join("");
      }
      messagesHost.scrollTop = messagesHost.scrollHeight;
      const answer = latestAnswer();
      const sources = answer?.sources || [];
      sourceCount.textContent = `${sources.length} cited`;
      if (sources.length) {
        sourcesHost.innerHTML = `<ul class="item-list">${sources.map((source, index) => `
          <li class="list-row">
            <span class="list-main-index" aria-hidden="true">[${index + 1}]</span>
            <div class="list-main">
              <div>${badge(source.page_type)}</div>
              <p class="list-title" style="margin-top:6px"><a href="#/wiki/${encodeURIComponent(source.slug)}">${esc(source.title)}</a></p>
              <p class="list-snippet">${esc(truncate(source.summary || "", 110))}</p>
            </div>
          </li>`).join("")}</ul>`;
      } else {
        sourcesHost.innerHTML = `<p class="panel-subtitle">Ask a question to see the wiki pages used as sources.</p>`;
      }
      const latency = $("#ask-latency");
      latency.textContent = answer?.stats ? fmtMs(answer.stats.latency_ms) : "—";
      latency.classList.toggle("is-good", Boolean(answer?.stats));
    }

    messagesHost.addEventListener("click", (event) => {
      const button = event.target.closest("[data-suggestion]");
      if (!button) return;
      input.value = button.dataset.suggestion;
      form.requestSubmit();
    });

    input.addEventListener("keydown", (event) => {
      if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
        event.preventDefault();
        form.requestSubmit();
      }
    });

    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (busy) return;
      const question = input.value.trim();
      if (!question) { input.focus(); return; }
      busy = true;
      input.value = "";
      messages.push({ role: "user", text: question }, { role: "assistant", pending: true });
      paint();
      setBusy(submitButton, true, "Thinking…");
      try {
        const result = await api("/api/ask", { method: "POST", body: JSON.stringify({ question, chat_id: chatId }) });
        if (token !== state.renderToken) {
          // The user moved elsewhere, but the server has saved the answer.
          if (result.chat) toast(`Answer ready in Ask Wiki: ${truncate(result.chat.title, 60)}`);
          return;
        }
        messages.pop();
        messages.push({ role: "assistant", text: result.answer, sources: result.sources || [], stats: result.stats || null });
        if (result.chat) {
          chatId = result.chat.id;
          chats = [result.chat, ...chats.filter((item) => item.id !== chatId)];
          window.history.replaceState(null, "", `#/ask/${encodeURIComponent(chatId)}`);
          paintHistory();
        } else {
          toast("The answer could not be saved to the conversation.", "error");
        }
        paint();
      } catch (error) {
        if (token !== state.renderToken) return;
        messages.pop();
        messages.push({ role: "assistant", error: true, text: error.message });
        paint();
      } finally {
        busy = false;
        setBusy(submitButton, false);
        input.focus();
      }
    });

    $("#new-chat").addEventListener("click", () => {
      if (chatId || busy) {
        if (window.location.hash === "#/ask") render();
        else navigate("#/ask");
        return;
      }
      messages = [];
      paint();
      input.focus();
    });

    $("#chat-history").addEventListener("click", async (event) => {
      const button = event.target.closest("[data-delete-chat]");
      if (!button) return;
      const id = button.dataset.deleteChat;
      const agreed = await confirmAction({
        title: "Delete conversation?",
        message: `"${chats.find((item) => item.id === id)?.title}" will be permanently deleted.`,
        confirmLabel: "Delete",
      });
      if (!agreed) return;
      try {
        await api(`/api/chats/${encodeURIComponent(id)}`, { method: "DELETE" });
      } catch (error) {
        toast(error.message, "error");
        return;
      }
      if (token !== state.renderToken) return;
      if (id === chatId) {
        navigate("#/ask");
        return;
      }
      chats = chats.filter((item) => item.id !== id);
      paintHistory();
    });

    paintHistory();
    paint();
  }

  // --- Embeddings ---

  async function renderEmbeddings(token) {
    const [emb, wikiData] = await Promise.all([api("/api/embeddings"), getWikiData(true)]);
    if (token !== state.renderToken) return;
    const counts = wikiData.counts || {};
    const statusMap = {
      healthy: { label: "Healthy", hint: `${fmtNumber(emb.indexed_pages)} of ${fmtNumber(emb.wiki_pages)} pages embedded`, dotClass: "is-good", glyph: "✓" },
      disabled: { label: "Disabled", hint: "Set MCPTUBE_EMBEDDING_ENABLED=true to enable", dotClass: "", glyph: "◉" },
      unavailable: { label: "Unavailable", hint: "Embedding backend could not load", dotClass: "", glyph: "!" },
      stale: { label: "Stale", hint: "Reindex to match configured model", dotClass: "", glyph: "↻" },
      empty: { label: "Empty", hint: "Run reindex to build vectors", dotClass: "", glyph: "◌" },
    };
    const status = statusMap[emb.status] || statusMap.unavailable;
    const byType = emb.chunks_by_page_type || {};
    const typeRows = [
      ["video", "Video", counts.video || 0, "is-indigo"],
      ["entity", "Entity", counts.entity || 0, "is-violet"],
      ["topic", "Topic", counts.topic || 0, "is-sky"],
      ["concept", "Concept", counts.concept || 0, "is-emerald"],
    ];
    const maxChunks = Math.max(1, ...typeRows.map(([type]) => byType[type] || 0));
    const avgChunks = emb.indexed_pages ? ((emb.chunks || 0) / emb.indexed_pages).toFixed(1) : "0";
    const storageHtml = (emb.storage || []).map((item) => `
      <li class="storage-item">
        <div>
          <p class="storage-name">${esc(item.name)}</p>
          <p class="storage-meta">${esc(item.path || "")}</p>
        </div>
        <span class="cell-muted">${esc(fmtBytes(item.size_bytes))}</span>
      </li>`).join("");

    main.innerHTML = `
      ${pageHeader({
        title: "Embeddings & Index",
        subtitle: `${friendlyModel(emb.configured_model || emb.model)} · ${fmtNumber(emb.dimensions)} dimensions · SQLite vector store.`,
        actions: `<button type="button" class="btn btn-primary" id="reindex-embeddings" ${emb.available ? "" : "disabled"}>↻ Reindex embeddings</button>`,
      })}
      <section class="grid grid-stats" aria-label="Embedding statistics">
        <article class="panel stat-card">
          <span class="stat-glyph ${emb.status === "healthy" ? "is-emerald" : "is-sky"}" aria-hidden="true">${status.glyph}</span>
          <p class="stat-label">INDEX HEALTH</p>
          <p class="stat-value">${esc(status.label)}</p>
          <p class="stat-hint ${emb.status === "healthy" ? "is-good" : ""}">${esc(status.hint)}</p>
        </article>
        <article class="panel stat-card">
          <span class="stat-glyph is-sky" aria-hidden="true">◈</span>
          <p class="stat-label">INDEXED CHUNKS</p>
          <p class="stat-value">${fmtNumber(emb.chunks)}</p>
          <p class="stat-hint">Float32 · ${fmtNumber(emb.dimensions)}-dim vectors</p>
        </article>
        <article class="panel stat-card">
          <span class="stat-glyph" aria-hidden="true">▤</span>
          <p class="stat-label">EMBEDDED PAGES</p>
          <p class="stat-value">${fmtNumber(emb.indexed_pages)}</p>
          <p class="stat-hint">Across ${fmtNumber(wikiData.video_count || 0)} videos</p>
        </article>
        <article class="panel stat-card">
          <span class="stat-glyph is-violet" aria-hidden="true">◉</span>
          <p class="stat-label">MODEL CACHE</p>
          <p class="stat-value">${esc(fmtBytes(emb.cache_bytes))}</p>
          <p class="stat-hint">Downloaded on demand</p>
        </article>
      </section>

      <div class="grid grid-2">
        <section class="panel panel-pad" aria-labelledby="chunks-type-heading">
          <div class="panel-header">
            <div>
              <h2 class="panel-title" id="chunks-type-heading">Chunks by page type</h2>
              <p class="panel-subtitle">Distribution of embeddings across wiki page types.</p>
            </div>
            <span class="panel-subtitle">${fmtNumber(emb.chunks)} total</span>
          </div>
          <div class="bar-list">
            ${typeRows.map(([type, label, pages, fillClass]) => {
              const value = byType[type] || 0;
              const width = Math.round((value / maxChunks) * 100);
              return `
                <div class="bar-row">
                  <p class="bar-label">${label}<small>${fmtNumber(pages)} pages</small></p>
                  <div class="bar-track" aria-hidden="true"><div class="bar-fill ${fillClass}" style="inline-size:${width}%"></div></div>
                  <p class="bar-value">${fmtNumber(value)} chunks</p>
                </div>`;
            }).join("")}
          </div>
          <div class="panel-footer">
            <span class="panel-subtitle">Average ${avgChunks} chunks per page · ${fmtNumber(emb.dimensions)}-dimensional float32 vectors</span>
          </div>
        </section>

        <section class="panel panel-pad" aria-labelledby="embeddings-config-heading">
          <div class="panel-header">
            <h2 class="panel-title" id="embeddings-config-heading">Configuration</h2>
            <span class="badge badge-muted">${esc(String(emb.backend || "onnx").toUpperCase())}</span>
          </div>
          <dl class="detail-rows">
            <div class="detail-row"><dt>Enabled</dt><dd class="${emb.enabled ? "is-good" : ""}">${emb.enabled ? "On" : "Off"}</dd></div>
            <div class="detail-row"><dt>Status</dt><dd>${esc(status.label)}</dd></div>
            <div class="detail-row"><dt>Backend</dt><dd>${esc(emb.backend)}</dd></div>
            <div class="detail-row"><dt>Model</dt><dd>${esc(emb.configured_model || emb.model)}</dd></div>
            <div class="detail-row"><dt>Revision</dt><dd>${esc(emb.revision)}</dd></div>
            <div class="detail-row"><dt>Dimensions</dt><dd>${fmtNumber(emb.dimensions)} (MRL)</dd></div>
            <div class="detail-row"><dt>Cache dir</dt><dd class="cell-mono" style="text-align:end">${esc(emb.cache_dir)}</dd></div>
            <div class="detail-row"><dt>Cache size</dt><dd>${esc(fmtBytes(emb.cache_bytes))}</dd></div>
            <div class="detail-row"><dt>Search modes</dt><dd>Hybrid · Semantic · Keyword</dd></div>
          </dl>
        </section>
      </div>

      <div class="grid grid-2" style="margin-top:20px">
        <section class="panel panel-pad" aria-labelledby="storage-heading">
          <div class="panel-header">
            <h2 class="panel-title" id="storage-heading">Storage &amp; cache</h2>
          </div>
          <ul class="storage-list">${storageHtml || `<li class="panel-subtitle">No storage files yet.</li>`}</ul>
          <div class="panel-footer" style="display:block">
            <p class="panel-title" style="font-size:0.75rem;margin-bottom:4px">Lazy model download</p>
            <p class="panel-subtitle">Weights live in the persistent data volume and are never baked into the Docker image.</p>
          </div>
        </section>
        <section class="panel panel-pad" aria-labelledby="index-coverage-heading">
          <div class="panel-header">
            <h2 class="panel-title" id="index-coverage-heading">Index coverage</h2>
          </div>
          <dl class="detail-rows">
            <div class="detail-row"><dt>Index stale</dt><dd class="${emb.stale ? "" : "is-good"}">${emb.stale ? "Yes — reindex needed" : "No"}</dd></div>
            <div class="detail-row"><dt>Coverage</dt><dd>${emb.wiki_pages ? `${Math.min(100, Math.round((100 * emb.indexed_pages) / emb.wiki_pages))}%` : "—"}</dd></div>
            <div class="detail-row"><dt>Embedded pages</dt><dd>${fmtNumber(emb.indexed_pages)} / ${fmtNumber(emb.wiki_pages)}</dd></div>
            <div class="detail-row"><dt>Average chunks</dt><dd>${avgChunks} per page</dd></div>
            <div class="detail-row"><dt>Storage backend</dt><dd>SQLite · embeddings.db</dd></div>
          </dl>
          ${emb.status === "disabled" ? `<p class="panel-subtitle" style="margin-top:14px">Embeddings are toggled at runtime with <span class="cell-mono">MCPTUBE_EMBEDDING_ENABLED=true</span> without rebuilding the image.</p>` : ""}
        </section>
      </div>`;

    const reindexButton = $("#reindex-embeddings");
    reindexButton.addEventListener("click", async () => {
      const agreed = await confirmAction({
        title: "Reindex embeddings?",
        message: "Re-encode every wiki page with the configured embedding model. This can take several minutes.",
        confirmLabel: "Reindex embeddings",
        danger: false,
      });
      if (!agreed) return;
      setBusy(reindexButton, true, "Reindexing…");
      try {
        const result = await api("/api/embeddings/reindex", { method: "POST" });
        invalidateCaches();
        toast(`Reindexed ${fmtNumber(result.stats.pages)} pages, ${fmtNumber(result.stats.chunks)} chunks.`);
        await render();
      } catch (error) {
        setBusy(reindexButton, false);
        toast(error.message, "error");
      }
    });
  }

  // --- Reports ---

  async function renderReports(token, route) {
    const [reportData, videoData] = await Promise.all([
      api("/api/reports"),
      getVideosData(true),
    ]);
    if (token !== state.renderToken) return;
    const reports = reportData.items || [];
    const counts = reportData.counts || { all: 0, single: 0, "cross-video": 0, synthesis: 0 };
    const videos = videoData.items || [];
    let activeKind = "all";
    let searchText = "";
    const preselect = route.params.get("video") || "";
    const defaultKind = "single";

    main.innerHTML = `
      ${pageHeader({
        title: "Reports",
        subtitle: "Illustrated summaries generated from one or many videos.",
        actions: `<button type="button" class="btn btn-primary" id="new-report-button">${icon.plus} New report</button>`,
      })}
      <div class="reports-layout">
        <div>
          <section class="panel toolbar" aria-label="Filter reports">
            <div class="chip-row" role="group" aria-label="Report type">
              ${[["all", "All reports", counts.all], ["single", "Single video", counts.single], ["cross-video", "Cross-video", counts["cross-video"]], ["synthesis", "Theme synthesis", counts.synthesis]]
                .map(([value, label, count]) => `<button type="button" class="filter-chip" data-report-kind="${value}" aria-pressed="${String(value === "all")}">${label} ${fmtNumber(count || 0)}</button>`).join("")}
            </div>
            <div class="toolbar-search">
              <label class="sr-only" for="report-filter">Search reports</label>
              <span aria-hidden="true">${icon.search}</span>
              <input id="report-filter" type="search" placeholder="Search reports…" autocomplete="off">
            </div>
          </section>
          <div id="reports-grid-host"></div>
        </div>
        <aside class="panel builder" id="report-builder-panel" aria-labelledby="builder-heading">
          <h2 class="panel-title" id="builder-heading" style="font-size:0.9375rem">Generate report</h2>
          <p class="panel-subtitle" style="margin-top:4px">Select videos and a focus query.</p>
          <form id="report-builder" class="builder-form">
            <fieldset class="fieldset">
              <legend class="field-legend">Report type</legend>
              ${[["single", "Single video", "Deep dive on one library video"], ["cross-video", "Cross-video query", "Find matching videos from the wiki"], ["synthesis", "Theme synthesis", "Compare selected videos on a topic"]]
                .map(([value, label, hint]) => `
                  <label class="checkbox-label" style="align-items:flex-start">
                    <input type="radio" name="kind" value="${value}" ${value === defaultKind ? "checked" : ""}>
                    <span><strong style="font-weight:600">${label}</strong><br><span class="field-hint">${hint}</span></span>
                  </label>`).join("")}
            </fieldset>
            <div data-kind-panel="single">
              <div class="field">
                <label for="report-video">Video</label>
                <select id="report-video" name="video_id">
                  ${videos.length ? videos.map((video) => `<option value="${esc(video.video_id)}" ${video.video_id === preselect ? "selected" : ""}>${esc(truncate(video.title, 54))} (${esc(fmtDuration(video.duration))})</option>`).join("") : `<option value="">No videos in library</option>`}
                </select>
              </div>
              <div class="field" style="margin-top:12px">
                <label for="report-single-query">Focus query (optional)</label>
                <input id="report-single-query" name="single_query" type="text" placeholder="Focus the report on a topic">
              </div>
            </div>
            <div data-kind-panel="cross-video" hidden>
              <div class="field">
                <label for="report-cross-query">Focus query</label>
                <textarea id="report-cross-query" name="cross_query" placeholder="e.g. energy-based models and inference costs"></textarea>
                <p class="field-hint">Searches the wiki to choose matching library videos.</p>
              </div>
            </div>
            <div data-kind-panel="synthesis" hidden>
              <fieldset class="fieldset">
                <legend class="field-legend">Source videos</legend>
                <div class="video-check-list">
                  ${videos.length ? videos.map((video) => `<label class="video-check"><input type="checkbox" name="synthesis_video" value="${esc(video.video_id)}" ${video.video_id === preselect ? "checked" : ""}><span>${esc(truncate(video.title, 54))}</span></label>`).join("") : `<p class="panel-subtitle">No videos in library.</p>`}
                </div>
              </fieldset>
              <div class="field" style="margin-top:12px">
                <label for="report-synthesis-topic">Topic</label>
                <input id="report-synthesis-topic" name="synthesis_topic" type="text" placeholder="Focus topic for cross-video synthesis">
              </div>
            </div>
            <p class="form-error" id="report-error" role="alert" hidden></p>
            <button type="submit" class="btn btn-primary" id="generate-report-button">Generate report →</button>
            <p class="field-hint">Uses the current LLM provider. Generation can take 60–90 seconds.</p>
          </form>
        </aside>
      </div>`;

    const gridHost = $("#reports-grid-host");

    function filteredReports() {
      const query = searchText.trim().toLowerCase();
      return reports.filter((report) => {
        if (activeKind !== "all" && report.kind !== activeKind) return false;
        if (!query) return true;
        return [report.title, report.summary, report.query, ...(report.tags || [])].join(" ").toLowerCase().includes(query);
      });
    }

    function renderReportsGrid() {
      const list = filteredReports();
      if (!reports.length) {
        gridHost.innerHTML = `<div class="panel panel-pad empty-state"><strong>No reports yet</strong><p>Generate your first report with the builder.</p></div>`;
        return;
      }
      if (!list.length) {
        gridHost.innerHTML = `<div class="panel panel-pad empty-state"><strong>No matching reports</strong><p>Try a different type or search text.</p></div>`;
        return;
      }
      gridHost.innerHTML = `<ul class="report-grid" style="list-style:none;padding:0;margin:0">${list.map((report) => `
        <li class="panel report-card">
          <div class="report-cover ${kindCoverClass(report.kind)}">
            <div class="report-cover-top">
              <span class="cover-badge">${esc(kindLabel(report.kind).toUpperCase())}</span>
              <span class="cover-sections">${fmtNumber(report.sections_count)} sections</span>
            </div>
            <span class="cover-sections">${esc(fmtDate(report.created_at))}</span>
          </div>
          <div class="report-body">
            <h2 class="report-title"><a href="#/reports/${encodeURIComponent(report.id)}">${esc(report.title)}</a></h2>
            <p class="report-meta">${report.source_video_ids && report.source_video_ids.length ? `From ${report.source_video_ids.length} video${report.source_video_ids.length === 1 ? "" : "s"} · ` : ""}${esc(fmtDate(report.created_at))}</p>
            <p class="report-summary">${esc(report.summary || report.query || "No summary available.")}</p>
            ${tagsHtml(report.tags)}
            <div class="report-body-footer">
              <a class="link-inline" href="#/reports/${encodeURIComponent(report.id)}">Open report →</a>
              <button type="button" class="btn btn-ghost btn-small" data-delete-report="${esc(report.id)}" data-report-title="${esc(report.title)}" aria-label="Delete ${esc(report.title)}">Remove</button>
            </div>
          </div>
        </li>`).join("")}</ul>`;
    }

    const filterInput = $("#report-filter");
    filterInput.addEventListener("input", () => {
      searchText = filterInput.value;
      renderReportsGrid();
    });
    document.querySelectorAll("[data-report-kind]").forEach((button) => {
      button.addEventListener("click", () => {
        activeKind = button.dataset.reportKind;
        document.querySelectorAll("[data-report-kind]").forEach((inner) => inner.setAttribute("aria-pressed", String(inner === button)));
        renderReportsGrid();
      });
    });
    gridHost.addEventListener("click", async (event) => {
      const button = event.target.closest("[data-delete-report]");
      if (!button) return;
      const reportId = button.dataset.deleteReport;
      const title = button.dataset.reportTitle || reportId;
      const agreed = await confirmAction({
        title: "Delete report?",
        message: `Delete “${title}”? This cannot be undone.`,
        confirmLabel: "Delete report",
      });
      if (!agreed) return;
      setBusy(button, true, "Deleting…");
      try {
        await api(`/api/reports/${encodeURIComponent(reportId)}`, { method: "DELETE" });
        invalidateCaches();
        toast("Report deleted.");
        await render();
      } catch (error) {
        setBusy(button, false);
        toast(error.message, "error");
      }
    });

    const builder = $("#report-builder");
    const kindRadios = builder.querySelectorAll('input[name="kind"]');
    function syncKindPanels() {
      const selected = builder.querySelector('input[name="kind"]:checked')?.value || "single";
      $$("[data-kind-panel]", builder).forEach((panel) => {
        const active = panel.dataset.kindPanel === selected;
        panel.hidden = !active;
        panel.querySelectorAll("input, select, textarea").forEach((control) => {
          control.disabled = !active;
        });
      });
    }
    kindRadios.forEach((radio) => radio.addEventListener("change", syncKindPanels));
    syncKindPanels();

    builder.addEventListener("submit", async (event) => {
      event.preventDefault();
      const errorNode = $("#report-error");
      errorNode.hidden = true;
      const submitButton = $("#generate-report-button");
      const kind = builder.querySelector('input[name="kind"]:checked')?.value;
      let payload;
      if (kind === "single") {
        const videoId = builder.querySelector("#report-video").value;
        if (!videoId) {
          errorNode.textContent = "Add a video to the library before generating a report.";
          errorNode.hidden = false;
          return;
        }
        payload = { kind, video_id: videoId, query: builder.querySelector("#report-single-query").value.trim() };
      } else if (kind === "cross-video") {
        const query = builder.querySelector("#report-cross-query").value.trim();
        if (!query) {
          errorNode.textContent = "Enter a focus query for the cross-video report.";
          errorNode.hidden = false;
          return;
        }
        payload = { kind, query };
      } else {
        const videoIds = Array.from(builder.querySelectorAll('input[name="synthesis_video"]:checked')).map((input) => input.value);
        const topic = builder.querySelector("#report-synthesis-topic").value.trim();
        if (!videoIds.length) {
          errorNode.textContent = "Select at least one video for the synthesis report.";
          errorNode.hidden = false;
          return;
        }
        if (!topic) {
          errorNode.textContent = "Enter a topic for the synthesis report.";
          errorNode.hidden = false;
          return;
        }
        payload = { kind, video_ids: videoIds, query: topic };
      }
      setBusy(submitButton, true, "Generating report…");
      try {
        const saved = await api("/api/reports", { method: "POST", body: JSON.stringify(payload) });
        invalidateCaches();
        toast("Report generated.");
        navigate(`#/reports/${encodeURIComponent(saved.id)}`);
      } catch (error) {
        errorNode.textContent = error.message;
        errorNode.hidden = false;
        setBusy(submitButton, false);
      }
    });

    $("#new-report-button").addEventListener("click", () => {
      const panel = $("#report-builder-panel");
      panel.scrollIntoView({ behavior: "smooth", block: "start" });
      panel.querySelector('input[name="kind"]:checked')?.focus();
    });

    renderReportsGrid();
  }

  async function renderReportDetail(token, reportId) {
    const data = await api(`/api/reports/${encodeURIComponent(reportId)}`);
    if (token !== state.renderToken) return;
    const report = data.report || {};
    const sections = report.sections || [];
    const takeaways = report.key_takeaways || [];
    const sourceCount = (data.source_video_ids || []).length;

    main.innerHTML = `
      <div class="page-actions" style="margin-bottom:12px">
        <a class="link-inline" href="#/reports">← Back to reports</a>
      </div>
      <header class="report-detail-header">
        <div style="display:flex;justify-content:space-between;gap:16px;align-items:flex-start;flex-wrap:wrap">
          <div>
            <span class="cover-badge" style="display:inline-block;margin-bottom:10px">${esc(kindLabel(data.kind).toUpperCase())}</span>
            <h1 class="page-title" style="margin:0">${esc(data.title)}</h1>
            <p class="page-subtitle">${esc(fmtDate(data.created_at))} · ${sourceCount} source video${sourceCount === 1 ? "" : "s"}${data.query ? ` · “${esc(data.query)}”` : ""}</p>
          </div>
          <button type="button" class="btn btn-secondary" id="delete-report-detail">Delete report</button>
        </div>
      </header>
      ${report.summary ? `<div class="report-summary-callout" style="margin-bottom:20px">${esc(report.summary)}</div>` : ""}
      <div style="display:flex;flex-direction:column;gap:18px">
        ${sections.map((section, sectionIndex) => `
          <section class="panel panel-pad report-section" aria-labelledby="report-section-${sectionIndex}">
            <h2 class="prose-heading" id="report-section-${sectionIndex}">${esc(section.heading)}</h2>
            <p class="prose">${esc(section.content)}</p>
            ${section.frames && section.frames.length ? `<div class="frame-grid" style="margin-top:14px">${section.frames.map((frame, frameIndex) => `
              <figure class="frame-card">
                <img class="report-frame-img" src="/api/reports/${encodeURIComponent(data.id)}/frames/${sectionIndex}/${frameIndex}" alt="${esc(frame.reason || `Frame at ${fmtDuration(frame.timestamp)}`)}" loading="lazy" data-video-id="${esc(frame.video_id || "")}" data-timestamp="${esc(frame.timestamp)}">
                <figcaption><a href="#/videos/${encodeURIComponent(frame.video_id || "")}">${esc(frame.video_id || "Video")}</a> · ${esc(fmtDuration(frame.timestamp))} — ${esc(frame.reason || "")}</figcaption>
              </figure>`).join("")}</div>` : ""}
          </section>`).join("")}
        ${takeaways.length ? `
          <section class="panel panel-pad" aria-labelledby="report-takeaways-heading">
            <h2 class="prose-heading" id="report-takeaways-heading">${esc(report.takeaways_heading || "Key takeaways")}</h2>
            <ul class="plain-list" style="list-style:disc;padding-left:20px">${takeaways.map((item) => `<li>${esc(item)}</li>`).join("")}</ul>
          </section>` : ""}
      </div>`;

    $$(".report-frame-img").forEach((img) => {
      img.addEventListener("error", () => {
        const figure = img.closest("figure");
        if (figure) figure.hidden = true;
      });
    });

    const deleteButton = $("#delete-report-detail");
    deleteButton.addEventListener("click", async () => {
      const agreed = await confirmAction({
        title: "Delete report?",
        message: `Delete “${data.title}”? This cannot be undone.`,
        confirmLabel: "Delete report",
      });
      if (!agreed) return;
      setBusy(deleteButton, true, "Deleting…");
      try {
        await api(`/api/reports/${encodeURIComponent(data.id)}`, { method: "DELETE" });
        invalidateCaches();
        toast("Report deleted.");
        navigate("#/reports");
      } catch (error) {
        setBusy(deleteButton, false);
        toast(error.message, "error");
      }
    });
  }

  // --- Discovery ---

  async function renderDiscovery(token, route) {
    const topic = (route.params.get("topic") || "").trim();
    let data = null;
    let errorMessage = null;
    if (topic) {
      try {
        data = await api(`/api/discovery?topic=${encodeURIComponent(topic)}`);
      } catch (error) {
        errorMessage = error.message;
      }
    }
    if (token !== state.renderToken) return;
    let sortOrder = "relevance";
    let results = data ? [...(data.results || [])] : [];

    main.innerHTML = `
      ${pageHeader({
        title: "Discovery",
        subtitle: "Find new YouTube videos by topic before adding them to the library.",
      })}
      <section class="panel hero-search" aria-labelledby="discovery-search-label">
        <label class="hero-search-label" id="discovery-search-label" for="discovery-topic">TOPIC OR QUESTION</label>
        <form id="discovery-form" role="search">
          <div class="hero-search-row">
            <div class="search-field">
              <span class="search-field-icon" aria-hidden="true">${icon.search}</span>
              <input id="discovery-topic" name="topic" type="search" value="${esc(topic)}" placeholder="AI agents and local models" autocomplete="off">
            </div>
            <button type="submit" class="btn btn-primary">Discover</button>
          </div>
          <div class="hero-meta">
            <div class="try-row">
              <span class="try-label">Try:</span>
              ${["AI news this week", "Local embeddings", "Video knowledge bases", "LLM benchmarks"].map((term) => `<button type="button" class="chip-button" data-discovery-try="${esc(term)}">${esc(term)}</button>`).join("")}
            </div>
          </div>
        </form>
      </section>
      <div id="discovery-results-host"></div>`;

    const host = $("#discovery-results-host");
    const form = $("#discovery-form");
    const input = $("#discovery-topic");

    function renderResults() {
      if (!topic) {
        host.innerHTML = `<div class="panel panel-pad empty-state"><strong>Search YouTube for new videos</strong><p>Enter a topic to discover relevant videos. Results are not in the library until you add them.</p></div>`;
        return;
      }
      if (errorMessage) {
        host.innerHTML = `<div class="panel panel-pad empty-state" role="alert"><strong>Discovery failed</strong><p>${esc(errorMessage)}</p></div>`;
        return;
      }
      if (!data) return;
      const inLibrary = results.filter((item) => item.in_library).length;
      const sorted = [...results];
      if (sortOrder === "shortest") sorted.sort((a, b) => (a.duration || 0) - (b.duration || 0));
      else if (sortOrder === "longest") sorted.sort((a, b) => (b.duration || 0) - (a.duration || 0));

      host.innerHTML = `
        <div class="panel-header" style="margin-bottom:12px">
          <h2 class="panel-title">${fmtNumber(data.total_found || results.length)} videos found · ${fmtNumber(inLibrary)} already in library</h2>
          <div style="display:flex;align-items:center;gap:8px">
            <label class="sr-only" for="discovery-sort">Sort results</label>
            <select id="discovery-sort" class="select-input">
              <option value="relevance" ${sortOrder === "relevance" ? "selected" : ""}>Sort: Relevance</option>
              <option value="shortest" ${sortOrder === "shortest" ? "selected" : ""}>Sort: Shortest</option>
              <option value="longest" ${sortOrder === "longest" ? "selected" : ""}>Sort: Longest</option>
            </select>
          </div>
        </div>
        ${sorted.length ? `<ul class="discovery-grid" style="list-style:none;padding:0;margin:0">${sorted.map((item, index) => `
          <li class="panel discovery-card">
            <div class="discovery-cover ${discoveryCoverClass(index, item.video_id)}">
              <span class="discovery-badge ${item.in_library ? "is-library" : ""}">${item.in_library ? "✓ In library" : "NEW"}</span>
              <span class="discovery-play" aria-hidden="true">${icon.play}</span>
              <span class="discovery-duration">${esc(fmtDuration(item.duration))}</span>
            </div>
            <div class="discovery-body">
              <h3 class="discovery-title"><a href="${esc(item.url)}" target="_blank" rel="noopener noreferrer">${esc(item.title)}</a></h3>
              <p class="discovery-meta">${esc(item.channel || "Unknown channel")}${item.cluster ? ` · ${esc(item.cluster)}` : ""}</p>
              ${item.description ? `<p class="discovery-desc">${esc(item.description)}</p>` : ""}
              <div class="discovery-body-footer">
                ${item.in_library
                  ? `<a class="btn btn-secondary btn-small" href="#/videos/${encodeURIComponent(item.video_id)}">Open in library</a>`
                  : `<button type="button" class="btn btn-primary btn-small" data-add-discovery="${esc(item.video_id)}">${icon.plus} Add to library</button>`}
                <span class="panel-subtitle">${esc(fmtDuration(item.duration))}</span>
              </div>
            </div>
          </li>`).join("")}</ul>` : `<div class="panel panel-pad empty-state"><strong>No results</strong><p>Try a different topic.</p></div>`}`;

      $("#discovery-sort")?.addEventListener("change", (event) => {
        sortOrder = event.target.value;
        renderResults();
      });
      host.querySelectorAll("[data-add-discovery]").forEach((button) => {
        button.addEventListener("click", async () => {
          const videoId = button.dataset.addDiscovery;
          setBusy(button, true, "Adding…");
          try {
            await addVideo(`https://www.youtube.com/watch?v=${videoId}`);
            button.textContent = "In progress";
          } catch (error) {
            setBusy(button, false);
            toast(error.message, "error");
          }
        });
      });
    }

    form.addEventListener("submit", (event) => {
      event.preventDefault();
      const nextTopic = input.value.trim();
      if (!nextTopic) { input.focus(); return; }
      navigate(hashFor("discovery", { topic: nextTopic }));
    });
    form.querySelectorAll("[data-discovery-try]").forEach((button) => {
      button.addEventListener("click", () => {
        input.value = button.dataset.discoveryTry;
        form.requestSubmit();
      });
    });

    renderResults();
  }

  // --- Background tasks ---

  const VIDEO_STAGES = {
    transcript: "Getting the transcript",
    frames: "Extracting frames",
    vision: "Describing frames",
    wiki: "Building wiki pages",
  };
  const watchedTasks = new Set();
  let dismissedTasks = new Set();
  let taskTimer;
  try {
    dismissedTasks = new Set(JSON.parse(localStorage.getItem("dismissedTasks") || "[]"));
  } catch { /* Storage may be unavailable; dismissals then last until reload. */ }

  async function addVideo(url, textOnly = false) {
    const { job } = await api("/api/videos", {
      method: "POST",
      body: JSON.stringify({ url, text_only: textOnly, background: true }),
    });
    watchedTasks.add(job.id);
    await refreshTasks();
  }

  function paintTasks(videos, translation) {
    const list = $("#task-list");
    const items = videos.map((job) => {
      const active = job.status === "queued" || job.status === "running";
      const counted = job.status === "running" && job.total > 0;
      const detail = job.status === "queued" ? "Waiting for the previous video"
        : job.status === "running" ? `${VIDEO_STAGES[job.stage] || "Starting"}${counted ? ` · ${job.done} of ${job.total}` : "…"}`
          : job.message || "Added to the library";
      const failed = job.status === "error" || Boolean(job.message);
      return `
        <li class="task ${failed ? "is-error" : ""}">
          <div class="task-head">
            <p class="task-title">${job.status === "done"
              ? `<a href="#/videos/${encodeURIComponent(job.video_id)}">${esc(job.title || job.video_id)}</a>`
              : esc(job.title || job.video_id)}</p>
            ${active ? "" : `<button type="button" class="chat-history-delete" data-dismiss-task="${esc(job.id)}" aria-label="Dismiss: ${esc(job.title || job.video_id)}">×</button>`}
          </div>
          ${active ? `<progress class="task-progress" aria-label="${esc(job.title || job.video_id)}" ${counted ? `max="${job.total}" value="${job.done}"` : job.status === "queued" ? 'value="0"' : ""}></progress>` : ""}
          <p class="task-detail" ${job.status === "error" ? 'role="alert"' : ""}>${esc(detail)}</p>
        </li>`;
    });
    if (translation.status === "running") {
      items.push(`
        <li class="task">
          <p class="task-title"><a href="#/settings">Translating the wiki</a></p>
          <progress class="task-progress" aria-label="Translating the wiki" ${translation.done ? `max="${translation.total}" value="${translation.done}"` : ""}></progress>
          <p class="task-detail">${translation.done ? `${fmtNumber(translation.done)} of ${fmtNumber(translation.total)} pages` : "Starting with the tags…"}</p>
        </li>`);
    }
    const html = items.join("");
    if (list.dataset.html !== html) {
      list.dataset.html = html;
      list.innerHTML = html;
    }
    $("#task-panel").hidden = !items.length;
  }

  async function refreshTasks() {
    clearTimeout(taskTimer);
    let data;
    try {
      data = await api("/api/tasks");
    } catch (error) {
      if (error.status !== 401) taskTimer = setTimeout(refreshTasks, 10000);
      return;
    }
    const isActive = (job) => job.status === "queued" || job.status === "running";
    let finished = false;
    const visible = data.videos.filter((job) => {
      if (isActive(job)) {
        watchedTasks.add(job.id);
        return true;
      }
      if (watchedTasks.has(job.id) && !watchedTasks.has(`${job.id}:seen`)) {
        watchedTasks.add(`${job.id}:seen`);
        finished = true;
      }
      // Successes are only news to whoever was waiting; problems stay until dismissed.
      return !dismissedTasks.has(job.id) && (watchedTasks.has(job.id) || Boolean(job.message));
    });
    paintTasks(visible, data.translation);
    if (finished) {
      invalidateCaches();
      fetchOverview().catch(() => {}); // Updates the sidebar and header status.
      const section = parseHash().segments[0] || "overview";
      const typing = document.activeElement?.matches("input, textarea, select");
      if (["overview", "library"].includes(section) && !typing && !$("dialog[open]")) render();
    }
    const busy = data.videos.some(isActive) || data.translation.status === "running";
    taskTimer = setTimeout(refreshTasks, busy ? 2000 : 30000);
  }

  $("#task-list").addEventListener("click", (event) => {
    const button = event.target.closest("[data-dismiss-task]");
    if (!button) return;
    dismissedTasks.add(button.dataset.dismissTask);
    try {
      localStorage.setItem("dismissedTasks", JSON.stringify([...dismissedTasks].slice(-50)));
    } catch { /* See above. */ }
    refreshTasks();
  });

  // --- Usage & cost ---

  const OPERATION_LABELS = {
    ask: "Ask Wiki",
    classification: "Video classification",
    discovery: "Discovery",
    report: "Reports",
    translation: "Wiki translation",
    vision: "Frame descriptions",
    wiki: "Wiki building",
    other: "Other",
  };

  function fmtCost(value) {
    if (value === null || value === undefined) return "—";
    if (value > 0 && value < 0.0001) return "<$0.0001";
    const digits = value === 0 || value >= 1 ? 2 : 4;
    return `$${value.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: digits })}`;
  }

  function fmtCompact(value) {
    return Number(value || 0).toLocaleString("en-US", { notation: "compact", maximumFractionDigits: 1 });
  }

  function niceCeiling(value) {
    const magnitude = 10 ** Math.floor(Math.log10(value));
    return [1, 2, 4, 5, 10].map((step) => step * magnitude).find((step) => step >= value * 0.9999);
  }

  async function renderUsage(token, route) {
    const ranges = [["7", "7 days"], ["30", "30 days"], ["90", "90 days"], ["365", "12 months"]];
    const days = ranges.some(([value]) => value === route.params.get("days")) ? route.params.get("days") : "30";
    const data = await api(`/api/usage?days=${days}&utc_offset=${-new Date().getTimezoneOffset()}`);
    if (token !== state.renderToken) return;
    const { totals, periods, prices } = data;
    const monthly = data.unit === "month";
    const byCost = totals.cost !== null;
    const cachedShare = totals.input_tokens ? Math.round((100 * totals.cached_tokens) / totals.input_tokens) : 0;
    const valueOf = (item) => (byCost ? item.cost || 0 : item.input_tokens + item.output_tokens);
    const showValue = (value) => (byCost ? fmtCost(value) : fmtCompact(value));
    const periodLabel = (name, long = false) => {
      const [year, month, day] = name.split("-").map(Number);
      return new Date(year, month - 1, day || 1).toLocaleDateString("en-US", monthly
        ? { month: "short", year: "numeric" }
        : { month: "short", day: "numeric", ...(long ? { weekday: "short", year: "numeric" } : {}) });
    };

    const table = (caption, heading, items, label) => `
      <div class="table-wrapper responsive-table" tabindex="0" role="region" aria-label="${esc(caption)}">
        <table class="usage-table">
          <caption class="sr-only">${esc(caption)}</caption>
          <thead><tr><th scope="col">${esc(heading)}</th><th scope="col">Calls</th><th scope="col">Input</th><th scope="col">From cache</th><th scope="col">Output</th><th scope="col">Cost</th></tr></thead>
          <tbody>${items.map((item) => `
            <tr>
              <th scope="row">${esc(label(item.name))}</th>
              <td data-label="Calls">${fmtNumber(item.calls)}</td>
              <td data-label="Input">${fmtNumber(item.input_tokens)}</td>
              <td data-label="From cache">${fmtNumber(item.cached_tokens)}</td>
              <td data-label="Output">${fmtNumber(item.output_tokens)}</td>
              <td data-label="Cost">${esc(fmtCost(item.cost))}${item.cost !== null && item.unpriced_calls ? " *" : ""}</td>
            </tr>`).join("")}</tbody>
        </table>
      </div>`;

    const priceNote = totals.unpriced_calls
      ? `<p class="notice"><strong>${byCost ? `The cost is incomplete: ${fmtNumber(totals.unpriced_calls)} of ${fmtNumber(totals.calls)} calls have no known price.` : "The price of your model is not known, so only tokens are shown."}</strong> Set <span class="cell-mono">MCPTUBE_LLM_PRICE_INPUT</span>, <span class="cell-mono">MCPTUBE_LLM_PRICE_CACHED_INPUT</span> and <span class="cell-mono">MCPTUBE_LLM_PRICE_OUTPUT</span> (USD per million tokens) and restart MCPTube. Calls already recorded will be priced too.</p>`
      : "";
    const priceSource = prices.input_price !== null
      ? `Configured prices per million tokens: ${fmtCost(prices.input_price)} input, ${fmtCost(prices.cached_price)} cached input, ${fmtCost(prices.output_price)} output.`
      : "Costs come from the provider or from public list prices.";

    const top = niceCeiling(Math.max(...periods.map(valueOf)) || 1);
    const labelEvery = Math.ceil(periods.length / 8);
    const body = !totals.calls
      ? `<section class="panel panel-pad empty-state"><strong>No LLM calls in this period</strong><p>${data.recorded_since ? "Choose a longer period to see earlier calls." : "Calls are recorded from this version on. Earlier usage is not available."}</p></section>`
      : `
        ${priceNote}
        <section class="grid grid-stats" aria-label="Totals">
          <article class="panel stat-card"><p class="stat-label">ESTIMATED COST</p><p class="stat-value">${esc(fmtCost(totals.cost))}</p><p class="stat-hint">${fmtNumber(totals.calls)} LLM call${totals.calls === 1 ? "" : "s"}</p></article>
          <article class="panel stat-card"><p class="stat-label">INPUT TOKENS</p><p class="stat-value">${fmtCompact(totals.input_tokens)}</p><p class="stat-hint">Including cached tokens</p></article>
          <article class="panel stat-card"><p class="stat-label">FROM CACHE</p><p class="stat-value">${fmtCompact(totals.cached_tokens)}</p><p class="stat-hint">${cachedShare}% of input tokens</p></article>
          <article class="panel stat-card"><p class="stat-label">OUTPUT TOKENS</p><p class="stat-value">${fmtCompact(totals.output_tokens)}</p><p class="stat-hint">Including reasoning tokens</p></article>
        </section>
        <section class="panel panel-pad" aria-labelledby="usage-chart-heading">
          <h2 class="panel-title" id="usage-chart-heading">${byCost ? "Cost" : "Tokens"} per ${data.unit}</h2>
          <div class="usage-chart" id="usage-chart" tabindex="0" role="group" aria-label="${byCost ? "Cost" : "Tokens"} per ${data.unit}. Use the arrow keys to read each ${data.unit}.">
            <div class="usage-axis" aria-hidden="true">${[1, 0.5, 0].map((part) => `<span>${esc(part ? showValue(top * part) : "0")}</span>`).join("")}</div>
            <div class="usage-plot" id="usage-plot">
              ${periods.map((item) => `<div class="usage-slot"><div class="usage-bar" style="block-size:${(100 * valueOf(item)) / top}%"></div></div>`).join("")}
              <div class="usage-tooltip" id="usage-tooltip" role="status" hidden></div>
            </div>
            <div class="usage-labels" aria-hidden="true">${periods.map((item, index) => {
              const fromEnd = periods.length - 1 - index;
              const label = monthly ? periodLabel(item.name).split(" ")[0] : periodLabel(item.name);
              return `<span>${fromEnd % labelEvery === 0 ? `<span class="${(fromEnd / labelEvery) % 2 ? "is-minor" : ""}">${esc(label)}</span>` : ""}</span>`;
            }).join("")}</div>
          </div>
          <details class="details"><summary>View as table</summary>${table(`Usage per ${data.unit}`, monthly ? "Month" : "Day", periods.filter((item) => item.calls).reverse(), (name) => periodLabel(name, true))}</details>
        </section>
        <section class="panel panel-pad" aria-labelledby="usage-operations-heading">
          <h2 class="panel-title" id="usage-operations-heading">By use</h2>
          ${table("Usage by use", "Use", data.operations, (name) => OPERATION_LABELS[name] || name)}
        </section>
        <section class="panel panel-pad" aria-labelledby="usage-models-heading">
          <h2 class="panel-title" id="usage-models-heading">By model</h2>
          ${table("Usage by model", "Model", data.models, (name) => name)}
        </section>
        <p class="panel-subtitle">${esc(priceSource)} This is an estimate: your provider's bill may differ, for example with subscription plans. Recorded since ${esc(fmtDate(data.recorded_since))}.${byCost && totals.unpriced_calls ? " * Includes calls without a known price." : ""}</p>`;

    main.innerHTML = `
      ${pageHeader({ title: "Usage & Cost", subtitle: "LLM calls made by this server. Answers written by your MCP client's own model are not included." })}
      <div class="usage-page">
        <div class="chip-row" role="group" aria-label="Period">
          ${ranges.map(([value, label]) => `<button type="button" class="filter-chip" data-days="${value}" aria-pressed="${String(value === days)}">${label}</button>`).join("")}
        </div>
        ${body}
      </div>`;

    $$("[data-days]").forEach((button) => {
      button.addEventListener("click", () => navigate(hashFor("usage", { days: button.dataset.days })));
    });

    const chart = $("#usage-chart");
    if (!chart) return;
    const plot = $("#usage-plot");
    const tooltip = $("#usage-tooltip");
    const slots = $$(".usage-slot", plot);
    let active = -1;

    function select(index) {
      slots[active]?.classList.remove("is-active");
      active = index;
      tooltip.hidden = index < 0;
      if (index < 0) return;
      slots[index].classList.add("is-active");
      const item = periods[index];
      const lines = [
        ["strong", showValue(valueOf(item))],
        ["span", periodLabel(item.name, true)],
        ["span", `${fmtNumber(item.calls)} call${item.calls === 1 ? "" : "s"} · ${fmtCompact(item.input_tokens)} in (${fmtCompact(item.cached_tokens)} cached) · ${fmtCompact(item.output_tokens)} out`],
      ];
      tooltip.replaceChildren(...lines.map(([tag, text]) => {
        const node = document.createElement(tag);
        node.textContent = text;
        return node;
      }));
      const center = slots[index].offsetLeft + slots[index].offsetWidth / 2;
      const half = tooltip.offsetWidth / 2;
      tooltip.style.insetInlineStart = `${Math.max(half, Math.min(plot.clientWidth - half, center))}px`;
    }

    plot.addEventListener("pointermove", (event) => {
      const box = plot.getBoundingClientRect();
      const index = Math.floor(((event.clientX - box.left) / box.width) * slots.length);
      if (index !== active && index >= 0 && index < slots.length) select(index);
    });
    plot.addEventListener("pointerleave", () => select(-1));
    chart.addEventListener("focus", () => { if (chart.matches(":focus-visible")) select(slots.length - 1); });
    chart.addEventListener("blur", () => select(-1));
    chart.addEventListener("keydown", (event) => {
      const last = slots.length - 1;
      const target = { ArrowLeft: Math.max(0, active - 1), ArrowRight: Math.min(last, active + 1), Home: 0, End: last }[event.key];
      if (target === undefined) return;
      event.preventDefault();
      select(target);
    });
  }

  // --- Settings ---

  async function renderSettings(token) {
    const data = await api("/api/wiki/translation");
    if (token !== state.renderToken) return;
    const { language, job, pending } = data;
    const running = job.status === "running";
    const range = ([low, high]) => (low === high ? fmtNumber(low) : `${fmtNumber(low)}–${fmtNumber(high)}`);

    let body;
    if (!language) {
      body = `<p class="panel-subtitle">Set <span class="cell-mono">MCPTUBE_LANGUAGE</span> (for example <span class="cell-mono">Spanish</span>) and restart MCPTube to generate content in your language and translate the existing wiki.</p>`;
    } else if (running) {
      body = `
        <label class="field-legend" for="translation-progress">Translating wiki pages</label>
        <progress id="translation-progress" class="task-progress" max="${esc(job.total)}" value="${esc(job.done)}"></progress>
        <p class="panel-subtitle"><span id="translation-count">${fmtNumber(job.done)} of ${fmtNumber(job.total)}</span> pages. You can leave this page; the translation continues on the server.</p>`;
    } else {
      const outcome = job.status === "error"
        ? `<p class="form-error" role="alert">The last translation stopped: ${esc(job.error)} Pages already translated were saved.</p>`
        : job.status === "done" && job.failed
          ? `<p class="form-error" role="alert">${fmtNumber(job.failed)} pages could not be translated. Run it again to retry them.</p>`
          : "";
      const blocked = !data.llm_available
        ? "Configure an LLM provider to translate the wiki."
        : !data.allowed ? "Only administrators can translate the wiki." : "";
      body = pending.pages
        ? `${outcome}
          <p class="panel-subtitle">${fmtNumber(pending.pages)} wiki pages still have text in another language.</p>
          <p class="notice"><strong>This uses tokens from your LLM provider and may cost money.</strong> Rough estimate: ${range(pending.tokens)} tokens and ${range(pending.minutes)} minutes, depending on the model.</p>
          ${blocked ? `<p class="panel-subtitle">${esc(blocked)}</p>` : ""}
          <div><button type="button" class="btn btn-primary" id="translate-wiki" ${blocked ? "disabled" : ""}>Translate existing wiki</button></div>`
        : `${outcome}<p class="panel-subtitle">All wiki pages are in the configured language.</p>`;
    }

    main.innerHTML = `
      ${pageHeader({ title: "Settings", subtitle: "Language of the content generated by MCPTube." })}
      <section class="panel panel-pad settings-panel" aria-labelledby="language-heading">
        <div class="panel-header">
          <div>
            <h2 class="panel-title" id="language-heading">Content language</h2>
            <p class="panel-subtitle">Used for summaries, wiki pages, tags, answers and reports.</p>
          </div>
          <span class="badge badge-muted">${esc(language || "Not set")}</span>
        </div>
        <div class="settings-body">${body}</div>
      </section>`;

    if (running) {
      pollTranslation(token);
      return;
    }
    const button = $("#translate-wiki");
    button?.addEventListener("click", async () => {
      const agreed = await confirmAction({
        title: "Translate the existing wiki?",
        message: `${fmtNumber(pending.pages)} pages will be translated into ${language}. Rough estimate: ${range(pending.tokens)} tokens and ${range(pending.minutes)} minutes. Your LLM provider may charge for it, and it cannot be stopped from here once started.`,
        confirmLabel: "Translate",
        danger: false,
      });
      if (!agreed) return;
      setBusy(button, true, "Starting…");
      try {
        await api("/api/wiki/translation", { method: "POST" });
        refreshTasks();
        if (token === state.renderToken) await render();
      } catch (error) {
        setBusy(button, false);
        toast(error.message, "error");
      }
    });
  }

  async function pollTranslation(token) {
    while (token === state.renderToken) {
      await new Promise((resolve) => { setTimeout(resolve, 2000); });
      if (token !== state.renderToken) return;
      let job;
      try {
        ({ job } = await api("/api/wiki/translation"));
      } catch (error) {
        if (error.status === 401) return;
        continue; // The server may be briefly unreachable; keep the last progress.
      }
      if (token !== state.renderToken) return;
      if (job.status !== "running") {
        invalidateCaches();
        toast(job.status === "done" ? `Translated ${fmtNumber(job.done)} pages.` : "The translation stopped.", job.status === "done" ? undefined : "error");
        await render();
        return;
      }
      $("#translation-progress").value = job.done;
      $("#translation-count").textContent = `${fmtNumber(job.done)} of ${fmtNumber(job.total)}`;
    }
  }

  // --- Account ---

  async function renderAccount(token) {
    const status = state.authStatus || {};
    if (!status.enabled) {
      main.innerHTML = `
        ${pageHeader({
          title: "Account",
          subtitle: "Authentication is currently disabled on this MCPTube instance.",
        })}
        <section class="panel panel-pad empty-state">
          <strong>Authentication disabled</strong>
          <p>Enable MCPTUBE_AUTH_ENABLED and configure local users or OIDC to manage your account.</p>
        </section>`;
      return;
    }
    const [me, tokensData] = await Promise.all([
      api("/api/auth/me"),
      api("/api/auth/tokens"),
    ]);
    if (token !== state.renderToken) return;
    state.authUser = me.user;
    state.csrfToken = me.csrf_token;
    state.authStatus = me.auth || state.authStatus;
    const user = me.user;
    const identity = user.oidc_identity || null;
    const oidcEnabled = Boolean(state.authStatus && state.authStatus.oidc_enabled);
    const localEnabled = Boolean(state.authStatus && state.authStatus.local_enabled);
    const oidcName = state.authStatus?.oidc_display_name || "OIDC";
    const accountError = state.accountError;
    state.accountError = null;

    const identityHtml = identity
      ? `<div class="account-identity-row">
          <div class="account-identity-meta">
            <span class="account-identity-title">${esc(oidcName)} identity linked</span>
            <span class="account-identity-detail">${esc(identity.email || identity.username || identity.subject)}</span>
            <span class="account-identity-detail">Linked ${esc(fmtDate(identity.linked_at))}</span>
          </div>
          <button type="button" class="btn btn-secondary btn-small" data-action="unlink-oidc">Unlink</button>
        </div>`
      : oidcEnabled
        ? `<div class="account-identity-row">
            <div class="account-identity-meta">
              <span class="account-identity-title">No ${esc(oidcName)} identity linked</span>
              <span class="account-identity-detail">Link your OIDC identity to sign in with ${esc(oidcName)} and MCP OAuth.</span>
            </div>
            <a class="btn btn-primary btn-small" href="/auth/oidc/link">Link ${esc(oidcName)}</a>
          </div>`
        : `<div class="account-identity-row">
            <div class="account-identity-meta">
              <span class="account-identity-title">OIDC not configured</span>
              <span class="account-identity-detail">Configure MCPTUBE_OIDC_* settings to enable single sign-on.</span>
            </div>
          </div>`;

    const tokens = tokensData.items || [];
    const tokenRows = tokens.length
      ? `<ul class="token-list">${tokens.map((item) => {
          const statusLabel = item.active ? "Active" : "Revoked";
          const details = [
            `Created ${fmtDate(item.created_at)}`,
            item.last_used_at ? `Last used ${fmtRelative(item.last_used_at)}` : "Never used",
            item.expires_at ? `Expires ${fmtDate(item.expires_at)}` : "No expiry",
          ].join(" · ");
          const revokeButton = item.active
            ? `<button type="button" class="btn btn-secondary btn-small" data-action="revoke-token" data-token-id="${esc(item.id)}">Revoke</button>`
            : "";
          return `<li class="token-row">
            <div class="token-meta">
              <span class="token-name">${esc(item.name)} <span class="badge badge-auth ${item.active ? "" : "is-danger"}">${statusLabel}</span></span>
              <span class="token-code">${esc(item.prefix)}…</span>
              <span class="token-detail">${esc(details)}</span>
            </div>
            ${revokeButton}
          </li>`;
        }).join("")}</ul>`
      : `<div class="empty-state"><strong>No personal access tokens</strong><p>Create a token to authenticate MCP clients or automation without a browser session.</p></div>`;

    const adminHtml = user.is_admin
      ? `<section class="panel panel-pad span-full" aria-labelledby="account-admin-title">
          <div class="panel-header" style="margin-block-end:12px">
            <div>
              <h2 class="panel-title" id="account-admin-title">Administration</h2>
              <p class="panel-subtitle">Instance-wide account settings</p>
            </div>
          </div>
          <div class="admin-toggle-row" style="margin-block-end:10px">
            <div class="admin-toggle-copy">
              <label class="admin-toggle-title" for="local-login-toggle">Allow username and password sign-in</label>
              <span class="admin-toggle-desc">Disables local password login and registration while keeping OIDC sign-in. Keep CLI access available to re-enable it if needed.</span>
            </div>
            <input id="local-login-toggle" type="checkbox" ${localEnabled ? "checked" : ""}>
          </div>
          <div class="admin-toggle-row">
            <div class="admin-toggle-copy">
              <label class="admin-toggle-title" for="registration-toggle">Allow new user registration</label>
              <span class="admin-toggle-desc">When enabled (and local sign-in is allowed), anyone who can reach the login page can create a local account. Disable it after onboarding users or when using OIDC only.</span>
            </div>
            <input id="registration-toggle" type="checkbox" ${state.authStatus?.registration_enabled ? "checked" : ""}>
          </div>
        </section>`
      : "";

    const methods = (user.auth_methods || ["password"]).map((method) => (
      `<span class="badge badge-auth ${method === "oidc" ? "is-oidc" : ""}">${method === "oidc" ? `${esc(oidcName)} OIDC` : "Password"}</span>`
    )).join(" ");

    main.innerHTML = `
      ${pageHeader({
        title: "Account",
        subtitle: "Manage local credentials, linked OIDC identity and personal access tokens.",
        actions: `<button type="button" class="btn btn-secondary" data-action="logout">Sign out</button>`,
      })}
      ${accountError ? `<p class="form-error" role="alert" style="margin-block-end:16px">${esc(accountError)}</p>` : ""}
      <div class="account-grid">
        <section class="panel panel-pad span-full account-profile" aria-labelledby="account-profile-title">
          <div class="panel-header" style="margin-block-end:0">
            <div>
              <h2 class="panel-title" id="account-profile-title">Profile</h2>
              <p class="panel-subtitle">Local account used across the dashboard, API and MCP.</p>
            </div>
            <span class="avatar" aria-hidden="true">${esc(initialsFor(user.label || user.username))}</span>
          </div>
          <div class="account-identity-row">
            <div class="account-identity-meta">
              <span class="account-identity-title">${esc(user.label || user.username)}</span>
              <span class="account-identity-detail">@${esc(user.username)}${user.email ? ` · ${esc(user.email)}` : ""}</span>
              <span class="account-identity-detail">Auth methods: ${methods}</span>
            </div>
          </div>
        </section>
        ${adminHtml}

        <section class="panel panel-pad" aria-labelledby="account-oidc-title">
          <div class="panel-header" style="margin-block-end:12px">
            <div>
              <h2 class="panel-title" id="account-oidc-title">Single sign-on</h2>
              <p class="panel-subtitle">${esc(oidcName)} OIDC identity linking</p>
            </div>
          </div>
          ${identityHtml}
        </section>

        <section class="panel panel-pad" aria-labelledby="account-password-title">
          <div class="panel-header" style="margin-block-end:12px">
            <div>
              <h2 class="panel-title" id="account-password-title">Change password</h2>
              <p class="panel-subtitle">Other sessions and tokens are revoked on change.</p>
            </div>
          </div>
          ${localEnabled ? `<form id="password-form" class="account-form" novalidate>
            <div class="field">
              <label for="password-current">Current password</label>
              <input id="password-current" name="current_password" type="password" autocomplete="current-password" required>
            </div>
            <div class="field">
              <label for="password-new">New password</label>
              <input id="password-new" name="new_password" type="password" autocomplete="new-password" minlength="8" required>
              <p class="field-hint">At least 8 characters.</p>
            </div>
            <div class="field">
              <label for="password-confirm">Confirm new password</label>
              <input id="password-confirm" name="confirm_password" type="password" autocomplete="new-password" minlength="8" required>
            </div>
            <p class="form-error" id="password-error" role="alert" hidden></p>
            <div class="account-form-actions">
              <button type="submit" class="btn btn-primary" id="password-submit">Update password</button>
            </div>
          </form>` : `<div class="account-identity-row">
            <div class="account-identity-meta">
              <span class="account-identity-title">Local password sign-in is disabled</span>
              <span class="account-identity-detail">An administrator disabled username/password sign-in. Your local credentials remain stored and can be used again when re-enabled.</span>
            </div>
          </div>`}
        </section>

        <section class="panel panel-pad span-full" aria-labelledby="account-tokens-title">
          <div class="panel-header">
            <div>
              <h2 class="panel-title" id="account-tokens-title">Personal access tokens</h2>
              <p class="panel-subtitle">Bearer credentials for the MCP endpoint and API. Shown once at creation.</p>
            </div>
          </div>
          <form id="token-form" class="account-form" novalidate style="margin-block-end:16px">
            <div class="grid grid-2">
              <div class="field">
                <label for="token-name">Token name</label>
                <input id="token-name" name="name" type="text" maxlength="100" placeholder="e.g. Claude Desktop" required>
              </div>
              <div class="field">
                <label for="token-expiry">Expires in days (optional)</label>
                <input id="token-expiry" name="expires_in_days" type="number" min="1" max="3650" placeholder="No expiry">
              </div>
            </div>
            <p class="form-error" id="token-error" role="alert" hidden></p>
            <div class="account-form-actions">
              <button type="submit" class="btn btn-primary" id="token-submit">Create token</button>
            </div>
          </form>
          ${tokenRows}
        </section>
      </div>`;

    const passwordForm = $("#password-form");
    passwordForm?.addEventListener("submit", async (event) => {
      event.preventDefault();
      const errorNode = $("#password-error");
      errorNode.hidden = true;
      const current = $("#password-current").value;
      const next = $("#password-new").value;
      const confirm = $("#password-confirm").value;
      if (!current || !next) {
        errorNode.textContent = "Enter your current and new password.";
        errorNode.hidden = false;
        return;
      }
      if (next !== confirm) {
        errorNode.textContent = "New passwords do not match.";
        errorNode.hidden = false;
        return;
      }
      const button = $("#password-submit");
      setBusy(button, true, "Updating…");
      try {
        await api("/api/auth/password", {
          method: "POST",
          body: JSON.stringify({ current_password: current, new_password: next }),
        });
        passwordForm.reset();
        toast("Password updated.");
      } catch (error) {
        errorNode.textContent = error.message;
        errorNode.hidden = false;
      } finally {
        setBusy(button, false);
      }
    });

    const tokenForm = $("#token-form");
    tokenForm?.addEventListener("submit", async (event) => {
      event.preventDefault();
      const errorNode = $("#token-error");
      errorNode.hidden = true;
      const name = $("#token-name").value.trim();
      const expiresRaw = $("#token-expiry").value.trim();
      if (!name) {
        errorNode.textContent = "A token name is required.";
        errorNode.hidden = false;
        return;
      }
      const payload = { name };
      if (expiresRaw) payload.expires_in_days = Number(expiresRaw);
      const button = $("#token-submit");
      setBusy(button, true, "Creating…");
      try {
        const result = await api("/api/auth/tokens", {
          method: "POST",
          body: JSON.stringify(payload),
        });
        tokenForm.reset();
        openTokenDialog(result.token);
        toast("Personal access token created.");
        render();
      } catch (error) {
        errorNode.textContent = error.message;
        errorNode.hidden = false;
      } finally {
        setBusy(button, false);
      }
    });

    $("#local-login-toggle")?.addEventListener("change", async (event) => {
      const checkbox = event.currentTarget;
      const enabled = checkbox.checked;
      try {
        const result = await api("/api/admin/local-login", {
          method: "POST",
          body: JSON.stringify({ enabled }),
        });
        state.authStatus = result.auth || { ...state.authStatus, local_enabled: enabled };
        toast(enabled ? "Username/password sign-in enabled." : "Username/password sign-in disabled.");
        render();
      } catch (error) {
        checkbox.checked = !enabled;
        toast(error.message, "error");
      }
    });

    $("#registration-toggle")?.addEventListener("change", async (event) => {
      const checkbox = event.currentTarget;
      const enabled = checkbox.checked;
      try {
        const result = await api("/api/admin/registration", {
          method: "POST",
          body: JSON.stringify({ enabled }),
        });
        state.authStatus = result.auth || { ...state.authStatus, registration_enabled: enabled };
        toast(enabled ? "Registration enabled." : "Registration disabled.");
      } catch (error) {
        checkbox.checked = !enabled;
        toast(error.message, "error");
      }
    });

    updateAuthChrome(state.authStatus);
  }

  // --- Global events ---

  document.addEventListener("click", async (event) => {
    const logoutButton = event.target.closest('[data-action="logout"]');
    if (logoutButton) {
      event.preventDefault();
      const confirmed = await confirmAction({
        title: "Sign out",
        message: "End your current session on this browser?",
        confirmLabel: "Sign out",
        danger: false,
      });
      if (confirmed) await logout();
      return;
    }
    const unlinkButton = event.target.closest('[data-action="unlink-oidc"]');
    if (unlinkButton) {
      event.preventDefault();
      const user = state.authUser || {};
      const localDisabled = Boolean(state.authStatus && state.authStatus.local_enabled === false);
      const willEnableLocal = Boolean(user.is_admin && localDisabled);
      let unlinkMessage = "Local username and password sign-in will remain available. You can link the identity again later.";
      if (willEnableLocal) {
        unlinkMessage = "Unlinking your OIDC identity as administrator will automatically re-enable username and password sign-in so you are not locked out. You can link the identity again later.";
      } else if (localDisabled) {
        unlinkMessage = "Username and password sign-in is currently disabled. After unlinking, an administrator may need to re-enable it before you can sign in again.";
      }
      const confirmed = await confirmAction({
        title: "Unlink OIDC identity",
        message: unlinkMessage,
        confirmLabel: "Unlink",
      });
      if (!confirmed) return;
      try {
        const result = await api("/api/auth/oidc/unlink", { method: "POST" });
        if (result.auth) state.authStatus = result.auth;
        toast(result.auto_enabled_local_login
          ? "OIDC identity unlinked. Username and password sign-in re-enabled."
          : "OIDC identity unlinked.");
        render();
      } catch (error) {
        toast(error.message, "error");
      }
      return;
    }
    const revokeButton = event.target.closest('[data-action="revoke-token"]');
    if (revokeButton) {
      event.preventDefault();
      const tokenId = revokeButton.dataset.tokenId;
      const confirmed = await confirmAction({
        title: "Revoke token",
        message: "Clients using this token will stop working immediately.",
        confirmLabel: "Revoke",
      });
      if (!confirmed) return;
      try {
        await api(`/api/auth/tokens/${encodeURIComponent(tokenId)}`, { method: "DELETE" });
        toast("Token revoked.");
        render();
      } catch (error) {
        toast(error.message, "error");
      }
      return;
    }
    const openAdd = event.target.closest('[data-action="open-add-video"]');
    if (openAdd) {
      event.preventDefault();
      openAddVideoDialog();
      return;
    }
    const closeDialog = event.target.closest("[data-close-dialog]");
    if (closeDialog) {
      closeDialog.closest("dialog")?.close();
      return;
    }
    const retry = event.target.closest('[data-action="retry-page"]');
    if (retry) {
      render();
      return;
    }
    const menuLink = event.target.closest("[data-menu-link]");
    if (menuLink) {
      const menu = $("#account-menu");
      if (menu && typeof menu.hidePopover === "function" && menu.matches(":popover-open")) {
        menu.hidePopover();
      }
    }
  });

  $("#add-video-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    if (!form.reportValidity()) return;
    const errorNode = $("#add-video-error");
    errorNode.hidden = true;
    const submitButton = $("#add-video-submit");
    const url = $("#add-video-url").value.trim();
    const textOnly = $("#add-video-text-only").checked;
    setBusy(submitButton, true, "Checking…");
    try {
      await addVideo(url, textOnly);
      $("#add-video-dialog").close();
      setBusy(submitButton, false);
    } catch (error) {
      errorNode.textContent = error.message;
      errorNode.hidden = false;
      setBusy(submitButton, false);
    }
  });

  $("#quick-search-form").addEventListener("submit", (event) => {
    event.preventDefault();
    const input = $("#quick-search-input");
    const query = input.value.trim();
    if (!query) {
      input.focus();
      return;
    }
    input.value = "";
    navigate(hashFor("search", { q: query }));
  });

  document.addEventListener("keydown", (event) => {
    if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
      event.preventDefault();
      const input = $("#quick-search-input");
      if (input && input.offsetParent !== null) {
        input.focus();
        input.select();
      } else {
        navigate("#/search");
        setTimeout(() => $("#search-query")?.focus(), 60);
      }
    }
  });

  $("#menu-logout")?.addEventListener("click", async () => {
    const menu = $("#account-menu");
    if (menu && typeof menu.hidePopover === "function" && menu.matches(":popover-open")) {
      menu.hidePopover();
    }
    const confirmed = await confirmAction({
      title: "Sign out",
      message: "End your current session on this browser?",
      confirmLabel: "Sign out",
      danger: false,
    });
    if (confirmed) await logout();
  });

  $("#token-dialog-copy")?.addEventListener("click", async () => {
    const input = $("#token-dialog-value");
    if (!input) return;
    try {
      await navigator.clipboard.writeText(input.value);
      toast("Token copied to clipboard.");
    } catch (error) {
      input.select();
      document.execCommand("copy");
      toast("Token copied to clipboard.");
    }
  });

  $("#register-toggle")?.addEventListener("click", () => {
    const form = $("#register-form");
    if (!form) return;
    setRegisterMode(form.hidden);
  });

  $("#register-form")?.addEventListener("submit", async (event) => {
    event.preventDefault();
    const errorNode = $("#register-error");
    errorNode.hidden = true;
    const username = $("#register-username").value.trim();
    const displayName = $("#register-display-name").value.trim();
    const password = $("#register-password").value;
    const confirm = $("#register-confirm").value;
    if (!username || !password) {
      errorNode.textContent = "Enter a username and password.";
      errorNode.hidden = false;
      return;
    }
    if (password !== confirm) {
      errorNode.textContent = "Passwords do not match.";
      errorNode.hidden = false;
      return;
    }
    const button = $("#register-submit");
    setBusy(button, true, "Creating account…");
    try {
      const payload = { username, password };
      if (displayName) payload.display_name = displayName;
      const data = await api("/api/auth/register", {
        method: "POST",
        body: JSON.stringify(payload),
        skipAuthRedirect: true,
      });
      state.authUser = data.user;
      state.csrfToken = data.csrf_token;
      state.authStatus = data.auth || state.authStatus;
      window.location.assign("/");
    } catch (error) {
      errorNode.textContent = error.message;
      errorNode.hidden = false;
      setBusy(button, false);
    }
  });

  $("#login-form")?.addEventListener("submit", async (event) => {
    event.preventDefault();
    const errorNode = $("#login-error");
    errorNode.hidden = true;
    const username = $("#login-username").value.trim();
    const password = $("#login-password").value;
    if (!username || !password) {
      errorNode.textContent = "Enter your username and password.";
      errorNode.hidden = false;
      return;
    }
    const button = $("#login-submit");
    setBusy(button, true, "Signing in…");
    try {
      const data = await api("/api/auth/login", {
        method: "POST",
        body: JSON.stringify({ username, password }),
        skipAuthRedirect: true,
      });
      state.authUser = data.user;
      state.csrfToken = data.csrf_token;
      state.authStatus = data.auth || state.authStatus;
      window.location.assign("/");
    } catch (error) {
      errorNode.textContent = error.message;
      errorNode.hidden = false;
      setBusy(button, false);
      $("#login-password").focus();
    }
  });

  window.addEventListener("hashchange", render);

  async function boot() {
    const query = consumeAuthQuery();
    try {
      const status = await api("/api/auth/status");
      state.authStatus = status;
      if (status.enabled) {
        try {
          const me = await api("/api/auth/me", { skipAuthRedirect: true });
          state.authUser = me.user;
          state.csrfToken = me.csrf_token;
        } catch (error) {
          if (error.status === 401) {
            showLogin(query.error ? authErrorMessage(query.error) : "");
            return;
          }
          throw error;
        }
        if (query.error) state.accountError = authErrorMessage(query.error);
        if (query.notice === "linked") state.authNotice = "OIDC identity linked.";
      }
      showApp();
      updateAuthChrome(status);
      if (state.authNotice) {
        toast(state.authNotice);
        state.authNotice = null;
      }
      fetchOverview().catch(() => {});
      render();
      refreshTasks();
    } catch (error) {
      showLogin(`Could not load authentication status: ${error.message || "Unknown error"}`);
    }
  }

  boot();
})();
