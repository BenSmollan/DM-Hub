import { useEffect, useState } from 'react';
import { ChevronDown, ChevronRight, MapPin, Swords, ScrollText } from 'lucide-react';
import { api, tool } from '../lib/api';
import { gotoNode, useStore } from '../lib/store';
import type { SceneBrief } from '../lib/types';

interface Full extends SceneBrief {
  read_alouds?: string[]; entries?: { id: number; kind: string; title: string }[]; tactics?: string;
}
interface Next { id: number; title: string; page: number; why: string; visited: boolean; encounter: boolean;
  monsters: { name: string; count: number }[] }

/** The Live screen's "you are here": the place's read-aloud (open on arrival), its fight, where next. */
export default function ScenePanel() {
  const sceneId = useStore((s) => s.game?.adventure?.scene ?? null);
  const active = useStore((s) => s.game?.adventure?.active ?? null);
  const edits = useStore((s) => JSON.stringify(s.game?.adventure?.edits ?? {}));
  const inCombat = useStore((s) => !!s.game?.combat.active);
  const [data, setData] = useState<{ scene: Full | null; next: Next[] } | null>(null);
  const [open, setOpen] = useState(false);
  const [seen, setSeen] = useState<number | null>(() => { try { return Number(localStorage.getItem('dmc.sceneSeen')) || null; } catch { return null; } });

  useEffect(() => {
    if (!active) { setData(null); return; }
    api.get<{ scene: Full | null; next: Next[] }>('/api/scene').then(setData).catch(() => {});
  }, [sceneId, active, edits]);
  useEffect(() => {  // arriving somewhere new opens its read-aloud once
    if (sceneId && sceneId !== seen) {
      setOpen(true); setSeen(sceneId);
      try { localStorage.setItem('dmc.sceneSeen', String(sceneId)); } catch { /* ignore */ }
    }
  }, [sceneId]);  // eslint-disable-line react-hooks/exhaustive-deps

  if (!active || !data || inCombat) return null;
  const sc = data.scene;
  const ras = sc?.read_alouds?.length ? sc.read_alouds : sc?.read_aloud ? [sc.read_aloud] : [];
  return (
    <section className={`scene ${open ? 'open' : ''}`}>
      <div className="scene-head">
        {sc ? <>
          <button className="scene-title" onClick={() => gotoNode(sc.id)} title="Open in the Adventure tab">
            <MapPin size={16} /> <b>{sc.title}</b> <span className="muted small">p{sc.page}</span>
          </button>
          {ras.length > 0 && (
            <button className="link small" onClick={() => setOpen((o) => !o)}>
              {open ? <ChevronDown size={14} /> : <ChevronRight size={14} />} Read aloud{ras.length > 1 ? ` (${ras.length})` : ''}
            </button>
          )}
          {(sc.monsters?.length ?? 0) > 0 && (
            <button className="btn danger small" onClick={() => tool('start_encounter', { node_id: sc.id })}>
              <Swords size={14} /> {sc.monsters!.map((m) => `${m.count}× ${m.name}`).join(', ')}: start the fight
            </button>
          )}
          {sc.entries?.filter((e) => ['npc', 'secret', 'treasure', 'item', 'map'].includes(e.kind)).slice(0, 5).map((e) => (
            <button key={e.id} className="chip" onClick={() => gotoNode(e.id)}><span className="muted">{e.kind}</span> {e.title}</button>
          ))}
        </> : <span className="muted"><MapPin size={15} /> Not placed yet: narrate it, or pick where the party is.</span>}
        <span className="spacer" />
        {data.next.length > 0 && <span className="scene-next">
          <span className="eyebrow">{sc ? 'Next' : 'Start'}</span>
          {data.next.slice(0, 3).map((n) => (
            <button key={n.id} className={`chip ${n.visited ? 'visited' : ''}`} title={`${n.why} · p${n.page} · click to move the party here`}
                    onClick={() => tool('set_scene', { scene: String(n.id) })}>
              {n.encounter && <Swords size={12} color="var(--err)" />} {n.title}
            </button>
          ))}
        </span>}
      </div>
      {open && ras.length > 0 && (
        <div className="scene-ra">
          {ras.map((t, i) => <p key={i}>{t}</p>)}
          <button className="link small" onClick={() => setOpen(false)}><ScrollText size={13} /> Done reading</button>
        </div>
      )}
    </section>
  );
}
