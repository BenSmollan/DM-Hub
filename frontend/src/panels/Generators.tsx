import { useEffect, useState } from 'react';
import { api, isTyping } from '../lib/api';
import { notify, useStore } from '../lib/store';

interface Result { title: string; items: string[]; source?: string; note?: string; kind: string; at: number }
const GENS = [
  { kind: 'name', label: 'Names', key: '1' }, { kind: 'npc', label: 'NPC', key: '2' }, { kind: 'tavern', label: 'Tavern', key: '3' },
  { kind: 'shop', label: 'Shop', key: '4' }, { kind: 'loot', label: 'Loot', key: '5' }, { kind: 'rumor', label: 'Rumours', key: '6' },
  { kind: 'weather', label: 'Weather', key: '7' },
];

export default function GeneratorsPanel() {
  const llm = useStore((s) => !!s.status?.llm_ready);
  const where = useStore((s) => s.game?.adventure?.scene_title || s.game?.location || '');
  const [ai, setAi] = useState(false);
  const [culture, setCulture] = useState('');
  const [shop, setShop] = useState('general');
  const [cr, setCr] = useState(3);
  const [results, setResults] = useState<Result[]>([]);
  const [busy, setBusy] = useState('');

  async function gen(kind: string) {
    setBusy(kind);
    try {
      const r = await api.post<Result>(`/api/generate/${kind}`, { culture: culture || undefined, shop, cr, ai: ai && llm });
      setResults((rs) => [{ ...r, kind, at: Date.now() }, ...rs].slice(0, 20));
      if (r.note) notify(r.note, 'warn');
    } finally { setBusy(''); }
  }
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (isTyping() || e.ctrlKey || e.metaKey || e.altKey) return;
      const g = GENS.find((x) => x.key === e.key);
      if (g) { e.preventDefault(); gen(g.kind); }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  });

  return (
    <div className="generators">
      <div className="toolbar">
        {GENS.map((g) => <button key={g.kind} className="btn" disabled={!!busy} onClick={() => gen(g.kind)} title={`Press ${g.key}`}>
          <span className="kbd">{g.key}</span> {busy === g.kind ? '…' : g.label}</button>)}
      </div>
      <div className="row small">
        <label>Culture <select value={culture} onChange={(e) => setCulture(e.target.value)}><option value="">any</option>
          {['human', 'dwarf', 'elf', 'halfling', 'gnome', 'orc', 'tiefling'].map((c) => <option key={c}>{c}</option>)}</select></label>
        <label>Shop <select value={shop} onChange={(e) => setShop(e.target.value)}>{['general', 'blacksmith', 'alchemist', 'magic'].map((c) => <option key={c}>{c}</option>)}</select></label>
        <label>Loot CR <input type="number" min={0} max={30} value={cr} onChange={(e) => setCr(Number(e.target.value))} style={{ width: 60 }} /></label>
        <label className="row tight"><input type="checkbox" disabled={!llm} checked={ai && llm} onChange={(e) => setAi(e.target.checked)} />
          ✨ with Claude{where ? `, fitted to ${where}` : ''}{!llm && ' (needs a key)'}</label>
      </div>
      <div className="gen-results">
        {results.map((r) => (
          <div key={r.at} className="card gen">
            <div className="card-title"><span className="tag">{r.kind}</span> {r.title}
              <button className="x right" title="Copy" onClick={() => navigator.clipboard?.writeText([r.title, ...r.items].join('\n'))}>⧉</button></div>
            <ul>{r.items.map((i, k) => <li key={k}>{i}</li>)}</ul>
            {r.source && <div className="muted small">{r.source}</div>}
          </div>
        ))}
        {!results.length && <div className="empty">Press 1–7 for an instant result. Results use the SRD for items and prices.</div>}
      </div>
    </div>
  );
}
