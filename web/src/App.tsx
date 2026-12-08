import { useCallback, useEffect, useRef, useState } from 'react';
import { api, ApiError, downloadBlob, formatBytes, formatTime, setUnauthorizedHandler } from './api';
import type { BatchRecord, JobRecord, ServerInfo, SessionInfo, Workflow, WorkflowRun } from './types';

type Panel = 'overview' | 'studio' | 'queue' | 'workflows' | 'fonts' | 'settings';
const PANELS: { id: Panel; label: string; hint: string }[] = [
  { id: 'overview', label: 'Overview', hint: 'System status and quick actions' },
  { id: 'studio', label: 'Translation Studio', hint: 'Translate pages and inspect results' },
  { id: 'queue', label: 'Jobs & Batches', hint: 'Track progress and download results' },
  { id: 'workflows', label: 'Workflows', hint: 'Automate recurring translation runs' },
  { id: 'fonts', label: 'Fonts', hint: 'Manage rendering fonts and defaults' },
  { id: 'settings', label: 'Settings & Access', hint: 'Defaults and API access tokens' },
];

type Toast = { id: number; kind: 'ok' | 'err' | 'info'; message: string };

function useToasts() {
  const [toasts, setToasts] = useState<Toast[]>([]);
  const push = useCallback((message: string, kind: Toast['kind'] = 'info') => {
    const id = Date.now() + Math.random();
    setToasts((t) => [...t, { id, kind, message }]);
    setTimeout(() => setToasts((t) => t.filter((x) => x.id !== id)), 3600);
  }, []);
  return { toasts, push };
}

function StatusPill({ status }: { status: string }) {
  const s = status.toLowerCase();
  const cls = ['completed', 'ok', 'online', 'healthy', 'configured'].includes(s) ? 'ok'
    : ['failed', 'cancelled', 'error', 'unavailable', 'unconfigured'].includes(s) ? 'err'
    : ['running', 'queued', 'partial_failure', 'processing'].includes(s) ? 'warn' : 'neutral';
  return <span className={`pill ${cls}`}>{status}</span>;
}

function errMsg(e: unknown) {
  if (e instanceof ApiError) return e.detail || e.message;
  if (e instanceof Error) return e.message;
  return 'Something went wrong.';
}

export default function App() {
  const [panel, setPanel] = useState<Panel>(() => {
    const m = window.location.pathname.match(/^\/admin\/([a-z-]+)/);
    const p = m?.[1] as Panel;
    return PANELS.some(x => x.id === p) ? p : 'overview';
  });
  const [session, setSession] = useState<SessionInfo | null>(null);
  const [sessionLoading, setSessionLoading] = useState(true);
  const [info, setInfo] = useState<ServerInfo | null>(null);
  const [health, setHealth] = useState<{ok:boolean; data?: any; status?: number} | null>(null);
  const [authError, setAuthError] = useState<string | null>(null);
  const { toasts, push } = useToasts();

  const navigate = (p: Panel) => {
    setPanel(p);
    const path = p === 'overview' ? '/admin' : `/admin/${p}`;
    if (window.location.pathname !== path) window.history.pushState({}, '', path);
  };

  useEffect(() => {
    const onPop = () => {
      const m = window.location.pathname.match(/^\/admin\/([a-z-]+)/);
      const p = m?.[1] as Panel;
      setPanel(PANELS.some(x => x.id === p) ? p : 'overview');
    };
    window.addEventListener('popstate', onPop);
    return () => window.removeEventListener('popstate', onPop);
  }, []);

  const loadSession = useCallback(async () => {
    try {
      const s = await api.getSession();
      setSession(s);
      return s;
    } catch (e) {
      setSession({ authenticated: false, admin_auth_required: true, api_token_required: true, login_mode: 'admin_password', session_ttl_seconds: 0 });
      return null;
    } finally {
      setSessionLoading(false);
    }
  }, []);

  const loadCore = useCallback(async () => {
    const [h, i] = await Promise.allSettled([api.getHealth(), api.getInfo()]);
    if (h.status === 'fulfilled') setHealth(h.value); else setHealth({ok:false});
    if (i.status === 'fulfilled') setInfo(i.value);
  }, []);

  useEffect(() => { setUnauthorizedHandler(() => { setSession(s => s ? { ...s, authenticated: false } : s); setAuthError('Your session expired. Please sign in again.'); }); return () => setUnauthorizedHandler(null); }, []);

  useEffect(() => { loadSession().then((s) => { if (s?.authenticated || s?.admin_auth_required === false) loadCore().catch(()=>{}); }); }, [loadSession, loadCore]);

  const handleLogin = async (password: string) => {
    setAuthError(null);
    try {
      await api.login(password);
      const s = await api.getSession();
      setSession(s);
      if (s.authenticated) {
        await loadCore();
        push('Signed in successfully.', 'ok');
      }
    } catch (e) { setAuthError(errMsg(e)); }
  };

  const handleLogout = async () => {
    try { await api.logout(); } catch {}
    setSession(s => s ? { ...s, authenticated: false } : s);
    setInfo(null);
    setAuthError(null);
    push('Signed out.', 'info');
  };

  if (sessionLoading) {
    return <div className="login-wrap"><div className="panel" style={{padding:28}}><span className="muted">Loading…</span></div></div>;
  }

  const needsLogin = !!session?.admin_auth_required && !session?.authenticated;
  if (needsLogin) {
    return <LoginScreen onLogin={handleLogin} error={authError} busy={false} health={health} />;
  }

  return (
    <div className="app">
      <aside className="sidebar">
        <div className="brand">
          <div className="brand-mark">S</div>
          <div>
            <h1>Scanflow</h1>
            <p>Admin Console</p>
          </div>
        </div>
        <nav className="nav">
          <div className="section-label">Workspace</div>
          {PANELS.map(p => (
            <button key={p.id} className={panel===p.id?'active':''} onClick={() => navigate(p.id)}>
              <span>{p.label}</span>
            </button>
          ))}
        </nav>
        <div className="sidebar-foot">
          <div style={{display:'flex',alignItems:'center', marginBottom:8}}>
            <span className={`status-dot ${health?.ok ? 'ok':'err'}`} />
            <strong style={{fontSize:13}}>{health?.ok ? 'Service online' : 'Service unavailable'}</strong>
          </div>
          <div className="small muted" style={{marginBottom:10}}>{info?.provider ? `Provider: ${info.provider}` : 'Checking status…'}</div>
          {session?.admin_auth_required && (
            <button className="btn ghost sm" style={{width:'100%'}} onClick={handleLogout}>Sign out</button>
          )}
        </div>
      </aside>
      <main className="main">
        <div className="topbar">
          <div>
            <h2>{PANELS.find(p=>p.id===panel)?.label}</h2>
            <p>{PANELS.find(p=>p.id===panel)?.hint}</p>
          </div>
          <div className="topbar-actions">
            <button className="btn ghost" onClick={() => { loadCore(); push('Status refreshed.'); }} disabled={false}>Refresh status</button>
          </div>
        </div>

        {panel === 'overview' && <Overview info={info} health={health} onGo={navigate} />}
        {panel === 'studio' && <Studio info={info} push={push} />}
        {panel === 'queue' && <Queue push={push} />}
        {panel === 'workflows' && <Workflows push={push} info={info} />}
        {panel === 'fonts' && <Fonts push={push} />}
        {panel === 'settings' && <Settings push={push} info={info} session={session} />}
      </main>

      <div className="toast-wrap">
        {toasts.map(t => <div key={t.id} className={`toast ${t.kind==='ok'?'ok':t.kind==='err'?'err':''}`}>{t.message}</div>)}
      </div>
    </div>
  );
}

function LoginScreen({ onLogin, error, health }: { onLogin: (p:string)=>Promise<void>; error: string|null; busy?: boolean; health: {ok:boolean; data?:any}|null }) {
  const [password, setPassword] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [show, setShow] = useState(false);
  const canSubmit = !submitting && password.trim().length > 0;
  return (
    <div className="login-wrap">
      <div className="login-card">
        <div className="login-hero">
          <div className="eyebrow">Scanflow Server</div>
          <h1>Comic &amp; manga translation, managed professionally.</h1>
          <p>Run translations, monitor jobs, automate workflows, and manage fonts and access from one clean admin console.</p>
          <div className="feature-list">
            <span>Translation Studio</span>
            <span>Job &amp; Batch Tracking</span>
            <span>Workflow Automation</span>
            <span>Font Management</span>
          </div>
        </div>
        <div className="login-form">
          <div style={{display:'flex', justifyContent:'space-between', alignItems:'center', marginBottom:18}}>
            <div>
              <h2 style={{margin:0}}>Sign in</h2>
              <p className="muted" style={{margin:'6px 0 0'}}>Sign in to manage translations, workflows, and settings.</p>
            </div>
            <span className={`pill ${health?.ok ? 'ok':'err'}`}>{health?.ok ? 'Online' : 'Offline'}</span>
          </div>
          {error && <div className="banner err">{error}</div>}
          <form onSubmit={async (e)=>{ e.preventDefault(); if (submitting) return; setSubmitting(true); try { await onLogin(password); } finally { setSubmitting(false); } }}>
            <div className="field">
              <label htmlFor="password">Password</label>
              <div className="row" style={{gap:8}}>
                <input id="password" type={show ? 'text':'password'} value={password} onChange={e=>setPassword(e.target.value)} placeholder="Enter your password" autoFocus />
                <button type="button" className="btn ghost" style={{flex:'0 0 auto'}} onClick={()=>setShow(s=>!s)}>{show?'Hide':'Show'}</button>
              </div>
            </div>
            <button className="btn primary" type="submit" disabled={!canSubmit} style={{width:'100%', marginTop:6}}>
              {submitting ? 'Signing in…' : 'Sign in'}
            </button>
          </form>
          <p className="small muted" style={{marginTop:16, lineHeight:1.6}}>
            Access is protected. If you need access, contact your server administrator.
          </p>
        </div>
      </div>
    </div>
  );
}

function Overview({ info, health, onGo }: { info: ServerInfo|null; health: {ok:boolean;data?:any;status?:number}|null; onGo:(p:Panel)=>void }) {
  const h = health?.data;
  return (
    <div className="grid" style={{gap:16}}>
      <div className="grid cards">
        <div className="card"><div className="label">Service</div><div className="value">{health?.ok ? 'Online' : 'Unavailable'}</div><div className="sub">{h?.provider ? `Provider: ${h.provider}` : 'Health check pending'}</div></div>
        <div className="card"><div className="label">Default model</div><div className="value" style={{fontSize:20}}>{info?.default_inpaint_model || '—'}</div><div className="sub">Inpainting model for new jobs</div></div>
        <div className="card"><div className="label">Languages</div><div className="value">{info?.v2_target_languages?.length ?? '—'}</div><div className="sub">Supported target languages</div></div>
        <div className="card"><div className="label">Auth</div><div className="value" style={{fontSize:20}}>{info?.admin_auth_required ? 'Protected' : 'Open'}</div><div className="sub">{info?.api_token_required ? 'API token required' : 'No API token required'}</div></div>
      </div>

      <div className="split">
        <div className="panel">
          <div className="panel-header"><div><h3>Quick actions</h3><p>Common tasks to get you moving.</p></div></div>
          <div className="panel-body row" style={{alignItems:'stretch'}}>
            <button className="btn primary" onClick={()=>onGo('studio')}>Open Translation Studio</button>
            <button className="btn" onClick={()=>onGo('queue')}>View jobs &amp; batches</button>
            <button className="btn" onClick={()=>onGo('workflows')}>Manage workflows</button>
            <button className="btn" onClick={()=>onGo('fonts')}>Manage fonts</button>
          </div>
        </div>
        <div className="panel">
          <div className="panel-header"><div><h3>Runtime details</h3><p>Current server configuration.</p></div></div>
          <div className="panel-body">
            <table>
              <tbody>
                <tr><th>Version</th><td>{info?.version || '—'}</td></tr>
                <tr><th>Provider</th><td>{info?.provider || '—'}</td></tr>
                <tr><th>Upload limit</th><td>{formatBytes(info?.max_upload_bytes)}</td></tr>
                <tr><th>Max batch pages</th><td>{info?.max_batch_pages ?? '—'}</td></tr>
                <tr><th>OCR retry</th><td>{info?.ocr_retry_enabled ? 'Enabled' : 'Disabled'}</td></tr>
              </tbody>
            </table>
          </div>
        </div>
      </div>
    </div>
  );
}

function Studio({ info, push }: { info: ServerInfo|null; push:(m:string,k?:any)=>void }) {
  const [file, setFile] = useState<File|null>(null);
  const [preview, setPreview] = useState<string|null>(null);
  const [resultUrl, setResultUrl] = useState<string|null>(null);
  const [targetLang, setTargetLang] = useState('en');
  const [sourceLang, setSourceLang] = useState('');
  const [inpaint, setInpaint] = useState('');
  const [fontFamily, setFontFamily] = useState('');
  const [extra, setExtra] = useState('');
  const [mode, setMode] = useState<'sync'|'async'|'inspect'>('sync');
  const [busy, setBusy] = useState(false);
  const [meta, setMeta] = useState<any>(null);
  const [error, setError] = useState<string|null>(null);
  const [inspect, setInspect] = useState<any>(null);
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => { if (info?.default_inpaint_model && !inpaint) setInpaint(info.default_inpaint_model); }, [info, inpaint]);
  useEffect(() => { if (!file) { setPreview(null); return; } const u = URL.createObjectURL(file); setPreview(u); return () => URL.revokeObjectURL(u); }, [file]);

  const pick = (f: File | null | undefined) => {
    if (!f) return;
    if (!/^image\/(png|jpeg|webp)$/.test(f.type) && !/\.(png|jpe?g|webp)$/i.test(f.name)) {
      setError('Please choose a PNG, JPEG, or WebP image.'); return;
    }
    setError(null); setFile(f); setResultUrl(null); setInspect(null); setMeta(null);
  };

  const run = async () => {
    if (!file || busy) return;
    setBusy(true); setError(null); setMeta(null);
    try {
      const fd = new FormData();
      fd.append('file', file);
      fd.append('target_lang', targetLang);
      if (sourceLang) fd.append('source_lang', sourceLang);
      if (extra.trim()) fd.append('extra_context', extra.trim());
      if (inpaint) fd.append('inpaint_model', inpaint);
      if (fontFamily) fd.append('font_family', fontFamily);

      if (mode === 'inspect') {
        const data = await api.inspect(fd);
        setInspect(data);
        setResultUrl(data.final_png || null);
        setMeta({ detected_source_lang: data.detected_source_lang, text_block_count: data.text_block_count, inpaint_model: data.inpaint_model, font_family: data.font_family });
        push('Inspection completed.', 'ok');
      } else if (mode === 'async') {
        const job = await api.submitJob(fd);
        push(`Job queued (${job.job_id.slice(0,8)}).`, 'ok');
        // poll
        let done = false;
        while (!done) {
          await new Promise(r=>setTimeout(r, 1200));
          const j = await api.getJob(job.job_id);
          setMeta(j);
          if (j.status === 'completed') {
            const res = await api.downloadJobResult(job.job_id);
            if (resultUrl) URL.revokeObjectURL(resultUrl);
            setResultUrl(URL.createObjectURL(res.blob));
            done = true; push('Translation completed.', 'ok');
          } else if (['failed','cancelled'].includes(j.status)) {
            throw new Error(j.error || `Job ${j.status}`);
          }
        }
      } else {
        const res = await api.translateImage(fd);
        if (resultUrl && resultUrl.startsWith('blob:')) URL.revokeObjectURL(resultUrl);
        setResultUrl(URL.createObjectURL(res.blob));
        setMeta({
          detected_source_lang: res.headers.get('x-detected-source-lang'),
          text_block_count: res.headers.get('x-text-block-count'),
          inpaint_model: res.headers.get('x-inpaint-model'),
          font_family: res.headers.get('x-font-family'),
        });
        push('Translation completed.', 'ok');
      }
    } catch (e) { setError(errMsg(e)); push(errMsg(e), 'err'); }
    finally { setBusy(false); }
  };

  const download = () => {
    if (!resultUrl) return;
    const a = document.createElement('a');
    a.href = resultUrl;
    a.download = `translated-${(file?.name || 'page').replace(/\.[^.]+$/, '')}.png`;
    a.click();
  };

  return (
    <div className="grid" style={{gap:16}}>
      <div className="panel">
        <div className="panel-header"><div><h3>Translate a page</h3><p>Upload a page image, choose options, and run translation.</p></div></div>
        <div className="panel-body">
          {error && <div className="banner err">{error}</div>}
          <div className="split">
            <div>
              <div className="field">
                <label>Page image</label>
                <div className={`dropzone ${file ? '' : ''}`} onDragOver={e=>e.preventDefault()} onDrop={e=>{e.preventDefault(); pick(e.dataTransfer.files?.[0]);}}>
                  <p style={{marginTop:0}}>{file ? <><strong>{file.name}</strong> <span className="muted">({formatBytes(file.size)})</span></> : 'Drag and drop an image here, or choose a file.'}</p>
                  <div className="row" style={{justifyContent:'center'}}>
                    <button className="btn" type="button" onClick={()=>inputRef.current?.click()}>Choose file</button>
                    {file && <button className="btn ghost" type="button" onClick={()=>{setFile(null); setResultUrl(null); setInspect(null); setMeta(null);}}>Remove</button>}
                  </div>
                  <input ref={inputRef} type="file" accept="image/png,image/jpeg,image/webp" style={{display:'none'}} onChange={e=>pick(e.target.files?.[0])} />
                </div>
              </div>
              <div className="row">
                <div className="field"><label>Target language</label>
                  <select value={targetLang} onChange={e=>setTargetLang(e.target.value)}>
                    {(info?.v2_target_languages || ['en','ar']).map(l => <option key={l} value={l}>{l}</option>)}
                  </select>
                </div>
                <div className="field"><label>Source language</label>
                  <select value={sourceLang} onChange={e=>setSourceLang(e.target.value)}>
                    <option value="">Auto-detect</option>
                    {(info?.v2_source_languages || []).map(l => <option key={l} value={l}>{l}</option>)}
                  </select>
                </div>
              </div>
              <div className="row">
                <div className="field"><label>Inpainting model</label>
                  <select value={inpaint} onChange={e=>setInpaint(e.target.value)}>
                    {(info?.inpaint_models || ['aot','lama']).map(m => <option key={m} value={m}>{m}</option>)}
                  </select>
                </div>
                <div className="field"><label>Mode</label>
                  <select value={mode} onChange={e=>setMode(e.target.value as any)}>
                    <option value="sync">Translate now (sync)</option>
                    <option value="async">Queue as job (async)</option>
                    <option value="inspect">Inspect layers (debug)</option>
                  </select>
                </div>
              </div>
              <div className="field"><label>Font (optional)</label>
                <select value={fontFamily} onChange={e=>setFontFamily(e.target.value)}>
                  <option value="">Default / auto</option>
                  {(info?.font_presets || []).map((f:any)=><option key={f.family} value={f.family}>{f.family}</option>)}
                  {(info?.custom_fonts || []).map((f:any)=><option key={f.id} value={f.family}>{f.family} (custom)</option>)}
                </select>
              </div>
              <div className="field"><label>Extra context (optional)</label>
                <textarea value={extra} onChange={e=>setExtra(e.target.value)} placeholder="Character names, tone, glossary hints…" />
              </div>
              <div className="row" style={{justifyContent:'flex-start'}}>
                <button className="btn primary" onClick={run} disabled={!file || busy}>{busy ? 'Working…' : (mode==='inspect'?'Run inspection':'Translate page')}</button>
                {resultUrl && <button className="btn" onClick={download} disabled={busy}>Download PNG</button>}
              </div>
            </div>
            <div>
              <div className="preview-grid">
                <div>
                  <div className="field"><label>Original</label></div>
                  {preview ? <img className="preview" src={preview} alt="Original page" /> : <div className="empty">No image selected.</div>}
                </div>
                <div>
                  <div className="field"><label>Result</label></div>
                  {resultUrl ? <img className="preview" src={resultUrl} alt="Translated result" /> : <div className="empty">{busy ? 'Processing…' : 'The translated result will appear here.'}</div>}
                </div>
              </div>
              {meta && (
                <div style={{marginTop:14}}>
                  <div className="meta">
                    {meta.detected_source_lang && <span className="kv"><strong>Source:</strong> {meta.detected_source_lang}</span>}
                    {meta.text_block_count != null && <span className="kv"><strong>Text blocks:</strong> {String(meta.text_block_count)}</span>}
                    {meta.status && <span className="kv"><strong>Status:</strong> {meta.status}</span>}
                    {meta.inpaint_model && <span className="kv"><strong>Inpaint:</strong> {meta.inpaint_model}</span>}
                  </div>
                </div>
              )}
              {inspect && (
                <div style={{marginTop:16}}>
                  <div className="field"><label>Inspection layers</label></div>
                  <div className="grid" style={{gridTemplateColumns:'repeat(3, minmax(0,1fr))', gap:10}}>
                    {inspect.boxes_png && <figure style={{margin:0}}><img className="preview" src={inspect.boxes_png} alt="Detected boxes"/><figcaption className="small muted" style={{marginTop:6}}>Detected boxes</figcaption></figure>}
                    {inspect.mask_png && <figure style={{margin:0}}><img className="preview" src={inspect.mask_png} alt="Mask"/><figcaption className="small muted" style={{marginTop:6}}>Mask</figcaption></figure>}
                    {inspect.cleaned_png && <figure style={{margin:0}}><img className="preview" src={inspect.cleaned_png} alt="Cleaned"/><figcaption className="small muted" style={{marginTop:6}}>Cleaned page</figcaption></figure>}
                  </div>
                </div>
              )}
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}

function Queue({ push }: { push:(m:string,k?:any)=>void }) {
  const [jobs, setJobs] = useState<JobRecord[]>([]);
  const [batches, setBatches] = useState<BatchRecord[]>([]);
  const [loading, setLoading] = useState(true);
  const [busyId, setBusyId] = useState<string|null>(null);
  const [auto, setAuto] = useState(true);
  const timer = useRef<number | null>(null);

  const load = useCallback(async (silent=false) => {
    if (!silent) setLoading(true);
    try {
      const [j,b] = await Promise.all([api.listJobs(), api.listBatches()]);
      setJobs(j.jobs || []);
      setBatches(b.batches || []);
    } catch (e) { if (!silent) push(errMsg(e), 'err'); }
    finally { if (!silent) setLoading(false); }
  }, [push]);

  useEffect(() => { load(); }, [load]);
  useEffect(() => {
    if (timer.current) window.clearInterval(timer.current);
    if (auto) timer.current = window.setInterval(() => { load(true).catch(()=>{}); }, 3000);
    return () => { if (timer.current) window.clearInterval(timer.current); };
  }, [auto, load]);

  const act = async (id: string, fn: ()=>Promise<any>, okMsg: string) => {
    setBusyId(id);
    try { await fn(); push(okMsg,'ok'); await load(true); } catch(e){ push(errMsg(e),'err'); } finally { setBusyId(null); }
  };

  const downloadJob = async (id: string) => {
    setBusyId(id);
    try { const r = await api.downloadJobResult(id); downloadBlob(r.blob, r.filename || `translated-${id.slice(0,8)}.png`); }
    catch(e){ push(errMsg(e),'err'); } finally { setBusyId(null); }
  };
  const downloadBatch = async (id: string) => {
    setBusyId(id);
    try { const r = await api.downloadBatchResult(id); downloadBlob(r.blob, r.filename || `translated-${id.slice(0,8)}.zip`); }
    catch(e){ push(errMsg(e),'err'); } finally { setBusyId(null); }
  };

  return (
    <div className="grid" style={{gap:16}}>
      <div className="panel">
        <div className="panel-header">
          <div><h3>Jobs</h3><p>Single-page translation jobs.</p></div>
          <div className="row" style={{flex:'0 0 auto'}}>
            <label className="small muted" style={{display:'flex',alignItems:'center',gap:8}}><input type="checkbox" checked={auto} onChange={e=>setAuto(e.target.checked)} /> Auto refresh</label>
            <button className="btn ghost" onClick={()=>load()} disabled={loading}>{loading?'Refreshing…':'Refresh'}</button>
          </div>
        </div>
        <div className="panel-body table-wrap">
          {jobs.length === 0 && !loading ? <div className="empty">No jobs yet. Translations you queue will appear here.</div> : (
            <table>
              <thead><tr><th>Job</th><th>Status</th><th>Details</th><th>Updated</th><th>Actions</th></tr></thead>
              <tbody>
                {jobs.map(j => (
                  <tr key={j.job_id}>
                    <td><code>{j.job_id.slice(0,12)}</code></td>
                    <td><StatusPill status={j.status} /></td>
                    <td className="muted">{j.detected_source_lang ? `${j.detected_source_lang} · ` : ''}{j.text_block_count != null ? `${j.text_block_count} blocks` : '—'}{j.error ? <div style={{color:'#ffb3b3', marginTop:4}}>{j.error}</div> : null}</td>
                    <td className="muted">{formatTime(j.updated_at)}</td>
                    <td>
                      <div className="row" style={{gap:8, flexWrap:'wrap'}}>
                        {j.status === 'completed' && <button className="btn sm" disabled={busyId===j.job_id} onClick={()=>downloadJob(j.job_id)}>Download</button>}
                        <button className="btn ghost sm" disabled={busyId===j.job_id} onClick={()=>act(j.job_id, ()=>api.deleteJob(j.job_id), (j.status==='queued'||j.status==='running')?'Job cancelled.':'Job removed.')}>{(j.status==='queued'||j.status==='running')?'Cancel':'Remove'}</button>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      </div>

      <div className="panel">
        <div className="panel-header"><div><h3>Batches</h3><p>Multi-page or archive translation batches.</p></div></div>
        <div className="panel-body table-wrap">
          {batches.length === 0 && !loading ? <div className="empty">No batches yet.</div> : (
            <table>
              <thead><tr><th>Batch</th><th>Status</th><th>Progress</th><th>Updated</th><th>Actions</th></tr></thead>
              <tbody>
                {batches.map(b => (
                  <tr key={b.batch_id}>
                    <td><code>{b.batch_id.slice(0,12)}</code></td>
                    <td><StatusPill status={b.status} /></td>
                    <td className="muted">{b.completed_pages}/{b.total_pages} done{b.failed_pages ? ` · ${b.failed_pages} failed` : ''}{b.error ? <div style={{color:'#ffb3b3', marginTop:4}}>{b.error}</div> : null}</td>
                    <td className="muted">{formatTime(b.updated_at)}</td>
                    <td>
                      <div className="row" style={{gap:8, flexWrap:'wrap'}}>
                        {b.result_url && b.status !== 'running' && b.status !== 'queued' && <button className="btn sm" disabled={busyId===b.batch_id} onClick={()=>downloadBatch(b.batch_id)}>Download</button>}
                        <button className="btn ghost sm" disabled={busyId===b.batch_id} onClick={()=>act(b.batch_id, ()=>api.deleteBatch(b.batch_id), (b.status==='queued'||b.status==='running')?'Batch cancelled.':'Batch removed.')}>{(b.status==='queued'||b.status==='running')?'Cancel':'Remove'}</button>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      </div>
    </div>
  );
}

function Fonts({ push }: { push:(m:string,k?:any)=>void }) {
  const [data, setData] = useState<{presets:any[]; custom:any[]; defaults:Record<string,string>} | null>(null);
  const [loading, setLoading] = useState(true);
  const [file, setFile] = useState<File|null>(null);
  const [scripts, setScripts] = useState('ar,en');
  const [busy, setBusy] = useState(false);
  const [previewFamily, setPreviewFamily] = useState('');
  const [previewUrl, setPreviewUrl] = useState<string>('');

  const load = useCallback(async () => {
    setLoading(true);
    try { setData(await api.listFonts()); } catch(e){ push(errMsg(e),'err'); } finally { setLoading(false); }
  }, [push]);
  useEffect(()=>{ load(); }, [load]);

  const upload = async () => {
    if (!file || busy) return;
    const ext = file.name.toLowerCase();
    if (!ext.endsWith('.ttf') && !ext.endsWith('.otf')) { push('Please select a .ttf or .otf font file.', 'err'); return; }
    setBusy(true);
    try { await api.uploadFont(file, scripts); setFile(null); push('Font uploaded.', 'ok'); await load(); }
    catch(e){ push(errMsg(e),'err'); } finally { setBusy(false); }
  };

  const remove = async (id: string) => {
    if (!confirm('Delete this custom font?')) return;
    setBusy(true);
    try { await api.deleteFont(id); push('Font deleted.', 'ok'); await load(); }
    catch(e){ push(errMsg(e),'err'); } finally { setBusy(false); }
  };

  const previewFamilyNow = async (family: string) => {
    const f = family || previewFamily;
    if (!f) return;
    setPreviewFamily(f);
    try {
      const res = await fetch(api.previewFontUrl(f, 'ar', ''), { credentials:'same-origin' });
      if (!res.ok) {
        const data = await res.json().catch(()=>null);
        throw new Error((data && data.detail) || 'Preview failed');
      }
      const blob = await res.blob();
      setPreviewUrl((old) => { if (old) URL.revokeObjectURL(old); return URL.createObjectURL(blob); });
    } catch(e){ push(errMsg(e),'err'); }
  };
  const preview = () => { void previewFamilyNow(previewFamily); };

  return (
    <div className="grid" style={{gap:16}}>
      <div className="panel">
        <div className="panel-header"><div><h3>Upload custom font</h3><p>Add a .ttf or .otf font for rendering translated text.</p></div></div>
        <div className="panel-body">
          <div className="row">
            <div className="field"><label>Font file</label><input type="file" accept=".ttf,.otf" onChange={e=>setFile(e.target.files?.[0] || null)} /></div>
            <div className="field"><label>Scripts / languages</label><input value={scripts} onChange={e=>setScripts(e.target.value)} placeholder="ar,en" /></div>
          </div>
          <button className="btn primary" onClick={upload} disabled={!file || busy}>{busy?'Uploading…':'Upload font'}</button>
        </div>
      </div>

      <div className="split">
        <div className="panel">
          <div className="panel-header"><div><h3>Available fonts</h3><p>Built-in presets and uploaded custom fonts.</p></div><button className="btn ghost" onClick={load} disabled={loading}>{loading?'Refreshing…':'Refresh'}</button></div>
          <div className="panel-body table-wrap">
            <table>
              <thead><tr><th>Family</th><th>Type</th><th>Scripts</th><th>Action</th></tr></thead>
              <tbody>
                {(data?.presets||[]).map((f:any)=> (
                  <tr key={f.family}><td>{f.family}</td><td className="muted">Preset</td><td className="muted">{(f.scripts||[]).join(', ')}</td><td><button className="btn ghost sm" onClick={()=>previewFamilyNow(f.family)}>Preview</button></td></tr>
                ))}
                {(data?.custom||[]).map((f:any)=> (
                  <tr key={f.id}><td>{f.family}</td><td className="muted">Custom</td><td className="muted">{(f.scripts||[]).join(', ')}</td><td><div className="row" style={{gap:8}}><button className="btn ghost sm" onClick={()=>{setPreviewFamily(f.family);}}>Select</button><button className="btn danger sm" disabled={busy} onClick={()=>remove(f.id)}>Delete</button></div></td></tr>
                ))}
                {!loading && !data?.presets?.length && !data?.custom?.length && <tr><td colSpan={4} className="muted">No fonts found.</td></tr>}
              </tbody>
            </table>
          </div>
        </div>
        <div className="panel">
          <div className="panel-header"><div><h3>Preview</h3><p>Render a sample with the selected font.</p></div></div>
          <div className="panel-body">
            <div className="row">
              <div className="field"><label>Font family</label><input value={previewFamily} onChange={e=>setPreviewFamily(e.target.value)} placeholder="Choose a font" /></div>
              <div style={{flex:'0 0 auto', alignSelf:'end', marginBottom:14}}><button className="btn" onClick={preview} disabled={!previewFamily}>Preview</button></div>
            </div>
            {previewUrl ? <img className="preview" src={previewUrl} alt="Font preview" /> : <div className="empty">Select a font and click Preview.</div>}
          </div>
        </div>
      </div>
    </div>
  );
}

function Settings({ push, info, session }: { push:(m:string,k?:any)=>void; info: ServerInfo|null; session: SessionInfo|null }) {
  const [tokens, setTokens] = useState<any[]>([]);
  const [envConfigured, setEnvConfigured] = useState(false);
  const [tokenRequired, setTokenRequired] = useState(false);
  const [newName, setNewName] = useState('');
  const [createdToken, setCreatedToken] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [settings, setSettings] = useState<any>(null);
  const [serverToken, setServerToken] = useState<string | null>(null);
  const [showServerToken, setShowServerToken] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [t, s] = await Promise.all([api.listTokens(), api.getSettings()]);
      setTokens(t.tokens || []);
      setEnvConfigured(!!t.env_token_configured);
      setTokenRequired(!!t.api_token_required);
      setSettings(s);
    } catch(e){ push(errMsg(e),'err'); }
    finally { setLoading(false); }
  }, [push]);
  useEffect(()=>{ load(); }, [load]);

  const create = async () => {
    if (busy) return;
    setBusy(true);
    try {
      const r = await api.createToken(newName.trim() || 'API Token');
      setCreatedToken(r.token);
      setNewName('');
      try { await navigator.clipboard.writeText(r.token); push('Token created and copied to clipboard.', 'ok'); }
      catch { push('Token created. Copy it now — it will not be shown again.', 'ok'); }
      await load();
    } catch(e){ push(errMsg(e),'err'); } finally { setBusy(false); }
  };

  const revoke = async (id: string) => {
    if (!confirm('Revoke this token? Applications using it will lose access.')) return;
    setBusy(true);
    try { await api.deleteToken(id); push('Token revoked.', 'ok'); await load(); }
    catch(e){ push(errMsg(e),'err'); } finally { setBusy(false); }
  };

  const saveSettings = async () => {
    if (!settings || busy) return;
    setBusy(true);
    try { await api.updateSettings(settings); push('Settings saved.', 'ok'); await load(); }
    catch(e){ push(errMsg(e),'err'); } finally { setBusy(false); }
  };

  const revealServerToken = async () => {
    if (showServerToken) { setShowServerToken(false); return; }
    setBusy(true);
    try {
      const r = await api.revealServerToken();
      setServerToken(r.api_token || '');
      setShowServerToken(true);
    } catch(e){ push(errMsg(e),'err'); } finally { setBusy(false); }
  };

  const copy = async (text: string, msg: string) => {
    try { await navigator.clipboard.writeText(text); push(msg, 'ok'); }
    catch { push('Could not copy to clipboard.', 'err'); }
  };

  return (
    <div className="grid" style={{gap:16}}>
      <div className="panel">
        <div className="panel-header"><div><h3>Runtime defaults</h3><p>Default settings applied to new translation jobs.</p></div></div>
        <div className="panel-body">
          {settings ? (
            <>
              <div className="row">
                <div className="field">
                  <label>Default inpainting model</label>
                  <select value={settings.default_inpaint_model || info?.default_inpaint_model || 'aot'} onChange={e=>setSettings({...settings, default_inpaint_model:e.target.value})}>
                    {(info?.inpaint_models || ['aot','lama']).map((m:string)=><option key={m} value={m}>{m}</option>)}
                  </select>
                </div>
                <div className="field">
                  <label>OCR retry</label>
                  <select value={settings.ocr_retry_enabled ? 'yes':'no'} onChange={e=>setSettings({...settings, ocr_retry_enabled: e.target.value==='yes'})}>
                    <option value="yes">Enabled</option>
                    <option value="no">Disabled</option>
                  </select>
                </div>
                <div className="field">
                  <label>Automatic text color</label>
                  <select value={settings.auto_text_color ? 'yes':'no'} onChange={e=>setSettings({...settings, auto_text_color: e.target.value==='yes'})}>
                    <option value="yes">Enabled</option>
                    <option value="no">Disabled</option>
                  </select>
                </div>
              </div>
              <button className="btn primary" onClick={saveSettings} disabled={busy}>{busy ? 'Saving…' : 'Save settings'}</button>
            </>
          ) : <div className="muted">{loading ? 'Loading settings…' : 'Settings unavailable.'}</div>}
        </div>
      </div>

      <div className="panel">
        <div className="panel-header">
          <div>
            <h3>API access tokens</h3>
            <p>Create and manage tokens for programmatic API access.</p>
          </div>
          <span className={`pill ${tokenRequired ? 'ok':'warn'}`}>{tokenRequired ? 'Token required' : 'Open access'}</span>
        </div>
        <div className="panel-body">
          {envConfigured && (
            <div className="banner" style={{marginBottom:16}}>
              <div className="row" style={{justifyContent:'space-between', alignItems:'center'}}>
                <div>
                  <strong>Primary server token</strong>
                  <div className="small muted" style={{marginTop:4}}>A server-configured token is active. You can reveal or copy it if you have admin access.</div>
                </div>
                <div className="row" style={{flex:'0 0 auto'}}>
                  <button className="btn ghost sm" onClick={revealServerToken} disabled={busy}>{showServerToken ? 'Hide' : 'Reveal'}</button>
                  <button className="btn ghost sm" onClick={async()=>{ 
                    const t = serverToken ?? (await api.revealServerToken()).api_token ?? '';
                    setServerToken(t); await copy(t, 'Server token copied.');
                  }} disabled={busy}>Copy</button>
                </div>
              </div>
              {showServerToken && (
                <div style={{marginTop:10}}>
                  <input readOnly value={serverToken || 'No server token configured.'} />
                </div>
              )}
            </div>
          )}

          <div className="field" style={{maxWidth:520}}>
            <label>Create a new token</label>
            <div className="row">
              <input value={newName} onChange={e=>setNewName(e.target.value)} placeholder="Token name (e.g. CI pipeline)" />
              <button className="btn primary" style={{flex:'0 0 auto'}} onClick={create} disabled={busy}>{busy ? 'Creating…' : 'Create token'}</button>
            </div>
            <div className="help">The token value is shown only once after creation. Store it securely.</div>
          </div>

          {createdToken && (
            <div className="banner ok">
              <strong>New token (copy now)</strong>
              <div className="row" style={{marginTop:8}}>
                <input readOnly value={createdToken} />
                <button className="btn ghost sm" style={{flex:'0 0 auto'}} onClick={()=>copy(createdToken,'Token copied.')}>Copy</button>
              </div>
            </div>
          )}

          <div className="table-wrap" style={{marginTop:16}}>
            <table>
              <thead><tr><th>Name</th><th>Prefix</th><th>Created</th><th>Last used</th><th>Action</th></tr></thead>
              <tbody>
                {tokens.map((t:any)=> (
                  <tr key={t.id}>
                    <td><strong>{t.name}</strong></td>
                    <td><code>{t.prefix}…</code></td>
                    <td className="muted">{formatTime(t.created_at)}</td>
                    <td className="muted">{formatTime(t.last_used_at)}</td>
                    <td><button className="btn danger sm" disabled={busy} onClick={()=>revoke(t.id)}>Revoke</button></td>
                  </tr>
                ))}
                {!loading && tokens.length === 0 && <tr><td colSpan={5} className="muted">No saved tokens yet.</td></tr>}
              </tbody>
            </table>
          </div>
        </div>
      </div>

      <div className="panel">
        <div className="panel-header"><div><h3>Session</h3><p>Current admin session details.</p></div></div>
        <div className="panel-body">
          <table>
            <tbody>
              <tr><th>Access mode</th><td>{session?.admin_auth_required ? 'Password protected' : 'Open access'}</td></tr>
              <tr><th>API protection</th><td>{session?.api_token_required ? 'API token required' : 'No API token required'}</td></tr>
              <tr><th>Session timeout</th><td>{session?.session_ttl_seconds ? `${Math.round(session.session_ttl_seconds/3600)} hours` : '—'}</td></tr>
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}

function Workflows({ push, info }: { push:(m:string,k?:any)=>void; info: ServerInfo|null }) {
  const [workflows, setWorkflows] = useState<Workflow[]>([]);
  const [runs, setRuns] = useState<WorkflowRun[]>([]);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState<string | null>(null);
  const [showForm, setShowForm] = useState(false);
  const [editing, setEditing] = useState<Workflow | null>(null);
  const [form, setForm] = useState<any>(defaultWorkflow(info));
  const [selectedRun, setSelectedRun] = useState<WorkflowRun | null>(null);

  const load = useCallback(async (silent=false) => {
    if (!silent) setLoading(true);
    try {
      const data = await api.listWorkflows();
      setWorkflows(data.workflows || []);
      setRuns(data.runs || []);
      if (selectedRun) {
        const fresh = (data.runs || []).find((r:any)=>r.run_id===selectedRun.run_id);
        if (fresh) setSelectedRun(fresh);
      }
    } catch(e){ if(!silent) push(errMsg(e),'err'); }
    finally { if(!silent) setLoading(false); }
  }, [push, selectedRun]);

  useEffect(()=>{ load(); }, []); // eslint-disable-line
  useEffect(()=>{ const t = window.setInterval(()=>load(true), 4000); return ()=>window.clearInterval(t); }, [load]);

  const openCreate = () => { setEditing(null); setForm(defaultWorkflow(info)); setShowForm(true); };
  const openEdit = (wf: Workflow) => {
    setEditing(wf);
    setForm({
      workflow_id: wf.workflow_id,
      name: wf.name, description: wf.description || '',
      source_type: wf.source_type, source_config: { ...wf.source_config },
      destination_type: wf.destination_type, destination_config: { ...wf.destination_config },
      pipeline_config: { ...wf.pipeline_config },
      trigger_type: wf.trigger_type, trigger_config: { ...wf.trigger_config },
      enabled: wf.enabled,
    });
    setShowForm(true);
  };

  const save = async () => {
    if (busy) return;
    if (!form.name.trim()) { push('Workflow name is required.', 'err'); return; }
    setBusy('save');
    try {
      const payload = normalizeWorkflowPayload(form);
      await api.saveWorkflow(payload);
      push(editing ? 'Workflow updated.' : 'Workflow created.', 'ok');
      setShowForm(false); setEditing(null);
      await load();
    } catch(e){ push(errMsg(e),'err'); } finally { setBusy(null); }
  };

  const doAction = async (id: string, label: string, fn: ()=>Promise<any>) => {
    setBusy(id+label);
    try { await fn(); push(label, 'ok'); await load(); }
    catch(e){ push(errMsg(e),'err'); } finally { setBusy(null); }
  };

  const testSource = async () => {
    setBusy('test');
    try {
      const res = await api.testWorkflowSource(normalizeWorkflowPayload(form));
      const count = res?.count ?? res?.files?.length ?? res?.items?.length;
      push(count != null ? `Source looks good (${count} item(s) found).` : 'Source test completed.', 'ok');
    } catch(e){ push(errMsg(e),'err'); } finally { setBusy(null); }
  };

  const downloadRun = async (runId: string) => {
    setBusy(runId+'dl');
    try { const r = await api.downloadWorkflowRun(runId); downloadBlob(r.blob, r.filename || `workflow-${runId.slice(0,8)}.zip`); }
    catch(e){ push(errMsg(e),'err'); } finally { setBusy(null); }
  };

  const viewRun = async (runId: string) => {
    try { setSelectedRun(await api.getWorkflowRun(runId)); } catch(e){ push(errMsg(e),'err'); }
  };

  return (
    <div className="grid" style={{gap:16}}>
      <div className="panel">
        <div className="panel-header">
          <div><h3>Workflows</h3><p>Automate translation from a source to a destination on a schedule or manual run.</p></div>
          <div className="row" style={{flex:'0 0 auto'}}>
            <button className="btn ghost" onClick={()=>load()} disabled={loading}>{loading?'Refreshing…':'Refresh'}</button>
            <button className="btn primary" onClick={openCreate}>New workflow</button>
          </div>
        </div>
        <div className="panel-body table-wrap">
          {workflows.length === 0 && !loading ? <div className="empty">No workflows yet. Create one to automate translation runs.</div> : (
            <table>
              <thead><tr><th>Name</th><th>Source</th><th>Destination</th><th>Trigger</th><th>Status</th><th>Actions</th></tr></thead>
              <tbody>
                {workflows.map(wf => (
                  <tr key={wf.workflow_id}>
                    <td><strong>{wf.name}</strong>{wf.description ? <div className="small muted" style={{marginTop:4}}>{wf.description}</div> : null}</td>
                    <td className="muted">{wf.source_type}</td>
                    <td className="muted">{wf.destination_type}</td>
                    <td className="muted">{wf.trigger_type}{wf.next_run_at ? <div className="small">Next: {formatTime(wf.next_run_at)}</div> : null}</td>
                    <td><StatusPill status={wf.enabled ? 'enabled' : 'disabled'} /></td>
                    <td>
                      <div className="row" style={{gap:8, flexWrap:'wrap'}}>
                        <button className="btn sm primary" disabled={busy!==null} onClick={()=>doAction(wf.workflow_id,'Workflow started.', ()=>api.runWorkflow(wf.workflow_id).then(()=>{}))}>Run</button>
                        <button className="btn sm ghost" disabled={busy!==null} onClick={()=>doAction(wf.workflow_id, wf.enabled?'Workflow paused.':'Workflow enabled.', ()=>api.toggleWorkflow(wf.workflow_id).then(()=>{}))}>{wf.enabled?'Pause':'Enable'}</button>
                        <button className="btn sm ghost" disabled={busy!==null} onClick={()=>openEdit(wf)}>Edit</button>
                        <button className="btn sm danger" disabled={busy!==null} onClick={()=>{ if(confirm(`Delete workflow "${wf.name}"?`)) doAction(wf.workflow_id,'Workflow deleted.', ()=>api.deleteWorkflow(wf.workflow_id).then(()=>{})); }}>Delete</button>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      </div>

      {showForm && (
        <div className="panel">
          <div className="panel-header">
            <div><h3>{editing ? 'Edit workflow' : 'Create workflow'}</h3><p>Configure source, destination, pipeline defaults, and trigger.</p></div>
            <button className="btn ghost" onClick={()=>{setShowForm(false); setEditing(null);}}>Close</button>
          </div>
          <div className="panel-body">
            <div className="row">
              <div className="field"><label>Name</label><input value={form.name} onChange={e=>setForm({...form,name:e.target.value})} placeholder="My workflow" /></div>
              <div className="field"><label>Enabled</label>
                <select value={form.enabled ? 'yes':'no'} onChange={e=>setForm({...form,enabled:e.target.value==='yes'})}><option value="yes">Yes</option><option value="no">No</option></select>
              </div>
            </div>
            <div className="field"><label>Description (optional)</label><input value={form.description} onChange={e=>setForm({...form,description:e.target.value})} placeholder="What this workflow does" /></div>

            <div className="split">
              <div>
                <h4 style={{margin:'6px 0 10px'}}>Source</h4>
                <div className="field"><label>Source type</label>
                  <select value={form.source_type} onChange={e=>setForm({...form,source_type:e.target.value, source_config:{}})}>
                    <option value="local_dir">Local folder</option>
                    <option value="url_list">URL list</option>
                    <option value="command">Command</option>
                  </select>
                </div>
                {form.source_type === 'local_dir' && <div className="field"><label>Folder path</label><input value={form.source_config.path||''} onChange={e=>setForm({...form,source_config:{...form.source_config,path:e.target.value}})} placeholder="folder/inside/workflow-data" /></div>}
                {form.source_type === 'url_list' && <div className="field"><label>Image URLs (one per line)</label><textarea value={(form.source_config.urls||[]).join('\n')} onChange={e=>setForm({...form,source_config:{...form.source_config,urls:e.target.value.split('\n').map((s:string)=>s.trim()).filter(Boolean)}})} placeholder="https://..." /></div>}
                {form.source_type === 'command' && <>
                  <div className="field"><label>Interpreter</label><select value={form.source_config.interpreter||'python'} onChange={e=>setForm({...form,source_config:{...form.source_config,interpreter:e.target.value}})}><option value="python">Python</option><option value="bash">Bash</option></select></div>
                  <div className="field"><label>Script / command</label><textarea value={form.source_config.script||form.source_config.command||''} onChange={e=>setForm({...form,source_config:{...form.source_config,script:e.target.value, command:e.target.value}})} placeholder="Print image paths or URLs" /></div>
                </>}
                <button className="btn ghost sm" onClick={testSource} disabled={busy==='test'}>{busy==='test'?'Testing…':'Test source'}</button>
              </div>
              <div>
                <h4 style={{margin:'6px 0 10px'}}>Destination</h4>
                <div className="field"><label>Destination type</label>
                  <select value={form.destination_type} onChange={e=>setForm({...form,destination_type:e.target.value, destination_config:{}})}>
                    <option value="archive">Downloadable archive</option>
                    <option value="local_dir">Local folder</option>
                    <option value="webhook">Webhook</option>
                  </select>
                </div>
                {form.destination_type === 'archive' && <div className="field"><label>Format</label><select value={form.destination_config.format||'zip'} onChange={e=>setForm({...form,destination_config:{...form.destination_config,format:e.target.value}})}><option value="zip">zip</option><option value="cbz">cbz</option></select></div>}
                {form.destination_type === 'local_dir' && <div className="field"><label>Output folder path</label><input value={form.destination_config.path||''} onChange={e=>setForm({...form,destination_config:{...form.destination_config,path:e.target.value}})} placeholder="output/folder" /></div>}
                {form.destination_type === 'webhook' && <div className="field"><label>Webhook URL</label><input value={form.destination_config.url||''} onChange={e=>setForm({...form,destination_config:{...form.destination_config,url:e.target.value}})} placeholder="https://..." /></div>}
              </div>
            </div>

            <div className="split" style={{marginTop:8}}>
              <div>
                <h4 style={{margin:'6px 0 10px'}}>Pipeline</h4>
                <div className="row">
                  <div className="field"><label>Target language</label><select value={form.pipeline_config.target_lang||'en'} onChange={e=>setForm({...form,pipeline_config:{...form.pipeline_config,target_lang:e.target.value}})}>{(info?.v2_target_languages||['en','ar']).map(l=><option key={l} value={l}>{l}</option>)}</select></div>
                  <div className="field"><label>Source language</label><select value={form.pipeline_config.source_lang||''} onChange={e=>setForm({...form,pipeline_config:{...form.pipeline_config,source_lang:e.target.value}})}><option value="">Auto-detect</option>{(info?.v2_source_languages||[]).map(l=><option key={l} value={l}>{l}</option>)}</select></div>
                </div>
              </div>
              <div>
                <h4 style={{margin:'6px 0 10px'}}>Trigger</h4>
                <div className="field"><label>Trigger type</label>
                  <select value={form.trigger_type} onChange={e=>setForm({...form,trigger_type:e.target.value, trigger_config:{}})}>
                    <option value="manual">Manual only</option>
                    <option value="interval">Interval</option>
                    <option value="cron">Cron</option>
                    <option value="watch">Folder watch</option>
                  </select>
                </div>
                {form.trigger_type === 'interval' && <div className="field"><label>Every N minutes</label><input type="number" min={1} value={form.trigger_config.interval_minutes||15} onChange={e=>setForm({...form,trigger_config:{...form.trigger_config,interval_minutes:Number(e.target.value)}})} /></div>}
                {form.trigger_type === 'cron' && <div className="field"><label>Cron expression (UTC, 5 fields)</label><input value={form.trigger_config.cron||'0 * * * *'} onChange={e=>setForm({...form,trigger_config:{...form.trigger_config,cron:e.target.value}})} /></div>}
                {form.trigger_type === 'watch' && <div className="field"><label>Poll seconds</label><input type="number" min={5} value={form.trigger_config.poll_seconds||15} onChange={e=>setForm({...form,trigger_config:{...form.trigger_config,poll_seconds:Number(e.target.value)}})} /></div>}
              </div>
            </div>

            <div className="row" style={{marginTop:10}}>
              <button className="btn primary" onClick={save} disabled={busy==='save'}>{busy==='save'?'Saving…':(editing?'Save changes':'Create workflow')}</button>
              <button className="btn ghost" onClick={()=>{setShowForm(false); setEditing(null);}}>Cancel</button>
            </div>
          </div>
        </div>
      )}

      <div className="panel">
        <div className="panel-header"><div><h3>Recent runs</h3><p>Execution history and logs.</p></div></div>
        <div className="panel-body table-wrap">
          {runs.length === 0 ? <div className="empty">No workflow runs yet.</div> : (
            <table>
              <thead><tr><th>Workflow</th><th>Status</th><th>Progress</th><th>Updated</th><th>Actions</th></tr></thead>
              <tbody>
                {runs.map(r => (
                  <tr key={r.run_id}>
                    <td><strong>{r.workflow_name}</strong><div className="small muted">{r.trigger_reason}</div></td>
                    <td><StatusPill status={r.status} /></td>
                    <td className="muted">{r.completed_pages}/{r.total_pages} done{r.failed_pages?` · ${r.failed_pages} failed`:''}{r.error ? <div style={{color:'#ffb3b3',marginTop:4}}>{r.error}</div>:null}</td>
                    <td className="muted">{formatTime(r.updated_at)}</td>
                    <td>
                      <div className="row" style={{gap:8, flexWrap:'wrap'}}>
                        <button className="btn sm ghost" onClick={()=>viewRun(r.run_id)}>Details</button>
                        {r.result_url && <button className="btn sm" disabled={busy===r.run_id+'dl'} onClick={()=>downloadRun(r.run_id)}>Download</button>}
                        <button className="btn sm ghost" disabled={busy===r.run_id+'rm'} onClick={()=>doAction(r.run_id+'rm','Run removed.', ()=>api.deleteWorkflowRun(r.run_id).then(()=>{ if(selectedRun?.run_id===r.run_id) setSelectedRun(null); }))}>{(r.status==='queued'||r.status==='running')?'Cancel':'Remove'}</button>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      </div>

      {selectedRun && (
        <div className="panel">
          <div className="panel-header"><div><h3>Run details</h3><p>{selectedRun.workflow_name} · <code>{selectedRun.run_id.slice(0,12)}</code></p></div><button className="btn ghost" onClick={()=>setSelectedRun(null)}>Close</button></div>
          <div className="panel-body">
            <div className="meta" style={{marginBottom:12}}>
              <span className="kv"><strong>Status:</strong> {selectedRun.status}</span>
              <span className="kv"><strong>Pages:</strong> {selectedRun.completed_pages}/{selectedRun.total_pages}</span>
              <span className="kv"><strong>Failed:</strong> {selectedRun.failed_pages}</span>
            </div>
            {selectedRun.pages?.length > 0 && (
              <div className="table-wrap" style={{marginBottom:14}}>
                <table><thead><tr><th>File</th><th>Status</th><th>Blocks</th><th>Note</th></tr></thead>
                <tbody>{selectedRun.pages.map((p,i)=>(<tr key={i}><td>{p.filename}</td><td><StatusPill status={p.status}/></td><td className="muted">{p.text_block_count ?? '—'}</td><td className="muted">{p.error || p.destination_ref || '—'}</td></tr>))}</tbody></table>
              </div>
            )}
            <div className="field"><label>Logs</label>
              <pre style={{background:'#0d1530',border:'1px solid #26345a',borderRadius:10,padding:12,overflow:'auto',maxHeight:260,whiteSpace:'pre-wrap',margin:0}}>
                {(selectedRun.logs && selectedRun.logs.length) ? selectedRun.logs.join('\n') : 'No logs yet.'}
              </pre>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

function defaultWorkflow(info: ServerInfo|null) {
  return {
    workflow_id: undefined,
    name: '',
    description: '',
    source_type: 'local_dir',
    source_config: { path: '' },
    destination_type: 'archive',
    destination_config: { format: 'zip' },
    pipeline_config: { target_lang: info?.v2_target_languages?.[0] || 'en', source_lang: '' },
    trigger_type: 'manual',
    trigger_config: {},
    enabled: true,
  };
}

function normalizeWorkflowPayload(form: any) {
  const payload = JSON.parse(JSON.stringify(form));
  // normalize urls array already handled
  if (payload.source_type === 'url_list' && typeof payload.source_config?.urls === 'string') {
    payload.source_config.urls = payload.source_config.urls.split('\n').map((s:string)=>s.trim()).filter(Boolean);
  }
  if (payload.trigger_type === 'interval') payload.trigger_config.interval_minutes = Number(payload.trigger_config.interval_minutes || 15);
  if (payload.trigger_type === 'watch') payload.trigger_config.poll_seconds = Number(payload.trigger_config.poll_seconds || 15);
  if (payload.pipeline_config && !payload.pipeline_config.source_lang) delete payload.pipeline_config.source_lang;
  return payload;
}
