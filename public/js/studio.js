import {
  $,
  authFetch,
  escapeHtml,
  handleUnauthorized,
  pollUntilDone,
  state,
} from "./core.js";

let previewMode = "side"; // "side" | "split" | "debug"
let activeDebugLayer = "boxes"; // "boxes" | "mask" | "cleaned" | "final"

export function populateStudioControls() {
  const info = state.info;
  if (!info) return;

  const inpaintSelect = $("inpaint-model-select");
  if (inpaintSelect) {
    inpaintSelect.innerHTML = "";
    for (const model of info.inpaint_models || ["aot", "lama"]) {
      const option = document.createElement("option");
      option.value = model;
      option.textContent =
        model === "aot" ? "aot · compact ~23 MB" : `${model} · high-detail ~197 MB`;
      if (model === info.default_inpaint_model) option.selected = true;
      inpaintSelect.appendChild(option);
    }
  }

  const fontSelect = $("font-preset-select");
  if (fontSelect) {
    const prev = fontSelect.value;
    fontSelect.innerHTML = "";
    const autoOption = document.createElement("option");
    autoOption.value = "auto";
    autoOption.textContent = "auto (match language default)";
    fontSelect.appendChild(autoOption);

    const seen = new Set();
    for (const custom of info.custom_fonts || []) {
      if (!custom.family || seen.has(custom.family)) continue;
      seen.add(custom.family);
      const option = document.createElement("option");
      option.value = custom.family;
      option.textContent = `★ ${custom.family} (custom)`;
      fontSelect.appendChild(option);
    }
    for (const preset of info.font_presets || []) {
      if (!preset.family || seen.has(preset.family)) continue;
      seen.add(preset.family);
      const option = document.createElement("option");
      option.value = preset.family;
      option.textContent = `${preset.family} (${(preset.scripts || []).join(", ")})`;
      fontSelect.appendChild(option);
    }
    if (prev) fontSelect.value = prev;
  }

  updateModeControls();
}

export function updateModeControls() {
  const info = state.info || {};
  const mode = $("mode-select").value;
  const isV2 = mode !== "sync";
  const isBatch = mode === "batch";
  const isInspect = mode === "inspect";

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
  const previousTarget = targetSelect.value || "ar";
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
    $("file-label").textContent = isInspect
      ? "Page image to inspect stage-by-stage"
      : "Page image (PNG / JPEG / WebP)";
    fileInput.multiple = false;
    fileInput.accept = "image/png,image/jpeg,image/webp";
  }
}

export function setPreviewMode(mode) {
  previewMode = ["split", "debug"].includes(mode) ? mode : "side";
  $("preview-mode-side")?.classList.toggle("active", previewMode === "side");
  $("preview-mode-split")?.classList.toggle("active", previewMode === "split");
  $("preview-mode-debug")?.classList.toggle("active", previewMode === "debug");

  const hasBoth = Boolean(state.beforeUrl && state.resultUrl);
  const hasDebug = Boolean(state.debugData);

  $("preview-side-wrap").classList.toggle(
    "hidden",
    (previewMode === "split" && hasBoth) || (previewMode === "debug" && hasDebug)
  );
  $("preview-split-wrap").classList.toggle("hidden", !(previewMode === "split" && hasBoth));
  $("preview-debug-wrap").classList.toggle("hidden", !(previewMode === "debug" && hasDebug));
}

function renderDebugStageView() {
  const dbg = state.debugData;
  if (!dbg) return;
  const img = $("debug-stage-img");
  const map = {
    boxes: dbg.boxes_png,
    mask: dbg.mask_png,
    cleaned: dbg.cleaned_png,
    final: dbg.final_png,
  };
  if (img && map[activeDebugLayer]) {
    img.src = map[activeDebugLayer];
  }
  document.querySelectorAll("[data-debug-layer]").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.debugLayer === activeDebugLayer);
  });

  const tbody = $("debug-blocks-body");
  if (tbody) {
    const blocks = dbg.blocks || [];
    tbody.innerHTML = blocks.length
      ? blocks
          .map(
            (b) => `
          <tr>
            <td>${b.index}</td>
            <td><code>${escapeHtml(b.text_class)}</code></td>
            <td>${escapeHtml(b.ocr_text || "—")}</td>
            <td>${escapeHtml(b.translation || "—")}</td>
            <td><code>${escapeHtml(b.font_color ? b.font_color.join(",") : "—")}</code></td>
          </tr>`
          )
          .join("")
      : '<tr><td colspan="5" class="muted">No blocks captured.</td></tr>';
  }
}

function updateSplitSlider() {
  const slider = $("split-slider");
  const overlay = $("split-after-layer");
  const handle = $("split-handle");
  if (!slider || !overlay || !handle) return;
  const pct = Number(slider.value || 50);
  overlay.style.clipPath = `inset(0 0 0 ${pct}%)`;
  handle.style.left = `${pct}%`;
}

export function handleFileSelection(files) {
  if (state.beforeUrl) {
    URL.revokeObjectURL(state.beforeUrl);
    state.beforeUrl = null;
  }
  const list = Array.from(files || []);
  const first = list[0];
  const dropHint = $("dropzone-hint");
  if (dropHint) {
    dropHint.textContent = list.length > 1
      ? `${list.length} files selected (${first.name} + ${list.length - 1} more)`
      : first
        ? `Selected: ${first.name}`
        : "Drop a Page or archive here, or click to browse";
  }

  if (first && first.type.startsWith("image/")) {
    state.beforeUrl = URL.createObjectURL(first);
    $("preview-before").src = state.beforeUrl;
    $("preview-before").classList.remove("hidden");
    $("preview-before-empty").classList.add("hidden");
    if ($("split-before-img")) $("split-before-img").src = state.beforeUrl;
  } else {
    $("preview-before").classList.add("hidden");
    $("preview-before-empty").textContent = first ? first.name : "Select an image or archive";
    $("preview-before-empty").classList.remove("hidden");
  }
  setPreviewMode(previewMode);
}

function clearResultPreview() {
  if (state.resultUrl) {
    URL.revokeObjectURL(state.resultUrl);
    state.resultUrl = null;
  }
  state.debugData = null;
  $("preview-mode-debug")?.classList.add("hidden");
  $("preview-after").classList.add("hidden");
  $("preview-after-empty").classList.remove("hidden");
  $("download-result-btn").classList.add("hidden");
  $("result-meta").classList.add("hidden");
  $("batch-log").classList.add("hidden");
  setPreviewMode(previewMode === "debug" ? "side" : previewMode);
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

function showResultBlob(blob, filename, isImage = true) {
  state.resultUrl = URL.createObjectURL(blob);
  if (isImage) {
    $("preview-after").src = state.resultUrl;
    $("preview-after").classList.remove("hidden");
    $("preview-after-empty").classList.add("hidden");
    if ($("split-after-img")) $("split-after-img").src = state.resultUrl;
  } else {
    $("preview-after").classList.add("hidden");
    $("preview-after-empty").textContent = `Archive ready: ${filename}`;
    $("preview-after-empty").classList.remove("hidden");
  }
  const download = $("download-result-btn");
  download.href = state.resultUrl;
  download.download = filename;
  download.classList.remove("hidden");
  setPreviewMode(isImage ? previewMode : "side");
  updateSplitSlider();
}

export async function runTranslation(event) {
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
      showResultBlob(await res.blob(), "translated.png", true);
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

    if (mode === "inspect") {
      form.append("file", files[0]);
      status.textContent = "Running pipeline + capturing stage layers…";
      const res = await authFetch("/v2/debug/inspect", { method: "POST", body: form });
      if (handleUnauthorized(res)) throw new Error("Session expired.");
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(data.detail || `HTTP ${res.status}`);
      }
      state.debugData = data;
      $("preview-mode-debug")?.classList.remove("hidden");
      const finalBlob = await (await fetch(data.final_png)).blob();
      showResultBlob(finalBlob, "translated.png", true);
      renderDebugStageView();
      setPreviewMode("debug");
      renderChips([
        ["source_lang", data.detected_source_lang],
        ["blocks", data.text_block_count],
        ["inpaint_model", data.inpaint_model],
        ["font_family", data.font_family],
      ]);
      status.textContent = "Stage inspection complete.";
      return;
    }

    if (mode === "async") {
      form.append("file", files[0]);
      const submit = await authFetch("/v2/jobs", { method: "POST", body: form });
      if (handleUnauthorized(submit)) throw new Error("Session expired.");
      if (!submit.ok) {
        const error = await submit.json().catch(() => ({}));
        throw new Error(error.detail || `HTTP ${submit.status}`);
      }
      const { job_id, status_url, result_url } = await submit.json();
      status.textContent = `Queued job ${job_id.slice(0, 8)}…`;
      const finalJob = await pollUntilDone(status_url, (body) => {
        status.textContent = `Job ${body.status} (${body.stage})…`;
      });
      if (finalJob.status !== "completed") {
        throw new Error(finalJob.error || `Job ended with ${finalJob.status}`);
      }
      const result = await authFetch(result_url);
      if (!result.ok) throw new Error(`Result fetch failed (${result.status})`);
      showResultBlob(await result.blob(), "translated.png", true);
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
    showResultBlob(await result.blob(), `translated.${format}`, false);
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

export function wireStudioEvents() {
  $("mode-select")?.addEventListener("change", updateModeControls);
  $("file-input")?.addEventListener("change", (event) => {
    handleFileSelection(event.target.files);
  });
  $("studio-form")?.addEventListener("submit", runTranslation);
  $("preview-mode-side")?.addEventListener("click", () => setPreviewMode("side"));
  $("preview-mode-split")?.addEventListener("click", () => setPreviewMode("split"));
  $("preview-mode-debug")?.addEventListener("click", () => setPreviewMode("debug"));
  $("split-slider")?.addEventListener("input", updateSplitSlider);

  document.addEventListener("click", (event) => {
    const dbgBtn = event.target.closest("[data-debug-layer]");
    if (dbgBtn) {
      activeDebugLayer = dbgBtn.dataset.debugLayer;
      renderDebugStageView();
    }
  });

  const dropzone = $("studio-dropzone");
  if (dropzone) {
    ["dragenter", "dragover"].forEach((evt) => {
      dropzone.addEventListener(evt, (event) => {
        event.preventDefault();
        dropzone.classList.add("drag-over");
      });
    });
    ["dragleave", "drop"].forEach((evt) => {
      dropzone.addEventListener(evt, (event) => {
        event.preventDefault();
        dropzone.classList.remove("drag-over");
      });
    });
    dropzone.addEventListener("drop", (event) => {
      const files = event.dataTransfer?.files;
      if (files && files.length) {
        $("file-input").files = files;
        handleFileSelection(files);
      }
    });
  }
}
