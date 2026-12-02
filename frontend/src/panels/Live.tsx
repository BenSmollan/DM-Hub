import { useState } from 'react';
import { KEY, tool } from '../lib/api';
import { creature, turnOrder, useStore } from '../lib/store';
import type { ActionGroup, GameState, Status } from '../lib/types';
import { InterimLines, ManualLineInput, TranscriptLine, useAutoScroll } from '../components/common';
import { PromptCard, RefCard, SuggestionCard, dismissCard } from '../components/play';
import { useRecap } from './Notes';
import ScenePanel from '../components/Scene';

const MAX_CARDS = 3;

/** The table screen: a compact strip, at most three cards, and a slim transcript. Nothing else. */
export default function LivePanel() {
  const lines = useStore((s) => s.lines);
  const actions = useStore((s) => s.actions);
  const status = useStore((s) => s.status);
  const game = useStore((s) => s.game)!;
  const cards = useStore((s) => s.cards);
  const interim = useStore((s) => s.interim);
  const [showAll, setShowAll] = useState(false);
  const recent = lines.slice(-14);
  const { ref, onScroll } = useAutoScroll(`${lines.length}:${JSON.stringify(interim).length}`);

  const recap = useRecap();
  const [recapHidden, setRecapHidden] = useState(() => { try { return localStorage.getItem('dmc.recapSeen') ?? ''; } catch { return ''; } });
  const items = buildCards(game, status, actions, cards);
  if (recap && !recap.none && (recap.recap || recap.offline) && String(recap.session_id) !== recapHidden && lines.length < 30) {
    items.unshift({ key: 'recap', node: (
      <div className="card recap-card"><div className="card-title">Where we left off (session {recap.number})
        <button className="x right" onClick={() => { try { localStorage.setItem('dmc.recapSeen', String(recap.session_id)); } catch { /* ignore */ } setRecapHidden(String(recap.session_id)); }}>×</button></div>
        <div className="card-body readaloud-small">{recap.recap || recap.offline}</div>
        {recap.left_off && <div className="small"><b>Left off:</b> {recap.left_off}</div>}</div>) });
  }
  const visible = showAll ? items : items.slice(0, MAX_CARDS);

  return (
    <div className="live">
      <Strip game={game} />
      <ScenePanel />
      <section className="cards">
        {items.length === 0 && <div className="card quiet">All quiet. Suggestions, rules answers and reminders appear here, never more than three.</div>}
        {visible.map((c) => <div key={c.key} className="card-slot">{c.node}</div>)}
        {items.length > MAX_CARDS && (
          <button className="link small more" onClick={() => setShowAll((v) => !v)}>
            {showAll ? 'Show fewer' : `+${items.length - MAX_CARDS} more`}
          </button>
        )}
      </section>
      <section className="slim-transcript" ref={ref} onScroll={onScroll}>
        {recent.length === 0 && <div className="empty">Start listening ({KEY.alt}L) or type a line below. The transcript appears here.</div>}
        {recent.map((l) => <TranscriptLine key={l.id} line={l} actions={actions} />)}
        <InterimLines />
      </section>
      <ManualLineInput />
    </div>
  );
}

function Strip({ game }: { game: GameState }) {
  const cb = game.combat;
  if (!cb.active) {
    return (
      <section className="strip">
        <span className="mode">Exploration</span>
        {!game.adventure?.active && game.location && <span>📍 {game.location}</span>}
        <span className="party-mini">
          {Object.values(game.characters).map((ch) => {
            const p = game.party[ch.id];
            return <span key={ch.id} className={`mini ${p.hp === 0 ? 'down' : p.hp / p.max_hp <= 0.25 ? 'low' : ''}`}>
              {ch.name.split(' ')[0]} {p.hp}/{p.max_hp}{p.concentration ? ' ◎' : ''}{p.inspiration ? ' ★' : ''}</span>;
          })}
        </span>
      </section>
    );
  }
  const order = turnOrder(game).filter((c) => c.initiative !== null);
  const i = order.findIndex((c) => c.id === cb.current);
  const next = order.slice(i + 1).concat(order.slice(0, Math.max(0, i))).filter((c) => !creature(game, c.id).down).slice(0, 3);
  const cur = cb.current ? cb.combatants[cb.current] : null;
  const missing = Object.values(cb.combatants).filter((c) => c.initiative === null).map((c) => c.name);
  return (
    <section className="strip combat-strip">
      <span className="mode combat">⚔ Round {cb.round}</span>
      {cur ? <>
        <span className="now"><b>{cur.name}</b> <span className="muted">{(() => { const r = creature(game, cur.id); return `${r.hp}/${r.max_hp}`; })()}</span></span>
        <span className="muted">then {next.map((c) => c.name).join(', ')}</span>
      </> : <span className="muted">{missing.length ? `Waiting for initiative: ${missing.join(', ')}` : 'Ready: say whose turn it is or press Next'}</span>}
      <span className="spacer" />
      <button className="btn on small" onClick={() => tool('next_turn')}>Next ▸</button>
    </section>
  );
}

interface Item { key: string; node: JSX.Element }

function buildCards(game: GameState, status: Status | null, actions: ActionGroup[], cards: ReturnType<typeof useStore<any>>): Item[] {
  const out: Item[] = [];
  const bad = status?.channels.find((c) => c.status === 'unavailable');
  if (bad) out.push({ key: 'stt', node: <div className="card warn"><div className="card-title">Speech-to-text is off</div>
    <div className="card-body">{bad.error}. Everything still works by hand: type lines, use the command bar.</div></div> });
  const retry = status?.channels.find((c) => c.status === 'retrying');
  if (retry) out.push({ key: 'retry', node: <div className="card warn"><div className="card-title">Reconnecting speech-to-text</div>
    <div className="card-body">Buffering {retry.backlog_s}s of audio; it will catch up automatically.</div></div> });
  // 1. reminders the rules require now (concentration, death saves, recharge)
  for (const p of Object.values(game.prompts)) out.push({ key: `p${p.id}`, node: <PromptCard p={p} /> });
  // 2. things the listener wasn't sure about
  for (const s of Object.values(game.suggestions).reverse()) out.push({ key: `s${s.id}`, node: <SuggestionCard s={s} /> });
  // 3. rules / spells / conditions surfaced from the conversation (last 3 minutes)
  const fresh = (cards as any[]).filter((c) => Date.now() / 1000 - c.ts < 180).reverse();
  for (const c of fresh) out.push({ key: `c${c.id}`, node: <RefCard card={c} compact onDismiss={() => dismissCard(c.id)} /> });
  // 4. recent automatic changes, each with Undo
  const cutoff = Date.now() - 45_000;
  actions.filter((a) => a.actor === 'auto' && a.tool !== 'suggest' && !a.undone && !a.is_undo && new Date(a.ts).getTime() > cutoff)
    .slice(-3).reverse().forEach((a) => out.push({ key: a.group_id, node: (
      <div className="card info auto"><div className="card-title">Applied automatically</div>
        <div className="card-body">{a.summaries.join('; ') || a.tool}</div>
        <button className="link" onClick={() => tool('undo', { group_id: a.group_id })}>Undo</button></div>) }));
  return out;
}
