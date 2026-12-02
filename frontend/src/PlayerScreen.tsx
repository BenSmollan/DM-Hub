import { useEffect, useMemo, useState } from 'react';
import { connectLive } from './lib/api';
import { creature, turnOrder, useStore } from './lib/store';
import type { GameState } from './lib/types';

/** For the TV or a second monitor facing the players: the map with only what they know, whose turn it is,
 *  and how the party is doing. Monsters show how hurt they look, never numbers. Read-only. */
export default function PlayerScreen() {
  const game = useStore((s) => s.game);
  const connected = useStore((s) => s.connected);
  useEffect(() => { connectLive(); document.title = 'DM Copilot · Player screen'; }, []);
  if (!game) return <div className="ps ps-wait"><Sigil /><span>Waiting for the DM…</span></div>;
  const ps = game.player_screen ?? { map: null, follow: true, blank: false };
  if (ps.blank) return <div className="ps ps-wait"><Sigil /></div>;
  return (
    <div className="ps">
      <PlayerMap game={game} />
      <aside className="ps-side">
        <header className="ps-head">
          <span className="ps-campaign">{game.campaign.name}</span>
          {game.adventure?.scene_title && <span className="ps-place">{cleanTitle(game.adventure.scene_title)}</span>}
        </header>
        {game.combat.active ? <Turns game={game} /> : <Party game={game} />}
        {!connected && <div className="ps-offline">reconnecting…</div>}
      </aside>
    </div>
  );
}

function cleanTitle(t: string) { return t.replace(/^(?:(?:area|room)\s+)?[A-Z]?\d{1,3}[a-z]?[.:)]\s*/i, ''); }

function PlayerMap({ game }: { game: GameState }) {
  const ps = game.player_screen ?? { map: null, follow: true, blank: false };
  const scene = game.adventure?.scene;
  const visited = new Set(game.adventure?.visited ?? []);
  const mapId = useMemo(() => {
    const maps = game.maps ?? {};
    if (ps.follow && scene) {
      const here = Object.entries(maps).find(([, m]) => Object.values(m.pins ?? {}).some((p: any) => p.node_id === scene));
      if (here) return here[0];
    }
    return ps.map;
  }, [ps.follow, ps.map, scene, game.maps]);
  const [ar, setAr] = useState(0.7);          // image height / width, to size the frame to the screen
  if (!mapId) return <div className="ps-map ps-nomap"><Sigil /></div>;
  const ms = game.maps?.[mapId];
  const pins = Object.values(ms?.pins ?? {}).filter((p: any) => p.revealed || (p.node_id && visited.has(p.node_id))) as any[];
  const herePin = pins.find((p) => scene && p.node_id === scene);
  const party = herePin ? { x: herePin.x, y: herePin.y } : ms?.party;
  return (
    <div className="ps-map">
      <div className="ps-map-frame" style={{ ['--ar' as any]: ar }}>
        <img src={`/api/maps/${mapId}/image?v=${ms?.image ?? ''}`} alt=""
             onLoad={(e) => { const i = e.currentTarget; if (i.naturalWidth) setAr(i.naturalHeight / i.naturalWidth); }} />
        {pins.map((p) => (
          <div key={p.id} className={`ps-pin ${p.node_id === scene ? 'here' : ''}`} style={{ left: `${p.x}%`, top: `${p.y}%` }}>
            <span className="ps-dot" /><span className="lbl">{cleanTitle(p.label)}</span>
          </div>
        ))}
        {party && <div className="ps-party" style={{ left: `${party.x}%`, top: `${party.y}%` }}>🧭</div>}
      </div>
    </div>
  );
}

const LOOK: [number, string][] = [[1, 'unhurt'], [0.5, 'hurt'], [0.25, 'bloodied'], [0.0001, 'near death']];
function looks(hp: number, max: number) {
  if (hp <= 0) return 'down';
  const r = hp / Math.max(1, max);
  return (LOOK.find(([t]) => r >= t) ?? LOOK[LOOK.length - 1])[1];
}

function Turns({ game }: { game: GameState }) {
  const order = turnOrder(game).filter((c) => !c.defeated);
  return (
    <section className="ps-turns">
      <div className="ps-round">Round {game.combat.round}</div>
      {order.map((c) => {
        const r = creature(game, c.id);
        const pc = c.kind === 'pc';
        return (
          <div key={c.id} className={`ps-turn ${game.combat.current === c.id ? 'now' : ''} ${pc ? 'pc' : 'foe'} ${r.down ? 'down' : ''}`}>
            <span className="nm">{c.name}{c.initiative === null && <span className="rolling"> rolling…</span>}</span>
            {pc ? <HpBar hp={r.hp} max={r.max_hp} /> : <span className={`look l-${looks(r.hp, r.max_hp).replace(' ', '-')}`}>{looks(r.hp, r.max_hp)}</span>}
            {r.conditions.length > 0 && <span className="conds">{r.conditions.map((x: any) => x.name).join(', ')}</span>}
          </div>
        );
      })}
    </section>
  );
}

function Party({ game }: { game: GameState }) {
  return (
    <section className="ps-party-list">
      {Object.values(game.characters).map((ch) => {
        const p = game.party[ch.id];
        return (
          <div key={ch.id} className={`ps-pc ${p.hp === 0 ? 'down' : ''}`}>
            <span className="nm">{ch.name}</span>
            <HpBar hp={p.hp} max={p.max_hp} />
            {p.conditions.length > 0 && <span className="conds">{p.conditions.map((x: any) => x.name).join(', ')}</span>}
          </div>
        );
      })}
    </section>
  );
}

function HpBar({ hp, max }: { hp: number; max: number }) {
  const r = Math.max(0, Math.min(1, hp / Math.max(1, max)));
  return <span className={`ps-hp ${r <= 0 ? 'down' : r <= 0.25 ? 'low' : r <= 0.5 ? 'mid' : ''}`}>
    <span className="fill" style={{ width: `${r * 100}%` }} /><span className="v">{hp}/{max}</span></span>;
}

function Sigil() {
  return (
    <svg className="ps-sigil" width="96" height="96" viewBox="0 0 48 48" fill="none" stroke="currentColor" strokeWidth="1.2" strokeLinejoin="round" aria-hidden>
      <path d="M24 3 42 13.5v21L24 45 6 34.5v-21Z" />
      <path d="M24 3 15.5 18h17Z M15.5 18 6 13.5 M32.5 18 42 13.5 M15.5 18 24 33l8.5-15 M24 33v12 M15.5 18 6 34.5 M32.5 18 42 34.5 M24 33 6 34.5 M24 33l18 1.5" opacity=".7" />
    </svg>
  );
}
