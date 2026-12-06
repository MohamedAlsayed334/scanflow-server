import {
  $,
  authFetch,
  copyText,
  escapeHtml,
  fetchJson,
  formatDuration,
  formatTime,
  handleUnauthorized,
  showToast,
  state,
} from "./core.js";

export async function refreshTokensAndSettings() {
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

  try {
    const [{ res: tokRes, data: tokData }, { res: setRes, data: setData }] = await Promise.all([
      fetchJson("/admin/tokens"),
      fetchJson("/admin/settings"),
    ]);
    if (handleUnauthorized(tokRes) || handleUnauthorized(setRes)) return;

    const envRequired = Boolean(tokData.env_token_configured);
    const dbTokens = tokData.tokens || [];
    const totalActive = (envRequired ? 1 : 0) + dbTokens.length;

    $("token-status").textContent = totalActive > 0
      ? `API requests require a token (${dbTokens.length} saved${envRequired ? " + .env" : ""})`
      : "API requests are open (no tokens configured)";
    $("token-status").className = totalActive > 0 ? "pill ok" : "pill warn";

    if (!$("api-token-value").dataset.revealed) {
      $("api-token-value").value = envRequired
        ? "•••••••••••••••••••• (hidden .env token)"
        : "(no .env API_TOKEN set)";
    }

    const body = $("saved-tokens-body");
    if (body) {
      body.innerHTML = dbTokens.length
        ? dbTokens
            .map(
              (tok) => `
            <tr>
              <td><strong>${escapeHtml(tok.name)}</strong></td>
              <td><code>${escapeHtml(tok.prefix)}…</code></td>
              <td>${escapeHtml(formatTime(tok.created_at))}</td>
              <td>${escapeHtml(formatTime(tok.last_used_at))}</td>
              <td>
                <button type="button" class="btn-secondary btn-sm" data-revoke-token="${escapeHtml(
                  tok.id
                )}">Revoke</button>
              </td>
            </tr>`
            )
            .join("")
        : '<tr><td colspan="5" class="muted">No database API tokens created yet.</td></tr>';
    }

    if ($("setting-inpaint-model")) {
      $("setting-inpaint-model").value = setData.default_inpaint_model || "aot";
    }
    if ($("setting-auto-text-color")) {
      $("setting-auto-text-color").checked = Boolean(setData.auto_text_color);
    }
    if ($("setting-ocr-retry")) {
      $("setting-ocr-retry").checked = Boolean(setData.ocr_retry_enabled);
    }
  } catch (error) {
    showToast(`Failed loading settings: ${error.message}`, "err");
  }
}

export async function revealApiToken() {
  const input = $("api-token-value");
  const button = $("reveal-token-btn");
  if (input.dataset.revealed === "true") {
    input.type = "password";
    input.value = state.info?.api_token_required
      ? "•••••••••••••••••••• (hidden .env token)"
      : "(no .env API_TOKEN set)";
    input.dataset.revealed = "false";
    button.textContent = "Reveal";
    return;
  }

  if (state.apiToken === undefined) {
    const { res, data } = await fetchJson("/admin/api-token");
    if (handleUnauthorized(res)) return;
    if (!res.ok) {
      showToast("Could not load .env API token.", "err");
      return;
    }
    state.apiToken = data.api_token;
  }
  input.type = "text";
  input.value = state.apiToken || "(no .env API_TOKEN set)";
  input.dataset.revealed = "true";
  button.textContent = "Hide";
}

export async function copyApiToken() {
  if (state.apiToken === undefined) {
    const { res, data } = await fetchJson("/admin/api-token");
    if (handleUnauthorized(res)) return;
    if (!res.ok) return;
    state.apiToken = data.api_token;
  }
  if (!state.apiToken) {
    showToast("No .env API_TOKEN configured. Create a token below instead.");
    return;
  }
  const ok = await copyText(state.apiToken);
  showToast(ok ? ".env API token copied." : "Copy failed.", ok ? "ok" : "err");
}

async function createToken(event) {
  event.preventDefault();
  const name = $("new-token-name").value.trim() || "API Token";
  const { res, data } = await fetchJson("/admin/tokens", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name }),
  });
  if (handleUnauthorized(res)) return;
  if (!res.ok) {
    showToast(data.detail || "Could not create token.", "err");
    return;
  }

  $("new-token-name").value = "";
  const createdBox = $("created-token-box");
  const createdInput = $("created-token-value");
  createdInput.value = data.token;
  createdBox.classList.remove("hidden");
  if ($("verify-token-input")) $("verify-token-input").value = data.token;

  await copyText(data.token);
  showToast("New API token created, saved to SQLite, and copied.", "ok");
  await refreshTokensAndSettings();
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
    result.textContent = "Valid API token. Accepted immediately by all API routes.";
    result.className = "banner";
    result.style.color = "var(--ok)";
  } else {
    result.textContent = "Invalid token. It does not match any saved token or .env API_TOKEN.";
    result.className = "banner";
    result.style.color = "var(--err)";
  }
}

async function saveRuntimeSettings(event) {
  event.preventDefault();
  const payload = {
    default_inpaint_model: $("setting-inpaint-model").value,
    auto_text_color: $("setting-auto-text-color").checked,
    ocr_retry_enabled: $("setting-ocr-retry").checked,
  };
  const { res, data } = await fetchJson("/admin/settings", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (handleUnauthorized(res)) return;
  if (!res.ok) {
    showToast(data.detail || "Could not save settings.", "err");
    return;
  }
  showToast("Pipeline defaults updated live.", "ok");
  await refreshTokensAndSettings();
}

export function wireSettingsEvents() {
  $("reveal-token-btn")?.addEventListener("click", revealApiToken);
  $("copy-token-btn")?.addEventListener("click", copyApiToken);
  $("create-token-form")?.addEventListener("submit", createToken);
  $("copy-created-token-btn")?.addEventListener("click", async () => {
    const ok = await copyText($("created-token-value").value);
    showToast(ok ? "Copied new token." : "Copy failed.", ok ? "ok" : "err");
  });
  $("verify-token-btn")?.addEventListener("click", verifyToken);
  $("verify-token-input")?.addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      verifyToken();
    }
  });
  $("runtime-settings-form")?.addEventListener("submit", saveRuntimeSettings);

  document.addEventListener("click", async (event) => {
    const rev = event.target.closest("[data-revoke-token]");
    if (!rev) return;
    const id = rev.dataset.revokeToken;
    const res = await authFetch(`/admin/tokens/${encodeURIComponent(id)}`, { method: "DELETE" });
    if (!handleUnauthorized(res) && res.ok) {
      showToast("Token revoked.");
      await refreshTokensAndSettings();
    }
  });
}
