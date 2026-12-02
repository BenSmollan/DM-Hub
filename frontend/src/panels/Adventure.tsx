import { useCallback, useEffect, useMemo, useState } from 'react';
import { BookMarked, Castle, DoorOpen, Gem, Map as MapIcon, MessageSquareQuote, Pilcrow, Skull, Swords, Anchor, EyeOff, User, Upload, Coins, MapPin } from 'lucide-react';
import { api, tool } from '../lib/api';
import { notify, takePendingNode, useStore } from '../lib/store';
import { EncounterEditor } from '../components/Encounter';

export interface AdvInfo { id: number; title: string; filename: string; pages: number; status: string; progress: number; message: string; used_llm: boolean }
export interface AdvNode {
  id: number; parent_id: number | null; kind: string; title: string; body: string; page_start: number; page_end: number;
  data: Record<string, any>; source: string; edited?: boolean; hidden?: boolean;
}
interface NextScene { id: number; title: string; kind: string; page: number; why: string; visited: boolean; read_aloud: string;
  monsters: { name: string; count: number }[]; encounter: boolean; flags: string[] }

const FILTERS: [string, string, (n: AdvNode) => boolean][] = [
  ['all', 'All', () => true],
  ['places', 'Places', (n) => ['chapter', 'section', 'room'].includes(n.kind)],
  ['encounters', 'Encounters', (n) => !!n.data?.encounter],
  ['npcs', 'NPCs', (n) => n.kind === 'npc'],
  ['secrets', 'Secrets', (n) => n.kind === 'secret'],
  ['treasure', 'Treasure', (n) => n.kind === 'treasure' || n.kind === 'item'],
  ['hooks', 'Hooks', (n) => n.kind === 'hook'],
  ['read', 'Read-aloud', (n) => n.kind === 'read_aloud'],
  ['maps', 'Maps', (n) => n.kind === 'map'],
  ['monsters', 'Stat blocks', (n) => n.kind === 'statblock'],
];
const ICONS: Record<string, typeof BookMarked> = { chapter: BookMarked, section: Castle, room: DoorOpen, read_aloud: MessageSquareQuote,
  statblock: Skull, npc: User, item: Gem, secret: EyeOff, hook: Anchor, treasure: Coins, map: MapIcon, text: Pilcrow };
const Ico = ({ kind, size = 15 }: { kind: string; size?: number }) => { const I = ICONS[kind] ?? Pilcrow; return <I size={size} strokeWidth={1.8} />; };
const ICON: Record<string, string> = { npc: 'NPC', secret: 'secret', treasure: 'treasure', item: 'item' };

export default function AdventurePanel() {
  const game = useStore((s) => s.game)!;
  const [advs, setAdvs] = useState<AdvInfo[]>([]);
  const [aid, setAid] = useState<number | null>(null);
  const [nodes, setNodes] = useState<AdvNode[]>([]);
  const [next, setNext] = useState<NextScene[]>([]);
  const [sel, setSel] = useState<number | null>(() => takePendingNode());
  useEffect(() => {  // a travel suggestion's "Go there" while this tab is already open
    const on = () => { const n = takePendingNode(); if (n) { setSel(n); setFilter('all'); setQ(''); } };
    window.addEventListener('dmc-goto', on);
    return () => window.removeEventListener('dmc-goto', on);
  }, []);
  const [filter, setFilter] = useState('all');
  const [q, setQ] = useState('');
  const [page, setPage] = useState<number | null>(null);
  const adv = game.adventure;
  const llmReady = useStore((s) => !!s.status?.llm_ready);

  const loadList = useCallback(async () => {
    const list = await api.get<AdvInfo[]>('/api/adventures');
    setAdvs(list);
    setAid((cur) => cur ?? adv?.active ?? list.at(-1)?.id ?? null);
  }, [adv?.active]);
  const loadOutline = useCallback(async () => {
    if (!aid) return;
    const o = await api.get<{ nodes: AdvNode[]; next: NextScene[] }>(`/api/adventures/${aid}`);
    setNodes(o.nodes);
    setNext(o.next);
  }, [aid]);

  useEffect(() => { loadList(); }, [loadList]);
  useEffect(() => { loadOutline(); }, [loadOutline, adv?.scene, JSON.stringify(adv?.edits ?? {})]);
  useEffect(() => {  // live progress from the ingestion job
    const onMsg = (e: Event) => {
      const a = (e as CustomEvent).detail as AdvInfo;
      setAdvs((l) => [...l.filter((x) => x.id !== a.id), a].sort((x, y) => x.id - y.id));
      if (a.status === 'ready') { setAid(a.id); loadOutline(); }
    };
    window.addEventListener('dmc-adventure', onMsg);
    return () => window.removeEventListener('dmc-adventure', onMsg);
  }, [loadOutline]);

  async function upload(f: File) {
    try {
      const r = await fetch('/api/adventures', { method: 'POST', body: await f.arrayBuffer(),
        headers: { 'x-filename': f.name, 'Content-Type': 'application/pdf' } });
      const j = await r.json();
      if (!r.ok) throw new Error(j.detail || j.error);
      setAid(j.id);
      loadList();
    } catch (e) { notify(`Upload failed: ${(e as Error).message}`, 'error'); }
  }

  const [over, setOver] = useState(false);
  const current = advs.find((a) => a.id === aid);
  const byId = useMemo(() => Object.fromEntries(nodes.map((n) => [n.id, n])), [nodes]);
  const f = FILTERS.find((x) => x[0] === filter)![2];
  const shown = nodes.filter((n) => !n.hidden && f(n) && (!q || (n.title + ' ' + n.body).toLowerCase().includes(q.toLowerCase())));
  const depth = (n: AdvNode) => { let d = 0, p = n.parent_id; while (p && byId[p]) { d++; p = byId[p].parent_id; } return d; };
  const selected = sel ? byId[sel] : null;

  return (
    <div className="adventure">
      <div className="toolbar">
        {advs.length > 1 && (
          <select value={aid ?? ''} onChange={(e) => { setAid(Number(e.target.value)); setSel(null); }}>
            {advs.map((a) => <option key={a.id} value={a.id}>{a.title}</option>)}
          </select>
        )}
        {current && <span className="adv-title">{current.title}</span>}
        {current && current.status !== 'ready' && current.status !== 'error' && (
          <span className="progress"><span style={{ width: `${current.progress * 100}%` }} /><i>{current.message}</i></span>
        )}
        {current?.status === 'error' && <span className="pill err" title={current.message}>failed: {current.message}</span>}
        {current?.status === 'ready' && <span className="muted small">{current.pages} pages · {current.message}{current.used_llm ? ' · read with Claude' : ' · layout only'}</span>}
        {current && ['ready', 'error'].includes(current.status) && <>
          <button className="btn ghost small" title="Read the PDF again with the latest reader (your corrections to this adventure are discarded)"
                  onClick={async () => { if (confirm('Re-read this adventure? Corrections you made to its entries will be lost.')) { await api.post(`/api/adventures/${current.id}/reprocess`); loadList(); } }}>Re-read</button>
          <button className="btn ghost small" onClick={async () => { if (confirm(`Delete “${current.title}” and its files from this laptop?`)) { await api.del(`/api/adventures/${current.id}`); setAid(null); setNodes([]); loadList(); } }}>Delete</button>
        </>}
        <span className="spacer" />
        <label className="btn ghost"><Upload size={15} /> Upload PDF<input type="file" accept="application/pdf,.pdf" hidden
          onChange={(e) => e.target.files?.[0] && upload(e.target.files[0])} /></label>
      </div>

      {!current && (
        <div className={`dropzone ${over ? 'over' : ''}`} onDragOver={(e) => { e.preventDefault(); setOver(true); }} onDragLeave={() => setOver(false)}
             onDrop={(e) => { e.preventDefault(); setOver(false); const f = e.dataTransfer.files?.[0]; if (f) upload(f); }}>
          <h2>Bring your adventure</h2>
          <p>Drop the PDF here. The copilot finds chapters, places, read-aloud text, encounters, NPCs, secrets, treasure and maps,
            each linked to its page. It stays on this computer{llmReady ? '; its text and maps are also read by Claude to build the outline' : ''}.</p>
          <label className="btn on"><Upload size={16} /> Choose a PDF<input type="file" accept="application/pdf,.pdf" hidden
            onChange={(e) => e.target.files?.[0] && upload(e.target.files[0])} /></label>
        </div>
      )}

      {current?.status === 'ready' && (
        <>
          <div className="where">
            <span><MapPin size={18} color="var(--ok)" /> <b>{adv?.scene_title || 'Where are we? Click “We’re here” on a place, or just narrate it.'}</b></span>
            <span className="muted small">Likely next:</span>
            {next.map((n) => (
              <button key={n.id} className={`next-card ${n.visited ? 'visited' : ''}`} onClick={() => setSel(n.id)} title={n.read_aloud}>
                <b>{n.title}</b> <span className="muted small">p{n.page} · {n.why}</span>
                <span className="small">{n.encounter && <Swords size={12} color="var(--err)" />} {n.monsters.map((m) => `${m.count}× ${m.name}`).join(', ')}
                  {n.flags.map((x) => ` · ${ICON[x] ?? x}`).join('')}</span>
              </button>
            ))}
          </div>
          <div className="adv-body">
            <aside className="adv-tree">
              <input className="search" placeholder="Search the adventure…" value={q} onChange={(e) => setQ(e.target.value)} />
              <div className="chips">{FILTERS.map(([id, label, fn]) => (
                <button key={id} className={`chip ${filter === id ? 'active' : ''}`} onClick={() => setFilter(id)}>
                  {label} <span className="muted small">{nodes.filter((n) => !n.hidden && fn(n)).length}</span></button>
              ))}</div>
              <div className="tree">
                {shown.map((n) => (
                  <button key={n.id} className={`tree-row k-${n.kind} ${sel === n.id ? 'active' : ''} ${adv?.scene === n.id ? 'here' : ''} ${adv?.visited?.includes(n.id) ? 'visited' : ''}`}
                          style={{ paddingLeft: 8 + (filter === 'all' ? depth(n) * 16 : 0) }} onClick={() => setSel(n.id)} title={n.title}>
                    <span className="ico"><Ico kind={n.kind} /></span><span className="t">{n.kind === 'read_aloud' && n.body ? `“${n.body.slice(0, 60)}…”` : n.title}</span>
                    {n.data?.encounter && <span className="enc"><Swords size={13} /></span>}
                    <span className="pg">{n.page_start}</span>
                  </button>
                ))}
              </div>
            </aside>
            <section className="adv-detail">
              {selected ? <NodeView n={selected} nodes={nodes} aid={aid!} onOpen={setSel} onPage={setPage} /> :
                <Overview nodes={nodes.filter((n) => !n.hidden)} aid={aid!} onOpen={setSel} onFilter={setFilter} />}
              {page && (
                <div className="page-view">
                  <div className="row"><b>Page {page}</b>
                    <button className="btn ghost small" onClick={() => setPage(page - 1)} disabled={page <= 1}>◂</button>
                    <button className="btn ghost small" onClick={() => setPage(page + 1)} disabled={!!current && page >= current.pages}>▸</button>
                    <button className="x" onClick={() => setPage(null)}>×</button></div>
                  <img src={`/api/adventures/${aid}/page/${page}.png`} alt={`page ${page}`} />
                </div>
              )}
            </section>
          </div>
        </>
      )}
    </div>
  );
}

function NodeView({ n, nodes, aid, onOpen, onPage }: { n: AdvNode; nodes: AdvNode[]; aid: number; onOpen: (id: number) => void; onPage: (p: number) => void }) {
  const [editing, setEditing] = useState<'' | 'title' | 'body'>('');
  const [prep, setPrep] = useState(false);
  const [draft, setDraft] = useState('');
  const kids = nodes.filter((c) => c.parent_id === n.id && !c.hidden);
  const save = async (field: 'title' | 'body') => {
    setEditing('');
    if (draft.trim() && draft !== n[field]) await tool('edit_adventure_node', { node_id: n.id, [field]: draft });
  };
  return (
    <div className="node">
      <div className="node-head">
        <span className="tag"><Ico kind={n.kind} size={11} /> {n.kind.replace('_', ' ')}</span>
        {editing === 'title' ? (
          <input autoFocus value={draft} onChange={(e) => setDraft(e.target.value)} onBlur={() => save('title')}
                 onKeyDown={(e) => e.key === 'Enter' && save('title')} />
        ) : <h3 onClick={() => { setDraft(n.title); setEditing('title'); }} title="Click to correct">{n.title}</h3>}
        <button className="link small" onClick={() => onPage(n.page_start)}>p{n.page_start}{n.page_end > n.page_start ? `–${n.page_end}` : ''}</button>
        {n.edited && <span className="badge">edited</span>}
        {n.source === 'llm' && <span className="badge">from Claude</span>}
        <span className="spacer" />
        {['room', 'section', 'chapter'].includes(n.kind) &&
          <button className="btn on small" onClick={() => tool('set_scene', { scene: String(n.id) })}>We're here</button>}
        {['room', 'section'].includes(n.kind) && !n.data?.monsters?.length &&
          <button className="link small" onClick={() => setPrep(true)}>+ encounter</button>}
        <button className="link small muted" onClick={() => tool('edit_adventure_node', { node_id: n.id, hidden: true })}>Hide</button>
      </div>
      {(n.data?.monsters?.length > 0 || prep) && (
        <div className="enc-box"><h4>Encounter</h4>
          <EncounterEditor key={n.id + JSON.stringify(n.data.encounter_edit ?? {})} nodeId={n.id}
            initial={{ monsters: n.data.monsters ?? [], tactics: n.data.tactics, terrain: n.data.terrain }} /></div>
      )}
      {n.kind === 'npc' && (n.data?.description || ['wants', 'secret', 'voice'].some((k) => n.data?.[k])) && (
        <dl className="npc-facts">
          {n.data.description && <><dt>Who</dt><dd>{n.data.description}</dd></>}
          {n.data.wants && <><dt>Wants</dt><dd>{n.data.wants}</dd></>}
          {n.data.voice && <><dt>Plays as</dt><dd>{n.data.voice}</dd></>}
          {n.data.secret && <><dt className="secret">Secret</dt><dd>{n.data.secret}</dd></>}
        </dl>
      )}
      {n.kind === 'map' && n.data?.file && <>
        <div className="row small">
          {n.data.checked ? <span className="pill ok">confirmed by Claude{n.data.map_kind ? ` · ${n.data.map_kind}` : ''}</span>
            : n.data.likely ? <span className="pill">captioned as a map</span>
            : <span className="pill warn" title="Found by layout only. Hide it if it isn't a map.">possible map</span>}
          {n.data.kind === 'vector' && <span className="muted">drawn map</span>}
        </div>
        <img className="map-img" src={`/api/adventures/${aid}/images/${n.data.file}`} alt="map" />
        {n.data.areas?.length > 0 && <div className="chips">{n.data.areas.map((a: any, i: number) => <span key={i} className="chip">{a.label}{a.name ? ` ${a.name}` : ''}</span>)}</div>}
      </>}
      {n.kind === 'statblock' && n.data?.statblock && (
        <p className="muted">AC {n.data.statblock.ac} · HP {n.data.statblock.hp} {n.data.statblock.hit_dice && `(${n.data.statblock.hit_dice})`} · CR {n.data.statblock.cr}</p>
      )}
      {editing === 'body' ? (
        <textarea autoFocus className="node-edit" value={draft} rows={10} onChange={(e) => setDraft(e.target.value)} onBlur={() => save('body')} />
      ) : (
        <div className={`node-body ${n.kind === 'read_aloud' ? 'readaloud' : ''}`} onClick={() => { setDraft(n.body); setEditing('body'); }}
             title="Click to correct">{n.body || <span className="muted">No text.</span>}</div>
      )}
      {kids.map((c) => c.kind === 'read_aloud' ? (
        <div key={c.id} className="node-body readaloud">{c.body}</div>
      ) : (
        <button key={c.id} className="kid" onClick={() => onOpen(c.id)}>
          <span className="ico"><Ico kind={c.kind} /></span> <b>{c.title}</b> <span className="muted small">{c.body.slice(0, 120)}</span>
        </button>
      ))}
      {n.data?.links?.length > 0 && (
        <div className="row small">Leads to: {n.data.links.map((id: number) => {
          const t = nodes.find((x) => x.id === id);
          return t ? <button key={id} className="link" onClick={() => onOpen(id)}>{t.title}</button> : null;
        })}</div>
      )}
    </div>
  );
}

/** What's in the book at a glance, and every map it holds. */
function Overview({ nodes, aid, onOpen, onFilter }: { nodes: AdvNode[]; aid: number; onOpen: (id: number) => void; onFilter: (f: string) => void }) {
  const count = (id: string) => nodes.filter(FILTERS.find((f) => f[0] === id)![2]).length;
  const maps = nodes.filter((n) => n.kind === 'map' && n.data?.file);
  const stats: [string, string][] = [['places', 'Places'], ['encounters', 'Encounters'], ['npcs', 'NPCs'], ['read', 'Read-aloud'], ['maps', 'Maps']];
  return (
    <div className="adv-overview">
      <div className="adv-stats">
        {stats.map(([id, label]) => (
          <button key={id} className="adv-stat" onClick={() => onFilter(id)}><span className="n">{count(id)}</span><span className="l">{label}</span></button>
        ))}
      </div>
      {maps.length > 0 && <>
        <h2>Maps</h2>
        <div className="map-gallery">
          {maps.map((m) => (
            <button key={m.id} className="map-thumb" onClick={() => onOpen(m.id)}>
              <span className="frame"><img src={`/api/adventures/${aid}/images/${m.data.file}`} alt="" loading="lazy" /></span>
              <b>{m.title}</b>
              <span className="muted small">page {m.page_start}{m.data.checked ? ' · confirmed by Claude' : m.data.likely ? '' : ' · possible map'}</span>
            </button>
          ))}
        </div>
      </>}
      <p className="muted small">Pick anything on the left to read it. Every entry can be corrected, and corrections can be undone.</p>
    </div>
  );
}
