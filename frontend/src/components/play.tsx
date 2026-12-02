import { useState } from 'react';
import { api, tool } from '../lib/api';
import { MapPin, Swords } from 'lucide-react';
import { creature, gotoNode, setState, useStore } from '../lib/store';
import type { Action, Card, Prompt, StatBlock, Suggestion } from '../lib/types';

export const CONDITIONS = ['blinded', 'charmed', 'deafened', 'frightened', 'grappled', 'incapacitated', 'invisible',
  'paralyzed', 'petrified', 'poisoned', 'prone', 'restrained', 'stunned', 'unconscious'];

/** HP bar plus a quick input: "8" damage, "+5" heal, "=12" set HP, "t5" temp HP. Enter applies. */
export function HpControl({ id, compact = false }: { id: string; compact?: boolean }) {
  const game = useStore((s) => s.game)!;
  const c = creature(game, id);
  const [v, setV] = useState('');
  const pct = Math.max(0, Math.min(100, (c.hp / Math.max(1, c.max_hp)) * 100));
  const tone = c.dead ? 'dead' : c.hp === 0 ? 'down' : pct <= 25 ? 'low' : pct <= 50 ? 'mid' : 'ok';
  async function apply() {
    const s = v.trim().toLowerCase();
    if (!s) return;
    const n = parseInt(s.replace(/^[+=t-]/, ''), 10);
    if (Number.isNaN(n)) return;
    if (s.startsWith('+')) await tool('heal', { target: id, amount: n });
    else if (s.startsWith('=')) await tool('set_hp', { target: id, hp: n });
    else if (s.startsWith('t')) await tool('set_temp_hp', { target: id, amount: n });
    else await tool('apply_damage', { target: id, amount: Math.abs(n) });
    setV('');
  }
  return (
    <div className={`hp ${compact ? 'compact' : ''}`}>
      <div className={`hpbar ${tone}`} title={`${c.hp}/${c.max_hp} HP`}>
        <div className="fill" style={{ width: `${pct}%` }} />
        <span className="label">{c.dead ? 'DEAD' : `${c.hp}/${c.max_hp}`}{c.temp_hp ? ` +${c.temp_hp}` : ''}</span>
      </div>
      <input className="quick" value={v} placeholder="dmg" title='8 = damage · +5 = heal · =12 = set HP · t5 = temp HP'
             onChange={(e) => setV(e.target.value)} onKeyDown={(e) => { if (e.key === 'Enter') apply(); }} />
    </div>
  );
}

export function ConditionChips({ id }: { id: string }) {
  const game = useStore((s) => s.game)!;
  const c = creature(game, id);
  const [adding, setAdding] = useState(false);
  return (
    <div className="conds">
      {c.concentration && (
        <span className="chip conc" title="Concentrating">◎ {c.concentration.spell}
          <button className="x" onClick={() => tool('set_concentration', { target: id, spell: null })}>×</button></span>
      )}
      {c.conditions.map((x: any) => (
        <span key={x.name} className="chip cond" title={x.note || ''}>{x.name}{x.rounds ? ` ${x.rounds}r` : ''}
          <button className="x" onClick={() => tool('set_condition', { target: id, condition: x.name, active: false })}>×</button></span>
      ))}
      {adding ? (
        <select autoFocus onBlur={() => setAdding(false)} defaultValue=""
                onChange={async (e) => { if (e.target.value) await tool('set_condition', { target: id, condition: e.target.value }); setAdding(false); }}>
          <option value="" disabled>condition…</option>
          {CONDITIONS.map((n) => <option key={n}>{n}</option>)}
        </select>
      ) : <button className="chip add" onClick={() => setAdding(true)} title="Add condition">+</button>}
    </div>
  );
}

export function Pips({ total, used, onToggle, title }: { total: number; used: number; onToggle?: (use: boolean) => void; title?: string }) {
  return (
    <span className="pips" title={title}>
      {Array.from({ length: total }, (_, i) => (
        <button key={i} className={`pip ${i < total - used ? 'on' : ''}`} onClick={() => onToggle?.(i < total - used)} />
      ))}
    </span>
  );
}

function ActionList({ title, items }: { title: string; items: Action[] }) {
  if (!items?.length) return null;
  return (
    <>
      <h5>{title}</h5>
      {items.map((a) => (
        <p key={a.name} className="sb-action"><b>{a.name}{a.recharge ? ` (Recharge ${a.recharge}${a.recharge < 6 ? '–6' : ''})` : ''}
          {a.per_day ? ` (${a.per_day}/Day)` : ''}{a.cost && a.cost > 1 ? ` (Costs ${a.cost} Actions)` : ''}.</b> {a.desc}</p>
      ))}
    </>
  );
}

export function StatBlockView({ sb }: { sb: StatBlock }) {
  const mod = (n: number) => `${n >= 10 ? '+' : ''}${Math.floor((n - 10) / 2)}`;
  return (
    <div className="statblock">
      <h4>{sb.name}</h4>
      <div className="muted small">{sb.size} {sb.type}{sb.alignment ? `, ${sb.alignment}` : ''} · CR {String(sb.cr)} ({sb.xp} XP)</div>
      <div className="sb-line"><b>AC</b> {sb.ac}{sb.ac_note ? ` (${sb.ac_note})` : ''} · <b>HP</b> {sb.hp} {sb.hit_dice ? `(${sb.hit_dice})` : ''} · <b>Speed</b> {sb.speed}</div>
      {sb.abilities && (
        <div className="abil">{Object.entries(sb.abilities).map(([k, v]) => <span key={k}><b>{k.toUpperCase()}</b> {v} ({mod(v)})</span>)}</div>
      )}
      {sb.saves && Object.keys(sb.saves).length > 0 && <div className="sb-line"><b>Saves</b> {Object.entries(sb.saves).map(([k, v]) => `${k.toUpperCase()} +${v}`).join(', ')}</div>}
      {sb.resistances?.length > 0 && <div className="sb-line"><b>Resistances</b> {sb.resistances.join('; ')}</div>}
      {sb.immunities?.length > 0 && <div className="sb-line"><b>Immunities</b> {sb.immunities.join('; ')}</div>}
      {sb.vulnerabilities?.length > 0 && <div className="sb-line"><b>Vulnerabilities</b> {sb.vulnerabilities.join('; ')}</div>}
      {sb.condition_immunities?.length > 0 && <div className="sb-line"><b>Condition immunities</b> {sb.condition_immunities.join(', ')}</div>}
      {sb.senses && <div className="sb-line"><b>Senses</b> {sb.senses}</div>}
      <ActionList title="Traits" items={sb.traits} />
      <ActionList title="Actions" items={sb.actions} />
      <ActionList title="Bonus actions" items={sb.bonus_actions} />
      <ActionList title="Reactions" items={sb.reactions} />
      <ActionList title={`Legendary actions (${sb.legendary_per_round}/round)`} items={sb.legendary_actions} />
      <div className="muted small source">{sb.custom ? 'Custom stat block' : sb.source}</div>
    </div>
  );
}

/** Rules / spell / condition text with its citation. */
export function RefCard({ card, onDismiss, compact }: { card: Card; onDismiss?: () => void; compact?: boolean }) {
  const [open, setOpen] = useState(!compact);
  const body = card.body.replace(/\*\*/g, '');
  return (
    <div className={`card ref ${card.kind}`}>
      <div className="card-title">
        <span className="tag">{card.kind}</span> {card.title}
        {onDismiss && <button className="x right" onClick={onDismiss} aria-label="dismiss">×</button>}
      </div>
      <div className={`card-body ref-body ${open ? 'open' : ''}`} onClick={() => setOpen(true)}>{body}</div>
      <div className="cite muted small">
        {card.source}{card.version_note ? ` · ⚠ ${card.version_note}` : ''}
        {card.extra?.length > 0 && <> · also: {card.extra.map((x) => x.name).join(', ')}</>}
        {!open && <button className="link small" onClick={() => setOpen(true)}>more</button>}
      </div>
    </div>
  );
}

export function SuggestionCard({ s }: { s: Suggestion }) {
  if (s.tool === 'set_scene' && s.scene?.title) return <TravelCard s={s} />;
  return (
    <div className="card suggest">
      <div className="card-title">Apply? <span className="muted small">{Math.round(s.confidence * 100)}%</span>
        <button className="x right" title="Dismiss" onClick={() => api.post(`/api/suggestions/${s.id}/dismiss`)}>×</button></div>
      {s.options.length > 1 ? (
        <>
          <div className="card-body muted small">{s.reason}</div>
          <div className="row tight">
            {s.options.map((o, i) => (
              <button key={i} className="btn" title={o.preview} onClick={() => api.post(`/api/suggestions/${s.id}/accept`, { option: i })}>{o.label}</button>
            ))}
          </div>
        </>
      ) : (
        <>
          <div className="card-body">{s.preview}</div>
          <div className="row tight">
            <button className="btn on" onClick={() => api.post(`/api/suggestions/${s.id}/accept`, {})}>Apply</button>
            <span className="muted small">{s.reason}</span>
          </div>
        </>
      )}
    </div>
  );
}

/** "They want to go to the Southern Farm": one tap to take the party (and you) there. */
export function TravelCard({ s, floating = false }: { s: Suggestion; floating?: boolean }) {
  const sc = s.scene!;
  const quote = s.reason.match(/^(.*?):\s*“(.*)”$/);
  const go = async () => { await api.post(`/api/suggestions/${s.id}/accept`, {}); gotoNode(sc.id); };
  const look = async () => { gotoNode(sc.id); await api.post(`/api/suggestions/${s.id}/dismiss`); };
  return (
    <div className={`card travel ${floating ? 'floating' : ''}`}>
      <div className="travel-head">
        <span className="travel-pin"><MapPin size={18} /></span>
        <div className="travel-title">
          <span className="eyebrow">Heading to</span>
          <b>{sc.title}</b>
        </div>
        {!floating && <>
          <button className="btn on small" onClick={go}>Go there</button>
          <button className="btn ghost small" onClick={look}>Just look</button>
        </>}
        <button className="x" title="Not now" onClick={() => api.post(`/api/suggestions/${s.id}/dismiss`)}>×</button>
      </div>
      {quote && <div className="travel-quote"><span className="muted">{quote[1]}:</span> “{quote[2]}”</div>}
      <div className="travel-meta small">
        {sc.page && <span>p{sc.page}</span>}
        {sc.visited && <span>been here</span>}
        {(sc.monsters?.length ?? 0) > 0 && <span className="danger"><Swords size={12} /> {sc.monsters!.map((m) => `${m.count}× ${m.name}`).join(', ')}</span>}
        {sc.flags?.filter((f) => f !== 'map').map((f) => <span key={f}>{f}</span>)}
        {sc.flags?.includes('map') && <span>map</span>}
      </div>
      {floating && sc.read_aloud && <div className="travel-ra">{sc.read_aloud}{sc.read_aloud.length >= 260 ? '…' : ''}</div>}
      {floating && <div className="row tight">
        <button className="btn on" onClick={go}>Go there</button>
        <button className="btn ghost" onClick={look}>Just look</button>
      </div>}
    </div>
  );
}

export function PromptCard({ p }: { p: Prompt }) {
  const actions: { label: string; run: () => void }[] = [];
  if (p.kind === 'concentration' && p.target) {
    actions.push({ label: 'Kept it', run: () => tool('dismiss_prompt', { id: p.id }) });
    actions.push({ label: 'Lost it', run: () => tool('set_concentration', { target: p.target, spell: null }) });
  } else if (p.kind === 'death_save' && p.target) {
    actions.push({ label: '✓ Success', run: () => tool('death_save', { target: p.target, result: 'success' }) });
    actions.push({ label: '✗ Fail', run: () => tool('death_save', { target: p.target, result: 'failure' }) });
    actions.push({ label: 'Nat 20', run: () => tool('death_save', { target: p.target, result: 'nat20' }) });
  } else if (p.kind === 'recharge' && p.target) {
    for (const a of p.data.actions ?? []) actions.push({ label: `${a} recharged`, run: () => tool('set_recharge', { target: p.target, action: a, available: true }) });
  }
  return (
    <div className={`card prompt ${p.kind}`}>
      <div className="card-title">{p.kind === 'concentration' ? 'Concentration check' : p.kind === 'death_save' ? 'Death save'
        : p.kind === 'recharge' ? 'Recharge roll' : p.kind === 'effects' ? 'On this turn' : p.kind === 'lair' ? 'Lair action' : 'Reminder'}
        <button className="x right" onClick={() => tool('dismiss_prompt', { id: p.id })}>×</button></div>
      <div className="card-body">{p.text}</div>
      {actions.length > 0 && <div className="row tight">{actions.map((a) => <button key={a.label} className="btn" onClick={a.run}>{a.label}</button>)}</div>}
    </div>
  );
}

export function dismissCard(id: string) {
  setState((s) => ({ cards: s.cards.filter((c) => c.id !== id) }));
  api.post(`/api/cards/${id}/dismiss`);
}
