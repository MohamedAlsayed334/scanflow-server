import {
  $,
  authFetch,
  escapeHtml,
  fetchJson,
  formatTime,
  handleUnauthorized,
  showToast,
  state,
} from "./core.js";
import { populateStudioControls } from "./studio.js";

let fontsData = { presets: [], custom: [], defaults: {} };

export async function refreshFonts() {
  const { res, data } = await fetchJson("/v2/fonts");
  if (handleUnauthorized(res) || !res.ok) return;
  fontsData = data;
  if (state.info) {
    state.info.font_presets = data.presets || [];
    state.info.custom_fonts = data.custom || [];
    state.info.default_fonts_by_lang = data.defaults || {};
    populateStudioControls();
  }
  renderFontsPage();
}

function allFontFamilies() {
  const seen = new Set();
  const families = [];
  for (const item of fontsData.custom || []) {
    if (item.family && !seen.has(item.family)) {
      seen.add(item.family);
      families.push(item.family);
    }
  }
  for (const item of fontsData.presets || []) {
    if (item.family && !seen.has(item.family)) {
      seen.add(item.family);
      families.push(item.family);
    }
  }
  return families;
}

function renderFontsPage() {
  const customBody = $("fonts-custom-body");
  if (customBody) {
    const custom = fontsData.custom || [];
    customBody.innerHTML = custom.length
      ? custom
          .map(
            (font) => `
          <tr>
            <td><strong>${escapeHtml(font.family)}</strong></td>
            <td><code>${escapeHtml(font.filename)}</code></td>
            <td>${escapeHtml((font.scripts || []).join(", "))}</td>
            <td>${escapeHtml(formatTime(font.created_at))}</td>
            <td class="row-actions">
              <button type="button" class="btn-secondary btn-sm" data-preview-font="${escapeHtml(
                font.family
              )}">Preview</button>
              <button type="button" class="btn-secondary btn-sm" data-delete-font="${escapeHtml(
                font.id
              )}">Delete</button>
            </td>
          </tr>`
          )
          .join("")
      : '<tr><td colspan="5" class="muted">No custom fonts uploaded yet. Upload a .ttf or .otf file on the left.</td></tr>';
  }

  const presetList = $("fonts-presets-grid");
  if (presetList) {
    presetList.innerHTML = (fontsData.presets || [])
      .map(
        (preset) => `
        <div class="font-row">
          <div>
            <strong>${escapeHtml(preset.family)}</strong>
            <div class="muted small">Scripts: ${escapeHtml((preset.scripts || []).join(", "))}</div>
          </div>
          <div class="row-actions">
            <span class="pill ${preset.cached ? "ok" : ""}">
              ${preset.cached ? "cached" : "auto-install"}
            </span>
            <button type="button" class="btn-secondary btn-sm" data-preview-font="${escapeHtml(
              preset.family
            )}">Preview</button>
          </div>
        </div>`
      )
      .join("");
  }

  const families = allFontFamilies();
  const previewSel = $("font-preview-family");
  if (previewSel) {
    const prev = previewSel.value;
    previewSel.innerHTML = families
      .map((f) => `<option value="${escapeHtml(f)}">${escapeHtml(f)}</option>`)
      .join("");
    if (prev && families.includes(prev)) previewSel.value = prev;
  }

  const defaultsBox = $("fonts-defaults-grid");
  if (defaultsBox) {
    const langs = state.info?.v2_target_languages || ["ar", "en", "fr", "de", "es", "ru", "zh", "ja", "ko"];
    const defaults = fontsData.defaults || {};
    defaultsBox.innerHTML = langs
      .map((lang) => {
        const current = defaults[lang] || "";
        const options = ['<option value="">Built-in auto</option>']
          .concat(
            families.map(
              (fam) =>
                `<option value="${escapeHtml(fam)}" ${
                  fam === current ? "selected" : ""
                }>${escapeHtml(fam)}</option>`
            )
          )
          .join("");
        return `
          <label class="field">
            <span>Target <code>${escapeHtml(lang)}</code></span>
            <select data-lang-default="${escapeHtml(lang)}">${options}</select>
          </label>`;
      })
      .join("");
  }
}

async function uploadFont(event) {
  event.preventDefault();
  const input = $("font-upload-file");
  const scripts = $("font-upload-scripts").value.trim() || "ar,en";
  const errBox = $("font-upload-error");
  errBox.classList.add("hidden");
  const file = input.files?.[0];
  if (!file) {
    errBox.textContent = "Please choose a .ttf or .otf file first.";
    errBox.classList.remove("hidden");
    return;
  }

  const form = new FormData();
  form.append("file", file);
  form.append("scripts", scripts);

  const res = await authFetch("/v2/fonts/upload", { method: "POST", body: form });
  if (handleUnauthorized(res)) return;
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    errBox.textContent = data.detail || `Upload failed (${res.status})`;
    errBox.classList.remove("hidden");
    return;
  }
  input.value = "";
  showToast(`Uploaded font "${data.family}".`, "ok");
  await refreshFonts();
  previewFont(data.family);
}

export async function previewFont(overrideFamily = null) {
  const family = overrideFamily || $("font-preview-family")?.value || "";
  if (overrideFamily && $("font-preview-family")) {
    $("font-preview-family").value = overrideFamily;
  }
  const targetLang = $("font-preview-lang")?.value || "ar";
  const text = $("font-preview-text")?.value || "";
  const img = $("font-preview-img");
  if (!img) return;
  const params = new URLSearchParams({
    family,
    target_lang: targetLang,
    text,
    _t: String(Date.now()),
  });
  const res = await authFetch(`/v2/fonts/preview?${params.toString()}`);
  if (handleUnauthorized(res) || !res.ok) {
    showToast("Could not render font preview.", "err");
    return;
  }
  const blob = await res.blob();
  if (img.dataset.url) URL.revokeObjectURL(img.dataset.url);
  const url = URL.createObjectURL(blob);
  img.dataset.url = url;
  img.src = url;
  img.classList.remove("hidden");
}

async function saveFontDefaults(event) {
  event.preventDefault();
  const defaults = {};
  document.querySelectorAll("[data-lang-default]").forEach((sel) => {
    const val = sel.value.trim();
    if (val) defaults[sel.dataset.langDefault] = val;
  });
  const { res } = await fetchJson("/admin/settings", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ default_fonts_by_lang: defaults }),
  });
  if (handleUnauthorized(res)) return;
  if (!res.ok) {
    showToast("Could not save default fonts.", "err");
    return;
  }
  showToast("Per-language default fonts saved.", "ok");
  await refreshFonts();
}

export function wireFontEvents() {
  $("font-upload-form")?.addEventListener("submit", uploadFont);
  $("font-preview-btn")?.addEventListener("click", () => previewFont());
  $("font-defaults-form")?.addEventListener("submit", saveFontDefaults);
  $("fonts-refresh-btn")?.addEventListener("click", refreshFonts);

  document.addEventListener("click", async (event) => {
    const prevBtn = event.target.closest("[data-preview-font]");
    if (prevBtn) {
      previewFont(prevBtn.dataset.previewFont);
      return;
    }
    const delBtn = event.target.closest("[data-delete-font]");
    if (delBtn) {
      const id = delBtn.dataset.deleteFont;
      const res = await authFetch(`/v2/fonts/${encodeURIComponent(id)}`, { method: "DELETE" });
      if (!handleUnauthorized(res) && res.ok) {
        showToast("Custom font deleted.");
        await refreshFonts();
      }
    }
  });
}
