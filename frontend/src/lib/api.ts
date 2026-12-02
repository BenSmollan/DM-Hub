import { applyBootstrap, getState, notify, setState, upsertLine } from './store';
import type { ActionGroup, Bootstrap, Line } from './types';

async function req<T>(method: string, url: string, body?: unknown): Promise<T> {
  const res = await fetch(url, {
    method,
    headers: body instanceof ArrayBuffer ? { 'Content-Type': 'application/octet-stream' } : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : body instanceof ArrayBuffer ? body : JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const err = typeof data.error === 'string' ? data.error : data.detail ?? JSON.stringify(data.error ?? data);
    throw new Error(err || res.statusText);
  }
  return data as T;
}

export const api = {
  get: <T,>(url: string) => req<T>('GET', url),
  post: <T,>(url: string, body?: unknown) => req<T>('POST', url, body ?? {}),
  put: <T,>(url: string, body: unknown) => req<T>('PUT', url, body),
  del: <T,>(url: string) => req<T>('DELETE', url),
};

/** Run a state-changing tool. Errors become a notice instead of crashing the table. */
export async function tool(name: string, params: Record<string, unknown> = {}): Promise<string | null> {
  try {
    const r = await api.post<{ group_id: string | null }>(`/api/tools/${name}`, params);
    return r.group_id;
  } catch (e) {
    notify(String((e as Error).message), 'error');
    return null;
  }
}

export async function refreshActions() {
  setState({ actions: await api.get<ActionGroup[]>('/api/actions?limit=50') });
}

export async function loadBootstrap() {
  applyBootstrap(await api.get<Bootstrap>('/api/bootstrap'));
}

// --- live connection -----------------------------------------------------------
let ws: WebSocket | null = null;
let retry = 0;

export function connectLive() {
  const proto = location.protocol === 'https:' ? 'wss' : 'ws';
  ws = new WebSocket(`${proto}://${location.host}/ws/ui`);
  ws.onopen = async () => {
    retry = 0;
    setState({ connected: true });
    try { await loadBootstrap(); } catch { /* next reconnect retries */ }
  };
  ws.onclose = () => {
    setState({ connected: false });
    setTimeout(connectLive, Math.min(500 * 2 ** retry++, 8000));
  };
  ws.onmessage = (ev) => {
    const { type, data } = JSON.parse(ev.data);
    switch (type) {
      case 'state': setState({ game: data }); break;
      case 'line': upsertLine(data as Line); break;
      case 'interim':
        setState((s) => ({ interim: { ...s.interim, [data.channel]: { ...data, at: Date.now() } } }));
        break;
      case 'action': {
        const g = data as ActionGroup;
        if (g.is_undo) { refreshActions(); break; }  // undo changes other groups' status
        setState((s) => ({ actions: [...s.actions.filter((a) => a.group_id !== g.group_id), g].slice(-50) }));
        break;
      }
      case 'status': setState({ status: data }); break;
      case 'settings': setState({ settings: data }); break;
      case 'voices': setState((s) => (s.status ? { status: { ...s.status, voice: data } } : {})); break;
      case 'notice': notify(data.text, data.level); break;
      case 'card': setState((s) => ({ cards: [...s.cards.filter((c) => c.id !== data.id), data].slice(-30) })); break;
      case 'cards': setState({ cards: data }); break;
      case 'reload': loadBootstrap(); break;
      case 'adventure': window.dispatchEvent(new CustomEvent('dmc-adventure', { detail: data })); break;
    }
  };
  setInterval(() => ws?.readyState === 1 && ws.send('ping'), 20000);
}

export function isTyping(): boolean {
  const el = document.activeElement as HTMLElement | null;
  return !!el && (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA' || el.tagName === 'SELECT' || el.isContentEditable);
}

export async function undo() {
  const g = await tool('undo');
  if (!g) notify('Nothing to undo');
}
export async function redo() {
  const g = await tool('redo');
  if (!g) notify('Nothing to redo');
}
export { getState };

/** Keyboard labels that match the machine: ⌘/⌥ on a Mac, Ctrl/Alt elsewhere. */
export const IS_MAC = typeof navigator !== 'undefined' && /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent);
export const KEY = { mod: IS_MAC ? '⌘' : 'Ctrl+', alt: IS_MAC ? '⌥' : 'Alt+', shift: IS_MAC ? '⇧' : 'Shift+' };
