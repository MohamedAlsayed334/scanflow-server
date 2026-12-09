import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { api, ApiError, downloadBlob, formatBytes, formatTime, setUnauthorizedHandler } from './api';
import type { BatchRecord, JobRecord, ServerInfo, SessionInfo, Workflow, WorkflowRun } from './types';

type Panel = 'overview' | 'studio' | 'queue' | 'workflows' | 'fonts' | 'api' | 'settings';
const PANELS: { id: Panel; label: string; hint: string; group: string; icon: string }[] = [
  { id: 'overview', label: 'Overview', hint: 'System status and quick actions', group: 'Workspace', icon: 'home' },
  { id: 'studio', label: 'Translation Studio', hint: 'Translate pages, batches, and inspect results', group: 'Workspace', icon: 'studio' },
  { id: 'queue', label: 'Jobs & Batches', hint: 'Track progress and download outputs', group: 'Workspace', icon: 'queue' },
  { id: 'workflows', label: 'Workflows', hint: 'Automate source → translate → destination runs', group: 'Automation', icon: 'flow' },
  { id: 'fonts', label: 'Fonts', hint: 'Manage rendering fonts and language defaults', group: 'Automation', icon: 'font' },
  { id: 'api', label: 'API & Integration', hint: 'Endpoints, auth, and integration reference', group: 'Developer', icon: 'api' },
  { id: 'settings', label: 'Settings & Access', hint: 'Runtime defaults, server token, and API tokens', group: 'System', icon: 'settings' },
];
const GROUPS = ['Workspace', 'Automation', 'Developer', 'System'];

type Toast = { id: number; kind: 'ok' | 'err' | 'info'; message: string };

function useToasts() {
  const [toasts, setToasts] = useState<Toast[]>([]);
  const push = useCallback((message: string, kind: Toast['kind'] = 'info') => {
    const id = Date.now() + Math.random();
    setToasts((t) => [...t, { id, kind, message }]);
    window.setTimeout(() => setToasts((t) => t.filter((x) => x.id !== id)), 3600);
  }, []);
  return { toasts, push };
}

function errMsg(e: unknown) {
  if (e instanceof ApiError) return e.detail || e.message;
  if (e instanceof Error) return e.message;
  return 'Something went wrong.';
}

function StatusPill({ status }: { status: string }) {
  const s = status.toLowerCase();
  const cls = ['completed', 'ok', 'online', 'healthy', 'configured', 'enabled', 'valid'].includes(s) ? 'ok'
    : ['failed', 'cancelled', 'error', 'unavailable', 'unconfigured', 'invalid', 'disabled'].includes(s) ? 'err'
    : ['running', 'queued', 'partial_failure', 'processing', 'partial'].includes(s) ? 'warn' : 'neutral';
  return <span className={`pill ${cls}`}>{status}</span>;
}

function Icon({ name }: { name: string }) {
  const common = { width: 18, height: 18, viewBox: '0 0 24 24', fill: 'none', stroke: 'currentColor', strokeWidth: 1.8, strokeLinecap: 'round' as const, strokeLinejoin: 'round' as const };
  switch (name) {
    case 'home': return <svg {...common}><path d="M3 10.5 12 3l9 7.5"/><path d="M5.5 9.8V21h13V9.8"/></svg>;
    case 'studio': return <svg {...common}><rect x="3" y="4" width="18" height="14" rx="2"/><path d="m8 14 2.2-2.2a1 1 0 0 1 1.4 0L14 14l1.2-1.2a1 1 0 0 1 1.4 0L18 14"/><circle cx="8.5" cy="8.5" r="1"/></svg>;
    case 'queue': return <svg {...common}><path d="M4 7h16M4 12h16M4 17h10"/></svg>;
    case 'flow': return <svg {...common}><circle cx="6" cy="7" r="2"/><circle cx="18" cy="7" r="2"/><circle cx="12" cy="18" r="2"/><path d="M8 7h8M7.2 8.5l3.2 6M16.8 8.5l-3.2 6"/></svg>;
    case 'font': return <svg {...common}><path d="M5 20 10 4h1l5 16"/><path d="M7 14h6"/><path d="M15 8h4m-2-2v8"/></svg>;
    case 'api': return <svg {...common}><path d="m8 9-3 3 3 3M16 9l3 3-3 3"/><path d="m13 8-2 8"/></svg>;
    case 'settings': return <svg {...common}><path d="M12 3v2.2M12 18.8V21M4.2 7.5l1.9 1.1M17.9 15.4l1.9 1.1M3 12h2.2M18.8 12H21M4.2 16.5l1.9-1.1M17.9 8.6l1.9-1.1"/><circle cx="12" cy="12" r="3.5"/></svg>;
    case 'menu': return <svg {...common}><path d="M4 7h16M4 12h16M4 17h16"/></svg>;
    case 'collapse': return <svg {...common}><path d="M15 6 9 12l6 6"/><path d="M20 6v12"/></svg>;
    case 'expand': return <svg {...common}><path d="m9 6 6 6-6 6"/><path d="M4 6v12"/></svg>;
    default: return <svg {...common}><circle cx="12" cy="12" r="8"/></svg>;
  }
}

function Logo({ size = 40 }: { size?: number }) {
  return <img src="/static/logo.svg" width={size} height={size} alt="Scanflow" className="brand-mark" style={{width:size,height:size}} />;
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
  const [sidebarCollapsed, setSidebarCollapsed] = useState<boolean>(() => localStorage.getItem('scanflow_sidebar') === 'collapsed');
  const [mobileNavOpen, setMobileNavOpen] = useState(false);
  const { toasts, push } = useToasts();

  const navigate = (p: Panel) => {
    setPanel(p); setMobileNavOpen(false);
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

  useEffect(() => { localStorage.setItem('scanflow_sidebar', sidebarCollapsed ? 'collapsed' : 'expanded'); }, [sidebarCollapsed]);

  const loadSession = useCallback(async () => {
    try { const s = await api.getSession(); setSession(s); return s; }
    catch { const s = { authenticated: false, admin_auth_required: true, api_token_required: true, login_mode: 'admin_password' as const, session_ttl_seconds: 0 }; setSession(s); return s; }
    finally { setSessionLoading(false); }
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
      if (s.authenticated) { await loadCore(); push('Signed in successfully.', 'ok'); }
    } catch (e) { setAuthError(errMsg(e)); }
  };

  const handleLogout = async () => {
    try { await api.logout(); } catch {}
    setSession(s => s ? { ...s, authenticated: false } : s);
    setInfo(null); setAuthError(null); push('Signed out.', 'info');
  };

  if (sessionLoading) return <div className="login-wrap"><div className="panel" style={{padding:28}}><span className="muted">Loading…</span></div></div>;
  const needsLogin = !!session?.admin_auth_required && !session?.authenticated;
  if (needsLogin) return <LoginScreen onLogin={handleLogin} error={authError} health={health} />;

  const active = PANELS.find(p=>p.id===panel)!;
  return (
    <div className={`app ${sidebarCollapsed ? 'sidebar-collapsed':''}`}>
      <div className={`backdrop ${mobileNavOpen?'show':''}`} onClick={()=>setMobileNavOpen(false)} />
      <aside className={`sidebar ${mobileNavOpen?'mobile-open':''}`}>
        <div className="sidebar-top">
          <div className="brand">
            <Logo size={40} />
            <div className="brand-copy">
              <h1>Scanflow</h1>
              <p>Admin Console</p>
            </div>
          </div>
          <button className="collapse-btn" aria-label={sidebarCollapsed ? 'Expand sidebar' : 'Collapse sidebar'} title={sidebarCollapsed ? 'Expand sidebar':'Collapse sidebar'} onClick={()=>setSidebarCollapsed(v=>!v)}>
            <Icon name={sidebarCollapsed ? 'expand':'collapse'} />
          </button>
        </div>

        <nav className="nav">
          {GROUPS.map(group => (
            <div className="nav-group" key={group}>
              <div className="section-label">{group}</div>
              {PANELS.filter(p=>p.group===group).map(p => (
                <button key={p.id} className={`nav-item ${panel===p.id?'active':''}`} onClick={() => navigate(p.id)} title={p.label}>
                  <span className="nav-icon"><Icon name={p.icon} /></span>
                  <span className="nav-label">{p.label}</span>
                </button>
              ))}
            </div>
          ))}
        </nav>

        <div className="sidebar-foot">
          <div style={{display:'flex',alignItems:'center', marginBottom:8}}>
            <span className={`status-dot ${health?.ok ? 'ok':'err'}`} />
            <strong className="sidebar-foot-details" style={{fontSize:13}}>{health?.ok ? 'Service online' : 'Service unavailable'}</strong>
          </div>
          <div className="small muted sidebar-foot-details" style={{marginBottom:10}}>{info?.provider ? `Provider: ${info.provider}` : 'Checking status…'}</div>
          {session?.admin_auth_required && (
            <button className="btn ghost sm sidebar-foot-details" style={{width:'100%'}} onClick={handleLogout}>Sign out</button>
          )}
        </div>
      </aside>

      <main className="main">
        <div className="topbar">
          <div style={{display:'flex', gap:12, alignItems:'flex-start'}}>
            <button className="btn ghost mobile-menu" onClick={()=>setMobileNavOpen(v=>!v)} aria-label="Open menu"><Icon name="menu" /></button>
            <div>
              <h2>{active.label}</h2>
              <p>{active.hint}</p>
            </div>
          </div>
          <div className="topbar-actions">
            <button className="btn ghost" onClick={() => { loadCore(); push('Status refreshed.'); }}>Refresh status</button>
          </div>
        </div>

        {panel === 'overview' && <Overview info={info} health={health} onGo={navigate} />}
        {panel === 'studio' && <Studio info={info} push={push} />}
        {panel === 'queue' && <Queue push={push} />}
        {panel === 'workflows' && <Workflows push={push} info={info} />}
        {panel === 'fonts' && <Fonts push={push} />}
        {panel === 'api' && <ApiReference info={info} push={push} />}
        {panel === 'settings' && <Settings push={push} info={info} session={session} />}
      </main>

      <div className="toast-wrap">
        {toasts.map(t => <div key={t.id} className={`toast ${t.kind==='ok'?'ok':t.kind==='err'?'err':''}`}>{t.message}</div>)}
      </div>
    </div>
  );
}

function LoginScreen({ onLogin, error, health }: { onLogin: (p:string)=>Promise<void>; error: string|null; health: {ok:boolean; data?:any}|null }) {
  const [password, setPassword] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [show, setShow] = useState(false);
  const canSubmit = !submitting && password.trim().length > 0;
  return (
    <div className="login-wrap">
      <div className="login-card">
        <div className="login-hero">
          <div style={{display:'flex', alignItems:'center', gap:12, marginBottom:8}}>
            <Logo size={46} />
            <div>
              <div className="eyebrow">Scanflow</div>
              <div className="small muted" style={{marginTop:4}}>Comic & manga translation platform</div>
            </div>
          </div>
          <h1>Translate pages.<br/>Manage workflows.</h1>
          <p>Run translations, monitor jobs, automate source-to-destination workflows, and manage fonts and access from one professional admin console.</p>
          <div className="feature-list">
            <span>Translation Studio</span><span>Jobs & Batches</span><span>Workflows</span><span>Font Management</span>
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
          <p className="small muted" style={{marginTop:16, lineHeight:1.7}}>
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
        <div className="card"><div className="label">Target languages</div><div className="value">{info?.v2_target_languages?.length ?? '—'}</div><div className="sub">Supported translation targets</div></div>
        <div className="card"><div className="label">Access</div><div className="value" style={{fontSize:20}}>{info?.admin_auth_required ? 'Protected' : 'Open'}</div><div className="sub">{info?.api_token_required ? 'API token required' : 'No API token required'}</div></div>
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
            <table><tbody>
              <tr><th>Version</th><td>{info?.version || '—'}</td></tr>
              <tr><th>Provider</th><td>{info?.provider || '—'}</td></tr>
              <tr><th>Upload limit</th><td>{formatBytes(info?.max_upload_bytes)}</td></tr>
              <tr><th>Max batch pages</th><td>{info?.max_batch_pages ?? '—'}</td></tr>
              <tr><th>OCR retry default</th><td>{info?.ocr_retry_enabled ? 'Enabled' : 'Disabled'}</td></tr>
              <tr><th>Workflow commands</th><td>{info?.workflow_allow_commands ? 'Enabled on server' : 'Disabled on server'}</td></tr>
            </tbody></table>
          </div>
        </div>
      </div>
    </div>
  );
}

type StudioMode = 'sync' | 'async' | 'batch' | 'inspect';
type PreviewMode = 'side' | 'split' | 'inspect';

function Studio({ info, push }: { info: ServerInfo|null; push:(m:string,k?:any)=>void }) {
  const [mode, setMode] = useState<StudioMode>('sync');
  const [files, setFiles] = useState<File[]>([]);
  const [preview, setPreview] = useState<string|null>(null);
  const [resultUrl, setResultUrl] = useState<string|null>(null);
  const [resultName, setResultName] = useState('translated.png');
  const [targetLang, setTargetLang] = useState('en');
  const [sourceLang, setSourceLang] = useState('');
  const [inpaint, setInpaint] = useState('');
  const [fontFamily, setFontFamily] = useState('');
  const [customFont, setCustomFont] = useState('');
  const [extra, setExtra] = useState('');
  const [glossaryText, setGlossaryText] = useState('');
  const [ocrRetry, setOcrRetry] = useState(false);
  const [failFast, setFailFast] = useState(false);
  const [batchFormat, setBatchFormat] = useState<'zip'|'cbz'>('zip');
  const [busy, setBusy] = useState(false);
  const [progress, setProgress] = useState<string | null>(null);
  const [meta, setMeta] = useState<any>(null);
  const [error, setError] = useState<string|null>(null);
  const [inspect, setInspect] = useState<any>(null);
  const [previewMode, setPreviewMode] = useState<PreviewMode>('side');
  const [inspectLayer, setInspectLayer] = useState<'boxes'|'mask'|'cleaned'|'final'>('boxes');
  const [split, setSplit] = useState(50);
  const [batchStatus, setBatchStatus] = useState<BatchRecord | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const cancelRef = useRef(false);

  useEffect(() => { if (info?.default_inpaint_model && !inpaint) setInpaint(info.default_inpaint_model); }, [info, inpaint]);
  useEffect(() => { if (info?.ocr_retry_enabled) setOcrRetry(true); }, [info]);
  const first = files[0] || null;
  useEffect(() => { if (!first) { setPreview(null); return; } const u = URL.createObjectURL(first); setPreview(u); return () => URL.revokeObjectURL(u); }, [first]);

  const resetOutput = () => { if (resultUrl?.startsWith('blob:')) URL.revokeObjectURL(resultUrl); setResultUrl(null); setInspect(null); setMeta(null); setBatchStatus(null); setProgress(null); };
  const pick = (picked: FileList | File[] | null | undefined) => {
    const arr = Array.from(picked || []);
    if (!arr.length) return;
    const bad = arr.find(f => !/^image\/(png|jpeg|webp)$/.test(f.type) && !/\.(png|jpe?g|webp|zip|cbz)$/i.test(f.name));
    if (bad) { setError(`Unsupported file: ${bad.name}. Use PNG, JPEG, WebP, or ZIP/CBZ for batch.`); return; }
    setError(null); resetOutput();
    if ((mode as StudioMode) === 'batch') setFiles(arr);
    else setFiles([arr[0]]);
  };

  const onModeChange = (m: StudioMode) => {
    setMode(m); setError(null); setProgress(null); cancelRef.current = true;
    // keep selection only when compatible
    if (m !== 'batch') setFiles(f => f[0] ? [f[0]] : []);
    if (m !== 'inspect') { setInspect(null); if (previewMode === 'inspect') setPreviewMode('side'); }
  };

  const parseGlossary = (): Record<string,string> | null => {
    const t = glossaryText.trim();
    if (!t) return null;
    try {
      const obj = JSON.parse(t);
      if (!obj || typeof obj !== 'object' || Array.isArray(obj)) throw new Error('Glossary must be a JSON object.');
      const out: Record<string,string> = {};
      for (const [k,v] of Object.entries(obj)) { if (typeof k !== 'string' || typeof v !== 'string') throw new Error('Glossary keys/values must be strings.'); if (k.trim() && String(v).trim()) out[k.trim()] = String(v).trim(); }
      return Object.keys(out).length ? out : null;
    } catch (e:any) { throw new Error(e?.message?.includes('JSON') ? 'Glossary must be valid JSON (object of "source":"target").' : e.message); }
  };

  const appendCommon = (fd: FormData) => {
    fd.append('target_lang', targetLang);
    if (sourceLang) fd.append('source_lang', sourceLang);
    if (extra.trim()) fd.append('extra_context', extra.trim());
    if (inpaint) fd.append('inpaint_model', inpaint);
    const font = customFont.trim() || fontFamily;
    if (font) fd.append('font_family', font);
  };

  const attachHints = async (file: File) => {
    const name = file.name.toLowerCase();
    const text = await file.text();
    if (name.endsWith('.json')) {
      // treat as glossary merge/replace
      try {
        const obj = JSON.parse(text);
        if (!obj || typeof obj !== 'object' || Array.isArray(obj)) throw new Error();
        setGlossaryText(JSON.stringify(obj, null, 2));
        push(`Loaded glossary from ${file.name}.`, 'ok');
      } catch { push('Glossary file must be a JSON object.', 'err'); }
      return;
    }
    // md/txt -> extra context
    const block = `## Hints (${file.name})\n${text.trim()}`;
    setExtra(prev => prev.trim() ? `${prev.trim()}\n\n${block}` : block);
    push(`Added hints from ${file.name}.`, 'ok');
  };

  const run = async () => {
    if (busy) return;
    setError(null); setMeta(null); setBatchStatus(null); setProgress(null); cancelRef.current = false;
    let glossary: Record<string,string> | null = null;
    try { glossary = parseGlossary(); } catch (e:any) { setError(e.message); return; }

    if ((mode as StudioMode) === 'batch') {
      if (!files.length) { setError('Choose one or more page images, or a .zip/.cbz archive.'); return; }
      setBusy(true);
      try {
        const fd = new FormData();
        const hasArchive = files.length === 1 && /\.(zip|cbz)$/i.test(files[0].name);
        if (hasArchive) fd.append('archive', files[0]);
        else files.forEach(f => fd.append('files', f));
        appendCommon(fd);
        fd.append('fail_fast', String(failFast));
        fd.append('output_format', batchFormat);
        fd.append('ocr_retry', String(ocrRetry));
        if (glossary) fd.append('glossary', JSON.stringify(glossary));
        setProgress('Submitting batch…');
        const batch = await api.submitBatch(fd);
        push(`Batch queued (${batch.batch_id.slice(0,8)}).`, 'ok');
        while (!cancelRef.current) {
          await new Promise(r=>setTimeout(r, 1500));
          const b = await api.getBatch(batch.batch_id);
          setBatchStatus(b);
          setProgress(`${b.completed_pages + b.failed_pages}/${b.total_pages} pages processed`);
          if (['completed','partial_failure','failed','cancelled'].includes(b.status)) {
            setMeta(b);
            if (b.status === 'completed' || b.status === 'partial_failure') {
              try {
                const res = await api.downloadBatchResult(batch.batch_id);
                if (resultUrl?.startsWith('blob:')) URL.revokeObjectURL(resultUrl);
                setResultUrl(URL.createObjectURL(res.blob));
                setResultName(res.filename || `translated.${b.output_format || 'zip'}`);
                push(b.status === 'completed' ? 'Batch completed.' : 'Batch finished with some failures.', b.status === 'completed' ? 'ok':'info');
              } catch (e) { push(`Batch finished but download failed: ${errMsg(e)}`, 'err'); }
            } else {
              setError(b.error || `Batch ${b.status}.`);
            }
            break;
          }
        }
      } catch (e) { setError(errMsg(e)); push(errMsg(e),'err'); }
      finally { setBusy(false); setProgress(null); }
      return;
    }

    const file = files[0];
    if (!file) { setError('Choose a page image to translate.'); return; }
    setBusy(true);
    try {
      const fd = new FormData();
      fd.append('file', file);
      appendCommon(fd);
      if (mode !== 'sync') { // v2 fields
        fd.append('ocr_retry', String(ocrRetry));
        if (glossary) fd.append('glossary', JSON.stringify(glossary));
      } else {
        // sync v1 also supports extra_context/inpaint/font; no ocr_retry/glossary on v1 route
      }

      if (mode === 'inspect') {
        setProgress('Running inspection…');
        const data = await api.inspect(fd);
        setInspect(data);
        const final = data.final_png || null;
        if (resultUrl?.startsWith('blob:')) URL.revokeObjectURL(resultUrl);
        setResultUrl(final);
        setResultName(`translated-${file.name.replace(/\.[^.]+$/,'')}.png`);
        setMeta({ detected_source_lang: data.detected_source_lang, text_block_count: data.text_block_count, inpaint_model: data.inpaint_model, font_family: data.font_family });
        setPreviewMode('inspect');
        push('Inspection completed.', 'ok');
      } else if (mode === 'async') {
        setProgress('Submitting job…');
        const job = await api.submitJob(fd);
        push(`Job queued (${job.job_id.slice(0,8)}).`, 'ok');
        while (!cancelRef.current) {
          await new Promise(r=>setTimeout(r, 1200));
          const j = await api.getJob(job.job_id);
          setMeta(j); setProgress(j.stage ? `Stage: ${j.stage}` : `Status: ${j.status}`);
          if (j.status === 'completed') {
            const res = await api.downloadJobResult(job.job_id);
            if (resultUrl?.startsWith('blob:')) URL.revokeObjectURL(resultUrl);
            setResultUrl(URL.createObjectURL(res.blob));
            setResultName(res.filename || `translated-${file.name.replace(/\.[^.]+$/,'')}.png`);
            push('Translation completed.', 'ok');
            break;
          } else if (['failed','cancelled'].includes(j.status)) {
            throw new Error(j.error || `Job ${j.status}`);
          }
        }
      } else {
        // sync
        // attach ocr_retry/glossary too? v1 doesn't accept; but better to use them when set by going through job? no: keep simple.
        setProgress('Translating…');
        const res = await api.translateImage(fd);
        if (resultUrl?.startsWith('blob:')) URL.revokeObjectURL(resultUrl);
        setResultUrl(URL.createObjectURL(res.blob));
        setResultName(res.filename || `translated-${file.name.replace(/\.[^.]+$/,'')}.png`);
        setMeta({
          detected_source_lang: res.headers.get('x-detected-source-lang'),
          text_block_count: res.headers.get('x-text-block-count'),
          inpaint_model: res.headers.get('x-inpaint-model'),
          font_family: res.headers.get('x-font-family'),
        });
        push('Translation completed.', 'ok');
      }
    } catch (e) { setError(errMsg(e)); push(errMsg(e), 'err'); }
    finally { setBusy(false); setProgress(null); }
  };

  const download = () => {
    if (!resultUrl) return;
    const a = document.createElement('a');
    a.href = resultUrl; a.download = resultName; a.click();
  };

  const canRun = !busy && ((mode as StudioMode) === 'batch' ? files.length > 0 : !!files[0]);
  const inspectImg = inspect ? ({ boxes: inspect.boxes_png, mask: inspect.mask_png, cleaned: inspect.cleaned_png, final: inspect.final_png || resultUrl } as any)[inspectLayer] : null;

  return (
    <div className="grid" style={{gap:16}}>
      <div className="panel">
        <div className="panel-header">
          <div><h3>Translation Studio</h3><p>Choose a mode, configure options, then run. Each mode keeps its own inputs.</p></div>
          <div className="seg">
            {([['sync','Sync'],['async','Job'],['batch','Batch'],['inspect','Inspect']] as const).map(([id,label])=>(
              <button key={id} className={mode===id?'active':''} onClick={()=>onModeChange(id)}>{label}</button>
            ))}
          </div>
        </div>
        <div className="panel-body">
          {error && <div className="banner err">{error}</div>}
          {progress && <div className="banner info">{busy ? 'Working: ' : ''}{progress}</div>}
          <div className="split">
            <div>
              <div className="field">
                <label>{mode==='batch' ? 'Page images or archive (.zip/.cbz)' : 'Page image'}</label>
                <div className={`dropzone ${files.length?'':'empty-drop'}`} onDragOver={e=>e.preventDefault()} onDrop={e=>{e.preventDefault(); pick(e.dataTransfer.files);}}>
                  <p style={{marginTop:0}}>
                    {files.length === 0 ? 'Drag and drop here, or choose a file.' :
                     files.length === 1 ? <><strong>{files[0].name}</strong> <span className="muted">({formatBytes(files[0].size)})</span></> :
                     <><strong>{files.length} files selected</strong> <span className="muted">({formatBytes(files.reduce((a,f)=>a+f.size,0))} total)</span></>}
                  </p>
                  <div className="row" style={{justifyContent:'center'}}>
                    <button className="btn" type="button" onClick={()=>inputRef.current?.click()}>{mode==='batch' ? 'Choose files' : 'Choose file'}</button>
                    {files.length>0 && <button className="btn ghost" type="button" onClick={()=>{setFiles([]); resetOutput();}}>Remove</button>}
                  </div>
                  <input ref={inputRef} type="file" multiple={mode==='batch'} accept={mode==='batch' ? 'image/png,image/jpeg,image/webp,.zip,.cbz' : 'image/png,image/jpeg,image/webp'} style={{display:'none'}} onChange={e=>pick(e.target.files)} />
                </div>
                {mode==='batch' && <div className="help">Batch mode: select multiple images, or a single ZIP/CBZ chapter archive.</div>}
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
                <div className="field"><label>Font preset</label>
                  <select value={fontFamily} onChange={e=>setFontFamily(e.target.value)}>
                    <option value="">Default / auto</option>
                    {(info?.font_presets || []).map((f:any)=><option key={f.family} value={f.family}>{f.family}</option>)}
                    {(info?.custom_fonts || []).map((f:any)=><option key={'c-'+f.id} value={f.family}>{f.family} (custom)</option>)}
                  </select>
                </div>
              </div>

              <div className="row">
                <div className="field"><label>Custom font family (optional)</label><input value={customFont} onChange={e=>setCustomFont(e.target.value)} placeholder="Overrides preset if set" /></div>
                <div className="field"><label>OCR retry</label>
                  <select value={ocrRetry ? 'yes':'no'} onChange={e=>setOcrRetry(e.target.value==='yes')}>
                    <option value="no">Off</option><option value="yes">On (retry low-confidence OCR)</option>
                  </select>
                </div>
              </div>

              {(mode as StudioMode) === 'batch' && (
                <div className="row">
                  <div className="field"><label>Batch output format</label>
                    <select value={batchFormat} onChange={e=>setBatchFormat(e.target.value as any)}><option value="zip">ZIP (.zip)</option><option value="cbz">CBZ (.cbz)</option></select>
                  </div>
                  <div className="field"><label>Fail fast</label>
                    <select value={failFast ? 'yes':'no'} onChange={e=>setFailFast(e.target.value==='yes')}><option value="no">No (continue other pages)</option><option value="yes">Yes (stop on first failure)</option></select>
                  </div>
                </div>
              )}

              <div className="field"><label>Extra context / hints (optional)</label>
                <textarea value={extra} onChange={e=>setExtra(e.target.value)} placeholder="Character names, tone, story context, translation rules…" />
                <div className="row" style={{marginTop:8}}>
                  <label className="btn ghost sm" style={{flex:'0 0 auto'}}>
                    Attach hints (.md/.txt/.json)
                    <input type="file" accept=".md,.txt,.json,.markdown" style={{display:'none'}} onChange={async e=>{ const f=e.target.files?.[0]; if(f) await attachHints(f); e.target.value=''; }} />
                  </label>
                  {extra && <button className="btn ghost sm" style={{flex:'0 0 auto'}} onClick={()=>setExtra('')}>Clear context</button>}
                  <span className="help">For B-read now: attached hint files are merged into context (and .json loads as glossary).</span>
                </div>
              </div>

              <details className="disclosure" style={{marginBottom:14}}>
                <summary>Glossary (JSON, optional)</summary>
                <div className="disclosure-body">
                  <div className="help" style={{margin:'8px 0'}}>Map source terms to preferred translations. Example: <code>{'{"Senpai":"Senpai","Tokyo":"Tokyo"}'}</code></div>
                  <textarea value={glossaryText} onChange={e=>setGlossaryText(e.target.value)} placeholder='{"source term":"preferred translation"}' style={{minHeight:100}} />
                </div>
              </details>

              <div className="row" style={{justifyContent:'flex-start'}}>
                <button className="btn primary" onClick={run} disabled={!canRun}>{busy ? 'Working…' : (mode==='inspect'?'Run inspection': mode==='batch'?'Run batch': mode==='async'?'Start job':'Translate page')}</button>
                {resultUrl && <button className="btn" onClick={download} disabled={busy}>{mode==='batch' ? 'Download archive' : 'Download PNG'}</button>}
                {busy && <button className="btn ghost" onClick={()=>{ cancelRef.current = true; push('Stopping local wait (server job may continue).','info'); }}>Stop waiting</button>}
              </div>
            </div>

            <div>
              <div className="row" style={{justifyContent:'space-between', marginBottom:10}}>
                <div className="field" style={{margin:0}}><label>Preview</label></div>
                <div className="seg">
                  <button className={previewMode==='side'?'active':''} onClick={()=>setPreviewMode('side')}>Side</button>
                  <button className={previewMode==='split'?'active':''} onClick={()=>setPreviewMode('split')} disabled={!preview || !resultUrl || mode==='batch'}>Split</button>
                  <button className={previewMode==='inspect'?'active':''} onClick={()=>setPreviewMode('inspect')} disabled={!inspect}>Inspect</button>
                </div>
              </div>

              {(mode as StudioMode) === 'batch' ? (
                <div className="stack">
                  {preview ? <img className="preview" src={preview} alt="First selected page" /> : <div className="empty">Select images or an archive to preview the first page.</div>}
                  {batchStatus && (
                    <div className="panel" style={{boxShadow:'none'}}>
                      <div className="panel-body">
                        <div className="meta" style={{marginBottom:10}}>
                          <span className="kv"><strong>Status:</strong> {batchStatus.status}</span>
                          <span className="kv"><strong>Progress:</strong> {batchStatus.completed_pages + batchStatus.failed_pages}/{batchStatus.total_pages}</span>
                          <span className="kv"><strong>Failed:</strong> {batchStatus.failed_pages}</span>
                        </div>
                        <div className="table-wrap" style={{maxHeight:260}}>
                          <table><thead><tr><th>Page</th><th>Status</th><th>Blocks</th></tr></thead>
                            <tbody>
                              {batchStatus.pages?.map((p,i)=>(<tr key={i}><td>{p.filename}</td><td><StatusPill status={p.status}/></td><td className="muted">{p.text_block_count ?? '—'}</td></tr>))}
                              {!batchStatus.pages?.length && <tr><td colSpan={3} className="muted">No page details yet.</td></tr>}
                            </tbody>
                          </table>
                        </div>
                      </div>
                    </div>
                  )}
                </div>
              ) : previewMode === 'split' && preview && resultUrl ? (
                <div>
                  <div className="compare">
                    <img src={preview} alt="Original" />
                    <div className="after" style={{clipPath:`inset(0 ${100-split}% 0 0)`}}>
                      <img src={resultUrl} alt="Translated" />
                    </div>
                    <div className="handle" style={{left:`${split}%`}} />
                    <input type="range" min={0} max={100} value={split} onChange={e=>setSplit(Number(e.target.value))} aria-label="Comparison slider" />
                  </div>
                  <div className="help" style={{marginTop:8}}>Drag to compare original (left) and translated (right).</div>
                </div>
              ) : previewMode === 'inspect' && inspect ? (
                <div>
                  <div className="tabs">
                    {([['boxes','Detected boxes'],['mask','Mask'],['cleaned','Cleaned'],['final','Final']] as const).map(([id,label])=> (
                      <button key={id} className={`tab ${inspectLayer===id?'active':''}`} onClick={()=>setInspectLayer(id)}>{label}</button>
                    ))}
                  </div>
                  {inspectImg ? <img className="preview" src={inspectImg} alt={inspectLayer} /> : <div className="empty">This layer is not available.</div>}
                </div>
              ) : (
                <div className="preview-grid">
                  <div>
                    <div className="small muted" style={{marginBottom:8}}>Original</div>
                    {preview ? <img className="preview" src={preview} alt="Original page" /> : <div className="empty">No image selected.</div>}
                  </div>
                  <div>
                    <div className="small muted" style={{marginBottom:8}}>Result</div>
                    {resultUrl && mode !== 'batch' ? <img className="preview" src={resultUrl} alt="Translated result" /> : <div className="empty">{busy ? 'Processing…' : (mode==='batch' ? 'Batch result will be downloadable when ready.' : 'The translated result will appear here.')}</div>}
                  </div>
                </div>
              )}

              {meta && (
                <div style={{marginTop:14}}>
                  <div className="meta">
                    {meta.detected_source_lang && <span className="kv"><strong>Source:</strong> {meta.detected_source_lang}</span>}
                    {(meta.text_block_count != null) && <span className="kv"><strong>Text blocks:</strong> {String(meta.text_block_count)}</span>}
                    {meta.status && <span className="kv"><strong>Status:</strong> {String(meta.status)}</span>}
                    {meta.inpaint_model && <span className="kv"><strong>Inpaint:</strong> {String(meta.inpaint_model)}</span>}
                    {meta.font_family && <span className="kv"><strong>Font:</strong> {String(meta.font_family)}</span>}
                  </div>
                </div>
              )}

              {inspect?.blocks?.length > 0 && previewMode === 'inspect' && (
                <div style={{marginTop:14}} className="table-wrap">
                  <table>
                    <thead><tr><th>#</th><th>Text</th><th>Translation</th></tr></thead>
                    <tbody>
                      {inspect.blocks.map((b:any, i:number) => (
                        <tr key={i}><td className="muted">{i+1}</td><td style={{maxWidth:220}}>{b.text || b.original || <span className="muted">—</span>}</td><td style={{maxWidth:220}}>{b.translation || b.translated || <span className="muted">—</span>}</td></tr>
                      ))}
                    </tbody>
                  </table>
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
      setJobs(j.jobs || []); setBatches(b.batches || []);
    } catch(e){ if(!silent) push(errMsg(e),'err'); }
    finally { if(!silent) setLoading(false); }
  }, [push]);

  useEffect(()=>{ load(); }, [load]);
  useEffect(() => {
    if (timer.current) window.clearInterval(timer.current);
    if (auto) timer.current = window.setInterval(()=>load(true), 4000);
    return () => { if (timer.current) window.clearInterval(timer.current); };
  }, [auto, load]);

  const downloadJob = async (id: string) => {
    setBusyId(id);
    try { const res = await api.downloadJobResult(id); downloadBlob(res.blob, res.filename || `job-${id.slice(0,8)}.png`); }
    catch(e){ push(errMsg(e),'err'); } finally { setBusyId(null); }
  };
  const downloadBatch = async (id: string, fmt?: string) => {
    setBusyId(id);
    try { const res = await api.downloadBatchResult(id); downloadBlob(res.blob, res.filename || `batch-${id.slice(0,8)}.${fmt||'zip'}`); }
    catch(e){ push(errMsg(e),'err'); } finally { setBusyId(null); }
  };
  const removeJob = async (id: string) => {
    setBusyId(id);
    try { await api.deleteJob(id); push('Job removed.', 'ok'); await load(); }
    catch(e){ push(errMsg(e),'err'); } finally { setBusyId(null); }
  };
  const removeBatch = async (id: string) => {
    setBusyId(id);
    try { await api.deleteBatch(id); push('Batch removed.', 'ok'); await load(); }
    catch(e){ push(errMsg(e),'err'); } finally { setBusyId(null); }
  };

  return (
    <div className="grid" style={{gap:16}}>
      <div className="panel">
        <div className="panel-header">
          <div><h3>Jobs</h3><p>Single-page translation jobs and their results.</p></div>
          <div className="row" style={{flex:'0 0 auto'}}>
            <label className="small muted" style={{display:'flex',alignItems:'center',gap:8}}><input type="checkbox" checked={auto} onChange={e=>setAuto(e.target.checked)} /> Auto-refresh</label>
            <button className="btn ghost" onClick={()=>load()} disabled={loading}>{loading?'Refreshing…':'Refresh'}</button>
          </div>
        </div>
        <div className="panel-body table-wrap">
          {jobs.length === 0 && !loading ? <div className="empty">No jobs yet. Run a page from Translation Studio.</div> : (
            <table>
              <thead><tr><th>Job</th><th>Status</th><th>Stage</th><th>Blocks</th><th>Updated</th><th>Actions</th></tr></thead>
              <tbody>
                {jobs.map(j => (
                  <tr key={j.job_id}>
                    <td><code>{j.job_id.slice(0,12)}</code></td>
                    <td><StatusPill status={j.status} /></td>
                    <td className="muted">{j.stage || '—'}</td>
                    <td className="muted">{j.text_block_count ?? '—'}</td>
                    <td className="muted">{formatTime(j.updated_at)}</td>
                    <td>
                      <div className="row" style={{gap:8, flexWrap:'wrap'}}>
                        {j.status === 'completed' && <button className="btn sm" disabled={busyId===j.job_id} onClick={()=>downloadJob(j.job_id)}>Download</button>}
                        <button className="btn sm ghost" disabled={busyId===j.job_id} onClick={()=>removeJob(j.job_id)}>{j.status==='queued'||j.status==='running' ? 'Cancel' : 'Remove'}</button>
                      </div>
                      {j.error && <div className="small" style={{color:'#ffb3b3',marginTop:6}}>{j.error}</div>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      </div>

      <div className="panel">
        <div className="panel-header"><div><h3>Batches</h3><p>Multi-page/chapter batch runs and archive downloads.</p></div></div>
        <div className="panel-body table-wrap">
          {batches.length === 0 && !loading ? <div className="empty">No batches yet. Submit multiple pages or an archive from Translation Studio.</div> : (
            <table>
              <thead><tr><th>Batch</th><th>Status</th><th>Progress</th><th>Format</th><th>Updated</th><th>Actions</th></tr></thead>
              <tbody>
                {batches.map(b => (
                  <tr key={b.batch_id}>
                    <td><code>{b.batch_id.slice(0,12)}</code></td>
                    <td><StatusPill status={b.status} /></td>
                    <td className="muted">{b.completed_pages}/{b.total_pages} done{b.failed_pages ? ` · ${b.failed_pages} failed` : ''}</td>
                    <td className="muted">{b.output_format || 'zip'}</td>
                    <td className="muted">{formatTime(b.updated_at)}</td>
                    <td>
                      <div className="row" style={{gap:8, flexWrap:'wrap'}}>
                        {(b.status === 'completed' || b.status === 'partial_failure') && <button className="btn sm" disabled={busyId===b.batch_id} onClick={()=>downloadBatch(b.batch_id, b.output_format)}>Download</button>}
                        <button className="btn sm ghost" disabled={busyId===b.batch_id} onClick={()=>removeBatch(b.batch_id)}>{b.status==='queued'||b.status==='running' ? 'Cancel' : 'Remove'}</button>
                      </div>
                      {b.error && <div className="small" style={{color:'#ffb3b3',marginTop:6}}>{b.error}</div>}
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

function Workflows({ push, info }: { push:(m:string,k?:any)=>void; info: ServerInfo|null }) {
  const [workflows, setWorkflows] = useState<Workflow[]>([]);
  const [runs, setRuns] = useState<WorkflowRun[]>([]);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState<string | null>(null);
  const [showForm, setShowForm] = useState(false);
  const [editing, setEditing] = useState<Workflow | null>(null);
  const [form, setForm] = useState<any>(defaultWorkflow(info));
  const [selectedRun, setSelectedRun] = useState<WorkflowRun | null>(null);
  const [testResult, setTestResult] = useState<any>(null);
  const [auto, setAuto] = useState(true);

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
  useEffect(()=>{ if(!auto) return; const t = window.setInterval(()=>load(true), 5000); return ()=>window.clearInterval(t); }, [auto, load]);

  const openCreate = () => { setEditing(null); setForm(defaultWorkflow(info)); setTestResult(null); setShowForm(true); };
  const openEdit = (wf: Workflow) => {
    setEditing(wf);
    setForm({
      workflow_id: wf.workflow_id,
      name: wf.name, description: wf.description || '',
      source_type: wf.source_type, source_config: { ...wf.source_config },
      destination_type: wf.destination_type, destination_config: { ...wf.destination_config },
      pipeline_config: { ...wf.pipeline_config, context_files: (wf.pipeline_config as any)?.context_files || [], auto_context: (wf.pipeline_config as any)?.auto_context ?? true },
      trigger_type: wf.trigger_type, trigger_config: { ...wf.trigger_config },
      enabled: wf.enabled,
    });
    setTestResult(null); setShowForm(true);
  };

  const save = async () => {
    if (busy) return;
    if (!form.name.trim()) { push('Workflow name is required.', 'err'); return; }
    setBusy('save');
    try {
      const payload = normalizeWorkflowPayload(form);
      await api.saveWorkflow(payload);
      push(editing ? 'Workflow updated.' : 'Workflow created.', 'ok');
      setShowForm(false); setEditing(null); setTestResult(null);
      await load();
    } catch(e){ push(errMsg(e),'err'); } finally { setBusy(null); }
  };

  const doAction = async (id: string, label: string, fn: ()=>Promise<any>) => {
    setBusy(id+label);
    try { await fn(); push(label, 'ok'); await load(); }
    catch(e){ push(errMsg(e),'err'); } finally { setBusy(null); }
  };

  const testSource = async () => {
    setBusy('test'); setTestResult(null);
    try {
      const res = await api.testWorkflowSource(normalizeWorkflowPayload(form));
      setTestResult(res);
      const count = res?.count ?? res?.files?.length ?? res?.items?.length ?? 0;
      push(`Source test found ${count} item(s).`, count>0 ? 'ok':'info');
    } catch(e){ const msg=errMsg(e); setTestResult({error:msg}); push(msg,'err'); } finally { setBusy(null); }
  };

  const downloadRun = async (runId: string) => {
    setBusy(runId+'dl');
    try { const r = await api.downloadWorkflowRun(runId); downloadBlob(r.blob, r.filename || `workflow-${runId.slice(0,8)}.zip`); }
    catch(e){ push(errMsg(e),'err'); } finally { setBusy(null); }
  };
  const viewRun = async (runId: string) => { try { setSelectedRun(await api.getWorkflowRun(runId)); } catch(e){ push(errMsg(e),'err'); } };

  const setPC = (patch:any) => setForm((f:any)=>({...f, pipeline_config:{...f.pipeline_config, ...patch}}));
  const setSC = (patch:any) => setForm((f:any)=>({...f, source_config:{...f.source_config, ...patch}}));
  const setDC = (patch:any) => setForm((f:any)=>({...f, destination_config:{...f.destination_config, ...patch}}));
  const setTC = (patch:any) => setForm((f:any)=>({...f, trigger_config:{...f.trigger_config, ...patch}}));

  const urls: string[] = Array.isArray(form.source_config?.urls) ? form.source_config.urls : [];
  const setUrls = (next: string[]) => setSC({ urls: next });

  return (
    <div className="grid" style={{gap:16}}>
      <div className="panel">
        <div className="panel-header">
          <div><h3>Workflows</h3><p>Automate <strong>source → translate → destination</strong> runs. Runs use the server pipeline and saved settings.</p></div>
          <div className="row" style={{flex:'0 0 auto'}}>
            <label className="small muted" style={{display:'flex',alignItems:'center',gap:8}}><input type="checkbox" checked={auto} onChange={e=>setAuto(e.target.checked)} /> Auto-refresh</label>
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
                    <td className="muted">{labelSource(wf.source_type)}</td>
                    <td className="muted">{labelDest(wf.destination_type)}</td>
                    <td className="muted">{labelTrigger(wf.trigger_type)}{wf.next_run_at ? <div className="small">Next: {formatTime(wf.next_run_at)}</div> : null}</td>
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
            <div><h3>{editing ? 'Edit workflow' : 'Create workflow'}</h3><p>Configure where images come from, how they are translated, and where results go.</p></div>
            <button className="btn ghost" onClick={()=>{setShowForm(false); setEditing(null);}}>Close</button>
          </div>
          <div className="panel-body">
            <div className="row">
              <div className="field"><label>Name</label><input value={form.name} onChange={e=>setForm({...form,name:e.target.value})} placeholder="Weekly chapter translation" /></div>
              <div className="field"><label>Enabled</label>
                <select value={form.enabled ? 'yes':'no'} onChange={e=>setForm({...form,enabled:e.target.value==='yes'})}><option value="yes">Yes</option><option value="no">No (save only)</option></select>
              </div>
            </div>
            <div className="field"><label>Description (optional)</label><input value={form.description} onChange={e=>setForm({...form,description:e.target.value})} placeholder="What this workflow does" /></div>

            <div className="split">
              <div>
                <h4 style={{margin:'6px 0 10px'}}>1. Source (where images come from)</h4>
                <div className="field"><label>Source type</label>
                  <select value={form.source_type} onChange={e=>setForm({...form,source_type:e.target.value, source_config: e.target.value==='url_list'?{urls:[]}: e.target.value==='command'?{interpreter:'python',script:'',command:'',timeout_seconds:30}:{path:''}})}>
                    <option value="local_dir">Server folder (on this server)</option>
                    <option value="url_list">Image URL list</option>
                    <option value="command">Command script (advanced)</option>
                  </select>
                </div>

                {form.source_type === 'local_dir' && (
                  <div className="field">
                    <label>Server folder path</label>
                    <input value={form.source_config.path||''} onChange={e=>setSC({path:e.target.value})} placeholder="manga/chapter-1" />
                    <div className="help">A folder inside the server workflow data folder. The server reads images from it (not your browser). Use this for "a folder of manhua + agent.md".</div>
                  </div>
                )}

                {form.source_type === 'url_list' && (
                  <div className="field">
                    <label>Image URLs</label>
                    <div className="url-list">
                      {(urls.length ? urls : ['']).map((u, i) => (
                        <div className="url-row" key={i}>
                          <span className="idx">{i+1}</span>
                          <input value={u} onChange={e=>{ const next=(urls.length?urls:['']).slice(); next[i]=e.target.value; setUrls(next); }} placeholder="https://example.com/page-001.png" />
                          <button className="btn ghost sm" type="button" onClick={()=>{ const next=(urls.length?urls:['']).slice(); next.splice(i,1); setUrls(next.length?next:['']); }}>Remove</button>
                        </div>
                      ))}
                    </div>
                    <div className="row" style={{marginTop:8}}>
                      <button className="btn ghost sm" type="button" onClick={()=>setUrls([...(urls.length?urls:['']), ''])}>Add URL</button>
                      <button className="btn ghost sm" type="button" onClick={async()=>{ try{ const t=await navigator.clipboard.readText(); const lines=t.split(/\r?\n/).map(s=>s.trim()).filter(Boolean); if(lines.length) setUrls([...(urls.filter(Boolean)), ...lines]); else push('Clipboard has no URLs.','info'); } catch { push('Could not read clipboard. Paste URLs manually.','err'); } }}>Paste from clipboard</button>
                    </div>
                    <div className="help">One image URL per row. The server downloads each URL when the workflow runs.</div>
                  </div>
                )}

                {form.source_type === 'command' && (
                  <>
                    {!info?.workflow_allow_commands && <div className="banner warn">Command sources are disabled on this server (disabled by server configuration). You can still save this workflow, but running/testing it will fail until enabled.</div>}
                    <div className="row">
                      <div className="field"><label>Interpreter</label>
                        <select value={form.source_config.interpreter||'python'} onChange={e=>setSC({interpreter:e.target.value})}><option value="python">Python</option><option value="bash">Bash</option></select>
                      </div>
                      <div className="field"><label>Timeout (seconds)</label><input type="number" min={5} max={300} value={form.source_config.timeout_seconds ?? 30} onChange={e=>setSC({timeout_seconds:Number(e.target.value)})} /></div>
                    </div>
                    <div className="field"><label>Script</label>
                      <textarea value={form.source_config.script||''} onChange={e=>setSC({script:e.target.value, command: form.source_config.command||''})} placeholder={form.source_config.interpreter==='bash' ? '# print image paths or URLs, one per line' : '# print image paths or URLs, one per line'} style={{minHeight:140, fontFamily:'ui-monospace, SFMono-Regular, Menlo, monospace'}} />
                      <div className="help">Your script should print image paths/URLs (one per line), or save images into <code>WORKFLOW_WORK_DIR</code>. It can also read <code>WORKFLOW_DATA_DIR</code>.</div>
                    </div>
                    <div className="row">
                      <button className="btn ghost sm" type="button" onClick={()=>setSC({script: commandTemplate(form.source_config.interpreter||'python')})}>Insert template</button>
                    </div>
                  </>
                )}

                <div className="row" style={{marginTop:10}}>
                  <button className="btn ghost sm" onClick={testSource} disabled={busy==='test'}>{busy==='test'?'Testing…':'Test source'}</button>
                  {testResult && !testResult.error && <span className="small muted">Found {testResult.count ?? 0} item(s).</span>}
                </div>
                {testResult?.error && <div className="banner err" style={{marginTop:10}}>{testResult.error}</div>}
                {testResult?.items?.length > 0 && (
                  <div className="table-wrap" style={{marginTop:10, maxHeight:180}}>
                    <table><thead><tr><th>#</th><th>Item</th></tr></thead><tbody>
                      {testResult.items.slice(0,20).map((it:any,i:number)=>(<tr key={i}><td className="muted">{i+1}</td><td className="mono" style={{fontSize:12}}>{typeof it==='string' ? it : (it.path || it.url || it.name || JSON.stringify(it))}</td></tr>))}
                    </tbody></table>
                  </div>
                )}
              </div>

              <div>
                <h4 style={{margin:'6px 0 10px'}}>2. Destination (where results go)</h4>
                <div className="field"><label>Destination type</label>
                  <select value={form.destination_type} onChange={e=>setForm({...form,destination_type:e.target.value, destination_config: e.target.value==='local_dir'?{path:''}: e.target.value==='webhook'?{url:''}:{format:'zip'}})}>
                    <option value="archive">Downloadable archive (ZIP/CBZ)</option>
                    <option value="local_dir">Server folder (save on server)</option>
                    <option value="webhook">Webhook (POST results)</option>
                  </select>
                </div>
                {form.destination_type === 'archive' && (
                  <div className="field"><label>Archive format</label>
                    <select value={form.destination_config.format||'zip'} onChange={e=>setDC({format:e.target.value})}>
                      <option value="zip">ZIP (.zip)</option>
                      <option value="cbz">CBZ (.cbz)</option>
                    </select>
                    <div className="help">Results are packaged as a downloadable archive in the run details.</div>
                  </div>
                )}
                {form.destination_type === 'local_dir' && (
                  <div className="field"><label>Server output folder path</label>
                    <input value={form.destination_config.path||''} onChange={e=>setDC({path:e.target.value})} placeholder="output/chapter-1" />
                    <div className="help">A folder inside the server workflow data directory where translated images/manifest will be written.</div>
                  </div>
                )}
                {form.destination_type === 'webhook' && (
                  <div className="field"><label>Webhook URL</label>
                    <input value={form.destination_config.url||''} onChange={e=>setDC({url:e.target.value})} placeholder="https://example.com/webhook" />
                    <div className="help">Each translated image is POSTed to this URL (with metadata headers).</div>
                  </div>
                )}

                <h4 style={{margin:'18px 0 10px'}}>3. Trigger (when it runs)</h4>
                <div className="field"><label>Trigger type</label>
                  <select value={form.trigger_type} onChange={e=>setForm({...form,trigger_type:e.target.value, trigger_config: e.target.value==='interval'?{interval_minutes:15}: e.target.value==='cron'?{cron:'0 * * * *'}: e.target.value==='watch'?{poll_seconds:15}:{}})}>
                    <option value="manual">Manual only</option>
                    <option value="interval">Interval</option>
                    <option value="cron">Cron (UTC)</option>
                    <option value="watch">Folder watch (new files)</option>
                  </select>
                </div>
                {form.trigger_type === 'interval' && <div className="field"><label>Every N minutes</label><input type="number" min={1} value={form.trigger_config.interval_minutes||15} onChange={e=>setTC({interval_minutes:Number(e.target.value)})} /></div>}
                {form.trigger_type === 'cron' && <div className="field"><label>Cron expression (UTC, 5 fields)</label><input value={form.trigger_config.cron||'0 * * * *'} onChange={e=>setTC({cron:e.target.value})} /><div className="help">Format: <code>min hour day month weekday</code> (UTC). Example: <code>0 */6 * * *</code></div></div>}
                {form.trigger_type === 'watch' && <div className="field"><label>Poll interval (seconds)</label><input type="number" min={5} value={form.trigger_config.poll_seconds||15} onChange={e=>setTC({poll_seconds:Number(e.target.value)})} /><div className="help">Watches the source folder for new/changed images. (Requires "Server folder" source.)</div></div>}
              </div>
            </div>

            <h4 style={{margin:'16px 0 10px'}}>4. Translation settings</h4>
            <div className="row">
              <div className="field"><label>Target language</label><select value={form.pipeline_config.target_lang||'en'} onChange={e=>setPC({target_lang:e.target.value})}>{(info?.v2_target_languages||['en','ar']).map((l:string)=><option key={l} value={l}>{l}</option>)}</select></div>
              <div className="field"><label>Source language</label><select value={form.pipeline_config.source_lang||''} onChange={e=>setPC({source_lang:e.target.value})}><option value="">Auto-detect</option>{(info?.v2_source_languages||[]).map((l:string)=><option key={l} value={l}>{l}</option>)}</select></div>
              <div className="field"><label>Inpainting model</label><select value={form.pipeline_config.inpaint_model||''} onChange={e=>setPC({inpaint_model:e.target.value})}><option value="">Server default</option>{(info?.inpaint_models||['aot','lama']).map((m:string)=><option key={m} value={m}>{m}</option>)}</select></div>
            </div>
            <div className="row">
              <div className="field"><label>Font (optional)</label><select value={form.pipeline_config.font_family||''} onChange={e=>setPC({font_family:e.target.value})}><option value="">Default / auto</option>{(info?.font_presets||[]).map((f:any)=><option key={f.family} value={f.family}>{f.family}</option>)}{(info?.custom_fonts||[]).map((f:any)=><option key={'c-'+f.id} value={f.family}>{f.family} (custom)</option>)}</select></div>
              <div className="field"><label>OCR retry</label><select value={form.pipeline_config.ocr_retry ? 'yes':'no'} onChange={e=>setPC({ocr_retry:e.target.value==='yes'})}><option value="no">Off</option><option value="yes">On</option></select></div>
              <div className="field"><label>Fail fast</label><select value={form.pipeline_config.fail_fast ? 'yes':'no'} onChange={e=>setPC({fail_fast:e.target.value==='yes'})}><option value="no">No (continue)</option><option value="yes">Yes (stop on first failure)</option></select></div>
            </div>
            <div className="field"><label>Extra context / hints (optional)</label><textarea value={form.pipeline_config.extra_context||''} onChange={e=>setPC({extra_context:e.target.value})} placeholder="Character names, tone, story rules…" /></div>
            <div className="row">
              <div className="field"><label>Context files (server paths, optional)</label><input value={(form.pipeline_config.context_files||[]).join(', ')} onChange={e=>setPC({context_files:e.target.value.split(',').map((s:string)=>s.trim()).filter(Boolean)})} placeholder="manga/chapter-1/agent.md, manga/chapter-1/glossary.json" />
                <div className="help">Read-only (B-read). Files inside <code>WORKFLOW_DATA_DIR</code>. Markdown/text is added as hints; <code>glossary.json</code> is merged as glossary terms.</div>
              </div>
              <div className="field"><label>Auto-detect context in source folder</label><select value={form.pipeline_config.auto_context === false ? 'no':'yes'} onChange={e=>setPC({auto_context:e.target.value==='yes'})}><option value="yes">Yes (agent.md/context.md/glossary.json)</option><option value="no">No</option></select></div>
            </div>
            <details className="disclosure" style={{marginBottom:10}}>
              <summary>Advanced: glossary JSON (optional)</summary>
              <div className="disclosure-body">
                <div className="help" style={{margin:'8px 0'}}>Optional JSON object mapping source terms to preferred translations.</div>
                <textarea value={typeof form.pipeline_config.glossary === 'string' ? form.pipeline_config.glossary : (form.pipeline_config.glossary ? JSON.stringify(form.pipeline_config.glossary, null, 2) : '')} onChange={e=>{
                  const v = e.target.value; if(!v.trim()) { setPC({glossary: undefined}); return; }
                  try { setPC({glossary: JSON.parse(v)}); } catch { setPC({glossary: v}); }
                }} placeholder='{"term":"translation"}' />
              </div>
            </details>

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
              <pre className="codeblock">{(selectedRun.logs && selectedRun.logs.length) ? selectedRun.logs.join('\n') : 'No logs yet.'}</pre>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

function labelSource(t: string){ return t==='local_dir'?'Server folder': t==='url_list'?'URL list': t==='command'?'Command script': t; }
function labelDest(t: string){ return t==='archive'?'Archive': t==='local_dir'?'Server folder': t==='webhook'?'Webhook': t; }
function labelTrigger(t: string){ return t==='manual'?'Manual': t==='interval'?'Interval': t==='cron'?'Cron': t==='watch'?'Folder watch': t; }
function commandTemplate(interpreter: string){
  if (interpreter === 'bash') return `#!/usr/bin/env bash
# Print image URLs/paths (one per line), or save images into $WORKFLOW_WORK_DIR
# Example: list images from a folder inside WORKFLOW_DATA_DIR
find "$WORKFLOW_DATA_DIR/manga/chapter-1" -maxdepth 1 -type f \( -name '*.png' -o -name '*.jpg' -o -name '*.webp' \) | sort`;
  return `# Print image URLs/paths (one per line), or save images into WORKFLOW_WORK_DIR.
# Available env vars: WORKFLOW_DATA_DIR, WORKFLOW_WORK_DIR
import os, pathlib
root = pathlib.Path(os.environ.get('WORKFLOW_DATA_DIR', '.')) / 'manga' / 'chapter-1'
for p in sorted(root.glob('*.png')):
    print(p)`;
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
    pipeline_config: { target_lang: info?.v2_target_languages?.[0] || 'en', source_lang: '', inpaint_model: '', font_family: '', ocr_retry: false, fail_fast: false, extra_context: '', glossary: undefined, context_files: [], auto_context: true },
    trigger_type: 'manual',
    trigger_config: {},
    enabled: true,
  };
}

function normalizeWorkflowPayload(form: any) {
  const payload = JSON.parse(JSON.stringify(form));
  // normalize urls
  if (payload.source_type === 'url_list') {
    const raw = payload.source_config?.urls;
    const arr = Array.isArray(raw) ? raw : String(raw||'').split('\n');
    payload.source_config.urls = arr.map((s:string)=>s.trim()).filter(Boolean);
  }
  if (payload.source_type === 'command') {
    payload.source_config.timeout_seconds = Number(payload.source_config.timeout_seconds || 30);
  }
  if (payload.trigger_type === 'interval') payload.trigger_config.interval_minutes = Number(payload.trigger_config.interval_minutes || 15);
  if (payload.trigger_type === 'watch') payload.trigger_config.poll_seconds = Number(payload.trigger_config.poll_seconds || 15);
  if (payload.pipeline_config) {
    if (!payload.pipeline_config.source_lang) delete payload.pipeline_config.source_lang;
    if (!payload.pipeline_config.inpaint_model) delete payload.pipeline_config.inpaint_model;
    if (!payload.pipeline_config.font_family) delete payload.pipeline_config.font_family;
    if (!payload.pipeline_config.extra_context) delete payload.pipeline_config.extra_context;
    if (typeof payload.pipeline_config.glossary === 'string') {
      try { payload.pipeline_config.glossary = JSON.parse(payload.pipeline_config.glossary); } catch { /* leave; server will validate */ }
    }
    if (!payload.pipeline_config.glossary || (typeof payload.pipeline_config.glossary==='object' && !Object.keys(payload.pipeline_config.glossary).length)) delete payload.pipeline_config.glossary;
    if (Array.isArray(payload.pipeline_config.context_files)) payload.pipeline_config.context_files = payload.pipeline_config.context_files.filter(Boolean);
  }
  return payload;
}

function Fonts({ push }: { push:(m:string,k?:any)=>void }) {
  const [data, setData] = useState<{presets:any[]; custom:any[]; defaults:Record<string,string>} | null>(null);
  const [loading, setLoading] = useState(true);
  const [file, setFile] = useState<File|null>(null);
  const [scripts, setScripts] = useState('ar,en');
  const [busy, setBusy] = useState(false);
  const [previewFamily, setPreviewFamily] = useState('');
  const [previewLang, setPreviewLang] = useState('ar');
  const [previewText, setPreviewText] = useState('مرحبا Hello 123');
  const [previewUrl, setPreviewUrl] = useState<string>('');
  const [defaults, setDefaults] = useState<Record<string,string>>({});

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const d = await api.listFonts();
      setData(d);
      setDefaults(d.defaults || {});
      if (!previewFamily) {
        const first = (d.custom?.[0]?.family) || (d.presets?.[0]?.family) || '';
        if (first) setPreviewFamily(first);
      }
    } catch(e){ push(errMsg(e),'err'); } finally { setLoading(false); }
  }, [push]); // eslint-disable-line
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

  const doPreview = async () => {
    const family = previewFamily.trim();
    if (!family) return;
    try {
      const res = await fetch(api.previewFontUrl(family, previewLang, previewText), { credentials:'same-origin' });
      if (!res.ok) {
        const d = await res.json().catch(()=>null);
        throw new Error((d && d.detail) || 'Preview failed');
      }
      const blob = await res.blob();
      setPreviewUrl((old) => { if (old) URL.revokeObjectURL(old); return URL.createObjectURL(blob); });
    } catch(e){ push(errMsg(e),'err'); }
  };

  const saveDefaults = async () => {
    setBusy(true);
    try { await api.updateSettings({ default_fonts_by_lang: defaults }); push('Default fonts saved.', 'ok'); await load(); }
    catch(e){ push(errMsg(e),'err'); } finally { setBusy(false); }
  };

  const allFamilies = useMemo(() => {
    const list = [...(data?.custom||[]).map((f:any)=>f.family), ...(data?.presets||[]).map((f:any)=>f.family)];
    return Array.from(new Set(list));
  }, [data]);

  const langs = ['ar','en','ja','zh','ko','fr','de','es','ru'];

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
          <div className="panel-header"><div><h3>Preview</h3><p>Render a sample with the selected font/language.</p></div></div>
          <div className="panel-body">
            <div className="row">
              <div className="field"><label>Font family</label>
                <select value={previewFamily} onChange={e=>setPreviewFamily(e.target.value)}>
                  <option value="">Select a font…</option>
                  {allFamilies.map(f => <option key={f} value={f}>{f}</option>)}
                </select>
              </div>
              <div className="field"><label>Language</label>
                <select value={previewLang} onChange={e=>setPreviewLang(e.target.value)}>{langs.map(l=><option key={l} value={l}>{l}</option>)}</select>
              </div>
            </div>
            <div className="field"><label>Sample text</label><input value={previewText} onChange={e=>setPreviewText(e.target.value)} /></div>
            <button className="btn" onClick={doPreview} disabled={!previewFamily}>Preview</button>
            <div style={{marginTop:14}}>
              {previewUrl ? <img className="preview" src={previewUrl} alt="Font preview" /> : <div className="empty">Select a font and click Preview.</div>}
            </div>
          </div>
        </div>

        <div className="panel">
          <div className="panel-header"><div><h3>Default font per language</h3><p>Used when a job doesn't specify a font.</p></div><button className="btn ghost" onClick={saveDefaults} disabled={busy}>{busy?'Saving…':'Save defaults'}</button></div>
          <div className="panel-body table-wrap">
            <table>
              <thead><tr><th>Language</th><th>Default font</th></tr></thead>
              <tbody>
                {langs.map(l => (
                  <tr key={l}>
                    <td><code>{l}</code></td>
                    <td>
                      <select value={defaults[l]||''} onChange={e=>setDefaults(d=>({ ...d, [l]: e.target.value }))} style={{width:'100%'}}>
                        <option value="">Auto</option>
                        {allFamilies.map(f => <option key={f} value={f}>{f}</option>)}
                      </select>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      </div>

      <div className="panel">
        <div className="panel-header"><div><h3>Available fonts</h3><p>Built-in presets and uploaded custom fonts.</p></div><button className="btn ghost" onClick={load} disabled={loading}>{loading?'Refreshing…':'Refresh'}</button></div>
        <div className="panel-body table-wrap">
          <table>
            <thead><tr><th>Family</th><th>Type</th><th>Scripts</th><th>Action</th></tr></thead>
            <tbody>
              {(data?.presets||[]).map((f:any)=> (
                <tr key={f.family}><td>{f.family}</td><td className="muted">Preset</td><td className="muted">{(f.scripts||[]).join(', ')}</td><td><button className="btn ghost sm" onClick={()=>{ setPreviewFamily(f.family); setTimeout(doPreview,0); }}>Preview</button></td></tr>
              ))}
              {(data?.custom||[]).map((f:any)=> (
                <tr key={f.id}><td>{f.family}</td><td className="muted">Custom</td><td className="muted">{(f.scripts||[]).join(', ')}</td><td><div className="row" style={{gap:8}}><button className="btn ghost sm" onClick={()=>{ setPreviewFamily(f.family); setTimeout(doPreview,0); }}>Preview</button><button className="btn danger sm" disabled={busy} onClick={()=>remove(f.id)}>Delete</button></div></td></tr>
              ))}
              {!loading && !data?.presets?.length && !data?.custom?.length && <tr><td colSpan={4} className="muted">No fonts found.</td></tr>}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}

function ApiReference({ info, push }: { info: ServerInfo|null; push:(m:string,k?:any)=>void }) {
  const [ping, setPing] = useState<any>(null);
  const base = window.location.origin;
  const copy = async (t:string) => { try { await navigator.clipboard.writeText(t); push('Copied.', 'ok'); } catch { push('Copy failed.','err'); } };

  const sampleCurl = `curl -X POST "${base}/v2/jobs" \\
  -H "X-API-Token: $TOKEN" \\
  -F "file=@page.png" \\
  -F "target_lang=en" \\
  -F "source_lang=ja"`;

  return (
    <div className="grid" style={{gap:16}}>
      <div className="panel">
        <div className="panel-header"><div><h3>API reference</h3><p>Key endpoints for integrating Scanflow. For full details, see the docs in the repository.</p></div>
          <div className="row" style={{flex:'0 0 auto'}}>
            <a className="btn ghost" href="/docs" target="_blank" rel="noreferrer">Open /docs (Swagger)</a>
            <button className="btn" onClick={async()=>{ try{ const h=await api.getHealth(); setPing(h); } catch(e){ push(errMsg(e),'err'); } }}>Check health</button>
          </div>
        </div>
        <div className="panel-body">
          {ping && <div className="banner ok" style={{marginBottom:12}}>Health: {String(ping.data?.status || (ping.ok?'ok':'error'))} · provider: {String(ping.data?.provider || '—')}</div>}
          <div className="table-wrap">
            <table>
              <thead><tr><th>Method</th><th>Path</th><th>Purpose</th></tr></thead>
              <tbody>
                <tr><td><code>POST</code></td><td><code>/translate-image</code></td><td>Sync translate a single page (returns PNG)</td></tr>
                <tr><td><code>POST</code></td><td><code>/v2/jobs</code></td><td>Create async single-page job</td></tr>
                <tr><td><code>GET</code></td><td><code>/v2/jobs/{'{id}'}</code></td><td>Get job status / result URL</td></tr>
                <tr><td><code>GET</code></td><td><code>/v2/jobs/{'{id}'}/result</code></td><td>Download translated PNG</td></tr>
                <tr><td><code>POST</code></td><td><code>/v2/batches</code></td><td>Create batch (multiple images or ZIP/CBZ)</td></tr>
                <tr><td><code>GET</code></td><td><code>/v2/batches/{'{id}'}</code></td><td>Get batch status</td></tr>
                <tr><td><code>GET</code></td><td><code>/v2/batches/{'{id}'}/result</code></td><td>Download batch archive</td></tr>
                <tr><td><code>POST</code></td><td><code>/v2/debug/inspect</code></td><td>Inspect detection/mask/cleaned layers</td></tr>
                <tr><td><code>GET</code></td><td><code>/v2/workflows</code></td><td>List workflows and runs</td></tr>
                <tr><td><code>POST</code></td><td><code>/v2/workflows</code></td><td>Create/update workflow</td></tr>
                <tr><td><code>POST</code></td><td><code>/v2/workflows/{'{id}'}/run</code></td><td>Run a workflow</td></tr>
                <tr><td><code>GET</code></td><td><code>/v2/fonts</code></td><td>List fonts and defaults</td></tr>
                <tr><td><code>GET</code></td><td><code>/v2/info</code></td><td>Server capabilities and defaults</td></tr>
              </tbody>
            </table>
          </div>
        </div>
      </div>

      <div className="split">
        <div className="panel">
          <div className="panel-header"><div><h3>Authentication</h3><p>How to call the API.</p></div></div>
          <div className="panel-body">
            <div className="banner info" style={{marginBottom:12}}>
              <strong>Admin session</strong> (browser) uses a secure login session. <strong>API access</strong> uses an API token.
            </div>
            <table><tbody>
              <tr><th>Header</th><td><code>X-API-Token: &lt;token&gt;</code> (also supports <code>Authorization: Bearer &lt;token&gt;</code>)</td></tr>
              <tr><th>Admin auth required</th><td>{info?.admin_auth_required ? 'Yes' : 'No'}</td></tr>
              <tr><th>API token required</th><td>{info?.api_token_required ? 'Yes' : 'No'}</td></tr>
            </tbody></table>
          </div>
        </div>
        <div className="panel">
          <div className="panel-header"><div><h3>Quick example</h3><p>Create an async job with curl.</p></div><button className="btn ghost sm" onClick={()=>copy(sampleCurl)}>Copy</button></div>
          <div className="panel-body">
            <pre className="codeblock">{sampleCurl}</pre>
            <p className="help" style={{marginTop:10}}>See <code>docs/api-reference.md</code> and <code>usage.md</code> in the repository for full workflows (batch, workflows, fonts).</p>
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
  const [busySettings, setBusySettings] = useState(false);
  const [busyToken, setBusyToken] = useState(false);
  const [busyReveal, setBusyReveal] = useState(false);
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
    if (busyToken) return;
    setBusyToken(true);
    try {
      const r = await api.createToken(newName.trim() || 'API Token');
      setCreatedToken(r.token);
      setNewName('');
      try { await navigator.clipboard.writeText(r.token); push('Token created and copied to clipboard.', 'ok'); }
      catch { push('Token created. Copy it now — it will not be shown again.', 'ok'); }
      await load();
    } catch(e){ push(errMsg(e),'err'); } finally { setBusyToken(false); }
  };

  const revoke = async (id: string) => {
    if (!confirm('Revoke this token? Applications using it will lose access.')) return;
    setBusyToken(true);
    try { await api.deleteToken(id); push('Token revoked.', 'ok'); await load(); }
    catch(e){ push(errMsg(e),'err'); } finally { setBusyToken(false); }
  };

  const saveSettings = async () => {
    if (!settings || busySettings) return;
    setBusySettings(true);
    try { await api.updateSettings(settings); push('Settings saved.', 'ok'); await load(); }
    catch(e){ push(errMsg(e),'err'); } finally { setBusySettings(false); }
  };

  const revealServerToken = async () => {
    if (showServerToken) { setShowServerToken(false); return; }
    setBusyReveal(true);
    try {
      const r = await api.revealServerToken();
      setServerToken(r.api_token || '');
      setShowServerToken(true);
    } catch(e){ push(errMsg(e),'err'); } finally { setBusyReveal(false); }
  };

  const copy = async (text: string, msg: string) => {
    try { await navigator.clipboard.writeText(text); push(msg, 'ok'); }
    catch { push('Could not copy to clipboard.', 'err'); }
  };

  return (
    <div className="grid" style={{gap:16}}>
      <div className="panel">
        <div className="panel-header"><div><h3>Runtime defaults</h3><p>Default settings applied to new translation jobs (does not create API tokens).</p></div></div>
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
                  <label>OCR retry default</label>
                  <select value={settings.ocr_retry_enabled ? 'yes':'no'} onChange={e=>setSettings({...settings, ocr_retry_enabled: e.target.value==='yes'})}>
                    <option value="yes">Enabled</option><option value="no">Disabled</option>
                  </select>
                </div>
                <div className="field">
                  <label>Automatic text color</label>
                  <select value={settings.auto_text_color ? 'yes':'no'} onChange={e=>setSettings({...settings, auto_text_color: e.target.value==='yes'})}>
                    <option value="yes">Enabled</option><option value="no">Disabled</option>
                  </select>
                </div>
              </div>
              <button className="btn primary" onClick={saveSettings} disabled={busySettings}>{busySettings ? 'Saving…' : 'Save settings'}</button>
            </>
          ) : <div className="muted">{loading ? 'Loading settings…' : 'Settings unavailable.'}</div>}
        </div>
      </div>

      <div className="panel">
        <div className="panel-header">
          <div>
            <h3>API access tokens</h3>
            <p>Create and manage tokens for programmatic API access. Creating/revoking tokens does not change runtime defaults.</p>
          </div>
          <span className={`pill ${tokenRequired ? 'ok':'warn'}`}>{tokenRequired ? 'Token required' : 'Open access'}</span>
        </div>
        <div className="panel-body">
          {envConfigured && (
            <div className="banner" style={{marginBottom:16}}>
              <div className="row" style={{justifyContent:'space-between', alignItems:'center'}}>
                <div>
                  <strong>Primary server token (server-configured)</strong>
                  <div className="small muted" style={{marginTop:4}}>An admin can reveal/copy the server-configured token. Keep it secret.</div>
                </div>
                <div className="row" style={{flex:'0 0 auto'}}>
                  <button className="btn ghost sm" onClick={revealServerToken} disabled={busyReveal}>{busyReveal ? 'Loading…' : (showServerToken ? 'Hide' : 'Reveal')}</button>
                  <button className="btn ghost sm" onClick={async()=>{ 
                    const t = serverToken ?? (await api.revealServerToken().then(r=>r.api_token||'').catch(()=>'')); 
                    setServerToken(t); await copy(t, 'Server token copied.');
                  }} disabled={busyReveal}>Copy</button>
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
            <label>New token name</label>
            <div className="row">
              <input value={newName} onChange={e=>setNewName(e.target.value)} placeholder="e.g. CI pipeline" />
              <button className="btn primary" style={{flex:'0 0 auto'}} onClick={create} disabled={busyToken}>{busyToken ? 'Creating…' : 'Create token'}</button>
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
                    <td><button className="btn danger sm" disabled={busyToken} onClick={()=>revoke(t.id)}>Revoke</button></td>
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
