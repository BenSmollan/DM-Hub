import { useState } from 'react';
import { api, tool } from '../lib/api';
import { notify, useStore } from '../lib/store';
import type { Character } from '../lib/types';
import { ConditionChips, HpControl, Pips } from '../components/play';

const sign = (n: number) => (n >= 0 ? `+${n}` : `${n}`);
const mod = (n: number) => Math.floor(((n ?? 10) - 10) / 2);

export default function PartyPanel() {
  const game = useStore((s) => s.game)!;
  const chars = Object.values(game.characters);
  const [importing, setImporting] = useState(false);
  return (
    <div className="party-panel">
      <div className="toolbar">
        <button className="btn" onClick={() => setImporting((v) => !v)}>{importing ? 'Close import' : '+ Add / import character'}</button>
        <button className="btn ghost" onClick={() => tool('rest', { kind: 'short' })}>Short rest</button>
        <button className="btn ghost" onClick={() => tool('rest', { kind: 'long' })}>Long rest</button>
      </div>
      {importing && <ImportCharacter onDone={() => setImporting(false)} />}
      {!chars.length && !importing && <div className="empty">No characters yet. Add or import one.</div>}
      <div className="party-grid">
        {chars.map((c) => <PCCard key={c.id} ch={c} />)}
      </div>
    </div>
  );
}

function PCCard({ ch }: { ch: Character }) {
  const game = useStore((s) => s.game)!;
  const p = game.party[ch.id];
  const [open, setOpen] = useState(false);
  const player = ch.player ? game.people[ch.player] : null;
  if (!p) return null;
  return (
    <div className={`pc-card ${p.dead ? 'dead' : p.hp === 0 ? 'down' : ''}`}>
      <div className="pc-head">
        <span className="dot" style={{ background: player?.color ?? '#888' }} />
        <b>{ch.name}</b>
        <span className="muted small">{ch.classes.map((c) => `${c.name} ${c.level}`).join(' / ')}{player ? ` · ${player.name}` : ''}</span>
        <span className="spacer" />
        <button className={`chip ${p.inspiration ? 'insp' : ''}`} title="Inspiration" onClick={() => tool('set_inspiration', { target: ch.id, has: !p.inspiration })}>★</button>
      </div>
      <HpControl id={ch.id} />
      <div className="pc-stats">
        <span><b>AC</b> {ch.ac}</span><span><b>PP</b> {ch.passive_perception}</span><span><b>Init</b> {sign(ch.init_bonus)}</span>
        <span><b>Speed</b> {ch.speed}</span>{ch.spell_save_dc ? <span><b>DC</b> {ch.spell_save_dc}</span> : null}
        {p.exhaustion > 0 && <span className="warn">Exhaustion {p.exhaustion}</span>}
      </div>
      <ConditionChips id={ch.id} />
      {Object.keys(ch.spell_slots || {}).length > 0 && (
        <div className="slots">
          {Object.entries(ch.spell_slots).map(([lvl, mx]) => (
            <span key={lvl} className="res">L{lvl} <Pips total={mx} used={p.slots_used[lvl] ?? 0}
              onToggle={(use) => tool('use_spell_slot', { target: ch.id, level: Number(lvl), count: use ? 1 : -1 })} /></span>
          ))}
        </div>
      )}
      {Object.keys(ch.resources || {}).length > 0 && (
        <div className="slots">
          {Object.entries(ch.resources).map(([name, r]) => (
            <span key={name} className="res" title={`recharges on a ${r.recharge} rest`}>{name} <Pips total={r.max} used={p.resources_used[name] ?? 0}
              onToggle={(use) => tool('use_resource', { target: ch.id, resource: name, count: use ? 1 : -1 })} /></span>
          ))}
        </div>
      )}
      {p.hp === 0 && !p.dead && (
        <div className="slots">Death saves <Pips total={3} used={3 - p.death_saves.success} title="successes" />
          <Pips total={3} used={3 - p.death_saves.failure} title="failures" />{p.stable && ' stable'}</div>
      )}
      <button className="link small" onClick={() => setOpen((v) => !v)}>{open ? 'Hide sheet' : 'Sheet'}</button>
      {open && <CharacterSheetView id={ch.id} />}
    </div>
  );
}

export function CharacterSheetView({ id }: { id: string }) {
  const game = useStore((s) => s.game)!;
  const ch = game.characters[id];
  const [editing, setEditing] = useState(false);
  if (!ch) return null;
  if (editing) return <SheetEditor initial={ch} onDone={() => setEditing(false)} />;
  return (
    <div className="sheet">
      <h4 className="sheet-name">{ch.name}</h4>
      <div className="muted small">{ch.race} · level {ch.level} · proficiency {sign(ch.prof_bonus)} · from {ch.source}</div>
      <div className="abil">{Object.entries(ch.abilities).map(([k, v]) => <span key={k}><b>{k.toUpperCase()}</b> {v} ({sign(mod(v))})</span>)}</div>
      {Object.keys(ch.saves).length > 0 && <div><b>Saves</b> {Object.entries(ch.saves).map(([k, v]) => `${k.toUpperCase()} ${sign(v)}`).join(', ')}</div>}
      {Object.keys(ch.skills).length > 0 && <div><b>Skills</b> {Object.entries(ch.skills).filter(([, v]) => v !== 0).map(([k, v]) => `${k} ${sign(v)}`).join(', ')}</div>}
      {ch.resistances.length > 0 && <div><b>Resistances</b> {ch.resistances.join(', ')}</div>}
      {ch.spells.length > 0 && <div><b>Spells</b> {ch.spells.join(', ')}</div>}
      {ch.features.length > 0 && <div><b>Features</b> {ch.features.join(' · ')}</div>}
      {ch.notes && <div className="muted small">{ch.notes}</div>}
      <div className="row tight">
        <button className="btn ghost small" onClick={() => setEditing(true)}>Edit sheet</button>
        <button className="link small muted" title="Remove character (undoable)" onClick={() => tool('remove_character', { character: id })}>Remove</button>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------------
const BLANK = { name: '', race: '', classes: [{ name: '', level: 1 }], max_hp: 10, ac: 10, speed: '30 ft.',
  abilities: { str: 10, dex: 10, con: 10, int: 10, wis: 10, cha: 10 }, saves: {}, skills: {}, spell_slots: {},
  resources: {}, resistances: [], features: [], spells: [], notes: '' };

function ImportCharacter({ onDone }: { onDone: () => void }) {
  const [sheet, setSheet] = useState<any | null>(null);
  const [url, setUrl] = useState('');
  const [token, setToken] = useState('');
  const [busy, setBusy] = useState(false);

  async function fromFile(f: File) {
    setBusy(true);
    try {
      const res = await fetch('/api/characters/parse', { method: 'POST', body: await f.arrayBuffer(),
        headers: { 'x-filename': f.name, 'Content-Type': 'application/octet-stream' } });
      const j = await res.json();
      if (!j.ok) throw new Error(j.error);
      setSheet(j.sheet);
    } catch (e) { notify((e as Error).message, 'warn'); } finally { setBusy(false); }
  }
  async function fromDDB() {
    setBusy(true);
    try {
      const j = await api.post<{ ok: boolean; sheet: any }>('/api/characters/parse', { url, token: token || null });
      setSheet(j.sheet);
    } catch (e) { notify((e as Error).message, 'warn'); } finally { setBusy(false); }
  }

  if (sheet) return <SheetEditor initial={sheet} onDone={onDone} isNew />;
  return (
    <div className="import-box">
      <div className="import-opt">
        <h4>From a file</h4>
        <p className="muted small">The official fillable 5e character sheet (PDF) or a JSON export. You review everything before saving.</p>
        <input type="file" accept=".pdf,.json,application/pdf,application/json" disabled={busy}
               onChange={(e) => e.target.files?.[0] && fromFile(e.target.files[0])} />
      </div>
      <div className="import-opt">
        <h4>From D&amp;D Beyond <span className="pill">best effort</span></h4>
        <p className="muted small">D&amp;D Beyond has no official API, so this may stop working. Public characters work with just the
          link; for private ones paste your own <code>CobaltSession</code> cookie (used once, not stored).</p>
        <input value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://www.dndbeyond.com/characters/12345678" />
        <input value={token} onChange={(e) => setToken(e.target.value)} placeholder="Session token (optional)" type="password" />
        <button className="btn" disabled={busy || !url} onClick={fromDDB}>Fetch</button>
      </div>
      <div className="import-opt">
        <h4>By hand</h4>
        <button className="btn" onClick={() => setSheet({ ...BLANK })}>Blank sheet</button>
      </div>
    </div>
  );
}

function SheetEditor({ initial, onDone, isNew = false }: { initial: any; onDone: () => void; isNew?: boolean }) {
  const game = useStore((s) => s.game)!;
  const [s, setS] = useState<any>(() => ({ ...initial, player: initial.player ?? '' }));
  const set = (k: string, v: any) => setS((x: any) => ({ ...x, [k]: v }));
  const num = (v: string) => (v === '' ? 0 : Number(v));
  const kv = (o: Record<string, number>) => Object.entries(o || {}).map(([k, v]) => `${k} ${v}`).join(', ');
  const parseKv = (txt: string) => Object.fromEntries(txt.split(',').map((x) => x.trim()).filter(Boolean)
    .map((x) => { const m = x.match(/^(.+?)\s*([+-]?\d+)$/); return m ? [m[1].trim().toLowerCase(), Number(m[2])] : null; }).filter(Boolean) as [string, number][]);
  async function save() {
    const payload = { ...s, player: s.player || null, classes: (s.classes || []).filter((c: any) => c.name) };
    if (!isNew) payload.id = initial.id;
    delete payload.level; delete payload.prof_bonus;
    const g = await tool('upsert_character', payload);
    if (g) { notify(`${s.name} saved`); onDone(); }
  }
  return (
    <div className="sheet-editor">
      <div className="grid2">
        <label>Name<input value={s.name} onChange={(e) => set('name', e.target.value)} /></label>
        <label>Player<select value={s.player ?? ''} onChange={(e) => set('player', e.target.value)}>
          <option value="">—</option>{Object.values(game.people).map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}</select></label>
        <label>Race<input value={s.race} onChange={(e) => set('race', e.target.value)} /></label>
        <label>Classes<input value={(s.classes || []).map((c: any) => `${c.name} ${c.level}`).join(' / ')}
          onChange={(e) => set('classes', e.target.value.split('/').map((x) => { const m = x.trim().match(/^(.+?)\s*(\d+)?$/); return m ? { name: m[1], level: Number(m[2] || 1) } : null; }).filter(Boolean))} /></label>
        <label>Max HP<input type="number" value={s.max_hp} onChange={(e) => set('max_hp', num(e.target.value))} /></label>
        <label>AC<input type="number" value={s.ac} onChange={(e) => set('ac', num(e.target.value))} /></label>
        <label>Speed<input value={s.speed} onChange={(e) => set('speed', e.target.value)} /></label>
        <label>Spell save DC<input type="number" value={s.spell_save_dc ?? ''} onChange={(e) => set('spell_save_dc', e.target.value ? num(e.target.value) : null)} /></label>
      </div>
      <div className="abil-edit">
        {['str', 'dex', 'con', 'int', 'wis', 'cha'].map((a) => (
          <label key={a}>{a.toUpperCase()}<input type="number" value={s.abilities?.[a] ?? 10}
            onChange={(e) => set('abilities', { ...s.abilities, [a]: num(e.target.value) })} /></label>
        ))}
      </div>
      <label className="wide">Saves (e.g. “dex 5, int 3”)<input defaultValue={kv(s.saves)} onBlur={(e) => set('saves', parseKv(e.target.value))} /></label>
      <label className="wide">Skills (e.g. “perception 5, stealth 7”)<input defaultValue={kv(s.skills)} onBlur={(e) => set('skills', parseKv(e.target.value))} /></label>
      <label className="wide">Spell slots by level (e.g. “1 4, 2 2”)<input defaultValue={kv(s.spell_slots)}
        onBlur={(e) => set('spell_slots', Object.fromEntries(Object.entries(parseKv(e.target.value)).map(([k, v]) => [k, v])))} /></label>
      <label className="wide">Resources (e.g. “Rage 3 long, Ki 4 short”)<input
        defaultValue={Object.entries(s.resources || {}).map(([k, v]: any) => `${k} ${v.max} ${v.recharge}`).join(', ')}
        onBlur={(e) => set('resources', Object.fromEntries(e.target.value.split(',').map((x) => x.trim().match(/^(.+?)\s+(\d+)\s*(short|long)?$/))
          .filter(Boolean).map((m) => [m![1], { max: Number(m![2]), recharge: m![3] || 'long' }])))} /></label>
      <label className="wide">Resistances<input defaultValue={(s.resistances || []).join(', ')} onBlur={(e) => set('resistances', e.target.value.split(',').map((x) => x.trim()).filter(Boolean))} /></label>
      <label className="wide">Spells<input defaultValue={(s.spells || []).join(', ')} onBlur={(e) => set('spells', e.target.value.split(',').map((x) => x.trim()).filter(Boolean))} /></label>
      <label className="wide">Notes<textarea value={s.notes || ''} onChange={(e) => set('notes', e.target.value)} rows={2} /></label>
      <div className="row">
        <button className="btn on" onClick={save}>{isNew ? 'Add to party' : 'Save'}</button>
        <button className="btn ghost" onClick={onDone}>Cancel</button>
        {s.source && <span className="muted small">source: {s.source}</span>}
      </div>
    </div>
  );
}
