import type { BatchRecord, Health, JobRecord, ServerInfo, SessionInfo, TokenRow, Workflow, WorkflowRun } from './types';

export class ApiError extends Error {
  status: number;
  detail?: string;
  constructor(status: number, message: string, detail?: string) {
    super(message);
    this.status = status;
    this.detail = detail;
  }
}

let onUnauthorized: (() => void) | null = null;
export function setUnauthorizedHandler(fn: (() => void) | null) { onUnauthorized = fn; }

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const res = await fetch(path, { credentials: 'same-origin', ...init });
  if (res.status === 401) {
    onUnauthorized?.();
  }
  const contentType = res.headers.get('content-type') || '';
  const isJson = contentType.includes('application/json');
  const data = isJson ? await res.json().catch(() => null) : await res.text().catch(() => null);
  if (!res.ok) {
    const detail = (data && typeof data === 'object' && 'detail' in data) ? String((data as any).detail) : undefined;
    throw new ApiError(res.status, detail || `Request failed (${res.status})`, detail);
  }
  return data as T;
}

async function requestBlob(path: string, init: RequestInit = {}): Promise<{ blob: Blob; headers: Headers; filename?: string }> {
  const res = await fetch(path, { credentials: 'same-origin', ...init });
  if (res.status === 401) onUnauthorized?.();
  if (!res.ok) {
    const data = await res.json().catch(() => null);
    const detail = (data && typeof data === 'object' && 'detail' in data) ? String((data as any).detail) : undefined;
    throw new ApiError(res.status, detail || `Request failed (${res.status})`, detail);
  }
  const cd = res.headers.get('content-disposition') || '';
  const m = cd.match(/filename="([^"]+)"/);
  return { blob: await res.blob(), headers: res.headers, filename: m?.[1] };
}

export const api = {
  getSession: () => request<SessionInfo>('/admin/session'),
  login: (password: string) => request<{authenticated:boolean; login_mode:string}>('/admin/login', { method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({password}) }),
  logout: () => request<{authenticated:boolean}>('/admin/logout', { method:'POST' }),
  getHealth: async () => {
    const res = await fetch('/health', { credentials:'same-origin' });
    const data = await res.json().catch(() => ({}));
    return { ok: res.ok, status: res.status, data: data as Health };
  },
  getInfo: () => request<ServerInfo>('/v2/info'),

  listJobs: () => request<{jobs: JobRecord[]}>('/v2/jobs'),
  getJob: (id: string) => request<JobRecord>(`/v2/jobs/${encodeURIComponent(id)}`),
  deleteJob: (id: string) => request<{job_id:string; status:string}>(`/v2/jobs/${encodeURIComponent(id)}`, { method:'DELETE' }),
  downloadJobResult: (id: string) => requestBlob(`/v2/jobs/${encodeURIComponent(id)}/result`),

  listBatches: () => request<{batches: BatchRecord[]}>('/v2/batches'),
  getBatch: (id: string) => request<BatchRecord>(`/v2/batches/${encodeURIComponent(id)}`),
  deleteBatch: (id: string) => request<{batch_id:string; status:string}>(`/v2/batches/${encodeURIComponent(id)}`, { method:'DELETE' }),
  downloadBatchResult: (id: string) => requestBlob(`/v2/batches/${encodeURIComponent(id)}/result`),

  listWorkflows: () => request<{workflows: Workflow[]; runs: WorkflowRun[]}>('/v2/workflows'),
  getWorkflowCapabilities: () => request<any>('/v2/workflows/capabilities'),
  saveWorkflow: (payload: any) => request<Workflow>('/v2/workflows', { method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(payload) }),
  deleteWorkflow: (id: string) => request<{deleted:boolean}>(`/v2/workflows/${encodeURIComponent(id)}`, { method:'DELETE' }),
  toggleWorkflow: (id: string) => request<Workflow>(`/v2/workflows/${encodeURIComponent(id)}/toggle`, { method:'POST' }),
  runWorkflow: (id: string) => request<WorkflowRun>(`/v2/workflows/${encodeURIComponent(id)}/run`, { method:'POST' }),
  testWorkflowSource: (payload: any) => request<any>('/v2/workflows/test-source', { method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(payload) }),
  getWorkflowRun: (id: string) => request<WorkflowRun>(`/v2/workflows/runs/${encodeURIComponent(id)}`),
  deleteWorkflowRun: (id: string) => request<WorkflowRun>(`/v2/workflows/runs/${encodeURIComponent(id)}`, { method:'DELETE' }),
  downloadWorkflowRun: (id: string) => requestBlob(`/v2/workflows/runs/${encodeURIComponent(id)}/result`),

  listFonts: () => request<{presets:any[]; custom:any[]; defaults:Record<string,string>}>('/v2/fonts'),
  uploadFont: async (file: File, scripts: string) => {
    const fd = new FormData();
    fd.append('file', file);
    fd.append('scripts', scripts);
    return request<any>('/v2/fonts/upload', { method:'POST', body: fd });
  },
  deleteFont: (id: string) => request<any>(`/v2/fonts/${encodeURIComponent(id)}`, { method:'DELETE' }),
  previewFontUrl: (family: string, targetLang='ar', text='') => `/v2/fonts/preview?family=${encodeURIComponent(family)}&target_lang=${encodeURIComponent(targetLang)}&text=${encodeURIComponent(text)}`,

  listTokens: () => request<{api_token_required:boolean; env_token_configured:boolean; tokens:TokenRow[]}>('/admin/tokens'),
  createToken: (name: string) => request<{id:string; name:string; prefix:string; token:string; created_at:string}>('/admin/tokens', { method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({name}) }),
  deleteToken: (id: string) => request<any>(`/admin/tokens/${encodeURIComponent(id)}`, { method:'DELETE' }),
  getSettings: () => request<{default_inpaint_model:string; auto_text_color:boolean; ocr_retry_enabled:boolean; default_fonts_by_lang:Record<string,string>}>('/admin/settings'),
  updateSettings: (payload: any) => request<any>('/admin/settings', { method:'PUT', headers:{'Content-Type':'application/json'}, body: JSON.stringify(payload) }),
  revealServerToken: () => request<{api_token:string|null; api_token_required:boolean}>('/admin/api-token'),
  verifyToken: (token: string) => request<{valid:boolean; api_token_required:boolean}>('/admin/api-token/verify', { method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({token}) }),

  translateImage: async (form: FormData) => requestBlob('/translate-image', { method:'POST', body: form }),
  submitJob: async (form: FormData) => request<{job_id:string; status:string; status_url:string; result_url:string}>('/v2/jobs', { method:'POST', body: form }),
  submitBatch: async (form: FormData) => request<{batch_id:string; status:string; total_pages:number; status_url:string; result_url:string}>('/v2/batches', { method:'POST', body: form }),
  inspect: async (form: FormData) => request<any>('/v2/debug/inspect', { method:'POST', body: form }),
};

export function downloadBlob(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

export function formatTime(iso?: string | null) {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString([], { month:'short', day:'numeric', hour:'2-digit', minute:'2-digit' });
}

export function formatBytes(n?: number) {
  if (!n || n <= 0) return '—';
  const units = ['B','KB','MB','GB'];
  let v=n, i=0; while(v>=1024 && i<units.length-1){v/=1024;i++;}
  return `${v%1===0?v:v.toFixed(1)} ${units[i]}`;
}
