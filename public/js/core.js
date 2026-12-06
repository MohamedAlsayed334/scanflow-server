export const PANEL_KEY = "scanflow_admin_panel";
export const SIDEBAR_COLLAPSE_KEY = "scanflow_sidebar_collapsed";
export const SIDEBAR_ENDPOINTS_KEY = "scanflow_sidebar_endpoints_open";

export const PANEL_TITLES = {
  overview: "Dashboard",
  studio: "Translation Studio",
  queue: "Queue & History",
  workflows: "Workflows & Scheduler",
  fonts: "Fonts Manager",
  endpoints: "Endpoints",
  integration: "Frontend Integration",
  docs: "API Docs",
  diagnostics: "Diagnostics",
  settings: "Settings & Tokens",
};

export const state = {
  info: null,
  session: null,
  health: null,
  panel: "overview",
  beforeUrl: null,
  resultUrl: null,
  debugData: null,
  apiToken: undefined,
  toastTimer: null,
  onUnauthorized: null,
};

export const $ = (id) => document.getElementById(id);
export const $$ = (selector) => Array.from(document.querySelectorAll(selector));

export function escapeHtml(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

export function formatBytes(bytes) {
  if (!Number.isFinite(bytes) || bytes <= 0) return "—";
  const units = ["B", "KiB", "MiB", "GiB"];
  let value = bytes;
  let index = 0;
  while (value >= 1024 && index < units.length - 1) {
    value /= 1024;
    index += 1;
  }
  return `${value % 1 === 0 ? value : value.toFixed(1)} ${units[index]}`;
}

export function formatDuration(seconds) {
  if (!Number.isFinite(seconds) || seconds <= 0) return "—";
  if (seconds >= 3600) {
    const hours = seconds / 3600;
    return `${hours % 1 === 0 ? hours : hours.toFixed(1)} h`;
  }
  if (seconds >= 60) return `${Math.round(seconds / 60)} min`;
  return `${Math.round(seconds)} s`;
}

export function formatTime(isoString) {
  if (!isoString) return "—";
  const dt = new Date(isoString);
  if (Number.isNaN(dt.getTime())) return String(isoString);
  return dt.toLocaleString([], {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

export function statusPillClass(status) {
  if (status === "completed") return "pill ok";
  if (status === "running" || status === "queued" || status === "partial_failure") {
    return "pill warn";
  }
  if (status === "failed" || status === "cancelled") return "pill err";
  return "pill";
}

export function methodClass(method) {
  return `method-${String(method).toLowerCase()}`;
}

export function authLabel(auth) {
  if (auth === "public") return "public";
  if (auth === "token") return "API token";
  if (auth === "admin") return "admin session";
  return auth;
}

export function showToast(message, kind = "") {
  const toast = $("toast");
  if (!toast) return;
  toast.textContent = message;
  toast.className = `toast ${kind}`.trim();
  window.clearTimeout(state.toastTimer);
  state.toastTimer = window.setTimeout(() => toast.classList.add("hidden"), 3200);
}

export async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    const area = document.createElement("textarea");
    area.value = text;
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    let ok = false;
    try {
      ok = document.execCommand("copy");
    } catch {
      ok = false;
    }
    document.body.removeChild(area);
    return ok;
  }
}

export function authFetch(path, options = {}) {
  return fetch(path, { credentials: "same-origin", ...options });
}

export async function fetchJson(path, options = {}) {
  const res = await authFetch(path, options);
  const data = await res.json().catch(() => ({}));
  return { res, data };
}

export function handleUnauthorized(res) {
  if (res.status === 401 && typeof state.onUnauthorized === "function") {
    state.onUnauthorized("Your admin session expired or is invalid. Sign in again.");
    return true;
  }
  return false;
}

export async function pollUntilDone(url, onTick, intervalMs = 1200) {
  while (true) {
    const res = await authFetch(url);
    if (handleUnauthorized(res)) throw new Error("Session expired.");
    if (!res.ok) {
      const error = await res.json().catch(() => ({}));
      throw new Error(error.detail || `Polling failed (${res.status})`);
    }
    const body = await res.json();
    onTick(body);
    if (["completed", "partial_failure", "failed", "cancelled"].includes(body.status)) {
      return body;
    }
    await new Promise((resolve) => setTimeout(resolve, intervalMs));
  }
}
