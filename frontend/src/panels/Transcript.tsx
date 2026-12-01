import { useEffect, useState } from 'react';
import { api } from '../lib/api';
import { useStore } from '../lib/store';
import type { Line } from '../lib/types';
import { InterimLines, ManualLineInput, TranscriptLine, useAutoScroll } from '../components/common';

export default function TranscriptPanel() {
  const lines = useStore((s) => s.lines);
  const actions = useStore((s) => s.actions);
  const [q, setQ] = useState('');
  const [results, setResults] = useState<Line[] | null>(null);
  const [showLog, setShowLog] = useState(false);
  const { ref, onScroll } = useAutoScroll(lines.length);

  useEffect(() => {
    if (!q.trim()) { setResults(null); return; }
    const t = setTimeout(async () => setResults(await api.get<Line[]>(`/api/transcript?limit=500&q=${encodeURIComponent(q)}`)), 200);
    return () => clearTimeout(t);
  }, [q]);

  // keep search results in sync with live edits
  const shown = (results ?? lines).map((l) => lines.find((x) => x.id === l.id) ?? l);

  return (
    <div className="transcript-panel">
      <div className="toolbar">
        <input className="search" placeholder="Search transcript or speaker…" value={q} onChange={(e) => setQ(e.target.value)} />
        <span className="muted small">{shown.length} lines · click text to correct · click a name to relabel</span>
        <button className="btn ghost" onClick={() => setShowLog((v) => !v)}>{showLog ? 'Hide' : 'Show'} action log</button>
      </div>
      <div className="transcript-body">
        <div className="lines" ref={ref} onScroll={onScroll}>
          {shown.map((l) => <TranscriptLine key={l.id} line={l} actions={actions} />)}
          {!results && <InterimLines />}
          {shown.length === 0 && <div className="empty">{q ? 'No matches.' : 'No transcript yet this session.'}</div>}
        </div>
        {showLog && <ActionLog />}
      </div>
      <ManualLineInput />
    </div>
  );
}

function ActionLog() {
  const actions = useStore((s) => s.actions);
  return (
    <aside className="action-log">
      <h3>Action log</h3>
      {[...actions].reverse().filter((a) => a.summaries.length).map((a) => (
        <div key={a.group_id} className={`action ${a.undone ? 'undone' : ''}`}>
          <span className="muted small">{new Date(a.ts).toLocaleTimeString()} · {a.actor}</span>
          <div>{a.summaries.join('; ')}</div>
        </div>
      ))}
    </aside>
  );
}
