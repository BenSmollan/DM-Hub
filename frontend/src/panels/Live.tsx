import { tool } from '../lib/api';
import { useStore } from '../lib/store';
import type { ActionGroup, Status } from '../lib/types';
import { InterimLines, ManualLineInput, TranscriptLine, useAutoScroll } from '../components/common';

/** The table screen: a compact strip, at most three cards, and a slim transcript. Nothing else. */
export default function LivePanel() {
  const lines = useStore((s) => s.lines);
  const actions = useStore((s) => s.actions);
  const status = useStore((s) => s.status);
  const interim = useStore((s) => s.interim);
  const recent = lines.slice(-14);
  const { ref, onScroll } = useAutoScroll(`${lines.length}:${JSON.stringify(interim).length}`);

  const cards = buildCards(status, actions);

  return (
    <div className="live">
      <section className="strip">
        <span className="mode">Exploration</span>
        <span className="muted">Combat tracker, party and rules cards arrive in Phase 2.</span>
      </section>
      <section className="cards">
        {cards.length === 0 && <div className="card quiet">All quiet. Suggestions appear here: never more than three.</div>}
        {cards.slice(0, 3).map((c) => (
          <div key={c.key} className={`card ${c.tone}`}>
            <div className="card-title">{c.title}</div>
            <div className="card-body">{c.body}</div>
            {c.undo && <button className="link" onClick={() => tool('undo', { group_id: c.undo })}>Undo</button>}
          </div>
        ))}
      </section>
      <section className="slim-transcript" ref={ref} onScroll={onScroll}>
        {recent.length === 0 && <div className="empty">Start listening (Alt+L) or type a line below. The transcript appears here.</div>}
        {recent.map((l) => <TranscriptLine key={l.id} line={l} actions={actions} />)}
        <InterimLines />
      </section>
      <ManualLineInput />
    </div>
  );
}

interface Card { key: string; title: string; body: string; tone: string; undo?: string }

function buildCards(status: Status | null, actions: ActionGroup[]): Card[] {
  const cards: Card[] = [];
  const bad = status?.channels.find((c) => c.status === 'unavailable');
  if (bad) cards.push({ key: 'stt', title: 'Speech-to-text is off', tone: 'warn',
    body: `${bad.error}. Everything still works by hand: type lines, use the command bar.` });
  const retry = status?.channels.find((c) => c.status === 'retrying');
  if (retry) cards.push({ key: 'retry', title: 'Reconnecting speech-to-text', tone: 'warn',
    body: `Buffering ${retry.backlog_s}s of audio; it will catch up automatically.` });
  // recent automatic changes (dismissible log entries with Undo)
  const cutoff = Date.now() - 60_000;
  actions.filter((a) => a.actor !== 'dm' && !a.undone && !a.is_undo && a.undoable && new Date(a.ts).getTime() > cutoff)
    .slice(-2).forEach((a) => cards.push({ key: a.group_id, title: a.actor === 'auto' ? 'Applied automatically' : 'Done',
      body: a.summaries.join('; ') || a.tool, tone: 'info', undo: a.group_id }));
  return cards;
}
