import {
  $,
  authFetch,
  escapeHtml,
  fetchJson,
  formatTime,
  handleUnauthorized,
  showToast,
  statusPillClass,
} from "./core.js";

let queueTimer = null;

export async function refreshQueue() {
  const jobsBody = $("queue-jobs-body");
  const batchesBody = $("queue-batches-body");
  if (!jobsBody || !batchesBody) return;

  try {
    const [{ res: jRes, data: jData }, { res: bRes, data: bData }] = await Promise.all([
      fetchJson("/v2/jobs"),
      fetchJson("/v2/batches"),
    ]);
    if (handleUnauthorized(jRes) || handleUnauthorized(bRes)) return;

    const jobs = jData.jobs || [];
    const batches = bData.batches || [];

    const activeCount =
      jobs.filter((j) => j.status === "queued" || j.status === "running").length +
      batches.filter((b) => b.status === "queued" || b.status === "running").length;
    const badge = $("queue-active-badge");
    if (badge) {
      badge.textContent = String(activeCount);
      badge.classList.toggle("hidden", activeCount === 0);
    }

    jobsBody.innerHTML = jobs.length
      ? jobs
          .map(
            (job) => `
          <tr>
            <td><code>${escapeHtml(job.job_id.slice(0, 10))}</code></td>
            <td><span class="${statusPillClass(job.status)}">${escapeHtml(job.status)}</span></td>
            <td>${escapeHtml(job.detected_source_lang || "—")} · ${job.text_block_count ?? "—"} blocks</td>
            <td>${escapeHtml(formatTime(job.updated_at))}</td>
            <td class="row-actions">
              ${
                job.result_url
                  ? `<a class="btn-secondary btn-sm link-btn" href="${escapeHtml(
                      job.result_url
                    )}" download="translated-${escapeHtml(job.job_id.slice(0, 8))}.png">PNG</a>`
                  : ""
              }
              <button type="button" class="btn-secondary btn-sm" data-delete-job="${escapeHtml(
                job.job_id
              )}">${job.status === "queued" || job.status === "running" ? "Cancel" : "Remove"}</button>
            </td>
          </tr>`
          )
          .join("")
      : '<tr><td colspan="5" class="muted">No async jobs in memory.</td></tr>';

    batchesBody.innerHTML = batches.length
      ? batches
          .map(
            (batch) => `
          <tr>
            <td><code>${escapeHtml(batch.batch_id.slice(0, 10))}</code></td>
            <td><span class="${statusPillClass(batch.status)}">${escapeHtml(batch.status)}</span></td>
            <td>${batch.completed_pages}/${batch.total_pages} (${batch.failed_pages} failed)</td>
            <td>${escapeHtml(formatTime(batch.updated_at))}</td>
            <td class="row-actions">
              ${
                batch.result_url
                  ? `<a class="btn-secondary btn-sm link-btn" href="${escapeHtml(
                      batch.result_url
                    )}">${escapeHtml(batch.output_format || "zip")}</a>`
                  : ""
              }
              <button type="button" class="btn-secondary btn-sm" data-delete-batch="${escapeHtml(
                batch.batch_id
              )}">${batch.status === "queued" || batch.status === "running" ? "Cancel" : "Remove"}</button>
            </td>
          </tr>`
          )
          .join("")
      : '<tr><td colspan="5" class="muted">No batch jobs in memory.</td></tr>';
  } catch (error) {
    showToast(`Failed to refresh queue: ${error.message}`, "err");
  }
}

export function setQueueAutoRefresh(enabled) {
  window.clearInterval(queueTimer);
  queueTimer = null;
  if (enabled) {
    queueTimer = window.setInterval(refreshQueue, 3000);
  }
}

export function wireQueueEvents() {
  $("refresh-queue-btn")?.addEventListener("click", refreshQueue);
  $("queue-auto-refresh")?.addEventListener("change", (event) => {
    setQueueAutoRefresh(event.target.checked);
  });

  document.addEventListener("click", async (event) => {
    const delJob = event.target.closest("[data-delete-job]");
    if (delJob) {
      const id = delJob.dataset.deleteJob;
      const res = await authFetch(`/v2/jobs/${encodeURIComponent(id)}`, { method: "DELETE" });
      if (!handleUnauthorized(res) && res.ok) {
        showToast("Job updated.");
        refreshQueue();
      }
      return;
    }
    const delBatch = event.target.closest("[data-delete-batch]");
    if (delBatch) {
      const id = delBatch.dataset.deleteBatch;
      const res = await authFetch(`/v2/batches/${encodeURIComponent(id)}`, { method: "DELETE" });
      if (!handleUnauthorized(res) && res.ok) {
        showToast("Batch updated.");
        refreshQueue();
      }
    }
  });
}
