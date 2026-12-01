import { useEffect, useRef, useState } from 'react';
import { api } from '../lib/api';
import { useStore } from '../lib/store';
import type { SrdHit } from '../lib/types';
import { RefCard, StatBlockView } from '../components/play';

const QUICK = ['Grappling', 'Shoving a Creature', 'Cover', 'Opportunity Attacks', 'Two-Weapon Fighting', 'Concentration',
  'Death Saving Throws', 'Hiding', 'Help', 'Ready', 'Dash', 'Disengage', 'Dodge', 'Surprise', 'Short Rest', 'Long Rest',
  'Falling', 'Underwater Combat', 'Unseen Attackers and Targets', 'Mounted Combat'];
const CONDS = ['Blinded', 'Charmed', 'Deafened', 'Exhaustion', 'Frightened', 'Grappled', 'Incapacitated', 'Invisible',
  'Paralyzed', 'Petrified', 'Poisoned', 'Prone', 'Restrained', 'Stunned', 'Unconscious'];

export default function RulesPanel() {
  const [q, setQ] = useState('');
  const [hits, setHits] = useState<SrdHit[]>([]);
  const [sel, setSel] = useState<SrdHit | null>(null);
  const cards = useStore((s) => s.cards);
  const version = useStore((s) => s.game?.campaign.rules_version);
  const ref = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (!q.trim()) { setHits([]); return; }
    const t = setTimeout(async () => {
      const r = await api.get<SrdHit[]>(`/api/rules/search?limit=15&q=${encodeURIComponent(q)}`);
      setHits(r);
      setSel(r[0] ?? null);
    }, 150);
    return () => clearTimeout(t);
  }, [q]);
  useEffect(() => { ref.current?.focus(); }, []);

  return (
    <div className="rules">
      <div className="rules-left">
        <input ref={ref} className="search" value={q} onChange={(e) => setQ(e.target.value)}
               placeholder={`Ask or search the ${version} rules: “can I grapple with a shield?”, “fireball”, “goblin”…`} />
        {hits.length > 0 ? (
          <div className="hits">
            {hits.map((h) => (
              <button key={h.kind + h.key + h.version} className={sel === h ? 'active' : ''} onClick={() => setSel(h)}>
                <span className="tag">{h.kind.replace('_', ' ')}</span> {h.name}
                {h.data?.parent && <span className="muted small"> · {h.data.parent}</span>}
              </button>
            ))}
          </div>
        ) : (
          <>
            <h4>Quick reference</h4>
            <div className="chips">{QUICK.map((x) => <button key={x} className="chip" onClick={() => setQ(x)}>{x}</button>)}</div>
            <h4>Conditions</h4>
            <div className="chips">{CONDS.map((x) => <button key={x} className="chip" onClick={() => setQ(x)}>{x}</button>)}</div>
            {cards.length > 0 && <>
              <h4>Surfaced at the table</h4>
              {[...cards].reverse().slice(0, 8).map((c) => <RefCard key={c.id} card={c} compact />)}
            </>}
          </>
        )}
      </div>
      <div className="rules-right">
        {sel && (sel.kind === 'monster'
          ? <StatBlockView sb={sel.data} />
          : <RefCard card={{ id: sel.key, kind: (sel.kind === 'spell' || sel.kind === 'condition' ? sel.kind : 'rule') as any,
              title: sel.name + (sel.data?.parent ? ` (${sel.data.parent})` : ''), body: sel.text, source: sel.source,
              version_note: sel.version_note, line_id: null, key: sel.key, extra: [], ts: 0 }} />)}
        {!sel && <p className="muted">Answers always show their source. If something isn't in the SRD (for example class features from
          other books), it won't be found here. Check your own books.</p>}
      </div>
    </div>
  );
}
