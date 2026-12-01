import { useEffect, useState } from 'react';
import { api, tool } from '../lib/api';
import { notify, useStore } from '../lib/store';
import { MonsterSearch } from '../panels/Combat';

export interface EncMonster { name: string; count: number; resolved?: string | null; cr?: any; xp?: number; ac?: number; hp?: number }
export interface Evaluation {
  monsters: EncMonster[]; unresolved: string[]; party_levels: number[];
  difficulty?: { difficulty: string; base_xp: number; adjusted_xp: number; reasons: string[]; thresholds: Record<string, number>; method: string };
  scaling?: { label: string; difficulty: string; change: number; monster: string }[];
}
export interface EncounterInfo extends Evaluation { node_id: number; title: string; page: number; tactics: string; terrain: string }

const SRC: Record<string, string> = { srd: 'SRD', book: 'from the book', custom: 'your stat block' };

export function DifficultyPill({ d }: { d?: Evaluation['difficulty'] }) {
  if (!d) return <span className="pill">no party / monsters</span>;
  return <span className={`pill diff-${d.difficulty.replace(' ', '-')}`} title={d.reasons.join('\n')}>{d.difficulty} · {d.adjusted_xp} XP</span>;
}

/** Edit an encounter's monsters (live difficulty), terrain and tactics; save or start it. */
export function EncounterEditor({ nodeId, initial, onDone }: { nodeId: number; initial: { monsters: EncMonster[]; tactics?: string; terrain?: string }; onDone?: () => void }) {
  const game = useStore((s) => s.game)!;
  const [mons, setMons] = useState<EncMonster[]>(initial.monsters.map((m) => ({ name: m.name, count: m.count ?? 1 })));
  const [tactics, setTactics] = useState(initial.tactics ?? '');
  const [terrain, setTerrain] = useState(initial.terrain ?? '');
  const [ev, setEv] = useState<Evaluation | null>(null);
  const [making, setMaking] = useState<string | null>(null);
  const [method, setMethod] = useState<string>(game.campaign.rules_version);
  const sig = JSON.stringify(mons) + method + Object.keys(game.bestiary ?? {}).length;

  useEffect(() => {
    const t = setTimeout(async () => setEv(await api.post<Evaluation>('/api/encounters/evaluate', { monsters: mons, method })), 150);
    return () => clearTimeout(t);
  }, [sig]);

  const setCount = (name: string, delta: number) =>
    setMons((ms) => ms.map((m) => m.name === name ? { ...m, count: Math.max(0, m.count + delta) } : m).filter((m) => m.count > 0));
  const save = () => tool('edit_adventure_node', { node_id: nodeId, encounter: { monsters: mons, tactics, terrain } });
  async function start() {
    const g = await save();
    if (g === null) return;
    const s = await tool('start_encounter', { node_id: nodeId });
    if (s) { notify('Encounter started: see the Combat tab'); onDone?.(); }
  }
  const info = (name: string) => ev?.monsters.find((m) => m.name === name);

  return (
    <div className="encounter-editor">
      <div className="enc-rows">
        {mons.map((m) => {
          const i = info(m.name);
          return (
            <div key={m.name} className="enc-row">
              <button className="btn ghost small" onClick={() => setCount(m.name, -1)}>−</button>
              <b className="enc-count">{m.count}</b>
              <button className="btn ghost small" onClick={() => setCount(m.name, +1)}>+</button>
              <span className="enc-name">{m.name}</span>
              {i?.resolved ? <span className="muted small">CR {String(i.cr)} · AC {i.ac} · HP {i.hp} · {SRC[i.resolved] ?? i.resolved}</span>
                : <button className="btn small warn-btn" onClick={() => setMaking(m.name)}>needs a stat block</button>}
            </div>
          );
        })}
        <MonsterSearch placeholder="Add a monster…" onPick={(name, count) => setMons((ms) => {
          const ex = ms.find((x) => x.name.toLowerCase() === name.toLowerCase());
          return ex ? ms.map((x) => x === ex ? { ...x, count: x.count + count } : x) : [...ms, { name, count }];
        })} />
        <button className="link small" onClick={() => setMaking('')}>+ custom creature</button>
      </div>
      {making !== null && <StatblockForm name={making} onDone={(n) => { setMaking(null); if (n && !mons.some((m) => m.name === n)) setMons((ms) => [...ms, { name: n, count: 1 }]); }} />}
      <div className="enc-diff">
        <DifficultyPill d={ev?.difficulty} />
        <select value={method} onChange={(e) => setMethod(e.target.value)} className="small">
          <option value="2014">2014 method</option><option value="2024">2024 method</option>
        </select>
        {ev?.difficulty && <span className="muted small">vs party of {ev.party_levels.length} (levels {ev.party_levels.join(', ')})</span>}
      </div>
      {ev?.difficulty?.reasons.map((r) => <div key={r} className="small">• {r}</div>)}
      {ev?.scaling && ev.scaling.length > 1 && (
        <div className="row tight small">Adjust:
          {ev.scaling.filter((s) => s.change !== 0).map((s) => (
            <button key={s.label} className={`chip diff-${s.difficulty.replace(' ', '-')}`} onClick={() => setCount(s.monster, s.change)}>{s.label} → {s.difficulty}</button>
          ))}
        </div>
      )}
      <label className="wide">Terrain<input value={terrain} onChange={(e) => setTerrain(e.target.value)} placeholder="e.g. waist-deep water (difficult terrain), slick stairs" /></label>
      <label className="wide">Tactics<textarea rows={2} value={tactics} onChange={(e) => setTactics(e.target.value)} placeholder="How the monsters fight, when they flee…" /></label>
      <div className="row">
        <button className="btn on" disabled={!mons.length || !!ev?.unresolved.length} onClick={start}
                title={ev?.unresolved.length ? `Create stat blocks first: ${ev.unresolved.join(', ')}` : ''}>⚔ Start this encounter</button>
        <button className="btn ghost" onClick={async () => { if (await save()) notify('Encounter saved'); }}>Save changes</button>
      </div>
    </div>
  );
}

export function StatblockForm({ name, onDone }: { name: string; onDone: (name: string | null) => void }) {
  const [f, setF] = useState({ name, ac: 12, hp: 10, cr: '1/2', speed: '30 ft.', attacks: '', resistances: '', notes: '' });
  async function save() {
    if (!f.name.trim()) return;
    const actions = f.attacks.split('\n').map((l) => l.trim()).filter(Boolean).map((l) => {
      const [n, ...rest] = l.split(':');
      return { name: n.trim(), desc: rest.join(':').trim() };
    });
    const g = await tool('save_statblock', { name: f.name.trim(), ac: Number(f.ac), hp: Number(f.hp), cr: f.cr, speed: f.speed, actions,
      resistances: f.resistances.split(',').map((x) => x.trim()).filter(Boolean), notes: f.notes });
    if (g) onDone(f.name.trim());
  }
  return (
    <div className="statblock-form">
      <div className="grid2">
        <label>Name<input value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} autoFocus /></label>
        <label>AC<input type="number" value={f.ac} onChange={(e) => setF({ ...f, ac: Number(e.target.value) })} /></label>
        <label>HP<input type="number" value={f.hp} onChange={(e) => setF({ ...f, hp: Number(e.target.value) })} /></label>
        <label>CR<input value={f.cr} onChange={(e) => setF({ ...f, cr: e.target.value })} /></label>
        <label>Speed<input value={f.speed} onChange={(e) => setF({ ...f, speed: e.target.value })} /></label>
        <label>Resistances<input value={f.resistances} onChange={(e) => setF({ ...f, resistances: e.target.value })} placeholder="fire, cold" /></label>
      </div>
      <label className="wide">Attacks, one per line (“Bite: +4 to hit, 1d6+2 piercing”)
        <textarea rows={3} value={f.attacks} onChange={(e) => setF({ ...f, attacks: e.target.value })} /></label>
      <div className="row"><button className="btn on" onClick={save}>Save stat block</button><button className="btn ghost" onClick={() => onDone(null)}>Cancel</button></div>
    </div>
  );
}

/** The adventure's encounters, for the Combat tab when no fight is running. */
export function EncounterList() {
  const game = useStore((s) => s.game)!;
  const [list, setList] = useState<EncounterInfo[]>([]);
  const [open, setOpen] = useState<number | null>(null);
  const sig = JSON.stringify(game.adventure?.edits ?? {}) + Object.keys(game.bestiary ?? {}).length + Object.keys(game.characters).length;
  useEffect(() => { api.get<EncounterInfo[]>('/api/encounters').then(setList); }, [sig]);
  if (!list.length) return null;
  return (
    <div className="enc-list">
      <h3>Encounters in this adventure</h3>
      {list.map((e) => (
        <div key={e.node_id} className={`enc-item ${game.adventure?.visited?.includes(e.node_id) ? 'visited' : ''}`}>
          <div className="row tight">
            <b>{e.title}</b><span className="muted small">p{e.page}</span>
            <span className="small">{e.monsters.map((m) => `${m.count} × ${m.name}`).join(', ')}</span>
            <span className="spacer" />
            <DifficultyPill d={e.difficulty} />
            <button className="btn small" onClick={() => setOpen(open === e.node_id ? null : e.node_id)}>{open === e.node_id ? 'Close' : 'Prepare'}</button>
            <button className="btn on small" disabled={!!e.unresolved.length} title={e.unresolved.length ? `Needs stat blocks: ${e.unresolved.join(', ')}` : ''}
                    onClick={() => tool('start_encounter', { node_id: e.node_id })}>Start</button>
          </div>
          {open === e.node_id && <EncounterEditor nodeId={e.node_id} initial={e} onDone={() => setOpen(null)} />}
        </div>
      ))}
    </div>
  );
}
