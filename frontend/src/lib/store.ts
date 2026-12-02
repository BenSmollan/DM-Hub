// Tiny global store (no dependency): server pushes over /ws/ui, components subscribe with useStore().
import { useSyncExternalStore } from 'react';
import type { ActionGroup, Bootstrap, Card, Combatant, GameState, Line, Notice, SessionInfo, Settings, Status } from './types';

export interface AppState {
  ready: boolean;
  connected: boolean;
  session: SessionInfo | null;
  game: GameState | null;
  lines: Line[];
  interim: Record<string, { text: string; diar_label: number | null; person_id: string | null; at: number }>;
  actions: ActionGroup[];
  settings: Settings;
  status: Status | null;
  providers: Bootstrap['providers'];
  notices: Notice[];
  cards: Card[];
}

let state: AppState = {
  ready: false, connected: false, session: null, game: null, lines: [], interim: {}, actions: [],
  settings: {}, status: null, providers: {}, notices: [], cards: [],
};
const listeners = new Set<() => void>();

export function getState() { return state; }
export function setState(patch: Partial<AppState> | ((s: AppState) => Partial<AppState>)) {
  state = { ...state, ...(typeof patch === 'function' ? patch(state) : patch) };
  listeners.forEach((l) => l());
}
export function useStore<T>(sel: (s: AppState) => T): T {
  return useSyncExternalStore((l) => { listeners.add(l); return () => listeners.delete(l); }, () => sel(state));
}

let noticeId = 1;
export function notify(text: string, level: Notice['level'] = 'info', groups?: string[]) {
  const n: Notice = { id: noticeId++, text, level, groups, ts: Date.now() };
  setState((s) => ({ notices: [...s.notices, n].slice(-6) }));
  if (level === 'info') setTimeout(() => dismissNotice(n.id), 8000);
}
export function dismissNotice(id: number) {
  setState((s) => ({ notices: s.notices.filter((n) => n.id !== id) }));
}

export function upsertLine(line: Line) {
  setState((s) => {
    const i = s.lines.findIndex((l) => l.id === line.id);
    if (i >= 0) { const lines = s.lines.slice(); lines[i] = line; return { lines }; }
    return { lines: [...s.lines, line].slice(-2000) };
  });
}

export function applyBootstrap(b: Bootstrap) {
  setState({
    ready: true, session: b.session, game: b.state, lines: b.lines, actions: b.actions,
    settings: b.settings, status: b.status, providers: b.providers, interim: {}, cards: b.cards ?? [],
  });
}

// --- helpers used across panels ---------------------------------------------------
export function personLabel(game: GameState | null, id: string | null | undefined): { name: string; char: string; color: string } {
  const p = id && game?.people[id];
  if (!p) return { name: 'Unknown', char: '', color: '#6b7280' };
  return { name: p.name, char: p.character_name, color: p.color };
}

/** Combatants in initiative order (ties: higher bonus first, then name). */
export function turnOrder(game: GameState | null): Combatant[] {
  if (!game) return [];
  return Object.values(game.combat.combatants).sort((a, b) =>
    (b.initiative ?? -99) - (a.initiative ?? -99) || b.init_bonus - a.init_bonus || a.name.localeCompare(b.name));
}

/** HP/conditions live on the party record for PCs and on the combatant for monsters. */
export function creature(game: GameState, id: string): { hp: number; max_hp: number; temp_hp: number; conditions: any[];
  concentration: { spell: string } | null; dead?: boolean; down: boolean } {
  const pc = game.party[id];
  if (pc) return { ...pc, down: pc.dead || pc.hp === 0 };
  const c = game.combat.combatants[id];
  return { hp: c?.hp ?? 0, max_hp: c?.max_hp ?? 1, temp_hp: c?.temp_hp ?? 0, conditions: c?.conditions ?? [],
    concentration: c?.concentration ?? null, down: !!c?.defeated };
}

// ---- jumping to a place in the adventure from anywhere (a travel suggestion, a card) ----
let pendingNode: number | null = null;
/** Open the Adventure tab on this entry. */
export function gotoNode(id: number) {
  pendingNode = id;
  window.dispatchEvent(new CustomEvent('dmc-goto', { detail: { tab: 'adventure', node: id } }));
}
/** The Adventure panel takes the entry it should show (once). */
export function takePendingNode(): number | null {
  const n = pendingNode;
  pendingNode = null;
  return n;
}
