import { useEffect, useMemo, useRef, useState } from 'react';
import { api, tool } from '../lib/api';
import { notify, useStore } from '../lib/store';
import type { AdvNode } from './Adventure';

interface MapInfo { id: string; title: string; adventure_id: number | null; adventure: string; page: number | null; areas: any[]; checked: boolean }
interface Pin { id: string; x: number; y: number; label: string; kind: string; color?: string; node_id?: number | null; revealed?: boolean; note?: string; auto?: boolean }

const KINDS: Record<string, { icon: string; color: string }> = {
  room: { icon: '●', color: '#f2c14e' }, trap: { icon: '⚠', color: '#e4572e' }, secret: { icon: '🤫', color: '#a58cf0' },
  monster: { icon: '👹', color: '#e4572e' }, treasure: { icon: '💰', color: '#4cb944' }, npc: { icon: '🧑', color: '#3fa7d6' },
  door: { icon: '🚪', color: '#c9a650' }, note: { icon: '✎', color: '#9198a6' },
};
type Mode = 'select' | 'pin' | 'party' | 'crop';

export default function MapPanel() {
  const game = useStore((s) => s.game)!;
  const [maps, setMaps] = useState<MapInfo[]>([]);
  const [mid, setMid] = useState<string | null>(() => localStorage.getItem('dmc.map'));
  const [nodes, setNodes] = useState<AdvNode[]>([]);
  const [mode, setMode] = useState<Mode>('select');
  const [selPin, setSelPin] = useState<string | null>(null);
  const [playersView, setPlayersView] = useState(false);
  const [zoom, setZoom] = useState(1);
  const [pan, setPan] = useState({ x: 0, y: 0 });
  const [imgVer, setImgVer] = useState(0);
  const [drag, setDrag] = useState<{ id: string; x: number; y: number } | null>(null);
  const [crop, setCrop] = useState<{ x0: number; y0: number; x1: number; y1: number } | null>(null);
  const [aspect, setAspect] = useState(0.75);   // image height / width
  const wrapRef = useRef<HTMLDivElement>(null);
  const panRef = useRef<{ sx: number; sy: number; px: number; py: number } | null>(null);

  const load = async () => setMaps(await api.get<MapInfo[]>('/api/maps'));
  useEffect(() => { load(); }, [game.adventure?.active]);
  const map = maps.find((m) => m.id === mid) ?? maps[0];
  useEffect(() => { if (map) { setMid(map.id); try { localStorage.setItem('dmc.map', map.id); } catch { /* ignore */ } } }, [map?.id]);
  useEffect(() => {
    if (map?.adventure_id) api.get<{ nodes: AdvNode[] }>(`/api/adventures/${map.adventure_id}`).then((o) => setNodes(o.nodes));
  }, [map?.adventure_id, JSON.stringify(game.adventure?.edits ?? {})]);

  const ms = map ? game.maps?.[map.id] : undefined;
  const ps = game.player_screen ?? { map: null, follow: true, blank: false };
  const pins: Pin[] = Object.values(ms?.pins ?? {}) as Pin[];
  const grid = ms?.grid ?? { on: false, size: 5, dx: 0, dy: 0, feet: 5 };
  const scene = game.adventure?.scene;
  const visited = new Set(game.adventure?.visited ?? []);
  const imgKey = `${map?.id}:${ms?.image ?? ''}:${imgVer}`;

  // follow the party: switch to the map that has a pin for the current scene
  useEffect(() => {
    if (!scene || !game.maps) return;
    const here = Object.entries(game.maps).find(([, m]: any) => Object.values(m.pins ?? {}).some((p: any) => p.node_id === scene));
    if (here && here[0] !== mid) setMid(here[0]);
  }, [scene]);

  const party = useMemo(() => {
    const p = pins.find((x) => scene && x.node_id === scene);
    if (p) return { x: p.x, y: p.y, auto: true };
    return ms?.party ? { ...ms.party, auto: false } : null;
  }, [pins, scene, ms?.party]);

  function pct(e: { clientX: number; clientY: number }) {
    const r = wrapRef.current!.getBoundingClientRect();
    return { x: Math.max(0, Math.min(100, ((e.clientX - r.left) / r.width) * 100)), y: Math.max(0, Math.min(100, ((e.clientY - r.top) / r.height) * 100)) };
  }

  async function onMapDown(e: React.PointerEvent) {
    if (!map) return;
    if (mode === 'pin') {
      const { x, y } = pct(e);
      const g = await tool('pin_map', { map_id: map.id, x: round(x), y: round(y), label: 'New pin', kind: 'note' });
      if (g) { setMode('select'); const st = (await api.get<any>('/api/state')).maps[map.id]; const last = Object.values(st.pins).at(-1) as Pin; setSelPin(last?.id ?? null); }
    } else if (mode === 'party') {
      const { x, y } = pct(e);
      await tool('update_map', { map_id: map.id, party_x: round(x), party_y: round(y) });
      setMode('select');
    } else if (mode === 'crop') {
      const { x, y } = pct(e);
      setCrop({ x0: x, y0: y, x1: x, y1: y });
    } else {
      setSelPin(null);
      panRef.current = { sx: e.clientX, sy: e.clientY, px: pan.x, py: pan.y };
    }
    (e.target as Element).setPointerCapture?.(e.pointerId);
  }
  function onMove(e: React.PointerEvent) {
    if (drag) { const { x, y } = pct(e); setDrag({ ...drag, x, y }); }
    else if (crop && mode === 'crop' && e.buttons) { const { x, y } = pct(e); setCrop({ ...crop, x1: x, y1: y }); }
    else if (panRef.current && e.buttons) setPan({ x: panRef.current.px + e.clientX - panRef.current.sx, y: panRef.current.py + e.clientY - panRef.current.sy });
  }
  async function onUp() {
    panRef.current = null;
    if (drag && map) {
      const d = drag;
      setDrag(null);
      const orig = pins.find((p) => p.id === d.id);
      if (orig && (Math.abs(orig.x - d.x) > 0.3 || Math.abs(orig.y - d.y) > 0.3)) await tool('pin_map', { map_id: map.id, pin_id: d.id, x: round(d.x), y: round(d.y) });
    }
  }
  async function applyCrop() {
    if (!crop || !map) return;
    const x = Math.min(crop.x0, crop.x1), y = Math.min(crop.y0, crop.y1), w = Math.abs(crop.x1 - crop.x0), h = Math.abs(crop.y1 - crop.y0);
    if (w < 3 || h < 3) { notify('Drag a bigger area to crop', 'warn'); return; }
    if (pins.length) notify('Pins keep their old positions: drag them back into place after cropping', 'warn');
    await api.post(`/api/maps/${map.id}/edit`, { crop: [x, y, w, h] });
    setCrop(null); setMode('select'); setImgVer((v) => v + 1);
  }
  async function upload(f: File) {
    const r = await fetch('/api/maps', { method: 'POST', body: await f.arrayBuffer(), headers: { 'x-title': f.name.replace(/\.[^.]+$/, '') } });
    const j = await r.json();
    if (!r.ok) { notify(j.detail || 'Upload failed', 'error'); return; }
    await load(); setMid(j.id);
  }

  if (!maps.length) {
    return (
      <div className="placeholder">
        <h2>No maps yet</h2>
        <p>Maps are cut out of your adventure PDF automatically (Adventure tab), or upload a map image.</p>
        <label className="btn">Upload a map image<input type="file" accept="image/*" hidden onChange={(e) => e.target.files?.[0] && upload(e.target.files[0])} /></label>
      </div>
    );
  }
  const sel = pins.find((p) => p.id === selPin);
  const places = nodes.filter((n) => ['room', 'section', 'npc', 'secret', 'treasure', 'item'].includes(n.kind) && !n.hidden);

  return (
    <div className="mapview">
      <aside className="map-side">
        <select value={map?.id} onChange={(e) => { setMid(e.target.value); setSelPin(null); setZoom(1); setPan({ x: 0, y: 0 }); }}>
          {maps.map((m) => <option key={m.id} value={m.id}>{m.title}{m.page ? ` (p${m.page})` : ''}</option>)}
        </select>
        <label className="btn ghost small">Upload map image<input type="file" accept="image/*" hidden onChange={(e) => e.target.files?.[0] && upload(e.target.files[0])} /></label>
        <div className="modes">
          {(['select', 'pin', 'party', 'crop'] as Mode[]).map((m) => (
            <button key={m} className={`btn small ${mode === m ? 'on' : 'ghost'}`} onClick={() => { setMode(m); setCrop(null); }}>
              {{ select: '✋ Move', pin: '📍 Add pin', party: '🧭 Party here', crop: '✂ Crop' }[m]}</button>
          ))}
        </div>
        {mode === 'crop' && <div className="row tight"><span className="small muted">Drag a rectangle, then</span>
          <button className="btn small on" onClick={applyCrop} disabled={!crop}>Apply crop</button></div>}
        <div className="row tight">
          <button className="btn ghost small" onClick={async () => { await api.post(`/api/maps/${map!.id}/edit`, { rotate: 90 }); setImgVer((v) => v + 1); }}>⟳ Rotate</button>
          <button className="btn ghost small" title={map?.areas.length ? 'Pins from Claude’s reading of this map' : 'Put the adventure’s rooms down the side, to drag into place'}
                  onClick={async () => { try { const r = await api.post<{ pins: number }>(`/api/maps/${map!.id}/autopin`); notify(`Placed ${r.pins} pins`); } catch (e) { notify((e as Error).message, 'warn'); } }}>
            {map?.areas.length ? 'Pins from Claude' : 'Room pins'}</button>
        </div>
        <label className="row tight small"><input type="checkbox" checked={playersView} onChange={(e) => setPlayersView(e.target.checked)} />
          Players’ view (only revealed and visited)</label>
        <h4>Player screen</h4>
        <p className="muted small" style={{ margin: 0 }}>For a TV or second monitor: the map with only what the players know, whose turn it is, how the party is doing.</p>
        <div className="row tight">
          <button className="btn small" onClick={() => window.open('/table', 'dmc-table')}>Open</button>
          {map && <button className={`btn small ${ps.map === map.id && !ps.follow ? 'on' : ''}`} onClick={() => tool('player_screen', { map_id: map.id })}>Show this map</button>}
        </div>
        <label className="row tight small"><input type="checkbox" checked={ps.follow} onChange={(e) => tool('player_screen', { follow: e.target.checked })} />
          Follow the party</label>
        <label className="row tight small"><input type="checkbox" checked={ps.blank} onChange={(e) => tool('player_screen', { blank: e.target.checked })} />
          Hide everything (for a reveal)</label>
        <h4>Grid</h4>
        <label className="row tight small"><input type="checkbox" checked={!!grid.on} onChange={(e) => tool('update_map', { map_id: map!.id, grid_on: e.target.checked })} /> Show grid</label>
        {grid.on && <>
          <label className="small">Square size <input type="range" min={0.5} max={15} step={0.1} value={grid.size}
            onChange={(e) => tool('update_map', { map_id: map!.id, grid_size: Number(e.target.value) })} /> {Number(grid.size).toFixed(1)}%</label>
          <label className="small">Offset X <input type="range" min={0} max={grid.size} step={0.1} value={grid.dx ?? 0}
            onChange={(e) => tool('update_map', { map_id: map!.id, grid_dx: Number(e.target.value) })} /></label>
          <label className="small">Offset Y <input type="range" min={0} max={grid.size} step={0.1} value={grid.dy ?? 0}
            onChange={(e) => tool('update_map', { map_id: map!.id, grid_dy: Number(e.target.value) })} /></label>
          <label className="small">1 square = <input type="number" style={{ width: 60 }} value={grid.feet ?? 5}
            onChange={(e) => tool('update_map', { map_id: map!.id, grid_feet: Number(e.target.value) })} /> ft</label>
        </>}
        {sel && (
          <div className="pin-edit">
            <h4>Pin</h4>
            <input defaultValue={sel.label} key={sel.id + sel.label} placeholder="Label"
                   onBlur={(e) => e.target.value !== sel.label && tool('pin_map', { map_id: map!.id, pin_id: sel.id, label: e.target.value })}
                   onKeyDown={(e) => e.key === 'Enter' && (e.target as HTMLInputElement).blur()} />
            <select value={sel.kind} onChange={(e) => tool('pin_map', { map_id: map!.id, pin_id: sel.id, kind: e.target.value })}>
              {Object.keys(KINDS).map((k) => <option key={k}>{k}</option>)}</select>
            <input type="color" value={sel.color || KINDS[sel.kind]?.color || '#f2c14e'} onChange={(e) => tool('pin_map', { map_id: map!.id, pin_id: sel.id, color: e.target.value })} />
            <select value={sel.node_id ?? ''} onChange={(e) => tool('pin_map', { map_id: map!.id, pin_id: sel.id, node_id: e.target.value ? Number(e.target.value) : 0 })}>
              <option value="">— not linked —</option>
              {places.map((n) => <option key={n.id} value={n.id}>{n.title}</option>)}
            </select>
            <label className="row tight small"><input type="checkbox" checked={!!sel.revealed}
              onChange={(e) => tool('pin_map', { map_id: map!.id, pin_id: sel.id, revealed: e.target.checked })} /> Players know about it</label>
            <textarea rows={2} placeholder="Note" defaultValue={sel.note ?? ''} key={'n' + sel.id}
              onBlur={(e) => e.target.value !== (sel.note ?? '') && tool('pin_map', { map_id: map!.id, pin_id: sel.id, note: e.target.value })} />
            {sel.node_id ? <div className="small muted">{nodes.find((n) => n.id === sel.node_id)?.body.slice(0, 220)}</div> : null}
            <div className="row tight">
              {sel.node_id ? <button className="btn small on" onClick={() => tool('set_scene', { scene: String(sel.node_id) })}>We're here</button> : null}
              <button className="btn small ghost" onClick={() => { tool('remove_pin', { map_id: map!.id, pin_id: sel.id }); setSelPin(null); }}>Delete pin</button>
            </div>
          </div>
        )}
      </aside>
      <section className="map-stage" onWheel={(e) => setZoom((z) => Math.max(0.3, Math.min(6, z * (e.deltaY < 0 ? 1.12 : 0.89))))}
               onPointerMove={onMove} onPointerUp={onUp}>
        <div className="zoom">
          <button className="btn small" onClick={() => setZoom((z) => Math.min(6, z * 1.25))}>+</button>
          <button className="btn small" onClick={() => setZoom((z) => Math.max(0.3, z / 1.25))}>−</button>
          <button className="btn small ghost" onClick={() => { setZoom(1); setPan({ x: 0, y: 0 }); }}>fit</button>
          {party && <span className="small muted">🧭 {party.auto ? game.adventure?.scene_title : 'party marker'}</span>}
        </div>
        <div className="map-canvas" style={{ transform: `translate(${pan.x}px, ${pan.y}px) scale(${zoom})` }}>
          <div className={`map-wrap mode-${mode}`} ref={wrapRef} onPointerDown={onMapDown}>
            {map && <img key={imgKey} src={`/api/maps/${map.id}/image?v=${imgKey}`} alt={map.title} draggable={false}
                         onLoad={(e) => { const i = e.currentTarget; if (i.naturalWidth) setAspect(i.naturalHeight / i.naturalWidth); }} />}
            {grid.on && (
              <svg className="grid" viewBox={`0 0 100 ${100 * aspect}`} preserveAspectRatio="none">
                <defs>
                  <pattern id="sq" width={grid.size} height={grid.size} patternUnits="userSpaceOnUse"
                           x={grid.dx ?? 0} y={grid.dy ?? 0}>
                    <path d={`M ${grid.size} 0 L 0 0 0 ${grid.size}`} fill="none" stroke="#000" strokeOpacity="0.55" strokeWidth={0.12} />
                  </pattern>
                </defs>
                <rect width="100" height={100 * aspect} fill="url(#sq)" />
              </svg>
            )}
            {pins.map((p) => {
              const shown = !playersView || p.revealed || (p.node_id && visited.has(p.node_id));
              if (!shown) return null;
              const pos = drag?.id === p.id ? drag : p;
              const k = KINDS[p.kind] ?? KINDS.note;
              return (
                <div key={p.id} className={`pin ${selPin === p.id ? 'sel' : ''} ${p.node_id === scene ? 'here' : ''} ${p.revealed ? 'revealed' : ''}`}
                     style={{ left: `${pos.x}%`, top: `${pos.y}%`, ['--c' as any]: p.color || k.color }}
                     onPointerDown={(e) => { e.stopPropagation(); setSelPin(p.id); if (mode === 'select') { setDrag({ id: p.id, x: p.x, y: p.y }); (e.target as Element).setPointerCapture?.(e.pointerId); } }}
                     title={p.note || p.label}>
                  <span className="dot">{k.icon}</span><span className="pin-label">{p.label}</span>
                </div>
              );
            })}
            {party && <div className="party-marker" style={{ left: `${party.x}%`, top: `${party.y}%` }} title="The party is here">🧭</div>}
            {crop && <div className="crop-box" style={{ left: `${Math.min(crop.x0, crop.x1)}%`, top: `${Math.min(crop.y0, crop.y1)}%`,
              width: `${Math.abs(crop.x1 - crop.x0)}%`, height: `${Math.abs(crop.y1 - crop.y0)}%` }} />}
          </div>
        </div>
      </section>
    </div>
  );
}

const round = (n: number) => Math.round(n * 10) / 10;
