import { useState } from 'react';
import { tool } from '../lib/api';
import { useStore } from '../lib/store';

export default function NotesPanel() {
  const notes = useStore((s) => s.game?.notes ?? []);
  const [text, setText] = useState('');
  const [kind, setKind] = useState('note');
  return (
    <div className="notes-panel narrow">
      <form className="row" onSubmit={async (e) => {
        e.preventDefault();
        if (!text.trim()) return;
        await tool('add_note', { text: text.trim(), kind });
        setText('');
      }}>
        <select value={kind} onChange={(e) => setKind(e.target.value)}>
          <option value="note">Note</option><option value="secret">Secret</option>
          <option value="todo">To-do</option><option value="hook">Plot hook</option>
        </select>
        <input value={text} onChange={(e) => setText(e.target.value)} placeholder="DM-only note… (or Ctrl+K → “note: …”)" />
        <button className="btn">Add</button>
      </form>
      <p className="muted small">Recaps, quest log, loot ledger and the loose-threads list arrive in Phase 6.</p>
      {[...notes].reverse().map((n) => (
        <div key={n.id} className={`note ${n.kind}`}>
          <span className="tag">{n.kind}</span> {n.text}
          <span className="muted small"> · {n.ts ? new Date(n.ts).toLocaleTimeString() : ''}</span>
        </div>
      ))}
    </div>
  );
}
