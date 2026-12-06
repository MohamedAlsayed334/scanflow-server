import {
  $,
  authFetch,
  copyText,
  fetchJson,
  formatDuration,
  handleUnauthorized,
  showToast,
  state,
} from "./core.js";

export function renderSettings() {
  const info = state.info || {};
  const mode = state.session?.login_mode || info.admin_login_mode || "open";
  $("admin-mode-status").textContent =
    mode === "admin_password"
      ? "ADMIN_PASSWORD"
      : mode === "api_token"
        ? "API_TOKEN fallback"
        : "Open (no password)";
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

export async function revealApiToken() {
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

export async function copyApiToken() {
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

export function generateApiToken() {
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
    "Generated locally. Add API_TOKEN=<this value> to .env and restart the server.";
  copyText(token).then((ok) => {
    showToast(ok ? "New token generated and copied." : "New token generated.", "ok");
  });
}

export async function verifyToken() {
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

export function wireSettingsEvents() {
  $("reveal-token-btn")?.addEventListener("click", revealApiToken);
  $("copy-token-btn")?.addEventListener("click", copyApiToken);
  $("generate-token-btn")?.addEventListener("click", generateApiToken);
  $("verify-token-btn")?.addEventListener("click", verifyToken);
  $("verify-token-input")?.addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      verifyToken();
    }
  });
}
