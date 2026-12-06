import {
  $,
  $$,
  PANEL_KEY,
  PANEL_TITLES,
  SIDEBAR_COLLAPSE_KEY,
  SIDEBAR_ENDPOINTS_KEY,
  authFetch,
  copyText,
  escapeHtml,
  fetchJson,
  methodClass,
  showToast,
  state,
} from "./js/core.js";
import { copyDiagnostics, refreshDiagnostics, renderOverview } from "./js/diagnostics.js";
import {
  ENDPOINTS,
  renderEndpointList,
  renderSidebarRoutes,
  sendExplorerRequest,
  setAllEndpointsExpanded,
  useEndpointInRunner,
} from "./js/endpoints.js";
import { refreshFonts, wireFontEvents } from "./js/fonts.js";
import { populateSnippets, renderIntegration } from "./js/integration.js";
import { refreshQueue, setQueueAutoRefresh, wireQueueEvents } from "./js/queue.js";
import { refreshTokensAndSettings, wireSettingsEvents } from "./js/settings.js";
import { populateStudioControls, wireStudioEvents } from "./js/studio.js";
import { refreshWorkflows, wireWorkflowEvents } from "./js/workflows.js";

function panelFromUrlOrStorage() {
  const match = window.location.pathname.match(/^\/admin\/([a-z0-9_-]+)\/?$/i);
  if (match && PANEL_TITLES[match[1]]) {
    return match[1];
  }
  const saved = localStorage.getItem(PANEL_KEY);
  return saved && PANEL_TITLES[saved] ? saved : "overview";
}

function setSidebarRoutesOpen(open) {
  const routes = $("sidebar-routes");
  const toggle = $("sidebar-endpoints-toggle");
  if (!routes || !toggle) return;
  routes.classList.toggle("collapsed", !open);
  toggle.setAttribute("aria-expanded", String(open));
  toggle.textContent = open ? "▾" : "▸";
  localStorage.setItem(SIDEBAR_ENDPOINTS_KEY, String(open));
}

function renderOverviewRoutes() {
  const routes = ENDPOINTS.filter((endpoint) => endpoint.group !== "Admin session").slice(0, 7);
  const container = $("overview-routes");
  if (!container) return;
  container.innerHTML = routes
    .map(
      (endpoint) => `
        <button type="button" class="mini-route" data-goto-panel="endpoints" data-endpoint-path="${escapeHtml(
          endpoint.path
        )}">
          <span class="method-badge ${methodClass(endpoint.method)}">${endpoint.method}</span>
          <code>${escapeHtml(endpoint.path)}</code>
          <span class="mini-desc">${escapeHtml(endpoint.summary)}</span>
        </button>`
    )
    .join("");
}

function showLogin(message = "") {
  $("app-view").classList.add("hidden");
  $("login-view").classList.remove("hidden");
  const error = $("login-error");
  if (message) {
    error.textContent = message;
    error.classList.remove("hidden");
  } else {
    error.classList.add("hidden");
  }
  window.setTimeout(() => $("login-password")?.focus(), 60);
}

state.onUnauthorized = showLogin;

function renderLoginMode() {
  const mode = state.session?.login_mode || "open";
  const label = $("login-password-label");
  const hint = $("login-mode-hint");
  const input = $("login-password");

  if (mode === "admin_password") {
    label.innerHTML = "Admin password <code>ADMIN_PASSWORD</code>";
    input.placeholder = "Enter your admin password…";
    input.required = true;
    hint.textContent =
      "ADMIN_PASSWORD is configured. This password only unlocks the console; API requests use saved tokens or API_TOKEN.";
  } else if (mode === "api_token") {
    label.innerHTML = "API token <code>API_TOKEN</code> (fallback login)";
    input.placeholder = "Enter your API token…";
    input.required = true;
    hint.textContent =
      "ADMIN_PASSWORD is not set, so the console falls back to API_TOKEN for login. Set ADMIN_PASSWORD to separate the two credentials.";
  } else {
    label.innerHTML = "No password configured";
    input.placeholder = "Press sign in to continue";
    input.required = false;
    hint.textContent =
      "Neither ADMIN_PASSWORD nor API_TOKEN is set. This server is open for local development.";
  }
}

async function submitLogin(event) {
  event.preventDefault();
  const password = $("login-password").value;
  const error = $("login-error");
  error.classList.add("hidden");

  const res = await authFetch("/admin/login", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ password }),
  });
  const data = await res.json().catch(() => ({}));

  if (!res.ok) {
    error.textContent =
      data.detail === "invalid admin password"
        ? "Invalid password. Check ADMIN_PASSWORD (or API_TOKEN fallback) and try again."
        : data.detail || `Login failed (${res.status}).`;
    error.classList.remove("hidden");
    return;
  }

  const session = await fetchJson("/admin/session");
  state.session = session.data;
  $("login-password").value = "";
  showApp();
  showToast("Signed in.", "ok");
}

async function logout() {
  await authFetch("/admin/logout", { method: "POST" }).catch(() => null);
  state.session = { authenticated: false };
  state.apiToken = undefined;
  setQueueAutoRefresh(false);
  $("login-password").value = "";
  showLogin();
  renderLoginMode();
  showToast("Signed out.");
}

async function refreshHealth() {
  let health = null;
  let ok = false;
  try {
    const res = await authFetch("/health");
    health = await res.json().catch(() => ({}));
    ok = res.ok;
    state.health = { ok, status: res.status, ...health };
  } catch (error) {
    state.health = { ok: false, error: error.message };
  }

  const pill = $("health-pill");
  const dot = $("health-dot");
  const sidebarText = $("health-text");
  const banner = $("login-health-banner");
  const overview = $("ov-status");

  if (ok) {
    const provider = health?.provider || "configured";
    pill.textContent = `healthy · ${provider}`;
    pill.className = "pill ok";
    dot.className = "status-dot ok";
    sidebarText.textContent = `Online · ${provider}`;
    banner.textContent = `Server online · provider ${provider}`;
    if (overview) overview.textContent = "Online";
  } else {
    pill.textContent = `unavailable (${state.health.status || "error"})`;
    pill.className = "pill err";
    dot.className = "status-dot err";
    sidebarText.textContent = "Provider unavailable";
    banner.textContent = `Server unavailable · provider ${health?.provider || "unconfigured"}`;
    if (overview) overview.textContent = "Unavailable";
  }
}

function switchPanel(name, options = {}) {
  const panel = PANEL_TITLES[name] ? name : "overview";
  state.panel = panel;
  localStorage.setItem(PANEL_KEY, panel);

  if (!options.skipHistory) {
    const targetPath = panel === "overview" ? "/admin" : `/admin/${panel}`;
    if (window.location.pathname !== targetPath) {
      window.history.pushState({ panel }, "", targetPath);
    }
  }

  $$(".nav-item").forEach((button) => {
    button.classList.toggle("active", button.dataset.panel === panel);
  });
  $$(".panel").forEach((section) => {
    section.classList.toggle("active", section.id === `panel-${panel}`);
  });
  $("page-title").textContent = PANEL_TITLES[panel];
  $("sidebar").classList.remove("open");

  if (panel === "queue") {
    refreshQueue();
    setQueueAutoRefresh($("queue-auto-refresh")?.checked ?? true);
  } else {
    setQueueAutoRefresh(false);
  }
  if (panel === "workflows") {
    refreshWorkflows();
  }
  if (panel === "fonts") {
    refreshFonts();
  }
  if (panel === "settings") {
    refreshTokensAndSettings();
  }
  if (panel === "studio") {
    populateStudioControls();
  }
  if (!options.silent) window.scrollTo({ top: 0, behavior: "smooth" });
}

function showApp() {
  $("login-view").classList.add("hidden");
  $("app-view").classList.remove("hidden");
  $("server-origin-label").textContent = window.location.origin;
  $("logout-btn").classList.toggle("hidden", !state.session?.admin_auth_required);
  $("session-pill").textContent = state.session?.admin_auth_required
    ? "Admin session"
    : "Local mode";

  const collapsed = localStorage.getItem(SIDEBAR_COLLAPSE_KEY) === "true";
  $("sidebar")?.classList.toggle("collapsed", collapsed);
  const endpointsOpen = localStorage.getItem(SIDEBAR_ENDPOINTS_KEY) === "true";
  setSidebarRoutesOpen(endpointsOpen);

  populateStudioControls();
  populateSnippets();
  renderOverview(renderOverviewRoutes);
  refreshTokensAndSettings();
  renderIntegration();
  switchPanel(state.panel, { silent: true, skipHistory: true });
  refreshDiagnostics(() => renderOverview(renderOverviewRoutes));
}

async function init() {
  state.panel = panelFromUrlOrStorage();
  renderSidebarRoutes();
  renderEndpointList();
  await refreshHealth();

  try {
    const [info, session] = await Promise.all([
      fetchJson("/v2/info"),
      fetchJson("/admin/session"),
    ]);
    state.info = info.data;
    state.session = session.data;
  } catch {
    state.info = {};
    state.session = { authenticated: false };
  }

  renderLoginMode();
  if (state.session?.authenticated) {
    showApp();
  } else {
    showLogin();
  }
}

$("toggle-password-visibility")?.addEventListener("click", () => {
  const input = $("login-password");
  const hidden = input.type === "password";
  input.type = hidden ? "text" : "password";
  $("toggle-password-visibility").textContent = hidden ? "Hide" : "Show";
});

$("login-form")?.addEventListener("submit", submitLogin);
$("logout-btn")?.addEventListener("click", logout);

$$(".nav-item").forEach((button) => {
  button.addEventListener("click", () => switchPanel(button.dataset.panel));
});

$("sidebar-collapse-btn")?.addEventListener("click", () => {
  const sidebar = $("sidebar");
  const next = !sidebar.classList.contains("collapsed");
  sidebar.classList.toggle("collapsed", next);
  localStorage.setItem(SIDEBAR_COLLAPSE_KEY, String(next));
});

$("sidebar-endpoints-toggle")?.addEventListener("click", (event) => {
  event.stopPropagation();
  const routes = $("sidebar-routes");
  const next = routes?.classList.contains("collapsed");
  setSidebarRoutesOpen(Boolean(next));
});

$("endpoints-expand-all")?.addEventListener("click", () => setAllEndpointsExpanded(true));
$("endpoints-collapse-all")?.addEventListener("click", () => setAllEndpointsExpanded(false));

$("menu-btn")?.addEventListener("click", () => {
  $("sidebar").classList.toggle("open");
});

window.addEventListener("popstate", () => {
  switchPanel(panelFromUrlOrStorage(), { silent: true, skipHistory: true });
});

document.addEventListener("click", (event) => {
  const goto = event.target.closest("[data-goto-panel]");
  if (goto) {
    const panel = goto.dataset.gotoPanel;
    if (goto.dataset.endpointPath) {
      const endpoint = ENDPOINTS.find((item) => item.path === goto.dataset.endpointPath);
      if (endpoint) useEndpointInRunner(endpoint.method, endpoint.path);
    }
    switchPanel(panel);
    return;
  }
  const sidebarRoute = event.target.closest("[data-sidebar-endpoint]");
  if (sidebarRoute) {
    const [method, path] = sidebarRoute.dataset.sidebarEndpoint.split(" ");
    useEndpointInRunner(method, path);
    switchPanel("endpoints");
    return;
  }
  const use = event.target.closest("[data-use-endpoint]");
  if (use) {
    const [method, path] = use.dataset.useEndpoint.split(" ");
    useEndpointInRunner(method, path);
  }
});

$("explorer-form")?.addEventListener("submit", (event) => sendExplorerRequest(event, showLogin));
$("endpoint-filter")?.addEventListener("input", renderEndpointList);
$("refresh-diag-btn")?.addEventListener("click", () => {
  refreshHealth();
  refreshDiagnostics(() => renderOverview(renderOverviewRoutes));
});
$("copy-diag-btn")?.addEventListener("click", copyDiagnostics);

document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") $("sidebar").classList.remove("open");
});

document.addEventListener("click", async (event) => {
  const button = event.target.closest(".copy-btn");
  if (!button) return;
  const target = $(button.dataset.copyTarget);
  if (!target) return;
  const ok = await copyText(target.textContent);
  const previous = button.textContent;
  button.textContent = ok ? "Copied!" : "Copy failed";
  window.setTimeout(() => {
    button.textContent = previous;
  }, 1200);
  showToast(ok ? "Copied to clipboard." : "Copy failed.", ok ? "ok" : "err");
});

wireStudioEvents();
wireQueueEvents();
wireWorkflowEvents();
wireFontEvents();
wireSettingsEvents();

init();
