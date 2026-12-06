import {
  $,
  authFetch,
  authLabel,
  escapeHtml,
  formatBytes,
  methodClass,
} from "./core.js";

export const ENDPOINTS = [
  {
    group: "Public",
    method: "GET",
    path: "/health",
    auth: "public",
    summary: "Readiness snapshot",
    description:
      "Reports whether the configured translator provider is ready without loading model weights.",
    params: [],
    returns: "200 with status, models, and provider; 503 when unconfigured.",
    example: (origin) => `curl -sS ${origin}/health`,
  },
  {
    group: "Public",
    method: "GET",
    path: "/v2/info",
    auth: "public",
    summary: "Runtime capabilities",
    description:
      "Returns supported languages, inpainting models, presets & custom fonts, tuning flags, and auth status.",
    params: [],
    returns: "JSON describing capabilities and runtime settings.",
    example: (origin) => `curl -sS ${origin}/v2/info`,
  },
  {
    group: "Translation",
    method: "POST",
    path: "/translate-image",
    auth: "token",
    summary: "Synchronous single Page",
    description: "Uploads one Page and returns the translated PNG synchronously.",
    params: [
      ["file", "multipart", "yes", "Page image: PNG, JPEG, or WebP."],
      ["target_lang", "form", "yes", "Target language code, e.g. ar or en."],
      ["source_lang", "form", "no", "Omit to auto-detect."],
      ["extra_context", "form", "no", "Translator hint; never rendered."],
      ["inpaint_model", "form", "no", "aot or lama."],
      ["font_family", "form", "no", "auto, preset, or uploaded custom font family."],
    ],
    returns: "200 image/png with metadata headers.",
    example: (origin) => `curl -sS -o translated.png -H "Authorization: Bearer $API_TOKEN" -F "file=@page.png" -F "target_lang=ar" ${origin}/translate-image`,
  },
  {
    group: "Translation",
    method: "POST",
    path: "/v2/debug/inspect",
    auth: "token",
    summary: "Stage-by-stage debug layers",
    description:
      "Translates one Page and returns base64 PNG layers for detected boxes, inpaint mask, cleaned page, final PNG, and block OCR/translations.",
    params: [
      ["file", "multipart", "yes", "Page image."],
      ["target_lang", "form", "yes", "Target language code."],
    ],
    returns: "JSON with boxes_png, mask_png, cleaned_png, final_png, and blocks.",
    example: (origin) => `curl -sS -H "Authorization: Bearer $API_TOKEN" -F "file=@page.png" -F "target_lang=ar" ${origin}/v2/debug/inspect`,
  },
  {
    group: "Async jobs",
    method: "POST",
    path: "/v2/jobs",
    auth: "token",
    summary: "Enqueue a Page job",
    description: "Validates and enqueues one Page on the single-worker queue.",
    params: [
      ["file", "multipart", "yes", "Page image."],
      ["target_lang", "form", "yes", "Target language code."],
      ["glossary", "form", "no", "JSON term map."],
    ],
    returns: "202 with job_id, status_url, and result_url.",
    example: (origin) => `curl -sS -X POST ${origin}/v2/jobs -H "Authorization: Bearer $API_TOKEN" -F "file=@page.png" -F "target_lang=ar"`,
  },
  {
    group: "Async jobs",
    method: "GET",
    path: "/v2/jobs",
    auth: "token",
    summary: "List active & saved jobs",
    description: "Lists active and SQLite-persisted job history.",
    params: [],
    returns: "JSON object with jobs array.",
    example: (origin) => `curl -sS -H "Authorization: Bearer $API_TOKEN" ${origin}/v2/jobs`,
  },
  {
    group: "Batches",
    method: "POST",
    path: "/v2/batches",
    auth: "token",
    summary: "Enqueue a chapter batch",
    description: "Translates multiple Pages or a .zip/.cbz archive sequentially.",
    params: [
      ["files", "multipart", "one of", "Multiple Page images."],
      ["archive", "multipart", "one of", "One .zip or .cbz archive."],
      ["target_lang", "form", "yes", "Target language."],
    ],
    returns: "202 with batch_id and status_url.",
    example: (origin) => `curl -sS -X POST ${origin}/v2/batches -H "Authorization: Bearer $API_TOKEN" -F "archive=@chapter.cbz" -F "target_lang=ar"`,
  },
  {
    group: "Fonts",
    method: "GET",
    path: "/v2/fonts",
    auth: "token",
    summary: "List presets & uploaded fonts",
    description: "Lists built-in presets, custom uploaded fonts, and per-language defaults.",
    params: [],
    returns: "JSON with presets, custom, and defaults.",
    example: (origin) => `curl -sS -H "Authorization: Bearer $API_TOKEN" ${origin}/v2/fonts`,
  },
  {
    group: "Fonts",
    method: "POST",
    path: "/v2/fonts/upload",
    auth: "token",
    summary: "Upload a .ttf / .otf font",
    description: "Validates and stores a custom font on the server for Qt rendering.",
    params: [
      ["file", "multipart", "yes", ".ttf or .otf font file."],
      ["scripts", "form", "no", "Comma-separated language codes, e.g. ar,en."],
    ],
    returns: "201 with saved custom font metadata.",
    example: (origin) => `curl -sS -X POST ${origin}/v2/fonts/upload -H "Authorization: Bearer $API_TOKEN" -F "file=@comic.ttf" -F "scripts=ar"`,
  },
  {
    group: "Workflows",
    method: "GET",
    path: "/v2/workflows",
    auth: "token",
    summary: "List workflows & runs",
    description: "Returns saved scheduled/script workflows and run history.",
    params: [],
    returns: "JSON with workflows and runs arrays.",
    example: (origin) => `curl -sS -H "Authorization: Bearer $API_TOKEN" ${origin}/v2/workflows`,
  },
  {
    group: "Workflows",
    method: "POST",
    path: "/v2/workflows",
    auth: "token",
    summary: "Save workflow & schedule",
    description: "Creates or updates a workflow with manual/interval/cron/watch trigger.",
    params: [],
    returns: "201 with saved workflow definition.",
    example: (origin) => `curl -sS -X POST ${origin}/v2/workflows -H "Authorization: Bearer $API_TOKEN" -H "Content-Type: application/json" -d '{}'`,
  },
  {
    group: "Workflows",
    method: "POST",
    path: "/v2/workflows/{workflow_id}/run",
    auth: "token",
    summary: "Trigger a workflow run",
    description: "Queues a workflow run on the single-worker pipeline lock.",
    params: [["workflow_id", "path", "yes", "Workflow ID."]],
    returns: "202 with run_id.",
    example: (origin) => `curl -sS -X POST -H "Authorization: Bearer $API_TOKEN" ${origin}/v2/workflows/WORKFLOW_ID/run`,
  },
];

export function renderSidebarRoutes() {
  const container = $("sidebar-routes");
  if (!container) return;
  const routes = ENDPOINTS.slice(0, 7);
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

export function renderEndpointList() {
  const filter = ($("endpoint-filter")?.value || "").trim().toLowerCase();
  const origin = window.location.origin;
  const groups = new Map();

  for (const endpoint of ENDPOINTS) {
    const haystack =
      `${endpoint.method} ${endpoint.path} ${endpoint.summary} ${endpoint.group}`.toLowerCase();
    if (filter && !haystack.includes(filter)) continue;
    if (!groups.has(endpoint.group)) groups.set(endpoint.group, []);
    groups.get(endpoint.group).push(endpoint);
  }

  const container = $("endpoint-list");
  if (!container) return;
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
                  <span class="auth-tag ${endpoint.auth === "token" ? "token" : ""} ${
                    endpoint.auth === "admin" ? "admin" : ""
                  }">${escapeHtml(authLabel(endpoint.auth))}</span>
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
                                `<tr><td><code>${escapeHtml(name)}</code></td><td>${escapeHtml(
                                  location
                                )}</td><td>${escapeHtml(required)}</td><td>${escapeHtml(
                                  description
                                )}</td></tr>`
                            )
                            .join("")}</tbody>
                        </table>`
                      : ""
                  }
                  <p><strong>Returns:</strong> ${escapeHtml(endpoint.returns)}</p>
                  <div class="card-header-row">
                    <span class="muted small">Example</span>
                    <button type="button" class="btn-secondary btn-sm" data-use-endpoint="${escapeHtml(
                      endpoint.method
                    )} ${escapeHtml(endpoint.path)}">Use in runner</button>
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

export function setAllEndpointsExpanded(open) {
  document.querySelectorAll("#endpoint-list details.endpoint-card").forEach((el) => {
    el.open = open;
  });
}

export function useEndpointInRunner(method, path) {
  $("explorer-method").value = method;
  $("explorer-path").value = path;
  $("explorer-body").value = "";
  $("explorer-response").textContent = `Ready: ${method} ${path}`;
  $("explorer-path").scrollIntoView({ behavior: "smooth", block: "center" });
  $("explorer-path").focus();
}

export async function sendExplorerRequest(event, onSessionExpired) {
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
    const res = await authFetch(path, options);
    if (res.status === 401) {
      onSessionExpired("Your admin session expired. Sign in again.");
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
