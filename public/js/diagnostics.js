import {
  $,
  copyText,
  escapeHtml,
  fetchJson,
  formatBytes,
  formatDuration,
  showToast,
  state,
} from "./core.js";
import { populateSnippets, renderIntegration } from "./integration.js";
import { refreshTokensAndSettings } from "./settings.js";

export function renderOverview(renderRoutesCb) {
  const info = state.info || {};
  const mode = state.session?.login_mode || info.admin_login_mode || "open";

  $("ov-provider").textContent = (info.provider || "—").split(".").pop() || "—";
  $("ov-api-token").textContent = info.api_token_required ? "Required" : "Open";
  $("ov-api-token").className = info.api_token_required ? "pill ok" : "pill warn";
  $("ov-auth-mode").textContent =
    mode === "admin_password"
      ? "ADMIN_PASSWORD"
      : mode === "api_token"
        ? "API_TOKEN fallback"
        : "Open";
  $("ov-auth-mode").className = mode === "open" ? "pill warn" : "pill ok";
  $("ov-session-ttl").textContent = `session ${formatDuration(
    state.session?.session_ttl_seconds || info.admin_session_ttl_seconds
  )}`;
  $("ov-version").textContent = `v${info.version || "0.1.0"}`;
  $("ov-origin").textContent = window.location.origin;
  $("ov-max-upload").textContent = formatBytes(info.max_upload_bytes);

  const cachePill = $("ov-model-cache");
  if (cachePill) {
    cachePill.textContent = info.keep_models_loaded ? "Resident in RAM" : "Lazy unload/stage";
    cachePill.className = info.keep_models_loaded ? "pill ok" : "pill";
  }

  if (typeof renderRoutesCb === "function") renderRoutesCb();
}

export async function refreshDiagnostics(onOverview) {
  try {
    const [{ data: health }, { data: info }] = await Promise.all([
      fetchJson("/health"),
      fetchJson("/v2/info"),
    ]);
    state.info = info;
    $("diag-json").textContent = JSON.stringify({ health, info }, null, 2);

    const runtimeEl = $("diag-runtime-list");
    if (runtimeEl) {
      const items = [
        ["Model RAM caching (KEEP_MODELS_LOADED)", info.keep_models_loaded ? "true (resident)" : "false (per-stage unload)"],
        ["ONNX intra-op threads (ORT_INTRA_OP_THREADS)", info.ort_intra_op_threads ? String(info.ort_intra_op_threads) : "0 (auto CPU cap)"],
        ["Auto text color (AUTO_TEXT_COLOR)", info.auto_text_color ? "true" : "false"],
        ["Default inpaint model", info.default_inpaint_model || "aot"],
        ["Custom fonts uploaded", String((info.custom_fonts || []).length)],
        ["Workflow data dir", info.workflow_data_dir || "./data/workflows"],
        ["Workflow script hooks", info.workflow_allow_commands ? "enabled" : "disabled (safe mode)"],
      ];
      runtimeEl.innerHTML = items
        .map(([k, v]) => `<div><dt>${escapeHtml(k)}</dt><dd>${escapeHtml(v)}</dd></div>`)
        .join("");
    }

    const list = $("fonts-list");
    if (list) {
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
    }

    if (typeof onOverview === "function") onOverview();
    renderIntegration();
    populateSnippets();
    if (state.panel === "settings") refreshTokensAndSettings();
  } catch (error) {
    $("diag-json").textContent = `Diagnostics failed: ${error.message}`;
  }
}

export async function copyDiagnostics() {
  const ok = await copyText($("diag-json").textContent);
  showToast(ok ? "Diagnostics JSON copied." : "Copy failed.", ok ? "ok" : "err");
}
