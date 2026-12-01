import { useEffect, useState } from 'react';
import { api, tool } from '../lib/api';
import { creature, turnOrder, useStore } from '../lib/store';
import type { Combatant, SrdHit } from '../lib/types';
import { ConditionChips, HpControl, Pips, StatBlockView } from '../components/play';
import { CharacterSheetView } from './Party';
import { EncounterList } from '../components/Encounter';

interface Encounter { difficulty: string; adjusted_xp: number; base_xp: number; reasons: string[]; method: string;
  thresholds: Record<string, number>; scaling: { label: string; difficulty: string }[] }

export default function CombatPanel() {
  const game = useStore((s) => s.game)!;
  const cb = game.combat;
  const order = turnOrder(game);
  const [selected, setSelected] = useState<string | null>(null);
  const focus = selected && cb.combatants[selected] ? selected : cb.current ?? order[0]?.id ?? null;

  if (!cb.active) return <NoCombat />;
  return (
    <div className="combat">
      <div className="combat-main">
        <div className="toolbar">
          <span className="round">Round {cb.round}</span>
          <button className="btn on" onClick={() => tool('next_turn')} title="Next turn">Next turn ▸</button>
          <button className="btn ghost" onClick={() => tool('previous_turn')}>◂ Back</button>
          <AddMonster />
          <span className="spacer" />
          <Difficulty />
          <button className="btn ghost" onClick={() => tool('end_combat')}>End combat</button>
        </div>
        <div className="init-list">
          {order.map((c) => <CombatRow key={c.id} c={c} current={c.id === cb.current} selected={c.id === focus}
                                         onSelect={() => setSelected(c.id)} />)}
        </div>
      </div>
      <aside className="combat-side">
        {focus && cb.combatants[focus]?.kind === 'monster' && cb.combatants[focus].statblock &&
          <StatBlockView sb={cb.combatants[focus].statblock!} />}
        {focus && game.characters[focus] && <CharacterSheetView id={focus} />}
      </aside>
    </div>
  );
}

function CombatRow({ c, current, selected, onSelect }: { c: Combatant; current: boolean; selected: boolean; onSelect: () => void }) {
  const game = useStore((s) => s.game)!;
  const r = creature(game, c.id);
  const [init, setInit] = useState('');
  const sb = c.statblock;
  const pc = game.party[c.id];
  return (
    <div className={`init-row ${current ? 'current' : ''} ${selected ? 'selected' : ''} ${r.down ? 'down' : ''}`} onClick={onSelect}>
      <div className="init-val" onClick={(e) => e.stopPropagation()}>
        {c.initiative ?? (
          <input className="quick" placeholder="init" value={init} onChange={(e) => setInit(e.target.value)}
                 onKeyDown={async (e) => { if (e.key === 'Enter' && init) { await tool('set_initiative', { target: c.id, value: Number(init) }); setInit(''); } }} />
        )}
      </div>
      <div className="init-name">
        <b>{c.name}</b>
        <span className="muted small"> AC {c.kind === 'pc' ? game.characters[c.id]?.ac : c.ac}</span>
        {c.notes && <span className="muted small"> · {c.notes}</span>}
      </div>
      <div onClick={(e) => e.stopPropagation()}><HpControl id={c.id} compact /></div>
      <div className="init-extra" onClick={(e) => e.stopPropagation()}>
        <ConditionChips id={c.id} />
        {pc && pc.hp === 0 && !pc.dead && (
          <span className="deathsaves" title="Death saves">
            <Pips total={3} used={3 - pc.death_saves.success} onToggle={() => tool('death_save', { target: c.id, result: 'success' })} title="successes" />
            <Pips total={3} used={3 - pc.death_saves.failure} onToggle={() => tool('death_save', { target: c.id, result: 'failure' })} title="failures" />
            {pc.stable && <span className="chip">stable</span>}
          </span>
        )}
        {sb && sb.legendary_per_round > 0 && (
          <span className="res" title="Legendary actions">LA <Pips total={sb.legendary_per_round} used={c.legendary_used ?? 0}
            onToggle={(use) => use && tool('use_legendary_action', { target: c.id })} /></span>
        )}
        {sb && sb.legendary_resistance > 0 && (
          <span className="res" title="Legendary Resistance">LR <Pips total={sb.legendary_resistance} used={c.lr_used ?? 0}
            onToggle={(use) => use && tool('use_legendary_resistance', { target: c.id })} /></span>
        )}
        {Object.entries(c.recharge ?? {}).map(([a, ok]) => (
          <button key={a} className={`chip ${ok ? 'ready' : 'spent'}`} title={ok ? 'Available: click when used' : 'Used: click when recharged'}
                  onClick={() => tool('set_recharge', { target: c.id, action: a, available: !ok })}>{a} {ok ? '●' : '○'}</button>
        ))}
        <button className={`chip ${c.reaction_used ? 'spent' : 'ready'}`} title="Reaction"
                onClick={() => tool('use_reaction', { target: c.id, used: !c.reaction_used })}>R {c.reaction_used ? '○' : '●'}</button>
        {c.kind === 'monster' && <button className="x" title="Remove from fight" onClick={() => tool('remove_combatant', { target: c.id })}>×</button>}
      </div>
    </div>
  );
}

export function MonsterSearch({ onPick, placeholder = 'Add monster…' }: { onPick: (name: string, count: number) => void; placeholder?: string }) {
  const [q, setQ] = useState('');
  const [hits, setHits] = useState<SrdHit[]>([]);
  const [count, setCount] = useState(1);
  useEffect(() => {
    if (q.trim().length < 2) { setHits([]); return; }
    const t = setTimeout(async () => setHits(await api.get<SrdHit[]>(`/api/rules/search?kind=monster&limit=8&q=${encodeURIComponent(q)}`)), 150);
    return () => clearTimeout(t);
  }, [q]);
  return (
    <div className="monster-search">
      <input type="number" min={1} max={20} value={count} onChange={(e) => setCount(Number(e.target.value) || 1)} className="count" />
      <input value={q} onChange={(e) => setQ(e.target.value)} placeholder={placeholder}
             onKeyDown={(e) => { if (e.key === 'Enter' && hits[0]) { onPick(hits[0].name, count); setQ(''); } }} />
      {hits.length > 0 && (
        <div className="dropdown">
          {hits.map((h) => (
            <button key={h.key + h.version} onClick={() => { onPick(h.name, count); setQ(''); }}>
              {h.name} <span className="muted small">CR {String(h.data.cr)} · AC {h.data.ac} · HP {h.data.hp}</span>
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

function AddMonster() {
  return <MonsterSearch onPick={(name, count) => tool('add_monsters', { monster: name, count })} />;
}

function Difficulty() {
  const game = useStore((s) => s.game)!;
  const [enc, setEnc] = useState<Encounter | null>(null);
  const [open, setOpen] = useState(false);
  const sig = Object.keys(game.combat.combatants).join(',') + Object.keys(game.characters).length;
  useEffect(() => { api.get<Encounter>('/api/encounter').then(setEnc).catch(() => setEnc(null)); }, [sig]);
  if (!enc || !enc.base_xp) return null;
  return (
    <span className="difficulty" onMouseEnter={() => setOpen(true)} onMouseLeave={() => setOpen(false)}>
      <span className={`pill diff-${enc.difficulty.replace(' ', '-')}`}>{enc.difficulty}</span>
      <span className="muted small"> {enc.adjusted_xp} XP</span>
      {open && (
        <div className="popover">
          <div><b>{enc.difficulty}</b> ({enc.method} method): {enc.base_xp} XP{enc.adjusted_xp !== enc.base_xp ? `, adjusted ${enc.adjusted_xp}` : ''}</div>
          <div className="muted small">{Object.entries(enc.thresholds).map(([k, v]) => `${k} ${v}`).join(' · ')}</div>
          {enc.reasons.map((r) => <div key={r}>• {r}</div>)}
          {enc.scaling.length > 0 && <div className="muted small">To adjust: {enc.scaling.map((s) => `${s.label} → ${s.difficulty}`).join(' · ')}</div>}
        </div>
      )}
    </span>
  );
}

function NoCombat() {
  const game = useStore((s) => s.game)!;
  const [mons, setMons] = useState<{ name: string; count: number }[]>([]);
  const [group, setGroup] = useState(game.combat.group_initiative);
  return (
    <div className="narrow">
      <h2>No combat running</h2>
      <p className="muted">Say “roll initiative” at the table and the copilot starts it for you, or set it up here.</p>
      <EncounterList />
      <h3>Or build a fight</h3>
      <MonsterSearch placeholder="Monsters for this fight…" onPick={(name, count) => setMons((m) => [...m, { name, count }])} />
      <div className="chips" style={{ margin: '10px 0' }}>
        {mons.map((m, i) => <span key={i} className="chip">{m.count} × {m.name}
          <button className="x" onClick={() => setMons((x) => x.filter((_, j) => j !== i))}>×</button></span>)}
      </div>
      <label className="row"><input type="checkbox" checked={group} onChange={(e) => setGroup(e.target.checked)} />
        Group initiative: monsters of the same kind act together on one roll</label>
      <button className="btn on" onClick={() => tool('start_combat', { monsters: mons.map((m) => `${m.count} ${m.name}`), group_initiative: group })}>
        Start combat {Object.keys(game.characters).length ? `with the party (${Object.keys(game.characters).length})` : ''}
      </button>
    </div>
  );
}
