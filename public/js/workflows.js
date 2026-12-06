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
    fontSelect.innerHTML = '<option value="">auto (target default)</option>';
    for (const preset of info.font_presets || []) {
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

  $("wf-src-local-wrap")?.classList.toggle("hidden", sourceType !== "local_dir");
  $("wf-src-urls-wrap")?.classList.toggle("hidden", sourceType !== "url_list");
  $("wf-src-cmd-wrap")?.classList.toggle("hidden", sourceType !== "command");

  $("wf-dest-archive-wrap")?.classList.toggle("hidden", destType !== "archive");
  $("wf-dest-local-wrap")?.classList.toggle("hidden", destType !== "local_dir");
  $("wf-dest-webhook-wrap")?.classList.toggle("hidden", destType !== "webhook");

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
    let headers = {};
    const rawHeaders = $("wf-dest-headers").value.trim();
    if (rawHeaders) {
      headers = JSON.parse(rawHeaders);
    }
    destinationConfig = { url: $("wf-dest-url").value.trim(), headers };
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
  $("wf-source-type").value = wf.source_type || "local_dir";
  $("wf-src-path").value = wf.source_config?.path || "";
  $("wf-src-urls").value = Array.isArray(wf.source_config?.urls)
    ? wf.source_config.urls.join("\n")
    : wf.source_config?.urls || "";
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
  $("wf-form-title").textContent = `Edit workflow: ${wf.name}`;
}

export function resetWorkflowForm() {
  $("wf-form")?.reset();
  $("wf-id").value = "";
  $("wf-form-title").textContent = "Create workflow";
  populateWorkflowSelects();
  updateWorkflowFieldVisibility();
}

function renderRunDetail(run) {
  const container = $("wf-run-detail");
  if (!container) return;
  if (!run) {
    container.innerHTML = '<p class="muted small">Run a workflow or pick a run below to inspect live logs and page outputs.</p>';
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
        <span class="muted small">· run <code>${escapeHtml(run.run_id.slice(0, 10))}</code></span>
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

function renderWorkflowLists() {
  const wfList = $("wf-saved-list");
  if (wfList) {
    wfList.innerHTML = workflowsCache.length
      ? workflowsCache
          .map(
            (wf) => `
          <div class="wf-item">
            <div>
              <strong>${escapeHtml(wf.name)}</strong>
              <div class="muted small">
                <code>${escapeHtml(wf.source_type)}</code> → <code>${escapeHtml(
                  wf.pipeline_config?.target_lang || "ar"
                )}</code> (${escapeHtml(wf.pipeline_config?.inpaint_model || "aot")}) → <code>${escapeHtml(
                  wf.destination_type
                )}</code>
              </div>
              ${wf.description ? `<div class="muted small">${escapeHtml(wf.description)}</div>` : ""}
            </div>
            <div class="row-actions">
              <button type="button" class="btn-primary btn-sm" data-run-wf="${escapeHtml(wf.workflow_id)}">Run</button>
              <button type="button" class="btn-secondary btn-sm" data-edit-wf="${escapeHtml(wf.workflow_id)}">Edit</button>
              <button type="button" class="btn-secondary btn-sm" data-delete-wf="${escapeHtml(wf.workflow_id)}">Delete</button>
            </div>
          </div>`
          )
          .join("")
      : '<p class="muted small">No saved workflows yet. Create one on the left.</p>';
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
                <code>${escapeHtml(run.run_id.slice(0, 8))}</code> · ${run.completed_pages}/${run.total_pages} · ${escapeHtml(
                  formatTime(run.updated_at)
                )}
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
  if (handleUnauthorized(res)) return;
  if (!res.ok) return;
  workflowsCache = data.workflows || [];
  runsCache = data.runs || [];
  renderWorkflowLists();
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
  $("wf-form")?.addEventListener("submit", submitWorkflow);
  $("wf-reset-btn")?.addEventListener("click", resetWorkflowForm);
  $("wf-refresh-btn")?.addEventListener("click", refreshWorkflows);

  document.addEventListener("click", async (event) => {
    const runBtn = event.target.closest("[data-run-wf]");
    if (runBtn) {
      await triggerWorkflowRun(runBtn.dataset.runWf);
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
