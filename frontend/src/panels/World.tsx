import { useState } from 'react';
import { tool } from '../lib/api';
import { useStore } from '../lib/store';

interface Entry { id: string; name: string; kind: string; description?: string; notes?: string; secret?: string; status?: string;
  aliases?: string[]; node_id?: number; met?: { session?: number } | null; last_seen?: any; knows?: { fact: string; who: string[] }[];
  mentions?: number; source?: string }

const KINDS = ['npc', 'place', 'faction', 'item', 'other'];

export default function WorldPanel() {
  const game = useStore((s) => s.game)!;
  const world = Object.values(game.world ?? {}) as Entry[];
  const [kind, setKind] = useState('npc');
  const [q, setQ] = useState('');
  const [onlyMet, setOnlyMet] = useState(false);
  const [sel, setSel] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);
  const list = world.filter((e) => (kind === 'all' || e.kind === kind) && (!onlyMet || e.met)
    && (!q || (e.name + ' ' + (e.description ?? '')).toLowerCase().includes(q.toLowerCase())))
    .sort((a, b) => Number(!!b.met) - Number(!!a.met) || a.name.localeCompare(b.name));
  const e = world.find((x) => x.id === sel);

  return (
    <div className="world">
      <aside className="world-list">
        <div className="row tight">
          <input className="search" placeholder="Search the wiki…" value={q} onChange={(ev) => setQ(ev.target.value)} />
          <button className="btn small" onClick={() => setAdding(true)}>+ Add</button>
        </div>
        <div className="chips">{['npc', 'place', 'faction', 'item', 'all'].map((k) => (
          <button key={k} className={`chip ${kind === k ? 'active' : ''}`} onClick={() => setKind(k)}>
            {k === 'npc' ? 'NPCs' : k === 'all' ? 'All' : k[0].toUpperCase() + k.slice(1) + 's'}
            <span className="muted small"> {world.filter((x) => k === 'all' || x.kind === k).length}</span></button>
        ))}</div>
        <label className="row tight small"><input type="checkbox" checked={onlyMet} onChange={(ev) => setOnlyMet(ev.target.checked)} /> Only ones the party has met</label>
        {adding && <NewEntry kind={kind === 'all' ? 'npc' : kind} onDone={() => setAdding(false)} />}
        <div className="tree">
          {list.map((x) => (
            <button key={x.id} className={`tree-row ${sel === x.id ? 'active' : ''}`} onClick={() => setSel(x.id)}>
              {x.met ? '●' : '○'} {x.name}{x.status ? <span className="muted small"> · {x.status}</span> : null}
              {x.met?.session ? <span className="muted small"> · s{x.met.session}</span> : null}
            </button>
          ))}
          {!list.length && <div className="empty small">Nothing yet. NPCs from your adventure appear here, and anyone named at the
            table is recorded the first time they come up.</div>}
        </div>
      </aside>
      <section className="world-detail">
        {e ? <EntryView key={e.id} e={e} /> : <div className="empty">Pick someone or somewhere. Everything here is editable and undoable.</div>}
        <Visited />
      </section>
    </div>
  );
}

function NewEntry({ kind, onDone }: { kind: string; onDone: () => void }) {
  const [name, setName] = useState('');
  const [k, setK] = useState(kind);
  return (
    <form className="row tight" onSubmit={async (ev) => { ev.preventDefault(); if (name.trim() && await tool('remember', { name: name.trim(), kind: k })) onDone(); }}>
      <input autoFocus value={name} onChange={(ev) => setName(ev.target.value)} placeholder="Name" />
      <select value={k} onChange={(ev) => setK(ev.target.value)}>{KINDS.map((x) => <option key={x}>{x}</option>)}</select>
      <button className="btn small on">Add</button><button type="button" className="btn small ghost" onClick={onDone}>×</button>
    </form>
  );
}

function Field({ label, value, onSave, rows = 2, secret = false }: { label: string; value?: string; onSave: (v: string) => void; rows?: number; secret?: boolean }) {
  return (
    <label className={`wfield ${secret ? 'secret' : ''}`}>{label}
      <textarea rows={rows} defaultValue={value ?? ''} onBlur={(ev) => ev.target.value !== (value ?? '') && onSave(ev.target.value)} />
    </label>
  );
}

function EntryView({ e }: { e: Entry }) {
  const game = useStore((s) => s.game)!;
  const [fact, setFact] = useState('');
  const [who, setWho] = useState('');
  const save = (patch: Record<string, unknown>) => tool('remember', { name: e.name, kind: e.kind, ...patch });
  const chars = Object.values(game.characters).map((c) => c.name);
  return (
    <div className="node">
      <div className="node-head">
        <span className="tag">{e.kind}</span><h3>{e.name}</h3>
        {e.met ? <span className="pill ok">met{e.met.session ? ` in session ${e.met.session}` : ''}</span> : <span className="pill">not met yet</span>}
        {e.source === 'adventure' && <span className="badge">from the adventure</span>}
        <span className="spacer" />
        {!e.met && <button className="btn small" onClick={() => tool('met_npc', { name: e.name })}>Mark met</button>}
        <button className="link small muted" onClick={() => confirm(`Remove ${e.name} from the wiki?`) && tool('forget_entry', { name: e.name })}>Remove</button>
      </div>
      <div className="row tight">
        <label className="small muted">Status <input defaultValue={e.status ?? ''} placeholder="alive, ally, hostile…"
          onBlur={(ev) => ev.target.value !== (e.status ?? '') && save({ status: ev.target.value })} /></label>
        <label className="small muted">Also called <input defaultValue={(e.aliases ?? []).join(', ')} placeholder="nicknames"
          onBlur={(ev) => save({ aliases: ev.target.value.split(',').map((x) => x.trim()).filter(Boolean) })} /></label>
      </div>
      <Field label="Description" value={e.description} onSave={(v) => save({ description: v })} rows={3} />
      {e.kind === 'npc' && <Field label="Voice & mannerisms" value={e.notes} onSave={(v) => save({ notes: v })} />}
      <Field label="🔒 Secret (DM only)" value={e.secret} onSave={(v) => save({ secret: v })} secret />
      <h4>Who knows what</h4>
      {(e.knows ?? []).map((k, i) => <div key={i} className="small">• {k.fact} <span className="muted">— {k.who.length ? k.who.join(', ') : 'the party'}</span></div>)}
      <form className="row tight" onSubmit={async (ev) => { ev.preventDefault(); if (fact.trim() && await tool('note_knowledge', { about: e.name, fact: fact.trim(), who: who ? who.split(',').map((x) => x.trim()) : [] })) { setFact(''); setWho(''); } }}>
        <input value={fact} onChange={(ev) => setFact(ev.target.value)} placeholder="A fact someone learned…" style={{ flex: 2 }} />
        <input value={who} onChange={(ev) => setWho(ev.target.value)} placeholder={`who (${chars.slice(0, 2).join(', ')}…; empty = party)`} list="who-list" />
        <datalist id="who-list">{chars.map((c) => <option key={c} value={c} />)}</datalist>
        <button className="btn small">Add</button>
      </form>
    </div>
  );
}

function Visited() {
  const game = useStore((s) => s.game)!;
  const visited = game.adventure?.visited ?? [];
  if (!visited.length) return null;
  return (
    <div className="node">
      <h4>Places the party has been</h4>
      <div className="small">{game.adventure.scene_title ? <>📍 now: <b>{game.adventure.scene_title}</b> · </> : null}{visited.length} visited (see the Adventure and Map tabs)</div>
    </div>
  );
}
