(() => {
  "use strict";

  const PANEL_KEY = "scanflow_admin_panel";
  const PANEL_TITLES = {
    overview: "Overview",
    studio: "Translation Studio",
    endpoints: "Endpoints",
    integration: "Frontend Integration",
    docs: "API Docs",
    diagnostics: "Diagnostics",
    settings: "Auth & Token",
  };

  const state = {
    info: null,
    session: null,
    health: null,
    panel: localStorage.getItem(PANEL_KEY) || "overview",
    beforeUrl: null,
    resultUrl: null,
    apiToken: undefined,
    toastTimer: null,
  };

  const $ = (id) => document.getElementById(id);
  const $$ = (selector) => Array.from(document.querySelectorAll(selector));

  /* ============================== ENDPOINTS ============================== */

  const ENDPOINTS = [
    {
      group: "Public",
      method: "GET",
      path: "/health",
      auth: "public",
      summary: "Readiness snapshot",
      description:
        "Reports whether the configured translator provider is ready. It never loads or downloads model weights, so models stay lazy.",
      params: [],
      returns: "200 with status, models, and provider; 503 when the provider is unconfigured.",
      example: (origin) => `curl -sS ${origin}/health`,
    },
    {
      group: "Public",
      method: "GET",
      path: "/v2/info",
      auth: "public",
      summary: "Runtime capabilities",
      description:
        "Returns supported languages, inpainting models, font presets, upload limits, CORS origins, and whether each auth layer is enabled. Useful for bootstrapping a frontend.",
      params: [],
      returns: "JSON describing languages, models, fonts, limits, and auth mode.",
      example: (origin) => `curl -sS ${origin}/v2/info`,
    },
    {
      group: "Translation",
      method: "POST",
      path: "/translate-image",
      auth: "token",
      summary: "Synchronous single Page",
      description:
        "Uploads one Page and waits for the translated PNG. Best for scripts and short Pages; the connection stays open until rendering finishes.",
      params: [
        ["file", "multipart", "yes", "Page image: PNG, JPEG, or WebP."],
        ["target_lang", "form", "yes", "Target language code, e.g. ar or en."],
        ["source_lang", "form", "no", "Omit to auto-detect; en, zh, ja on v1."],
        ["extra_context", "form", "no", "Translator hint; never rendered."],
        ["inpaint_model", "form", "no", "aot (default) or lama."],
        ["font_family", "form", "no", "auto or a preset/custom font family."],
      ],
      returns:
        "200 image/png with X-Detected-Source-Lang, X-Text-Block-Count, X-Inpaint-Model, and X-Font-Family.",
      example: (origin) => `curl -sS -D headers.txt -o translated.png \\
  -H "Authorization: Bearer $API_TOKEN" \\
  -F "file=@page.png;type=image/png" \\
  -F "target_lang=ar" \\
  ${origin}/translate-image`,
    },
    {
      group: "Async jobs",
      method: "POST",
      path: "/v2/jobs",
      auth: "token",
      summary: "Enqueue a Page job",
      description:
        "Validates and enqueues one Page on the bounded single-worker queue. Recommended for web apps because polling avoids long-lived HTTP connections.",
      params: [
        ["file", "multipart", "yes", "Page image."],
        ["target_lang", "form", "yes", "Target language code."],
        ["source_lang", "form", "no", "Optional source language; auto-detected."],
        ["ocr_retry", "form", "no", "Cross-engine OCR retry override."],
        ["glossary", "form", "no", "JSON object mapping source terms to translations."],
        ["inpaint_model", "form", "no", "aot or lama."],
        ["font_family", "form", "no", "auto or font family."],
      ],
      returns: "202 with job_id, status, status_url, and result_url; 503 when the queue is full.",
      example: (origin) => `curl -sS -X POST ${origin}/v2/jobs \\
  -H "Authorization: Bearer $API_TOKEN" \\
  -F "file=@page.png;type=image/png" \\
  -F "target_lang=ar"`,
    },
    {
      group: "Async jobs",
      method: "GET",
      path: "/v2/jobs/{job_id}",
      auth: "token",
      summary: "Poll job status",
      description:
        "Returns the current status (queued, running, completed, failed, cancelled), pipeline stage, timestamps, error, and result_url.",
      params: [["job_id", "path", "yes", "Identifier returned by POST /v2/jobs."]],
      returns: "Job status JSON; 404 when the job is unknown or expired.",
      example: (origin) => `curl -sS -H "Authorization: Bearer $API_TOKEN" \\
  ${origin}/v2/jobs/JOB_ID`,
    },
    {
      group: "Async jobs",
      method: "GET",
      path: "/v2/jobs/{job_id}/result",
      auth: "token",
      summary: "Download job PNG",
      description:
        "Downloads the finished Page as image/png. Returns 409 until the job is complete, then the pipeline failure code if it failed.",
      params: [["job_id", "path", "yes", "Identifier returned by POST /v2/jobs."]],
      returns: "200 image/png with translation metadata headers.",
      example: (origin) => `curl -sS -o translated.png \\
  -H "Authorization: Bearer $API_TOKEN" \\
  ${origin}/v2/jobs/JOB_ID/result`,
    },
    {
      group: "Async jobs",
      method: "DELETE",
      path: "/v2/jobs/{job_id}",
      auth: "token",
      summary: "Cancel or delete a job",
      description: "Cancels a queued/running job or removes a finished job record.",
      params: [["job_id", "path", "yes", "Identifier returned by POST /v2/jobs."]],
      returns: "JSON with job_id and the resulting status.",
      example: (origin) => `curl -sS -X DELETE \\
  -H "Authorization: Bearer $API_TOKEN" \\
  ${origin}/v2/jobs/JOB_ID`,
    },
    {
      group: "Batches",
      method: "POST",
      path: "/v2/batches",
      auth: "token",
      summary: "Enqueue a chapter batch",
      description:
        "Translates multiple Pages sequentially or a whole .zip/.cbz archive. Returns 202 and processes one Page at a time to keep memory bounded.",
      params: [
        ["files", "multipart", "one of", "Multiple Page images (mutually exclusive with archive)."],
        ["archive", "multipart", "one of", "One .zip or .cbz chapter archive."],
        ["target_lang", "form", "yes", "Target language for every Page."],
        ["source_lang", "form", "no", "Source language; auto-detected per Page."],
        ["fail_fast", "form", "no", "Stop on the first Page error."],
        ["output_format", "form", "no", "zip (default) or cbz."],
        ["extra_context", "form", "no", "Shared chapter context hint."],
        ["glossary", "form", "no", "JSON term mapping shared across Pages."],
      ],
      returns: "202 with batch_id, total_pages, status_url, and result_url.",
      example: (origin) => `curl -sS -X POST ${origin}/v2/batches \\
  -H "Authorization: Bearer $API_TOKEN" \\
  -F "archive=@chapter.cbz" \\
  -F "target_lang=ar" \\
  -F "output_format=cbz"`,
    },
    {
      group: "Batches",
      method: "GET",
      path: "/v2/batches/{batch_id}",
      auth: "token",
      summary: "Poll batch progress",
      description:
        "Returns batch status, completed/failed Page counts, timestamps, and per-Page status entries.",
      params: [["batch_id", "path", "yes", "Identifier returned by POST /v2/batches."]],
      returns: "Batch progress JSON with a pages array; 404 when unknown or expired.",
      example: (origin) => `curl -sS -H "Authorization: Bearer $API_TOKEN" \\
  ${origin}/v2/batches/BATCH_ID`,
    },
    {
      group: "Batches",
      method: "GET",
      path: "/v2/batches/{batch_id}/result",
      auth: "token",
      summary: "Download translated archive",
      description:
        "Downloads the translated .zip/.cbz archive, including manifest.json. Returns 409 while the batch is still running.",
      params: [["batch_id", "path", "yes", "Identifier returned by POST /v2/batches."]],
      returns:
        "200 application/zip with Content-Disposition, X-Completed-Pages, and X-Failed-Pages.",
      example: (origin) => `curl -sS -OJ \\
  -H "Authorization: Bearer $API_TOKEN" \\
  ${origin}/v2/batches/BATCH_ID/result`,
    },
    {
      group: "Batches",
      method: "DELETE",
      path: "/v2/batches/{batch_id}",
      auth: "token",
      summary: "Cancel or delete a batch",
      description: "Cancels a queued/running batch or removes a finished batch record.",
      params: [["batch_id", "path", "yes", "Identifier returned by POST /v2/batches."]],
      returns: "JSON with batch_id and the resulting status.",
      example: (origin) => `curl -sS -X DELETE \\
  -H "Authorization: Bearer $API_TOKEN" \\
  ${origin}/v2/batches/BATCH_ID`,
    },
    {
      group: "Admin session",
      method: "POST",
      path: "/admin/login",
      auth: "admin",
      summary: "Create an admin session",
      description:
        "Verifies ADMIN_PASSWORD (or API_TOKEN as a fallback when ADMIN_PASSWORD is unset) and sets a signed HttpOnly session cookie for this console.",
      params: [["password", "json", "yes", "The configured admin password."]],
      returns: "JSON with authenticated: true and a Set-Cookie session.",
      example: (origin) => `curl -sS -c cookies.txt -X POST \\
  -H "Content-Type: application/json" \\
  -d '{"password":"$ADMIN_PASSWORD"}' \\
  ${origin}/admin/login`,
    },
    {
      group: "Admin session",
      method: "GET",
      path: "/admin/session",
      auth: "admin",
      summary: "Inspect login state",
      description:
        "Public endpoint used by the login screen to report which login mode is active and whether the current cookie is valid.",
      params: [],
      returns: "authenticated, login_mode, admin_auth_required, api_token_required, and session TTL.",
      example: (origin) => `curl -sS ${origin}/admin/session`,
    },
    {
      group: "Admin session",
      method: "POST",
      path: "/admin/logout",
      auth: "admin",
      summary: "Clear the admin session",
      description: "Deletes the admin session cookie.",
      params: [],
      returns: "JSON with authenticated: false.",
      example: (origin) => `curl -sS -X POST ${origin}/admin/logout`,
    },
    {
      group: "Admin session",
      method: "GET",
      path: "/admin/api-token",
      auth: "admin",
      summary: "Reveal the request token",
      description:
        "Returns the configured API_TOKEN to an authenticated admin session. The UI only calls this when you click Reveal.",
      params: [],
      returns: "configured and api_token (null when API auth is disabled).",
      example: (origin) => `curl -sS -b cookies.txt ${origin}/admin/api-token`,
    },
  ];

  /* =============================== HELPERS ============================== */

  function escapeHtml(value) {
    return String(value ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function formatBytes(bytes) {
    if (!Number.isFinite(bytes) || bytes <= 0) return "—";
    const units = ["B", "KiB", "MiB", "GiB"];
    let value = bytes;
    let index = 0;
    while (value >= 1024 && index < units.length - 1) {
      value /= 1024;
      index += 1;
    }
    return `${value % 1 === 0 ? value : value.toFixed(1)} ${units[index]}`;
  }

  function formatDuration(seconds) {
    if (!Number.isFinite(seconds) || seconds <= 0) return "—";
    if (seconds >= 3600) {
      const hours = seconds / 3600;
      return `${hours % 1 === 0 ? hours : hours.toFixed(1)} h`;
    }
    if (seconds >= 60) return `${Math.round(seconds / 60)} min`;
    return `${Math.round(seconds)} s`;
  }

  function methodClass(method) {
    return `method-${String(method).toLowerCase()}`;
  }

  function authLabel(auth) {
    if (auth === "public") return "public";
    if (auth === "token") return "API token";
    if (auth === "admin") return "admin session";
    return auth;
  }

  function showToast(message, kind = "") {
    const toast = $("toast");
    toast.textContent = message;
    toast.className = `toast ${kind}`.trim();
    window.clearTimeout(state.toastTimer);
    state.toastTimer = window.setTimeout(() => toast.classList.add("hidden"), 3200);
  }

  async function copyText(text) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      const area = document.createElement("textarea");
      area.value = text;
      area.style.position = "fixed";
      area.style.opacity = "0";
      document.body.appendChild(area);
      area.select();
      let ok = false;
      try {
        ok = document.execCommand("copy");
      } catch {
        ok = false;
      }
      document.body.removeChild(area);
      return ok;
    }
  }

  function authFetch(path, options = {}) {
    return fetch(path, { credentials: "same-origin", ...options });
  }

  async function fetchJson(path, options = {}) {
    const res = await authFetch(path, options);
    const data = await res.json().catch(() => ({}));
    return { res, data };
  }

  function handleUnauthorized(res) {
    if (res.status === 401) {
      showLogin("Your admin session expired or is invalid. Sign in again.");
      return true;
    }
    return false;
  }

  /* ================================ LOGIN =============================== */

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
    window.setTimeout(() => $("login-password").focus(), 60);
  }

  function showApp() {
    $("login-view").classList.add("hidden");
    $("app-view").classList.remove("hidden");
    $("server-origin-label").textContent = window.location.origin;
    $("logout-btn").classList.toggle("hidden", !state.session?.admin_auth_required);
    $("session-pill").textContent = state.session?.admin_auth_required
      ? "Admin session"
      : "Local mode";
    populateControls();
    populateSnippets();
    renderOverview();
    renderSettings();
    renderIntegration();
    switchPanel(state.panel, { silent: true });
    refreshDiagnostics();
  }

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
        "ADMIN_PASSWORD is configured. This password only unlocks the console; API requests use API_TOKEN.";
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
          ? "Invalid password. Check ADMIN_PASSWORD (or API_TOKEN when it is used as fallback) and try again."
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
    $("login-password").value = "";
    showLogin();
    renderLoginMode();
    showToast("Signed out.");
  }

  /* ================================ HEALTH ============================== */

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
      banner.textContent = `Server online · provider ${provider} · models lazy-loaded`;
      if (overview) overview.textContent = "Online";
    } else {
      pill.textContent = `unavailable (${state.health.status || "error"})`;
      pill.className = "pill err";
      dot.className = "status-dot err";
      sidebarText.textContent = "Provider unavailable";
      banner.textContent = `Server unavailable · provider ${
        health?.provider || "unconfigured"
      }`;
      if (overview) overview.textContent = "Unavailable";
    }
  }

  /* =============================== OVERVIEW ============================= */

  function renderOverview() {
    const info = state.info || {};
    const mode = state.session?.login_mode || info.admin_login_mode || "open";

    $("ov-provider").textContent = (info.provider || "—")
      .split(".")
      .pop() || "—";
    $("ov-api-token").textContent = info.api_token_required ? "Required" : "Open";
    $("ov-api-token").className = info.api_token_required ? "pill ok" : "pill warn";
    $("ov-auth-mode").textContent =
      mode === "admin_password" ? "ADMIN_PASSWORD" : mode === "api_token" ? "API_TOKEN fallback" : "Open";
    $("ov-auth-mode").className = mode === "open" ? "pill warn" : "pill ok";
    $("ov-session-ttl").textContent = `session ${formatDuration(
      state.session?.session_ttl_seconds || info.admin_session_ttl_seconds
    )}`;
    $("ov-version").textContent = `v${info.version || "0.1.0"}`;
    $("ov-origin").textContent = window.location.origin;
    $("ov-max-upload").textContent = formatBytes(info.max_upload_bytes);

    const routes = ENDPOINTS.filter((endpoint) => endpoint.group !== "Admin session").slice(0, 7);
    const container = $("overview-routes");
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

  /* ================================ STUDIO ============================== */

  function populateControls() {
    const info = state.info;
    if (!info) return;

    const inpaintSelect = $("inpaint-model-select");
    inpaintSelect.innerHTML = "";
    for (const model of info.inpaint_models || ["aot", "lama"]) {
      const option = document.createElement("option");
      option.value = model;
      option.textContent =
        model === "aot" ? "aot · compact ~23 MB" : `${model} · high-detail`;
      if (model === info.default_inpaint_model) option.selected = true;
      inpaintSelect.appendChild(option);
    }

    const fontSelect = $("font-preset-select");
    fontSelect.innerHTML = "";
    const autoOption = document.createElement("option");
    autoOption.value = "auto";
    autoOption.textContent = "auto (match target language)";
    fontSelect.appendChild(autoOption);
    for (const preset of info.font_presets || []) {
      const option = document.createElement("option");
      option.value = preset.family;
      option.textContent = `${preset.family} (${(preset.scripts || []).join(", ")})`;
      fontSelect.appendChild(option);
    }

    updateModeControls();
  }

  function updateModeControls() {
    const info = state.info || {};
    const mode = $("mode-select").value;
    const isV2 = mode !== "sync";
    const isBatch = mode === "batch";

    const sources = isV2
      ? info.v2_source_languages || ["en", "zh", "ja", "ko", "ru", "fr", "de", "es"]
      : info.v1_source_languages || ["en", "zh", "ja"];
    const targets = isV2
      ? info.v2_target_languages || ["en", "ar", "zh", "ja", "ko", "ru", "fr", "de", "es"]
      : info.v1_target_languages || ["en", "ar"];

    const sourceSelect = $("source-lang-select");
    const previousSource = sourceSelect.value;
    sourceSelect.innerHTML = '<option value="">Auto-detect (OSD Script)</option>';
    for (const lang of sources) {
      const option = document.createElement("option");
      option.value = lang;
      option.textContent = lang;
      if (lang === previousSource) option.selected = true;
      sourceSelect.appendChild(option);
    }

    const targetSelect = $("target-lang-select");
    const previousTarget = targetSelect.value || "en";
    targetSelect.innerHTML = "";
    for (const lang of targets) {
      const option = document.createElement("option");
      option.value = lang;
      option.textContent = lang;
      if (lang === previousTarget) option.selected = true;
      targetSelect.appendChild(option);
    }

    $("v2-extra-options").classList.toggle("hidden", !isV2);
    $("glossary-wrap").classList.toggle("hidden", !isV2);
    $("batch-only-options").classList.toggle("hidden", !isBatch);

    const fileInput = $("file-input");
    if (isBatch) {
      $("file-label").textContent = "Page images (multi-select) or one .zip / .cbz archive";
      fileInput.multiple = true;
      fileInput.accept = "image/png,image/jpeg,image/webp,.zip,.cbz,application/zip";
    } else {
      $("file-label").textContent = "Page image (PNG / JPEG / WebP)";
      fileInput.multiple = false;
      fileInput.accept = "image/png,image/jpeg,image/webp";
    }
  }

  function clearResultPreview() {
    if (state.resultUrl) {
      URL.revokeObjectURL(state.resultUrl);
      state.resultUrl = null;
    }
    $("preview-after").classList.add("hidden");
    $("preview-after-empty").classList.remove("hidden");
    $("download-result-btn").classList.add("hidden");
    $("result-meta").classList.add("hidden");
    $("batch-log").classList.add("hidden");
  }

  function showStudioError(message) {
    const box = $("studio-error");
    box.textContent = message;
    box.classList.remove("hidden");
  }

  function renderChips(entries) {
    const container = $("result-meta");
    container.innerHTML = "";
    for (const [key, value] of entries) {
      if (value === null || value === undefined || value === "") continue;
      const chip = document.createElement("span");
      chip.className = "chip";
      chip.textContent = `${key}: ${value}`;
      container.appendChild(chip);
    }
    container.classList.toggle("hidden", container.children.length === 0);
  }

  function appendCommonFields(form) {
    const source = $("source-lang-select").value;
    const target = $("target-lang-select").value;
    const inpaint = $("inpaint-model-select").value;
    const customFont = $("custom-font-input").value.trim();
    const presetFont = $("font-preset-select").value;
    const fontFamily = customFont || presetFont;
    const extra = $("extra-context-input").value.trim();

    form.append("target_lang", target);
    if (source) form.append("source_lang", source);
    if (inpaint) form.append("inpaint_model", inpaint);
    if (fontFamily) form.append("font_family", fontFamily);
    if (extra) form.append("extra_context", extra);
  }

  async function pollUntilDone(url, onTick) {
    while (true) {
      const res = await authFetch(url);
      if (handleUnauthorized(res)) throw new Error("Session expired.");
      if (!res.ok) {
        const error = await res.json().catch(() => ({}));
        throw new Error(error.detail || `Polling failed (${res.status})`);
      }
      const body = await res.json();
      onTick(body);
      if (["completed", "partial_failure", "failed", "cancelled"].includes(body.status)) {
        return body;
      }
      await new Promise((resolve) => setTimeout(resolve, 1200));
    }
  }

  function showResultBlob(blob, filename) {
    state.resultUrl = URL.createObjectURL(blob);
    $("preview-after").src = state.resultUrl;
    $("preview-after").classList.remove("hidden");
    $("preview-after-empty").classList.add("hidden");
    const download = $("download-result-btn");
    download.href = state.resultUrl;
    download.download = filename;
    download.classList.remove("hidden");
  }

  async function runTranslation(event) {
    event.preventDefault();
    $("studio-error").classList.add("hidden");
    clearResultPreview();

    const files = Array.from($("file-input").files || []);
    if (!files.length) {
      showStudioError("Please select an image or archive first.");
      return;
    }

    const mode = $("mode-select").value;
    const runButton = $("run-btn");
    const status = $("run-status");
    runButton.disabled = true;
    status.textContent = "Submitting…";

    try {
      const form = new FormData();
      appendCommonFields(form);

      if (mode === "sync") {
        form.append("file", files[0]);
        status.textContent = "Running pipeline synchronously…";
        const res = await authFetch("/translate-image", { method: "POST", body: form });
        if (handleUnauthorized(res)) throw new Error("Session expired.");
        if (!res.ok) {
          const error = await res.json().catch(() => ({}));
          throw new Error(error.detail || `HTTP ${res.status}`);
        }
        showResultBlob(await res.blob(), "translated.png");
        renderChips([
          ["X-Detected-Source-Lang", res.headers.get("X-Detected-Source-Lang")],
          ["X-Text-Block-Count", res.headers.get("X-Text-Block-Count")],
          ["X-Inpaint-Model", res.headers.get("X-Inpaint-Model")],
          ["X-Font-Family", res.headers.get("X-Font-Family")],
        ]);
        status.textContent = "Done.";
        return;
      }

      if ($("ocr-retry-checkbox").checked) form.append("ocr_retry", "true");
      const glossary = $("glossary-input").value.trim();
      if (glossary) form.append("glossary", glossary);

      if (mode === "async") {
        form.append("file", files[0]);
        const submit = await authFetch("/v2/jobs", { method: "POST", body: form });
        if (handleUnauthorized(submit)) throw new Error("Session expired.");
        if (!submit.ok) {
          const error = await submit.json().catch(() => ({}));
          throw new Error(error.detail || `HTTP ${submit.status}`);
        }
        const { job_id, status_url, result_url } = await submit.json();
        status.textContent = `Queued job ${job_id}…`;
        const finalJob = await pollUntilDone(status_url, (body) => {
          status.textContent = `Job ${body.status} (${body.stage})…`;
        });
        if (finalJob.status !== "completed") {
          throw new Error(finalJob.error || `Job ended with ${finalJob.status}`);
        }
        const result = await authFetch(result_url);
        if (!result.ok) throw new Error(`Result fetch failed (${result.status})`);
        showResultBlob(await result.blob(), "translated.png");
        renderChips([
          ["job_id", job_id],
          ["X-Detected-Source-Lang", result.headers.get("X-Detected-Source-Lang")],
          ["X-Text-Block-Count", result.headers.get("X-Text-Block-Count")],
          ["X-Inpaint-Model", result.headers.get("X-Inpaint-Model")],
          ["X-Font-Family", result.headers.get("X-Font-Family")],
        ]);
        status.textContent = "Completed.";
        return;
      }

      const isArchive = files.length === 1 && /\.(zip|cbz)$/i.test(files[0].name || "");
      if (isArchive) {
        form.append("archive", files[0]);
      } else {
        for (const file of files) form.append("files", file);
      }
      const format = $("batch-format-select").value;
      form.append("output_format", format);
      if ($("fail-fast-checkbox").checked) form.append("fail_fast", "true");

      const submit = await authFetch("/v2/batches", { method: "POST", body: form });
      if (handleUnauthorized(submit)) throw new Error("Session expired.");
      if (!submit.ok) {
        const error = await submit.json().catch(() => ({}));
        throw new Error(error.detail || `HTTP ${submit.status}`);
      }
      const { batch_id, status_url, result_url } = await submit.json();
      const log = $("batch-log");
      log.classList.remove("hidden");
      const finalBatch = await pollUntilDone(status_url, (body) => {
        status.textContent = `Batch ${body.status}: ${body.completed_pages}/${body.total_pages} done`;
        log.textContent = JSON.stringify(body, null, 2);
      });
      if (!["completed", "partial_failure"].includes(finalBatch.status)) {
        throw new Error(finalBatch.error || `Batch ended with ${finalBatch.status}`);
      }
      const result = await authFetch(result_url);
      if (!result.ok) throw new Error(`Archive download failed (${result.status})`);
      showResultBlob(await result.blob(), `translated.${format}`);
      renderChips([
        ["batch_id", batch_id],
        ["status", finalBatch.status],
        ["X-Completed-Pages", result.headers.get("X-Completed-Pages")],
        ["X-Failed-Pages", result.headers.get("X-Failed-Pages")],
      ]);
      status.textContent = `Archive ready (${finalBatch.status}).`;
    } catch (error) {
      status.textContent = "";
      showStudioError(error.message);
    } finally {
      runButton.disabled = false;
    }
  }

  /* ============================== ENDPOINTS ============================= */

  function renderSidebarRoutes() {
    const container = $("sidebar-routes");
    if (!container) return;
    const routes = ENDPOINTS.filter((endpoint) => endpoint.auth !== "admin").slice(0, 7);
    container.innerHTML = routes
      .map(
        (endpoint) => `
          <button type="button" class="sidebar-route" data-sidebar-endpoint="${escapeHtml(
            endpoint.method
          )} ${escapeHtml(endpoint.path)}" title="${escapeHtml(endpoint.path)}">
            <span class="method-badge ${methodClass(endpoint.method)}">${endpoint.method}</span>
            <code>${escapeHtml(endpoint.path.replace(/^\/v2\//, ""))}</code>
          </button>`
      )
      .join("");
  }

  function renderEndpointList() {
    const filter = ($("endpoint-filter").value || "").trim().toLowerCase();
    const origin = window.location.origin;
    const groups = new Map();

    for (const endpoint of ENDPOINTS) {
      const haystack = `${endpoint.method} ${endpoint.path} ${endpoint.summary} ${endpoint.group}`.toLowerCase();
      if (filter && !haystack.includes(filter)) continue;
      if (!groups.has(endpoint.group)) groups.set(endpoint.group, []);
      groups.get(endpoint.group).push(endpoint);
    }

    const container = $("endpoint-list");
    if (!groups.size) {
      container.innerHTML = '<p class="muted small">No endpoints match that filter.</p>';
      return;
    }

    container.innerHTML = Array.from(groups.entries())
      .map(
        ([group, endpoints]) => `
          <div class="endpoint-group">
            <div class="endpoint-group-title">${escapeHtml(group)}</div>
            ${endpoints
              .map(
                (endpoint) => `
                <details class="endpoint-card">
                  <summary>
                    <span class="method-badge ${methodClass(endpoint.method)}">${endpoint.method}</span>
                    <span class="endpoint-path">${escapeHtml(endpoint.path)}</span>
                    <span class="auth-tag ${endpoint.auth === "token" ? "token" : ""} ${endpoint.auth === "admin" ? "admin" : ""}">${escapeHtml(authLabel(endpoint.auth))}</span>
                    <span class="endpoint-summary">${escapeHtml(endpoint.summary)}</span>
                  </summary>
                  <div class="endpoint-body">
                    <p>${escapeHtml(endpoint.description)}</p>
                    ${
                      endpoint.params.length
                        ? `<table class="param-table">
                            <thead><tr><th>Field</th><th>In</th><th>Required</th><th>Description</th></tr></thead>
                            <tbody>${endpoint.params
                              .map(
                                ([name, location, required, description]) =>
                                  `<tr><td><code>${escapeHtml(name)}</code></td><td>${escapeHtml(location)}</td><td>${escapeHtml(required)}</td><td>${escapeHtml(description)}</td></tr>`
                              )
                              .join("")}</tbody>
                          </table>`
                        : ""
                    }
                    <p><strong>Returns:</strong> ${escapeHtml(endpoint.returns)}</p>
                    <div class="card-header-row">
                      <span class="muted small">Example</span>
                      <button type="button" class="btn-secondary btn-sm" data-use-endpoint="${escapeHtml(endpoint.method)} ${escapeHtml(endpoint.path)}">Use in runner</button>
                    </div>
                    <pre class="code-box">${escapeHtml(endpoint.example(origin))}</pre>
                  </div>
                </details>`
              )
              .join("")}
          </div>`
      )
      .join("");
  }

  function useEndpointInRunner(method, path) {
    $("explorer-method").value = method;
    $("explorer-path").value = path;
    $("explorer-body").value = method === "GET" || method === "DELETE" ? "" : "";
    $("explorer-response").textContent = `Ready: ${method} ${path}`;
    $("explorer-path").scrollIntoView({ behavior: "smooth", block: "center" });
    $("explorer-path").focus();
  }

  async function sendExplorerRequest(event) {
    event.preventDefault();
    const method = $("explorer-method").value;
    const path = $("explorer-path").value.trim();
    const bodyText = $("explorer-body").value.trim();
    const output = $("explorer-response");
    const button = $("explorer-send-btn");
    if (!path.startsWith("/")) {
      output.textContent = "Path must start with /.";
      return;
    }

    const options = { method, credentials: "same-origin", headers: {} };
    if (method !== "GET" && method !== "DELETE" && bodyText) {
      try {
        JSON.parse(bodyText);
      } catch {
        output.textContent = "JSON body is not valid JSON.";
        return;
      }
      options.headers["Content-Type"] = "application/json";
      options.body = bodyText;
    }

    button.disabled = true;
    output.textContent = "Sending…";
    try {
      const res = await fetch(path, options);
      if (res.status === 401) {
        showLogin("Your admin session expired. Sign in again.");
        output.textContent = "401 — admin session expired.";
        return;
      }
      const contentType = res.headers.get("content-type") || "";
      const headerLines = [
        `HTTP ${res.status} ${res.statusText}`,
        `content-type: ${contentType || "(none)"}`,
        `content-length: ${res.headers.get("content-length") || "(streamed)"}`,
      ];
      for (const name of [
        "X-Detected-Source-Lang",
        "X-Text-Block-Count",
        "X-Inpaint-Model",
        "X-Font-Family",
        "X-Completed-Pages",
        "X-Failed-Pages",
      ]) {
        const value = res.headers.get(name);
        if (value !== null) headerLines.push(`${name}: ${value}`);
      }

      let body;
      if (contentType.includes("application/json")) {
        const data = await res.json().catch(() => null);
        body = JSON.stringify(data, null, 2);
      } else if (contentType.startsWith("image/") || contentType.includes("zip")) {
        const blob = await res.blob();
        body = `[binary ${contentType} · ${formatBytes(blob.size)}]`;
      } else {
        body = await res.text();
      }
      output.textContent = `${headerLines.join("\n")}\n\n${body}`;
    } catch (error) {
      output.textContent = `Request failed: ${error.message}`;
    } finally {
      button.disabled = false;
    }
  }

  /* ============================= INTEGRATION ============================ */

  function populateSnippets() {
    const base = window.location.origin;
    const tokenHint = state.info?.api_token_required ? "YOUR_API_TOKEN" : "OPTIONAL_TOKEN";
    const hasToken = state.info?.api_token_required;

    $("snippet-env").textContent = `# .env
ADMIN_PASSWORD=replace-with-a-strong-admin-password
API_TOKEN=replace-with-a-strong-api-token
ADMIN_SESSION_TTL_SECONDS=43200
CORS_ALLOW_ORIGINS=https://your-frontend.example

# The admin password only unlocks /admin.
# API clients and your frontend backend send API_TOKEN.`;

    $("snippet-node").textContent = `// Backend route (Node 18+ / Next.js Route Handler)
// Keep API_TOKEN on the server. Never expose it in browser JS.
import fs from "node:fs/promises";
import path from "node:path";

const BASE = "${base}";
const TOKEN = process.env.SCANFLOW_API_TOKEN; // your API_TOKEN

export async function translatePage(inputPath, outPath) {
  const form = new FormData();
  form.append("file", new Blob([await fs.readFile(inputPath)]), path.basename(inputPath));
  form.append("source_lang", "zh");
  form.append("target_lang", "ar");
  form.append("inpaint_model", "aot");
  form.append("font_family", "Noto Naskh Arabic");

  const submit = await fetch(\`\${BASE}/v2/jobs\`, {
    method: "POST",
    headers: { Authorization: \`Bearer \${TOKEN}\` },
    body: form,
  });
  if (!submit.ok) throw new Error(await submit.text());
  const { job_id } = await submit.json();

  let status;
  do {
    await new Promise((resolve) => setTimeout(resolve, 1500));
    const res = await fetch(\`\${BASE}/v2/jobs/\${job_id}\`, {
      headers: { Authorization: \`Bearer \${TOKEN}\` },
    });
    status = await res.json();
  } while (status.status === "queued" || status.status === "running");

  if (status.status !== "completed") throw new Error(status.error || status.status);

  const png = await fetch(\`\${BASE}/v2/jobs/\${job_id}/result\`, {
    headers: { Authorization: \`Bearer \${TOKEN}\` },
  });
  await fs.mkdir(path.dirname(outPath), { recursive: true });
  await fs.writeFile(outPath, Buffer.from(await png.arrayBuffer()));

  await fetch(\`\${BASE}/v2/jobs/\${job_id}\`, {
    method: "DELETE",
    headers: { Authorization: \`Bearer \${TOKEN}\` },
  });
}`;

    $("snippet-fetch").textContent = `// Direct browser call. Only do this when the browser is allowed to hold
// the API token (trusted/internal app) and CORS_ALLOW_ORIGINS includes this origin.
const form = new FormData();
form.append("file", fileInput.files[0]);
form.append("source_lang", "zh");
form.append("target_lang", "ar");
form.append("inpaint_model", "aot");
form.append("font_family", "Noto Naskh Arabic");

const res = await fetch("${base}/translate-image", {
  method: "POST",
  headers: { Authorization: "Bearer ${tokenHint}" },
  body: form,
});
if (!res.ok) throw new Error(await res.text());

console.log("source:", res.headers.get("X-Detected-Source-Lang"));
console.log("blocks:", res.headers.get("X-Text-Block-Count"));
imgEl.src = URL.createObjectURL(await res.blob());`;

    $("snippet-python").textContent = `from pathlib import Path
import httpx

BASE = "${base}"
TOKEN = "${tokenHint}"  # set from your environment

with Path("page.png").open("rb") as page:
    res = httpx.post(
        f"{BASE}/translate-image",
        headers={"Authorization": f"Bearer {TOKEN}"},
        files={"file": ("page.png", page, "image/png")},
        data={"source_lang": "zh", "target_lang": "ar", "inpaint_model": "aot"},
        timeout=180.0,
    )

res.raise_for_status()
Path("translated.png").write_bytes(res.content)
print("source:", res.headers.get("X-Detected-Source-Lang"))
print("blocks:", res.headers.get("X-Text-Block-Count"))`;

    $("snippet-curl").textContent = `curl -sS -D headers.txt -o translated.png \\
  -H "Authorization: Bearer ${tokenHint}" \\
  -F "file=@page.png;type=image/png" \\
  -F "source_lang=zh" \\
  -F "target_lang=ar" \\
  -F "inpaint_model=aot" \\
  -F "font_family=Noto Naskh Arabic" \\
  ${base}/translate-image`;

    if (!hasToken) {
      $("snippet-curl").textContent = $("snippet-curl").textContent.replace(
        '  -H "Authorization: Bearer OPTIONAL_TOKEN" \\\n',
        ""
      );
    }
  }

  function renderIntegration() {
    const info = state.info || {};
    const mode = state.session?.login_mode || info.admin_login_mode || "open";
    $("integration-base").textContent = window.location.origin;
    $("integration-admin-mode").textContent =
      mode === "admin_password" ? "ADMIN_PASSWORD" : mode === "api_token" ? "API_TOKEN fallback" : "Open";
    $("integration-token-mode").textContent = info.api_token_required ? "API_TOKEN required" : "Open (no token)";
    $("integration-max-upload").textContent = formatBytes(info.max_upload_bytes);
    $("integration-max-batch").textContent = `${info.max_batch_pages || "—"} Pages / ${formatBytes(
      info.max_batch_bytes
    )}`;
    $("integration-provider").textContent = (info.provider || "—").split(".").pop() || "—";
    const cors = info.cors_allow_origins || [];
    $("integration-cors").textContent = cors.length ? cors.join(", ") : "disabled";
    $("integration-cors").className = cors.includes("*") ? "pill warn" : "pill ok";
  }

  /* ============================== SETTINGS ============================== */

  function renderSettings() {
    const info = state.info || {};
    const mode = state.session?.login_mode || info.admin_login_mode || "open";
    $("admin-mode-status").textContent =
      mode === "admin_password" ? "ADMIN_PASSWORD" : mode === "api_token" ? "API_TOKEN fallback" : "Open (no password)";
    $("session-ttl").textContent = formatDuration(
      state.session?.session_ttl_seconds || info.admin_session_ttl_seconds
    );
    $("token-status").textContent = info.api_token_required
      ? "API requests require a token"
      : "API requests are open";
    $("token-status").className = info.api_token_required ? "pill ok" : "pill warn";
    if (!$("api-token-value").dataset.revealed) {
      $("api-token-value").value = info.api_token_required
        ? "•••••••••••••••••••• (hidden)"
        : "(no API_TOKEN configured)";
    }
  }

  async function revealApiToken() {
    const input = $("api-token-value");
    const button = $("reveal-token-btn");
    if (input.dataset.revealed === "true") {
      input.type = "password";
      input.value = state.info?.api_token_required
        ? "•••••••••••••••••••• (hidden)"
        : "(no API_TOKEN configured)";
      input.dataset.revealed = "false";
      button.textContent = "Reveal";
      return;
    }

    if (state.apiToken === undefined) {
      const { res, data } = await fetchJson("/admin/api-token");
      if (handleUnauthorized(res)) return;
      if (!res.ok) {
        showToast("Could not load the API token.", "err");
        return;
      }
      state.apiToken = data.api_token;
    }
    input.type = "text";
    input.value = state.apiToken || "(no API_TOKEN configured)";
    input.dataset.revealed = "true";
    button.textContent = "Hide";
  }

  async function copyApiToken() {
    if (state.apiToken === undefined) {
      const { res, data } = await fetchJson("/admin/api-token");
      if (handleUnauthorized(res)) return;
      if (!res.ok) {
        showToast("Could not load the API token.", "err");
        return;
      }
      state.apiToken = data.api_token;
    }
    if (!state.apiToken) {
      showToast("No API_TOKEN is configured on this server.");
      return;
    }
    const ok = await copyText(state.apiToken);
    showToast(ok ? "API token copied." : "Copy failed.", ok ? "ok" : "err");
  }

  function generateApiToken() {
    const bytes = new Uint8Array(24);
    crypto.getRandomValues(bytes);
    const token = Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
    state.apiToken = token;
    const input = $("api-token-value");
    input.type = "text";
    input.value = token;
    input.dataset.revealed = "true";
    $("reveal-token-btn").textContent = "Hide";
    $("generate-token-note").textContent =
      "Generated locally. Add API_TOKEN=<this value> to .env and restart the server, then update your frontend.";
    copyText(token).then((ok) => {
      showToast(ok ? "New token generated and copied. Add it to .env." : "New token generated.", "ok");
    });
  }

  async function verifyToken() {
    const candidate = $("verify-token-input").value.trim();
    const result = $("verify-token-result");
    if (!candidate) {
      result.textContent = "Enter a token first.";
      result.className = "banner hidden";
      return;
    }
    const res = await authFetch("/admin/api-token/verify", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ token: candidate }),
    });
    if (handleUnauthorized(res)) return;
    const data = await res.json().catch(() => ({}));
    result.classList.remove("hidden");
    if (res.ok && data.valid) {
      result.textContent = "Valid API token. This token can authenticate requests.";
      result.className = "banner";
      result.style.color = "var(--ok)";
    } else {
      result.textContent = "Invalid token. It does not match this server's API_TOKEN.";
      result.className = "banner";
      result.style.color = "var(--err)";
    }
  }

  /* ============================= DIAGNOSTICS ============================ */

  async function refreshDiagnostics() {
    try {
      const [{ data: health }, { data: info }] = await Promise.all([
        fetchJson("/health"),
        fetchJson("/v2/info"),
      ]);
      state.info = info;
      $("diag-json").textContent = JSON.stringify({ health, info }, null, 2);

      const list = $("fonts-list");
      list.innerHTML = "";
      for (const preset of info.font_presets || []) {
        const row = document.createElement("div");
        row.className = "font-row";
        row.innerHTML = `
          <div>
            <strong>${escapeHtml(preset.family)}</strong>
            <div class="muted small">Scripts: ${escapeHtml((preset.scripts || []).join(", "))}</div>
          </div>
          <span class="pill ${preset.cached ? "ok" : ""}">
            ${preset.cached ? "cached" : "auto-install on render"}
          </span>`;
        list.appendChild(row);
      }
      renderOverview();
      renderIntegration();
      renderSettings();
      populateSnippets();
    } catch (error) {
      $("diag-json").textContent = `Diagnostics failed: ${error.message}`;
    }
  }

  async function copyDiagnostics() {
    const ok = await copyText($("diag-json").textContent);
    showToast(ok ? "Diagnostics JSON copied." : "Copy failed.", ok ? "ok" : "err");
  }

  /* ================================ PANELS ============================== */

  function switchPanel(name, options = {}) {
    const panel = PANEL_TITLES[name] ? name : "overview";
    state.panel = panel;
    localStorage.setItem(PANEL_KEY, panel);

    $$(".nav-item").forEach((button) => {
      button.classList.toggle("active", button.dataset.panel === panel);
    });
    $$(".panel").forEach((section) => {
      section.classList.toggle("active", section.id === `panel-${panel}`);
    });
    $("page-title").textContent = PANEL_TITLES[panel];
    $("sidebar").classList.remove("open");
    if (!options.silent) window.scrollTo({ top: 0, behavior: "smooth" });
  }

  /* ================================= INIT =============================== */

  async function init() {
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

  /* ============================ EVENT WIRING ============================ */

  $("toggle-password-visibility").addEventListener("click", () => {
    const input = $("login-password");
    const hidden = input.type === "password";
    input.type = hidden ? "text" : "password";
    $("toggle-password-visibility").textContent = hidden ? "Hide" : "Show";
  });

  $("login-form").addEventListener("submit", submitLogin);
  $("logout-btn").addEventListener("click", logout);

  $$(".nav-item").forEach((button) => {
    button.addEventListener("click", () => switchPanel(button.dataset.panel));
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

  $("menu-btn").addEventListener("click", () => {
    $("sidebar").classList.toggle("open");
  });

  $("mode-select").addEventListener("change", updateModeControls);

  $("file-input").addEventListener("change", () => {
    if (state.beforeUrl) {
      URL.revokeObjectURL(state.beforeUrl);
      state.beforeUrl = null;
    }
    const first = $("file-input").files?.[0];
    if (first && first.type.startsWith("image/")) {
      state.beforeUrl = URL.createObjectURL(first);
      $("preview-before").src = state.beforeUrl;
      $("preview-before").classList.remove("hidden");
      $("preview-before-empty").classList.add("hidden");
    } else {
      $("preview-before").classList.add("hidden");
      $("preview-before-empty").textContent = first ? first.name : "Select an image or archive";
      $("preview-before-empty").classList.remove("hidden");
    }
  });

  $("studio-form").addEventListener("submit", runTranslation);
  $("explorer-form").addEventListener("submit", sendExplorerRequest);
  $("endpoint-filter").addEventListener("input", renderEndpointList);
  $("refresh-diag-btn").addEventListener("click", () => {
    refreshHealth();
    refreshDiagnostics();
  });
  $("copy-diag-btn").addEventListener("click", copyDiagnostics);
  $("reveal-token-btn").addEventListener("click", revealApiToken);
  $("copy-token-btn").addEventListener("click", copyApiToken);
  $("generate-token-btn").addEventListener("click", generateApiToken);
  $("verify-token-btn").addEventListener("click", verifyToken);
  $("verify-token-input").addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      verifyToken();
    }
  });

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

  init();
})();
