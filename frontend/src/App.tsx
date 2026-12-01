import { useEffect, useRef, useState } from 'react';
import { api, connectLive, isTyping, redo, tool, undo } from './lib/api';
import { micRegistry, openCapture } from './lib/mic';
import { dismissNotice, notify, useStore } from './lib/store';
import { LevelMeter, useMics } from './components/common';
import LivePanel from './panels/Live';
import TranscriptPanel from './panels/Transcript';
import SettingsPanel from './panels/Settings';
import NotesPanel from './panels/Notes';
import Placeholder from './panels/Placeholder';
import CombatPanel from './panels/Combat';
import PartyPanel from './panels/Party';
import RulesPanel from './panels/Rules';
import AdventurePanel from './panels/Adventure';
import MapPanel from './panels/Map';
import WorldPanel from './panels/World';
import GeneratorsPanel from './panels/Generators';

const TABS = [
  { id: 'live', label: 'Live' },
  { id: 'combat', label: 'Combat' },
  { id: 'party', label: 'Party' },
  { id: 'rules', label: 'Rules' },
  { id: 'map', label: 'Map' },
  { id: 'adventure', label: 'Adventure' },
  { id: 'world', label: 'NPCs & World' },
  { id: 'notes', label: 'Notes & Recap' },
  { id: 'gen', label: 'Generators' },
  { id: 'transcript', label: 'Transcript' },
  { id: 'settings', label: 'Settings' },
] as const;
type TabId = (typeof TABS)[number]['id'];

micRegistry.load();

export default function App() {
  const [tab, setTab] = useState<TabId>(() => (localStorage.getItem('dmc.tab') as TabId) || 'live');
  const cmdRef = useRef<HTMLInputElement>(null);
  const ready = useStore((s) => s.ready);
  const combatActive = useStore((s) => !!s.game?.combat.active);
  const pendingCount = useStore((s) => (s.game ? Object.keys(s.game.suggestions).length + Object.keys(s.game.prompts).length : 0));

  useEffect(() => { connectLive(); }, []);
  useEffect(() => { try { localStorage.setItem('dmc.tab', tab); } catch { /* ignore */ } }, [tab]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const mod = e.ctrlKey || e.metaKey;
      if (mod && e.key.toLowerCase() === 'k') { e.preventDefault(); cmdRef.current?.focus(); cmdRef.current?.select(); return; }
      if (e.altKey && /^[0-9]$/.test(e.key)) {
        const i = e.key === '0' ? 9 : Number(e.key) - 1;
        if (TABS[i]) { e.preventDefault(); setTab(TABS[i].id); }
        return;
      }
      if (e.altKey && e.key === '-') { e.preventDefault(); setTab('settings'); return; }
      if (isTyping()) return;
      if (mod && e.key.toLowerCase() === 'z' && !e.shiftKey) { e.preventDefault(); undo(); }
      else if (mod && (e.key.toLowerCase() === 'y' || (e.key.toLowerCase() === 'z' && e.shiftKey))) { e.preventDefault(); redo(); }
      else if (e.altKey && e.key.toLowerCase() === 'l') { e.preventDefault(); toggleListening(); }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, []);

  return (
    <div className="app">
      <TopBar cmdRef={cmdRef} />
      <nav className="tabs" role="tablist">
        {TABS.map((t, i) => (
          <button key={t.id} role="tab" aria-selected={tab === t.id} className={tab === t.id ? 'active' : ''}
                  onClick={() => setTab(t.id)} title={i < 10 ? `Alt+${(i + 1) % 10}` : 'Alt+-'}>
            {t.label}{t.id === 'combat' && combatActive ? ' ⚔' : ''}
            {t.id === 'live' && pendingCount > 0 && tab !== 'live' ? <span className="badge-dot">{pendingCount}</span> : null}
          </button>
        ))}
      </nav>
      <main className="panel">
        {!ready ? <div className="empty">Connecting to the backend…</div> :
          tab === 'live' ? <LivePanel /> :
          tab === 'transcript' ? <TranscriptPanel /> :
          tab === 'settings' ? <SettingsPanel /> :
          tab === 'notes' ? <NotesPanel /> :
          tab === 'combat' ? <CombatPanel /> :
          tab === 'party' ? <PartyPanel /> :
          tab === 'rules' ? <RulesPanel /> :
          tab === 'adventure' ? <AdventurePanel /> :
          tab === 'map' ? <MapPanel /> :
          tab === 'world' ? <WorldPanel /> :
          tab === 'gen' ? <GeneratorsPanel /> :
          <Placeholder tab={tab} />}
      </main>
      <Toasts />
    </div>
  );
}

async function toggleListening() {
  const s = (await api.get<{ listening: boolean }>('/api/status'));
  if (s.listening && micRegistry.anyOn()) {
    micRegistry.stopAll();
    await api.post('/api/listening', { paused: true });
  } else {
    await api.post('/api/listening', { paused: false });
    micRegistry.startAll();
  }
}

function TopBar({ cmdRef }: { cmdRef: React.RefObject<HTMLInputElement> }) {
  const game = useStore((s) => s.game);
  const session = useStore((s) => s.session);
  const status = useStore((s) => s.status);
  const connected = useStore((s) => s.connected);
  const mics = useMics();
  const anyOn = mics.some((m) => m.state === 'on');
  const listening = !!status?.listening && anyOn;
  const level = Math.max(0, ...mics.map((m) => m.level), ...(status?.channels.filter((c) => c.kind === 'phone').map((c) => c.level) ?? []));
  const sttProblem = status?.channels.find((c) => c.status === 'unavailable' || c.status === 'retrying');
  const micError = mics.find((m) => m.state === 'error');

  return (
    <header className="topbar">
      <div className="brand" title={game?.campaign.name}>
        <span className="dice">🎲</span>
        <span className="campaign">{game?.campaign.name ?? '…'}</span>
        <span className="muted small">{game?.campaign.rules_version} rules</span>
      </div>
      <div className="session muted">Session {session?.number} · <SessionTimer start={session?.started_at} /></div>
      <div className="mic-status">
        <button className={`btn listen ${listening ? 'on' : ''}`} onClick={toggleListening} title="Alt+L">
          {listening ? '● Listening' : status?.pause_reason ? '❚❚ Paused' : '○ Not listening'}
        </button>
        <LevelMeter level={listening ? level : 0} />
        {!connected && <span className="pill err">Backend offline: manual mode</span>}
        {connected && micError && <span className="pill err" title={micError.error}>Mic blocked</span>}
        {connected && !micError && sttProblem && (
          <span className="pill warn" title={sttProblem.error}>
            {sttProblem.status === 'unavailable' ? 'Speech-to-text off' : 'STT reconnecting'}
          </span>
        )}
        {status?.pause_reason && status.pause_reason !== 'Paused by DM' && <span className="pill warn">{status.pause_reason}</span>}
      </div>
      <CommandBar inputRef={cmdRef} />
      <div className="undo">
        <button className="btn" onClick={undo} title="Undo (Ctrl+Z)">↶ Undo</button>
        <button className="btn ghost" onClick={redo} title="Redo (Ctrl+Shift+Z)">↷</button>
      </div>
      <div className="cost muted small" title="Estimated spend this session">
        ${status?.cost.session_usd.toFixed(2) ?? '0.00'}
      </div>
    </header>
  );
}

function SessionTimer({ start }: { start?: string }) {
  const [, tick] = useState(0);
  useEffect(() => { const t = setInterval(() => tick((n) => n + 1), 1000); return () => clearInterval(t); }, []);
  if (!start) return <span>--:--</span>;
  const s = Math.max(0, Math.floor((Date.now() - new Date(start).getTime()) / 1000));
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60);
  return <span>{h}:{String(m).padStart(2, '0')}:{String(s % 60).padStart(2, '0')}</span>;
}

function CommandBar({ inputRef }: { inputRef: React.RefObject<HTMLInputElement> }) {
  const [text, setText] = useState('');
  const [busy, setBusy] = useState(false);
  const [history, setHistory] = useState<string[]>([]);
  const [hi, setHi] = useState(-1);

  async function submit() {
    const t = text.trim();
    if (!t || busy) return;
    setBusy(true);
    try {
      const r = await api.post<{ ok: boolean; message: string; groups?: string[] }>('/api/command', { text: t });
      notify(r.message, r.ok ? 'info' : 'warn', r.groups);
      setHistory((h) => [t, ...h.filter((x) => x !== t)].slice(0, 30));
      setText(''); setHi(-1);
    } catch (e) {
      notify(`Command failed: ${(e as Error).message}`, 'error');
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className={`cmdbar ${busy ? 'busy' : ''}`}>
      <span className="kbd">Ctrl K</span>
      <input ref={inputRef} value={text} placeholder='Tell the copilot… e.g. "undo that", "note: the mayor lied"'
             onChange={(e) => setText(e.target.value)}
             onKeyDown={(e) => {
               if (e.key === 'Enter') submit();
               else if (e.key === 'Escape') { setText(''); (e.target as HTMLInputElement).blur(); }
               else if (e.key === 'ArrowUp' && history.length) { e.preventDefault(); const i = Math.min(hi + 1, history.length - 1); setHi(i); setText(history[i]); }
               else if (e.key === 'ArrowDown') { e.preventDefault(); const i = hi - 1; setHi(i); setText(i >= 0 ? history[i] : ''); }
             }} />
      {busy && <span className="spinner" />}
      <PushToTalk />
    </div>
  );
}

/** Hold the mic button (or the ` key) and speak a command; release to run it. */
function PushToTalk() {
  const [state, setStateL] = useState<'idle' | 'rec' | 'busy'>('idle');
  const rec = useRef<{ stop: () => void; chunks: ArrayBuffer[] } | null>(null);

  async function start() {
    if (rec.current || state === 'busy') return;
    const chunks: ArrayBuffer[] = [];
    setStateL('rec');
    api.post('/api/ptt', { paused: false }).catch(() => {});
    try {
      const cap = await openCapture(micRegistry.list()[0]?.cfg.deviceId ?? '', (pcm) => chunks.push(pcm));
      rec.current = { stop: cap.stop, chunks };
    } catch (e) {
      setStateL('idle');
      notify(`Microphone unavailable: ${(e as Error).message}`, 'error');
    }
  }
  async function stop() {
    const r = rec.current;
    if (!r) return;
    rec.current = null;
    await new Promise((res) => setTimeout(res, 250)); // keep the tail of the last word
    r.stop();
    api.post('/api/ptt', { paused: true }).catch(() => {});
    setStateL('busy');
    const total = r.chunks.reduce((n, c) => n + c.byteLength, 0);
    const buf = new Uint8Array(total);
    let off = 0;
    for (const c of r.chunks) { buf.set(new Uint8Array(c), off); off += c.byteLength; }
    try {
      const res = await api.post<{ ok: boolean; message: string; heard?: string; groups?: string[] }>('/api/command/voice', buf.buffer);
      notify(res.heard ? `🎙 “${res.heard}” → ${res.message}` : res.message, res.ok ? 'info' : 'warn', res.groups);
    } catch (e) { notify(`Voice command failed: ${(e as Error).message}`, 'error'); }
    setStateL('idle');
  }
  useEffect(() => {
    const down = (e: KeyboardEvent) => { if (e.key === '`' && !e.repeat && !isTyping()) { e.preventDefault(); start(); } };
    const up = (e: KeyboardEvent) => { if (e.key === '`') { e.preventDefault(); stop(); } };
    window.addEventListener('keydown', down);
    window.addEventListener('keyup', up);
    return () => { window.removeEventListener('keydown', down); window.removeEventListener('keyup', up); };
  });
  return (
    <button className={`ptt ${state}`} title="Hold to speak a command (or hold the ` key)"
            onPointerDown={start} onPointerUp={stop} onPointerLeave={() => state === 'rec' && stop()}>
      {state === 'busy' ? '…' : '🎙'}
    </button>
  );
}

function Toasts() {
  const notices = useStore((s) => s.notices);
  return (
    <div className="toasts" aria-live="polite">
      {notices.slice(-3).map((n) => (
        <div key={n.id} className={`toast ${n.level}`}>
          <span>{n.text}</span>
          {n.groups && n.groups.length > 0 && (
            <button className="link" onClick={async () => { for (const g of [...n.groups!].reverse()) await tool('undo', { group_id: g }); dismissNotice(n.id); }}>
              Undo
            </button>
          )}
          <button className="x" onClick={() => dismissNotice(n.id)} aria-label="Dismiss">×</button>
        </div>
      ))}
    </div>
  );
}
