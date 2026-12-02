import { useEffect, useReducer, useRef, useState } from 'react';
import { tool } from '../lib/api';
import { micRegistry, type MicChannel } from '../lib/mic';
import { personLabel, useStore } from '../lib/store';
import type { ActionGroup, Line } from '../lib/types';

export function useMics(): MicChannel[] {
  const [, force] = useReducer((n: number) => n + 1, 0);
  useEffect(() => {
    const unsubs: (() => void)[] = [];
    const wire = () => {
      unsubs.splice(0).forEach((u) => u());
      micRegistry.list().forEach((m) => unsubs.push(m.on(force)));
      force();
    };
    wire();
    const off = micRegistry.on(wire);
    return () => { off(); unsubs.forEach((u) => u()); };
  }, []);
  return micRegistry.list();
}

export function LevelMeter({ level, threshold }: { level: number; threshold?: number }) {
  const pct = Math.min(100, Math.sqrt(level) * 180);
  return (
    <div className="meter" aria-label="input level">
      <div className="fill" style={{ width: `${pct}%` }} />
      {threshold !== undefined && <div className="threshold" style={{ left: `${Math.min(100, Math.sqrt(threshold) * 180)}%` }} />}
    </div>
  );
}

export function Speaker({ id, compact = false }: { id: string | null; compact?: boolean }) {
  const game = useStore((s) => s.game);
  const p = personLabel(game, id);
  return (
    <span className="speaker" style={{ color: p.color }}>
      {p.name}{p.char && !compact ? <span className="char"> · {p.char}</span> : null}
    </span>
  );
}

const SOURCE_LABEL: Record<string, string> = {
  channel: 'phone mic', voiceprint: 'voice match', learned: 'learned voice', typed: 'typed',
};

/** One transcript line: click text to edit, click speaker to relabel. */
export function TranscriptLine({ line, actions }: { line: Line; actions?: ActionGroup[] }) {
  const game = useStore((s) => s.game);
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(line.text);
  const [picking, setPicking] = useState(false);
  const [optimistic, setOptimistic] = useState<string | null>(null);
  const ref = useRef<HTMLTextAreaElement>(null);

  useEffect(() => { setOptimistic(null); }, [line.text]);
  useEffect(() => { if (editing) { ref.current?.focus(); ref.current?.select(); } }, [editing]);

  async function save() {
    setEditing(false);
    const t = draft.trim();
    if (!t || t === line.text) return;
    setOptimistic(t);
    const g = await tool('edit_line_text', { line_id: line.id, text: t });
    if (!g) setOptimistic(null);
  }

  async function relabel(person: string | null, scope: 'line' | 'voice') {
    setPicking(false);
    await tool('set_line_speaker', { line_id: line.id, person, scope });
  }

  const linked = actions?.filter((a) => a.source_line_ids.includes(line.id) && !a.undone && a.tool !== 'edit_line_text' && a.tool !== 'set_line_speaker');
  const time = new Date(line.ts).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', hour12: false });
  const src = line.speaker_edited ? 'set by you' : SOURCE_LABEL[line.speaker_source] ?? (line.speaker_id ? line.speaker_source : 'unidentified');

  return (
    <div className={`tline ${line.speaker_id ? '' : 'unknown'}`} data-line-id={line.id}>
      <span className="time muted">{time}</span>
      <span className="who">
        <button className="speaker-btn" onClick={() => setPicking((p) => !p)}
                title={`${src}${line.speaker_conf ? ` (${Math.round(line.speaker_conf * 100)}%)` : ''}${line.diar_label !== null ? ` · voice ${line.diar_label}` : ''} — click to change`}>
          {line.speaker_id || line.diar_label === null ? <Speaker id={line.speaker_id} compact />
            : <span className="speaker voice-tag">Voice {voiceNumber(line.diar_label)}</span>}
        </button>
        {picking && game && (
          <div className="picker" onMouseLeave={() => setPicking(false)}>
            {Object.values(game.people).map((p) => (
              <div key={p.id} className="pick-row">
                <button onClick={() => relabel(p.id, 'line')} style={{ color: p.color }}>{p.name}{p.character_name ? ` · ${p.character_name}` : ''}</button>
                {line.diar_label !== null && (
                  <button className="small muted" onClick={() => relabel(p.id, 'voice')}
                          title="Relabel every line in this voice, and remember it for the rest of the session">all of Voice {voiceNumber(line.diar_label)}</button>
                )}
              </div>
            ))}
            <div className="pick-row"><button className="muted" onClick={() => relabel(null, 'line')}>Unknown</button></div>
          </div>
        )}
      </span>
      {editing ? (
        <textarea ref={ref} className="edit" value={draft} rows={2}
                  onChange={(e) => setDraft(e.target.value)} onBlur={save}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); save(); }
                    if (e.key === 'Escape') { setEditing(false); setDraft(line.text); }
                  }} />
      ) : (
        <span className="text" onClick={() => { setDraft(optimistic ?? line.text); setEditing(true); }}
              title={line.edited || line.text !== line.raw_text ? `Heard: "${line.raw_text}"` : 'Click to correct'}>
          {optimistic ?? line.text}
          {(line.edited || line.text !== line.raw_text) && <span className="badge" title={`Heard: "${line.raw_text}"`}>{line.edited ? 'edited' : 'auto-fixed'}</span>}
          {linked?.map((a) => <span key={a.group_id} className="badge event" title={a.summaries.join('; ')}>⚡ {a.summaries[0] ?? a.tool}</span>)}
        </span>
      )}
    </div>
  );
}

export function InterimLines() {
  const interim = useStore((s) => s.interim);
  const now = Date.now();
  const live = Object.entries(interim).filter(([, v]) => v.text && now - v.at < 6000);
  if (!live.length) return null;
  return (
    <>
      {live.map(([ch, v]) => (
        <div key={ch} className="tline interim">
          <span className="time muted">…</span>
          <span className="who">{v.person_id ? <Speaker id={v.person_id} compact /> : <span className="muted">voice {v.diar_label ?? '?'}</span>}</span>
          <span className="text muted">{v.text}</span>
        </div>
      ))}
    </>
  );
}

export function useAutoScroll(dep: unknown) {
  const ref = useRef<HTMLDivElement>(null);
  const stick = useRef(true);
  useEffect(() => {
    const el = ref.current;
    if (el && stick.current) el.scrollTop = el.scrollHeight;
  }, [dep]);
  useEffect(() => {  // panels above it appear or grow: stay on the newest line
    const el = ref.current;
    if (!el || typeof ResizeObserver === 'undefined') return;
    const ro = new ResizeObserver(() => { if (stick.current) el.scrollTop = el.scrollHeight; });
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  const onScroll = () => {
    const el = ref.current;
    if (el) stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 60;
  };
  return { ref, onScroll };
}

export function ManualLineInput() {
  const game = useStore((s) => s.game);
  const [text, setText] = useState('');
  const [person, setPerson] = useState('dm');
  return (
    <form className="manual-line" onSubmit={async (e) => {
      e.preventDefault();
      if (!text.trim()) return;
      const { api } = await import('../lib/api');
      await api.post('/api/dev/say', { text: text.trim(), person: person || null, channel: 'typed' });
      setText('');
    }}>
      <select value={person} onChange={(e) => setPerson(e.target.value)} aria-label="speaker">
        {game && Object.values(game.people).map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
        <option value="">Unknown</option>
      </select>
      <input value={text} onChange={(e) => setText(e.target.value)} placeholder="Type a line (works with the mic off)…" />
    </form>
  );
}

/** Voice groups: the speech engine's own labels start at 0, the app's own (local engine) at 100. */
export function voiceNumber(label: number): number {
  return label >= 100 ? label - 99 : label + 1;
}
