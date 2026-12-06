import { $, formatBytes, state } from "./core.js";

export function populateSnippets() {
  const base = window.location.origin;
  const tokenHint = state.info?.api_token_required ? "YOUR_API_TOKEN" : "OPTIONAL_TOKEN";
  const hasToken = state.info?.api_token_required;

  $("snippet-env").textContent = `# .env (recommended for 6 GiB RAM / 2 CPU server)
KEEP_MODELS_LOADED=true
ORT_INTRA_OP_THREADS=0
AUTO_TEXT_COLOR=true
INPAINT_MODEL=aot

ADMIN_PASSWORD=replace-with-a-strong-admin-password
API_TOKEN=replace-with-a-strong-api-token
ADMIN_SESSION_TTL_SECONDS=43200
CORS_ALLOW_ORIGINS=https://your-frontend.example`;

  $("snippet-node").textContent = `// Backend route (Node 18+ / Next.js Route Handler)
import fs from "node:fs/promises";
import path from "node:path";

const BASE = "${base}";
const TOKEN = process.env.SCANFLOW_API_TOKEN;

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

  $("snippet-fetch").textContent = `const form = new FormData();
form.append("file", fileInput.files[0]);
form.append("target_lang", "ar");
form.append("inpaint_model", "aot");

const res = await fetch("${base}/translate-image", {
  method: "POST",
  headers: { Authorization: "Bearer ${tokenHint}" },
  body: form,
});
if (!res.ok) throw new Error(await res.text());
imgEl.src = URL.createObjectURL(await res.blob());`;

  $("snippet-python").textContent = `from pathlib import Path
import httpx

BASE = "${base}"
TOKEN = "${tokenHint}"

with Path("page.png").open("rb") as page:
    res = httpx.post(
        f"{BASE}/translate-image",
        headers={"Authorization": f"Bearer {TOKEN}"},
        files={"file": ("page.png", page, "image/png")},
        data={"target_lang": "ar", "inpaint_model": "aot"},
        timeout=180.0,
    )
res.raise_for_status()
Path("translated.png").write_bytes(res.content)`;

  $("snippet-curl").textContent = `curl -sS -D headers.txt -o translated.png \\
  -H "Authorization: Bearer ${tokenHint}" \\
  -F "file=@page.png;type=image/png" \\
  -F "target_lang=ar" \\
  -F "inpaint_model=aot" \\
  ${base}/translate-image`;

  if (!hasToken) {
    $("snippet-curl").textContent = $("snippet-curl").textContent.replace(
      '  -H "Authorization: Bearer OPTIONAL_TOKEN" \\\n',
      ""
    );
  }
}

export function renderIntegration() {
  const info = state.info || {};
  const mode = state.session?.login_mode || info.admin_login_mode || "open";
  $("integration-base").textContent = window.location.origin;
  $("integration-admin-mode").textContent =
    mode === "admin_password"
      ? "ADMIN_PASSWORD"
      : mode === "api_token"
        ? "API_TOKEN fallback"
        : "Open";
  $("integration-token-mode").textContent = info.api_token_required
    ? "API_TOKEN required"
    : "Open (no token)";
  $("integration-max-upload").textContent = formatBytes(info.max_upload_bytes);
  $("integration-max-batch").textContent = `${info.max_batch_pages || "—"} Pages / ${formatBytes(
    info.max_batch_bytes
  )}`;
  $("integration-provider").textContent = (info.provider || "—").split(".").pop() || "—";
  const cors = info.cors_allow_origins || [];
  $("integration-cors").textContent = cors.length ? cors.join(", ") : "disabled";
  $("integration-cors").className = cors.includes("*") ? "pill warn" : "pill ok";
}
