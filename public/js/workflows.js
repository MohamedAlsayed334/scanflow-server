import {
  $,
  authFetch,
  escapeHtml,
  fetchJson,
  formatTime,
  handleUnauthorized,
  pollUntilDone,
  showToast,
  state,
  statusPillClass,
} from "./core.js";

let workflowsCache = [];
let runsCache = [];
let activeRunId = null;

const SCRIPT_TEMPLATES = {
  python: `import os
from pathlib import Path

# Print local image paths (under WORKFLOW_DATA_DIR) or http(s):// image URLs,
# OR save downloaded PNG/JPG files directly into os.environ["WORKFLOW_WORK_DIR"].
work_dir = Path(os.environ["WORKFLOW_WORK_DIR"])
print("inbox/page_001.png")
`,
  bash: `#!/usr/bin/env bash
set -euo pipefail
# Print image paths (under WORKFLOW_DATA_DIR) or URLs, or write files to $WORKFLOW_WORK_DIR.
ls -1 "$WORKFLOW_DATA_DIR"/inbox/*.png 2>/dev/null || true
`,
};

function populateWorkflowSelects() {
  const info = state.info || {};
  const srcSelect = $("wf-source-lang");
  const trgSelect = $("wf-target-lang");
  const inpSelect = $("wf-inpaint-model");
  const fontSelect = $("wf-font-family");

  if (srcSelect) {
    const prev = srcSelect.value;
    srcSelect.innerHTML = '<option value="">Auto-detect</option>';
    for (const lang of info.v2_source_languages || ["en", "zh", "ja", "ko", "ru", "fr", "de", "es"]) {
      const opt = document.createElement("option");
      opt.value = lang;
      opt.textContent = lang;
      if (lang === prev) opt.selected = true;
      srcSelect.appendChild(opt);
    }
  }
  if (trgSelect) {
    const prev = trgSelect.value || "ar";
    trgSelect.innerHTML = "";
    for (const lang of info.v2_target_languages || ["en", "ar", "zh", "ja", "ko", "ru", "fr", "de", "es"]) {
      const opt = document.createElement("option");
      opt.value = lang;
      opt.textContent = lang;
      if (lang === prev) opt.selected = true;
      trgSelect.appendChild(opt);
    }
  }
  if (inpSelect) {
    const prev = inpSelect.value || info.default_inpaint_model || "aot";
    inpSelect.innerHTML = "";
    for (const model of info.inpaint_models || ["aot", "lama"]) {
      const opt = document.createElement("option");
      opt.value = model;
      opt.textContent = model;
      if (model === prev) opt.selected = true;
      inpSelect.appendChild(opt);
    }
  }
  if (fontSelect) {
    const prev = fontSelect.value;
    fontSelect.innerHTML = '<option value="">auto (language default)</option>';
    const seen = new Set();
    for (const custom of info.custom_fonts || []) {
      if (!custom.family || seen.has(custom.family)) continue;
      seen.add(custom.family);
      const opt = document.createElement("option");
      opt.value = custom.family;
      opt.textContent = `★ ${custom.family}`;
      if (custom.family === prev) opt.selected = true;
      fontSelect.appendChild(opt);
    }
    for (const preset of info.font_presets || []) {
      if (!preset.family || seen.has(preset.family)) continue;
      seen.add(preset.family);
      const opt = document.createElement("option");
      opt.value = preset.family;
      opt.textContent = preset.family;
      if (preset.family === prev) opt.selected = true;
      fontSelect.appendChild(opt);
    }
  }
}

export function updateWorkflowFieldVisibility() {
  const sourceType = $("wf-source-type")?.value || "local_dir";
  const destType = $("wf-dest-type")?.value || "archive";
  const triggerType = $("wf-trigger-type")?.value || "manual";

  $("wf-src-local-wrap")?.classList.toggle("hidden", sourceType !== "local_dir");
  $("wf-src-urls-wrap")?.classList.toggle("hidden", sourceType !== "url_list");
  $("wf-src-cmd-wrap")?.classList.toggle("hidden", sourceType !== "command");

  $("wf-dest-archive-wrap")?.classList.toggle("hidden", destType !== "archive");
  $("wf-dest-local-wrap")?.classList.toggle("hidden", destType !== "local_dir");
  $("wf-dest-webhook-wrap")?.classList.toggle("hidden", destType !== "webhook");

  $("wf-trig-interval-wrap")?.classList.toggle("hidden", triggerType !== "interval");
  $("wf-trig-cron-wrap")?.classList.toggle("hidden", triggerType !== "cron");
  $("wf-trig-watch-wrap")?.classList.toggle("hidden", triggerType !== "watch");

  const allowCmd = Boolean(state.info?.workflow_allow_commands);
  const cmdWarn = $("wf-cmd-disabled-note");
  if (cmdWarn) {
    cmdWarn.classList.toggle("hidden", allowCmd || sourceType !== "command");
  }
}

function buildWorkflowPayload() {
  const sourceType = $("wf-source-type").value;
  let sourceConfig = {};
  if (sourceType === "local_dir") {
    sourceConfig = { path: $("wf-src-path").value.trim() };
  } else if (sourceType === "url_list") {
    sourceConfig = { urls: $("wf-src-urls").value };
  } else if (sourceType === "command") {
    sourceConfig = {
      interpreter: $("wf-src-interpreter").value,
      script: $("wf-src-script").value,
      command: $("wf-src-command").value.trim(),
      timeout_seconds: Number($("wf-src-timeout").value || 30),
    };
  }

  const destType = $("wf-dest-type").value;
  let destinationConfig = {};
  if (destType === "archive") {
    destinationConfig = { format: $("wf-dest-format").value };
  } else if (destType === "local_dir") {
    destinationConfig = { path: $("wf-dest-path").value.trim() };
  } else if (destType === "webhook") {
    const rawHeaders = $("wf-dest-headers").value.trim();
    const headers = rawHeaders ? JSON.parse(rawHeaders) : {};
    destinationConfig = { url: $("wf-dest-url").value.trim(), headers };
  }

  const triggerType = $("wf-trigger-type").value;
  let triggerConfig = {};
  if (triggerType === "interval") {
    triggerConfig = { interval_minutes: Number($("wf-trig-interval").value || 15) };
  } else if (triggerType === "cron") {
    triggerConfig = { cron: $("wf-trig-cron").value.trim() };
  } else if (triggerType === "watch") {
    triggerConfig = { poll_seconds: Number($("wf-trig-watch-poll").value || 15) };
  }

  const glossaryRaw = $("wf-glossary").value.trim();
  const glossary = glossaryRaw ? JSON.parse(glossaryRaw) : null;

  return {
    workflow_id: $("wf-id").value.trim() || null,
    name: $("wf-name").value.trim(),
    description: $("wf-description").value.trim(),
    source_type: sourceType,
    source_config: sourceConfig,
    destination_type: destType,
    destination_config: destinationConfig,
    trigger_type: triggerType,
    trigger_config: triggerConfig,
    enabled: $("wf-enabled").checked,
    pipeline_config: {
      source_lang: $("wf-source-lang").value || null,
      target_lang: $("wf-target-lang").value,
      inpaint_model: $("wf-inpaint-model").value || null,
      font_family: $("wf-font-family").value || null,
      ocr_retry: $("wf-ocr-retry").checked,
      fail_fast: $("wf-fail-fast").checked,
      extra_context: $("wf-extra-context").value.trim() || null,
      glossary,
    },
  };
}

function loadWorkflowIntoForm(wf) {
  $("wf-id").value = wf.workflow_id || "";
  $("wf-name").value = wf.name || "";
  $("wf-description").value = wf.description || "";
  $("wf-enabled").checked = wf.enabled !== false;

  $("wf-trigger-type").value = wf.trigger_type || "manual";
  $("wf-trig-interval").value = wf.trigger_config?.interval_minutes || 15;
  $("wf-trig-cron").value = wf.trigger_config?.cron || "0 * * * *";
  $("wf-trig-watch-poll").value = wf.trigger_config?.poll_seconds || 15;

  $("wf-source-type").value = wf.source_type || "local_dir";
  $("wf-src-path").value = wf.source_config?.path || "";
  $("wf-src-urls").value = Array.isArray(wf.source_config?.urls)
    ? wf.source_config.urls.join("\n")
    : wf.source_config?.urls || "";
  $("wf-src-interpreter").value = wf.source_config?.interpreter || "python";
  $("wf-src-script").value = wf.source_config?.script || "";
  $("wf-src-command").value = wf.source_config?.command || "";
  $("wf-src-timeout").value = wf.source_config?.timeout_seconds || 30;

  $("wf-dest-type").value = wf.destination_type || "archive";
  $("wf-dest-format").value = wf.destination_config?.format || "zip";
  $("wf-dest-path").value = wf.destination_config?.path || "";
  $("wf-dest-url").value = wf.destination_config?.url || "";
  $("wf-dest-headers").value = wf.destination_config?.headers
    ? JSON.stringify(wf.destination_config.headers, null, 2)
    : "";

  const pipe = wf.pipeline_config || {};
  $("wf-source-lang").value = pipe.source_lang || "";
  $("wf-target-lang").value = pipe.target_lang || "ar";
  $("wf-inpaint-model").value = pipe.inpaint_model || "aot";
  $("wf-font-family").value = pipe.font_family || "";
  $("wf-ocr-retry").checked = Boolean(pipe.ocr_retry);
  $("wf-fail-fast").checked = Boolean(pipe.fail_fast);
  $("wf-extra-context").value = pipe.extra_context || "";
  $("wf-glossary").value = pipe.glossary ? JSON.stringify(pipe.glossary, null, 2) : "";

  updateWorkflowFieldVisibility();
  $("wf-form-title").textContent = `Editing: ${wf.name}`;
  $("wf-form").scrollIntoView({ behavior: "smooth", block: "start" });
}

export function resetWorkflowForm() {
  $("wf-form")?.reset();
  $("wf-id").value = "";
  $("wf-enabled").checked = true;
  $("wf-form-title").textContent = "Create workflow";
  $("wf-test-output")?.classList.add("hidden");
  populateWorkflowSelects();
  updateWorkflowFieldVisibility();
}

function renderRunDetail(run) {
  const container = $("wf-run-detail");
  if (!container) return;
  if (!run) {
    container.innerHTML =
      '<p class="muted small">Run a workflow or pick a run to inspect live logs and page outputs.</p>';
    return;
  }
  activeRunId = run.run_id;
  const pct =
    run.total_pages > 0
      ? Math.round(((run.completed_pages + run.failed_pages) / run.total_pages) * 100)
      : 0;

  container.innerHTML = `
    <div class="card-header-row">
      <div>
        <strong>${escapeHtml(run.workflow_name)}</strong>
        <span class="muted small">· <code>${escapeHtml(run.run_id.slice(0, 10))}</code> · trigger: ${escapeHtml(
          run.trigger_reason || "manual"
        )}</span>
      </div>
      <div class="row-actions">
        <span class="${statusPillClass(run.status)}">${escapeHtml(run.status)}</span>
        ${
          run.result_url
            ? `<a class="btn-primary btn-sm link-btn" href="${escapeHtml(run.result_url)}">Download ${escapeHtml(
                run.archive_format || "zip"
              )}</a>`
            : ""
        }
      </div>
    </div>
    <div class="progress-track"><div class="progress-bar" style="width:${pct}%"></div></div>
    <div class="muted small">
      ${run.completed_pages} completed · ${run.failed_pages} failed · ${run.total_pages} total · destination: <code>${escapeHtml(
        run.destination_type
      )}</code>
    </div>
    ${run.error ? `<div class="error-box">${escapeHtml(run.error)}</div>` : ""}
    <pre class="code-box wf-log-box">${escapeHtml((run.logs || []).join("\n") || "Waiting…")}</pre>
    ${
      run.pages?.length
        ? `<table class="param-table">
            <thead><tr><th>File</th><th>Status</th><th>Lang / Blocks</th><th>Destination / Error</th></tr></thead>
            <tbody>
              ${run.pages
                .map(
                  (page) => `
                  <tr>
                    <td><code>${escapeHtml(page.filename)}</code></td>
                    <td><span class="${statusPillClass(page.status)}">${escapeHtml(page.status)}</span></td>
                    <td>${escapeHtml(page.detected_source_lang || "—")} · ${page.text_block_count ?? "—"}</td>
                    <td>${escapeHtml(page.error || page.destination_ref || "—")}</td>
                  </tr>`
                )
                .join("")}
            </tbody>
          </table>`
        : ""
    }
  `;
}

function describeTrigger(wf) {
  if (wf.trigger_type === "interval") {
    return `Every ${wf.trigger_config?.interval_minutes || 15} min`;
  }
  if (wf.trigger_type === "cron") {
    return `Cron (${wf.trigger_config?.cron || ""})`;
  }
  if (wf.trigger_type === "watch") {
    return `Watch (${wf.trigger_config?.poll_seconds || 15}s)`;
  }
  return "Manual";
}

function renderWorkflowLists() {
  const wfBody = $("wf-saved-body");
  if (wfBody) {
    wfBody.innerHTML = workflowsCache.length
      ? workflowsCache
          .map(
            (wf) => `
          <tr>
            <td>
              <strong>${escapeHtml(wf.name)}</strong>
              ${wf.description ? `<div class="muted small">${escapeHtml(wf.description)}</div>` : ""}
            </td>
            <td><code>${escapeHtml(wf.source_type)}</code> → <code>${escapeHtml(
              wf.pipeline_config?.target_lang || "ar"
            )}</code> → <code>${escapeHtml(wf.destination_type)}</code></td>
            <td>
              <span class="pill ${wf.enabled ? "ok" : ""}">${escapeHtml(describeTrigger(wf))}</span>
              <div class="muted small">Next: ${escapeHtml(formatTime(wf.next_run_at))}</div>
            </td>
            <td class="row-actions">
              <button type="button" class="btn-primary btn-sm" data-run-wf="${escapeHtml(wf.workflow_id)}">Run</button>
              <button type="button" class="btn-secondary btn-sm" data-toggle-wf="${escapeHtml(
                wf.workflow_id
              )}">${wf.enabled ? "Pause" : "Enable"}</button>
              <button type="button" class="btn-secondary btn-sm" data-edit-wf="${escapeHtml(wf.workflow_id)}">Edit</button>
              <button type="button" class="btn-secondary btn-sm" data-delete-wf="${escapeHtml(wf.workflow_id)}">Delete</button>
            </td>
          </tr>`
          )
          .join("")
      : '<tr><td colspan="4" class="muted">No saved workflows yet. Build one above.</td></tr>';
  }

  const runsList = $("wf-runs-list");
  if (runsList) {
    runsList.innerHTML = runsCache.length
      ? runsCache
          .map(
            (run) => `
          <div class="wf-item ${run.run_id === activeRunId ? "active" : ""}">
            <div>
              <strong>${escapeHtml(run.workflow_name)}</strong>
              <div class="muted small">
                <code>${escapeHtml(run.run_id.slice(0, 8))}</code> · ${escapeHtml(
                  run.trigger_reason || "manual"
                )} · ${run.completed_pages}/${run.total_pages} · ${escapeHtml(formatTime(run.updated_at))}
              </div>
            </div>
            <div class="row-actions">
              <span class="${statusPillClass(run.status)}">${escapeHtml(run.status)}</span>
              <button type="button" class="btn-secondary btn-sm" data-inspect-run="${escapeHtml(run.run_id)}">Inspect</button>
            </div>
          </div>`
          )
          .join("")
      : '<p class="muted small">No workflow runs yet.</p>';
  }

  const selectedRun = runsCache.find((r) => r.run_id === activeRunId) || runsCache[0] || null;
  renderRunDetail(selectedRun);
}

export async function refreshWorkflows() {
  populateWorkflowSelects();
  updateWorkflowFieldVisibility();
  const { res, data } = await fetchJson("/v2/workflows");
  if (handleUnauthorized(res) || !res.ok) return;
  workflowsCache = data.workflows || [];
  runsCache = data.runs || [];
  renderWorkflowLists();
}

async function testWorkflowSource() {
  const errBox = $("wf-error");
  const outBox = $("wf-test-output");
  errBox.classList.add("hidden");
  outBox.classList.remove("hidden");
  outBox.textContent = "Testing source discovery…";

  let payload;
  try {
    payload = buildWorkflowPayload();
    if (!payload.name) payload.name = "Source Test";
  } catch (error) {
    outBox.classList.add("hidden");
    errBox.textContent = `Invalid JSON field: ${error.message}`;
    errBox.classList.remove("hidden");
    return;
  }

  const { res, data } = await fetchJson("/v2/workflows/test-source", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (handleUnauthorized(res)) return;
  if (!res.ok) {
    outBox.textContent = `Source test failed: ${data.detail || res.status}`;
    return;
  }
  outBox.textContent = JSON.stringify(data, null, 2);
}

async function submitWorkflow(event) {
  event.preventDefault();
  const errBox = $("wf-error");
  errBox.classList.add("hidden");

  let payload;
  try {
    payload = buildWorkflowPayload();
  } catch (error) {
    errBox.textContent = `Invalid JSON field: ${error.message}`;
    errBox.classList.remove("hidden");
    return;
  }

  const { res, data } = await fetchJson("/v2/workflows", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (handleUnauthorized(res)) return;
  if (!res.ok) {
    errBox.textContent = data.detail || `Could not save workflow (${res.status})`;
    errBox.classList.remove("hidden");
    return;
  }
  showToast(`Saved workflow "${data.name}".`, "ok");
  resetWorkflowForm();
  await refreshWorkflows();
}

async function triggerWorkflowRun(workflowId) {
  const res = await authFetch(`/v2/workflows/${encodeURIComponent(workflowId)}/run`, {
    method: "POST",
  });
  if (handleUnauthorized(res)) return;
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    showToast(data.detail || `Failed to start run (${res.status})`, "err");
    return;
  }
  activeRunId = data.run_id;
  showToast(`Started workflow run ${data.run_id.slice(0, 8)}…`, "ok");
  await refreshWorkflows();
  try {
    const finalRun = await pollUntilDone(
      `/v2/workflows/runs/${encodeURIComponent(data.run_id)}`,
      (tick) => renderRunDetail(tick),
      1500
    );
    renderRunDetail(finalRun);
    await refreshWorkflows();
  } catch (error) {
    showToast(error.message, "err");
  }
}

export function wireWorkflowEvents() {
  $("wf-source-type")?.addEventListener("change", updateWorkflowFieldVisibility);
  $("wf-dest-type")?.addEventListener("change", updateWorkflowFieldVisibility);
  $("wf-trigger-type")?.addEventListener("change", updateWorkflowFieldVisibility);
  $("wf-form")?.addEventListener("submit", submitWorkflow);
  $("wf-reset-btn")?.addEventListener("click", resetWorkflowForm);
  $("wf-refresh-btn")?.addEventListener("click", refreshWorkflows);
  $("wf-test-source-btn")?.addEventListener("click", testWorkflowSource);

  $("wf-insert-template-btn")?.addEventListener("click", () => {
    const interp = $("wf-src-interpreter")?.value || "python";
    $("wf-src-script").value = SCRIPT_TEMPLATES[interp] || SCRIPT_TEMPLATES.python;
  });

  document.addEventListener("click", async (event) => {
    const cronPreset = event.target.closest("[data-cron-preset]");
    if (cronPreset && $("wf-trig-cron")) {
      $("wf-trig-cron").value = cronPreset.dataset.cronPreset;
      return;
    }
    const runBtn = event.target.closest("[data-run-wf]");
    if (runBtn) {
      await triggerWorkflowRun(runBtn.dataset.runWf);
      return;
    }
    const toggleBtn = event.target.closest("[data-toggle-wf]");
    if (toggleBtn) {
      const id = toggleBtn.dataset.toggleWf;
      const res = await authFetch(`/v2/workflows/${encodeURIComponent(id)}/toggle`, {
        method: "POST",
      });
      if (!handleUnauthorized(res) && res.ok) {
        await refreshWorkflows();
      }
      return;
    }
    const editBtn = event.target.closest("[data-edit-wf]");
    if (editBtn) {
      const wf = workflowsCache.find((item) => item.workflow_id === editBtn.dataset.editWf);
      if (wf) loadWorkflowIntoForm(wf);
      return;
    }
    const delBtn = event.target.closest("[data-delete-wf]");
    if (delBtn) {
      const id = delBtn.dataset.deleteWf;
      const res = await authFetch(`/v2/workflows/${encodeURIComponent(id)}`, { method: "DELETE" });
      if (!handleUnauthorized(res) && res.ok) {
        showToast("Workflow deleted.");
        await refreshWorkflows();
      }
      return;
    }
    const inspectBtn = event.target.closest("[data-inspect-run]");
    if (inspectBtn) {
      const id = inspectBtn.dataset.inspectRun;
      const { res, data } = await fetchJson(`/v2/workflows/runs/${encodeURIComponent(id)}`);
      if (!handleUnauthorized(res) && res.ok) {
        renderRunDetail(data);
        renderWorkflowLists();
      }
    }
  });
}
