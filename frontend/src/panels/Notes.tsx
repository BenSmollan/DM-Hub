import { useEffect, useState } from 'react';
import { KEY, api, tool } from '../lib/api';
import { notify, useStore } from '../lib/store';

interface Recap { session_id?: number; number?: number; recap?: string; left_off?: string; offline?: string; pending?: boolean; none?: boolean; error?: string }
interface Prep { where: string; next_scenes: any[]; quests: any[]; threads: any[]; party: string[]; suggestions: string[]; npcs_unmet_nearby: string[] }

export default function NotesPanel() {
  const [sec, setSec] = useState<'recap' | 'quests' | 'loot' | 'notes'>('recap');
  return (
    <div className="settings">
      <nav className="subnav">
        {([['recap', 'Recap & prep'], ['quests', 'Quests & threads'], ['loot', 'Loot & XP'], ['notes', 'DM notes']] as const).map(([id, l]) =>
          <button key={id} className={sec === id ? 'active' : ''} onClick={() => setSec(id)}>{l}</button>)}
      </nav>
      <div className="settings-body">
        {sec === 'recap' && <RecapPrep />}
        {sec === 'quests' && <Quests />}
        {sec === 'loot' && <Ledger />}
        {sec === 'notes' && <DMNotes />}
      </div>
    </div>
  );
}

export function useRecap() {
  const [r, setR] = useState<Recap | null>(null);
  useEffect(() => { api.get<Recap>('/api/recap').then(setR).catch(() => setR(null)); }, []);
  return r;
}

function RecapPrep() {
  const r = useRecap();
  const [now, setNow] = useState<Recap | null>(null);
  const [prep, setPrep] = useState<Prep | null>(null);
  const [busy, setBusy] = useState(false);
  const llm = useStore((s) => !!s.status?.llm_ready);
  useEffect(() => { api.get<Prep>('/api/prep').then(setPrep); }, []);
  async function recapThisSession() {
    setBusy(true);
    try { setNow(await api.post<Recap>('/api/recap/generate')); } finally { setBusy(false); }
  }
  return (
    <div className="narrow">
      <h2>Previously on…</h2>
      {!r || r.none ? <p className="muted">When you end a session (button below), its recap appears here and on the Live tab at the start of the next one.</p> : (
        <div className="recap">
          <div className="muted small">Session {r.number ?? ''}{r.recap ? ' · written by Claude' : ' · from the session log'}</div>
          <p className="readaloud">{r.recap || r.offline}</p>
          {r.left_off && <p><b>Where we left off:</b> {r.left_off}</p>}
        </div>
      )}
      <div className="row"><button className="btn" disabled={busy} onClick={recapThisSession}>{busy ? 'Writing…' : 'Recap this session so far'}</button>
        {!llm && <span className="muted small">Without a Claude key the recap is a plain summary of the log.</span>}</div>
      {now && <div className="recap"><p className="readaloud">{now.recap || now.offline}</p>{now.left_off && <p><b>Left off:</b> {now.left_off}</p>}</div>}
      <div className="end-session">
        <div><b>Done for tonight?</b> <span className="muted small">Ends this session, writes its “previously on…” for next time and starts a fresh session log.
          Nothing is deleted.</span></div>
        <button className="btn danger" onClick={async () => {
          if (!confirm('End this session? Its recap is written for next time and a new session starts.')) return;
          await api.post('/api/session/end');
          notify('Session ended. The recap for next time is being written.');
        }}>End session</button>
      </div>

      <h2>Next session prep</h2>
      {prep && <>
        {prep.where && <p>📍 The party is at <b>{prep.where}</b>.</p>}
        {prep.next_scenes.length > 0 && <><h4>Likely next</h4>
          {prep.next_scenes.map((n) => <div key={n.id} className="small">☐ <b>{n.title}</b> (p{n.page}){n.encounter ? ` · ⚔ ${n.difficulty ?? ''}` : ''}
            {n.monsters?.length ? ` · ${n.monsters.map((m: any) => `${m.count}× ${m.name}`).join(', ')}` : ''}
            {n.unresolved?.length ? <span className="warn"> · needs stat blocks: {n.unresolved.join(', ')}</span> : null}
            {n.read_aloud ? <div className="muted">“{n.read_aloud.slice(0, 120)}…”</div> : null}</div>)}</>}
        {prep.party.length > 0 && <><h4>Party condition</h4>{prep.party.map((p) => <div key={p} className="small">☐ {p}</div>)}</>}
        {prep.quests.length > 0 && <><h4>Open quests</h4>{prep.quests.map((q: any) => <div key={q.id} className="small">☐ {q.title}{q.giver ? ` (for ${q.giver})` : ''}</div>)}</>}
        {prep.threads.length > 0 && <><h4>Loose threads to pick up</h4>{prep.threads.map((t: any) => <div key={t.id} className="small">☐ {t.text}</div>)}</>}
        {prep.npcs_unmet_nearby.length > 0 && <><h4>NPCs not met yet</h4><div className="small">{prep.npcs_unmet_nearby.join(', ')}</div></>}
        {prep.suggestions.length > 0 && <><h4>Unanswered suggestions</h4>{prep.suggestions.map((s) => <div key={s} className="small">☐ {s}</div>)}</>}
      </>}
    </div>
  );
}

function Quests() {
  const game = useStore((s) => s.game)!;
  const [t, setT] = useState('');
  const [th, setTh] = useState('');
  const quests = Object.values(game.quests ?? {}) as any[];
  const threads = Object.values(game.threads ?? {}) as any[];
  return (
    <div className="narrow">
      <h2>Quests</h2>
      <form className="row" onSubmit={async (e) => { e.preventDefault(); if (t.trim() && await tool('quest', { title: t.trim() })) setT(''); }}>
        <input value={t} onChange={(e) => setT(e.target.value)} placeholder="New quest…" /><button className="btn">Add</button></form>
      {quests.map((q) => (
        <div key={q.id} className={`quest ${q.status}`}>
          <select value={q.status ?? 'open'} onChange={(e) => tool('quest', { title: q.title, status: e.target.value })}>
            {['open', 'done', 'failed', 'abandoned'].map((s) => <option key={s}>{s}</option>)}</select>
          <b>{q.title}</b>{q.giver && <span className="muted small"> from {q.giver}</span>}{q.reward && <span className="muted small"> · reward: {q.reward}</span>}
          <input className="small" defaultValue={q.notes ?? ''} placeholder="notes" onBlur={(e) => e.target.value !== (q.notes ?? '') && tool('quest', { title: q.title, notes: e.target.value })} />
        </div>
      ))}
      <h2>Loose threads <span className="muted small">(Chekhov's list)</span></h2>
      <p className="muted small">Promises, mysteries and foreshadowing to pay off. The copilot suggests some when it hears them.</p>
      <form className="row" onSubmit={async (e) => { e.preventDefault(); if (th.trim() && await tool('loose_thread', { text: th.trim() })) setTh(''); }}>
        <input value={th} onChange={(e) => setTh(e.target.value)} placeholder="Something not to forget…" /><button className="btn">Add</button></form>
      {threads.map((x) => (
        <label key={x.id} className={`row tight thread ${x.status}`}>
          <input type="checkbox" checked={x.status === 'resolved'} onChange={() => x.status !== 'resolved' && tool('loose_thread', { text: x.text, resolve: true })} />
          {x.text}</label>
      ))}
    </div>
  );
}

function Ledger() {
  const game = useStore((s) => s.game)!;
  const ledger = (game.ledger ?? []) as any[];
  const [f, setF] = useState({ item: '', gp: '', xp: '', to: '' });
  const gp = ledger.reduce((n, e) => n + (e.gp || 0), 0);
  const xp = ledger.reduce((n, e) => n + (e.xp || 0), 0);
  const n = Math.max(1, Object.keys(game.characters).length);
  return (
    <div className="narrow">
      <h2>Loot & XP</h2>
      <div className="cost-box"><b>{gp.toFixed(2).replace(/\.00$/, '')} gp</b> in the party purse · <b>{xp} XP</b> total ({Math.floor(xp / n)} each)</div>
      <form className="row" onSubmit={async (e) => {
        e.preventDefault();
        const p: any = {};
        if (f.item) p.item = f.item; if (f.gp) p.gp = Number(f.gp); if (f.xp) p.xp = Number(f.xp); if (f.to) p.to = f.to;
        if (await tool('add_loot', p)) setF({ item: '', gp: '', xp: '', to: '' });
      }}>
        <input value={f.item} onChange={(e) => setF({ ...f, item: e.target.value })} placeholder="Item" />
        <input value={f.gp} onChange={(e) => setF({ ...f, gp: e.target.value })} placeholder="gp (− to spend)" style={{ width: 110 }} />
        <input value={f.xp} onChange={(e) => setF({ ...f, xp: e.target.value })} placeholder="XP" style={{ width: 80 }} />
        <select value={f.to} onChange={(e) => setF({ ...f, to: e.target.value })}><option value="">the party</option>
          {Object.values(game.characters).map((c) => <option key={c.id}>{c.name}</option>)}</select>
        <button className="btn">Log</button>
      </form>
      {[...ledger].reverse().map((e, i) => (
        <div key={i} className="small ledger-row">
          {e.item && <b>{e.quantity > 1 ? `${e.quantity} × ` : ''}{e.item}</b>} {e.gp ? <span>{e.gp > 0 ? '+' : ''}{e.gp} gp</span> : null} {e.xp ? <span>{e.xp} XP</span> : null}
          {e.to && <span className="muted"> → {e.to}</span>} {e.note && <span className="muted"> · {e.note}</span>}
        </div>
      ))}
    </div>
  );
}

function DMNotes() {
  const notes = useStore((s) => s.game?.notes ?? []);
  const [text, setText] = useState('');
  const [kind, setKind] = useState('note');
  return (
    <div className="notes-panel narrow">
      <form className="row" onSubmit={async (e) => {
        e.preventDefault();
        if (!text.trim()) return;
        await tool('add_note', { text: text.trim(), kind });
        setText('');
        notify('Noted');
      }}>
        <select value={kind} onChange={(e) => setKind(e.target.value)}>
          <option value="note">Note</option><option value="secret">Secret</option>
          <option value="todo">To-do</option><option value="hook">Plot hook</option>
        </select>
        <input value={text} onChange={(e) => setText(e.target.value)} placeholder={`DM-only note… (or ${KEY.mod}K → “note: …”)`} />
        <button className="btn">Add</button>
      </form>
      {[...notes].reverse().map((n) => (
        <div key={n.id} className={`note ${n.kind}`}>
          <span className="tag">{n.kind}</span> {n.text}
          <span className="muted small"> · {n.ts ? new Date(n.ts).toLocaleTimeString() : ''}</span>
        </div>
      ))}
    </div>
  );
}
