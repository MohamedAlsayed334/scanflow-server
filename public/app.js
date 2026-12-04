(() => {
  const TOKEN_KEY = "scanflow_admin_token";
  const state = {
    info: null,
    token: localStorage.getItem(TOKEN_KEY) || "",
    resultUrl: null,
    beforeUrl: null,
  };

  const $ = (id) => document.getElementById(id);
  const loginView = $("login-view");
  const appView = $("app-view");

  function authHeaders() {
    return state.token ? { Authorization: `Bearer ${state.token}` } : {};
  }

  async function fetchJson(path, options = {}) {
    const res = await fetch(path, options);
    const data = await res.json().catch(() => ({}));
    return { res, data };
  }

  async function verifyToken(token) {
    const res = await fetch("/v2/auth/verify", {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    return res.ok;
  }

  function showLogin(message = "") {
    appView.classList.add("hidden");
    loginView.classList.remove("hidden");
    const err = $("login-error");
    if (message) {
      err.textContent = message;
      err.classList.remove("hidden");
    } else {
      err.classList.add("hidden");
    }
  }

  function showApp() {
    loginView.classList.add("hidden");
    appView.classList.remove("hidden");
    $("server-origin-label").textContent = window.location.origin;
    $("logout-btn").classList.toggle("hidden", !state.info?.auth_required);
    populateControls();
    populateSnippets();
    refreshDiagnostics();
  }

  async function refreshHealth() {
    try {
      const { res, data } = await fetchJson("/health");
      const pill = $("health-pill");
      const banner = $("login-health-banner");
      if (res.ok) {
        pill.textContent = `healthy · ${data.provider}`;
        pill.className = "pill ok";
        banner.textContent = `Server online · provider ${data.provider} · models lazy`;
      } else {
        pill.textContent = `unavailable (${res.status})`;
        pill.className = "pill err";
        banner.textContent = `Server unavailable (${res.status}) · provider ${data.provider || "unconfigured"}`;
      }
    } catch (err) {
      $("health-pill").textContent = "unreachable";
      $("health-pill").className = "pill err";
      $("login-health-banner").textContent = `Could not reach server: ${err.message}`;
    }
  }

  function populateControls() {
    const info = state.info;
    if (!info) return;

    const inpaintSelect = $("inpaint-model-select");
    inpaintSelect.innerHTML = "";
    for (const model of info.inpaint_models || ["aot", "lama"]) {
      const opt = document.createElement("option");
      opt.value = model;
      opt.textContent =
        model === "aot"
          ? "aot (compact ~23 MB, low RAM)"
          : "lama (high-detail ~197 MB)";
      if (model === info.default_inpaint_model) opt.selected = true;
      inpaintSelect.appendChild(opt);
    }

    const fontSelect = $("font-preset-select");
    fontSelect.innerHTML = "";
    const autoOpt = document.createElement("option");
    autoOpt.value = "auto";
    autoOpt.textContent = "auto (match target language)";
    fontSelect.appendChild(autoOpt);
    for (const preset of info.font_presets || []) {
      const opt = document.createElement("option");
      opt.value = preset.family;
      opt.textContent = `${preset.family} (${preset.scripts.join(", ")})`;
      fontSelect.appendChild(opt);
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

    const srcSelect = $("source-lang-select");
    const prevSrc = srcSelect.value;
    srcSelect.innerHTML = '<option value="">Auto-detect (OSD Script)</option>';
    for (const lang of sources) {
      const opt = document.createElement("option");
      opt.value = lang;
      opt.textContent = lang;
      if (lang === prevSrc) opt.selected = true;
      srcSelect.appendChild(opt);
    }

    const tgtSelect = $("target-lang-select");
    const prevTgt = tgtSelect.value || "en";
    tgtSelect.innerHTML = "";
    for (const lang of targets) {
      const opt = document.createElement("option");
      opt.value = lang;
      opt.textContent = lang;
      if (lang === prevTgt) opt.selected = true;
      tgtSelect.appendChild(opt);
    }

    $("v2-extra-options").classList.toggle("hidden", !isV2);
    $("glossary-wrap").classList.toggle("hidden", !isV2);
    $("batch-only-options").classList.toggle("hidden", !isBatch);

    const fileInput = $("file-input");
    if (isBatch) {
      $("file-label").textContent = "Page Images (multi-select) or one .zip / .cbz Archive";
      fileInput.multiple = true;
      fileInput.accept = "image/png,image/jpeg,image/webp,.zip,.cbz,application/zip";
    } else {
      $("file-label").textContent = "Page Image (PNG / JPEG / WebP)";
      fileInput.multiple = false;
      fileInput.accept = "image/png,image/jpeg,image/webp";
    }
  }

  function populateSnippets() {
    const base = window.location.origin;
    const tokenHint = state.info?.auth_required ? "YOUR_API_TOKEN" : "OPTIONAL_TOKEN";

    $("snippet-node").textContent = `// Example backend service (Node 18+ / Next.js Route)
import fs from "node:fs/promises";
import path from "node:path";

export async function translateManhuaPage(inputPath, outPath) {
  const form = new FormData();
  const bytes = await fs.readFile(inputPath);
  form.append("file", new Blob([bytes]), path.basename(inputPath));
  form.append("source_lang", "zh");
  form.append("target_lang", "ar");
  form.append("inpaint_model", "aot");           // or "lama"
  form.append("font_family", "Noto Naskh Arabic"); // auto-installed by server

  const submit = await fetch("${base}/v2/jobs", {
    method: "POST",
    headers: { Authorization: "Bearer ${tokenHint}" },
    body: form,
  });
  if (!submit.ok) throw new Error(await submit.text());
  const { job_id } = await submit.json();

  // Poll until completed
  while (true) {
    const st = await fetch(\`${base}/v2/jobs/\${job_id}\`, {
      headers: { Authorization: "Bearer ${tokenHint}" },
    }).then((r) => r.json());
    if (st.status === "completed") break;
    if (st.status === "failed" || st.status === "cancelled") {
      throw new Error(st.error || st.status);
    }
    await new Promise((r) => setTimeout(r, 1500));
  }

  const pngRes = await fetch(\`${base}/v2/jobs/\${job_id}/result\`, {
    headers: { Authorization: "Bearer ${tokenHint}" },
  });
  await fs.mkdir(path.dirname(outPath), { recursive: true });
  await fs.writeFile(outPath, Buffer.from(await pngRes.arrayBuffer()));
  await fetch(\`${base}/v2/jobs/\${job_id}\`, {
    method: "DELETE",
    headers: { Authorization: "Bearer ${tokenHint}" },
  });
}`;

    $("snippet-fetch").textContent = `const form = new FormData();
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
const blob = await res.blob();
imgEl.src = URL.createObjectURL(blob);`;

    $("snippet-curl").textContent = `curl -sS -D headers.txt -o translated.png \\
  -H "Authorization: Bearer ${tokenHint}" \\
  -F "file=@page.png" \\
  -F "source_lang=zh" \\
  -F "target_lang=ar" \\
  -F "inpaint_model=aot" \\
  -F "font_family=Noto Naskh Arabic" \\
  ${base}/translate-image`;
  }

  async function refreshDiagnostics() {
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
          <strong>${preset.family}</strong>
          <div class="muted small">Scripts: ${preset.scripts.join(", ")}</div>
        </div>
        <span class="pill ${preset.cached ? "ok" : ""}">
          ${preset.cached ? "cached" : "auto-install on render"}
        </span>`;
      list.appendChild(row);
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

  function showError(msg) {
    const box = $("studio-error");
    box.textContent = msg;
    box.classList.remove("hidden");
  }

  function renderChips(entries) {
    const container = $("result-meta");
    container.innerHTML = "";
    for (const [k, v] of entries) {
      if (v === null || v === undefined || v === "") continue;
      const chip = document.createElement("span");
      chip.className = "chip";
      chip.textContent = `${k}: ${v}`;
      container.appendChild(chip);
    }
    container.classList.toggle("hidden", container.children.length === 0);
  }

  function appendCommonFields(form) {
    const src = $("source-lang-select").value;
    const tgt = $("target-lang-select").value;
    const inpaint = $("inpaint-model-select").value;
    const customFont = $("custom-font-input").value.trim();
    const presetFont = $("font-preset-select").value;
    const fontFamily = customFont || presetFont;
    const extra = $("extra-context-input").value.trim();

    form.append("target_lang", tgt);
    if (src) form.append("source_lang", src);
    if (inpaint) form.append("inpaint_model", inpaint);
    if (fontFamily) form.append("font_family", fontFamily);
    if (extra) form.append("extra_context", extra);
  }

  async function pollUntilDone(url, onTick) {
    while (true) {
      const res = await fetch(url, { headers: authHeaders() });
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error(err.detail || `Polling failed (${res.status})`);
      }
      const body = await res.json();
      onTick(body);
      if (["completed", "partial_failure", "failed", "cancelled"].includes(body.status)) {
        return body;
      }
      await new Promise((r) => setTimeout(r, 1200));
    }
  }

  async function runTranslation(event) {
    event.preventDefault();
    $("studio-error").classList.add("hidden");
    clearResultPreview();

    const files = Array.from($("file-input").files || []);
    if (!files.length) {
      showError("Please select an image or archive first.");
      return;
    }

    const mode = $("mode-select").value;
    const runBtn = $("run-btn");
    const statusEl = $("run-status");
    runBtn.disabled = true;
    statusEl.textContent = "Submitting…";

    try {
      const form = new FormData();
      appendCommonFields(form);

      if (mode === "sync") {
        form.append("file", files[0]);
        statusEl.textContent = "Running pipeline synchronously…";
        const res = await fetch("/translate-image", {
          method: "POST",
          headers: authHeaders(),
          body: form,
        });
        if (!res.ok) {
          const err = await res.json().catch(() => ({}));
          throw new Error(err.detail || `HTTP ${res.status}`);
        }
        const blob = await res.blob();
        state.resultUrl = URL.createObjectURL(blob);
        $("preview-after").src = state.resultUrl;
        $("preview-after").classList.remove("hidden");
        $("preview-after-empty").classList.add("hidden");
        const dl = $("download-result-btn");
        dl.href = state.resultUrl;
        dl.download = "translated.png";
        dl.classList.remove("hidden");
        renderChips([
          ["X-Detected-Source-Lang", res.headers.get("X-Detected-Source-Lang")],
          ["X-Text-Block-Count", res.headers.get("X-Text-Block-Count")],
          ["X-Inpaint-Model", res.headers.get("X-Inpaint-Model")],
          ["X-Font-Family", res.headers.get("X-Font-Family")],
        ]);
        statusEl.textContent = "Done.";
        return;
      }

      if ($("ocr-retry-checkbox").checked) {
        form.append("ocr_retry", "true");
      }
      const glossary = $("glossary-input").value.trim();
      if (glossary) form.append("glossary", glossary);

      if (mode === "async") {
        form.append("file", files[0]);
        const sub = await fetch("/v2/jobs", {
          method: "POST",
          headers: authHeaders(),
          body: form,
        });
        if (!sub.ok) {
          const err = await sub.json().catch(() => ({}));
          throw new Error(err.detail || `HTTP ${sub.status}`);
        }
        const { job_id, status_url, result_url } = await sub.json();
        statusEl.textContent = `Queued job ${job_id}…`;
        const finalJob = await pollUntilDone(status_url, (b) => {
          statusEl.textContent = `Job ${b.status} (${b.stage})…`;
        });
        if (finalJob.status !== "completed") {
          throw new Error(finalJob.error || `Job ended with ${finalJob.status}`);
        }
        const res = await fetch(result_url, { headers: authHeaders() });
        if (!res.ok) throw new Error(`Result fetch failed (${res.status})`);
        const blob = await res.blob();
        state.resultUrl = URL.createObjectURL(blob);
        $("preview-after").src = state.resultUrl;
        $("preview-after").classList.remove("hidden");
        $("preview-after-empty").classList.add("hidden");
        const dl = $("download-result-btn");
        dl.href = state.resultUrl;
        dl.download = "translated.png";
        dl.classList.remove("hidden");
        renderChips([
          ["job_id", job_id],
          ["X-Detected-Source-Lang", res.headers.get("X-Detected-Source-Lang")],
          ["X-Text-Block-Count", res.headers.get("X-Text-Block-Count")],
          ["X-Inpaint-Model", res.headers.get("X-Inpaint-Model")],
          ["X-Font-Family", res.headers.get("X-Font-Family")],
        ]);
        statusEl.textContent = "Completed.";
        return;
      }

      // Batch mode
      const isArchive =
        files.length === 1 && /\.(zip|cbz)$/i.test(files[0].name || "");
      if (isArchive) {
        form.append("archive", files[0]);
      } else {
        for (const f of files) form.append("files", f);
      }
      const fmt = $("batch-format-select").value;
      form.append("output_format", fmt);
      if ($("fail-fast-checkbox").checked) form.append("fail_fast", "true");

      const sub = await fetch("/v2/batches", {
        method: "POST",
        headers: authHeaders(),
        body: form,
      });
      if (!sub.ok) {
        const err = await sub.json().catch(() => ({}));
        throw new Error(err.detail || `HTTP ${sub.status}`);
      }
      const { batch_id, status_url, result_url } = await sub.json();
      const batchLog = $("batch-log");
      batchLog.classList.remove("hidden");
      const finalBatch = await pollUntilDone(status_url, (b) => {
        statusEl.textContent = `Batch ${b.status}: ${b.completed_pages}/${b.total_pages} done`;
        batchLog.textContent = JSON.stringify(b, null, 2);
      });
      if (finalBatch.status !== "completed" && finalBatch.status !== "partial_failure") {
        throw new Error(finalBatch.error || `Batch ended with ${finalBatch.status}`);
      }
      const res = await fetch(result_url, { headers: authHeaders() });
      if (!res.ok) throw new Error(`Archive download failed (${res.status})`);
      const blob = await res.blob();
      state.resultUrl = URL.createObjectURL(blob);
      const dl = $("download-result-btn");
      dl.href = state.resultUrl;
      dl.download = `translated.${fmt}`;
      dl.classList.remove("hidden");
      renderChips([
        ["batch_id", batch_id],
        ["status", finalBatch.status],
        ["X-Completed-Pages", res.headers.get("X-Completed-Pages")],
        ["X-Failed-Pages", res.headers.get("X-Failed-Pages")],
      ]);
      statusEl.textContent = `Archive ready (${finalBatch.status}).`;
    } catch (err) {
      statusEl.textContent = "";
      showError(err.message);
    } finally {
      runBtn.disabled = false;
    }
  }

  async function init() {
    await refreshHealth();
    try {
      const { data: info } = await fetchJson("/v2/info");
      state.info = info;
    } catch {
      state.info = {};
    }

    if (!state.info?.auth_required) {
      showApp();
    } else if (state.token && (await verifyToken(state.token))) {
      showApp();
    } else {
      state.token = "";
      localStorage.removeItem(TOKEN_KEY);
      showLogin();
    }
  }

  // Event wiring
  $("toggle-token-visibility").addEventListener("click", () => {
    const input = $("login-token");
    const hidden = input.type === "password";
    input.type = hidden ? "text" : "password";
    $("toggle-token-visibility").textContent = hidden ? "Hide" : "Show";
  });

  $("login-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const candidate = $("login-token").value.trim();
    if (!candidate) return;
    if (await verifyToken(candidate)) {
      state.token = candidate;
      localStorage.setItem(TOKEN_KEY, candidate);
      showApp();
    } else {
      showLogin("Invalid API token. Check your API_TOKEN value and try again.");
    }
  });

  $("logout-btn").addEventListener("click", () => {
    state.token = "";
    localStorage.removeItem(TOKEN_KEY);
    $("login-token").value = "";
    showLogin();
  });

  document.querySelectorAll(".tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".tab").forEach((b) => b.classList.remove("active"));
      document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
      btn.classList.add("active");
      $(`tab-${btn.dataset.tab}`).classList.add("active");
    });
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
  $("refresh-diag-btn").addEventListener("click", () => {
    refreshHealth();
    refreshDiagnostics();
  });

  document.querySelectorAll(".copy-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const target = $(btn.dataset.copyTarget);
      await navigator.clipboard.writeText(target.textContent);
      const old = btn.textContent;
      btn.textContent = "Copied!";
      setTimeout(() => { btn.textContent = old; }, 1200);
    });
  });

  init();
})();
