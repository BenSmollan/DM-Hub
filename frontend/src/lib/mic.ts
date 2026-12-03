// Browser microphone capture → 16 kHz PCM16 → backend WebSocket.
// Audio is buffered locally (up to 2 min) if the backend connection drops, then flushed.

export interface MicConfig { id: string; label: string; deviceId: string; personId?: string }

type Listener = () => void;
const MAX_BUFFER_CHUNKS = 1200; // 1200 × 100 ms = 2 min

export async function openCapture(deviceId: string, onChunk: (pcm: ArrayBuffer, rms: number) => void) {
  const stream = await navigator.mediaDevices.getUserMedia({
    audio: {
      deviceId: deviceId ? { exact: deviceId } : undefined,
      // Room mics: browser echo cancellation / noise suppression tend to eat distant voices.
      echoCancellation: false, noiseSuppression: false, autoGainControl: true, channelCount: 1,
    },
  });
  let ctx: AudioContext;
  try { ctx = new AudioContext({ sampleRate: 16000 }); } catch { ctx = new AudioContext(); }
  await ctx.audioWorklet.addModule('/api/worklet.js');
  let src: MediaStreamAudioSourceNode;
  try { src = ctx.createMediaStreamSource(stream); } catch {
    // Firefox can't connect a mic to a context with a different rate; resample in the worklet instead.
    await ctx.close();
    ctx = new AudioContext();
    await ctx.audioWorklet.addModule('/api/worklet.js');
    src = ctx.createMediaStreamSource(stream);
  }
  const node = new AudioWorkletNode(ctx, 'pcm16-downsampler');
  node.port.onmessage = ({ data }) => onChunk(data.pcm, data.rms);
  src.connect(node);
  return {
    stop: () => { stream.getTracks().forEach((t) => t.stop()); ctx.close(); },
  };
}

export class MicChannel {
  level = 0;
  state: 'off' | 'starting' | 'on' | 'error' = 'off';
  error = '';
  private capture: { stop: () => void } | null = null;
  private ws: WebSocket | null = null;
  private buffer: ArrayBuffer[] = [];
  private retry = 0;
  private listeners = new Set<Listener>();
  private lastEmit = 0;

  constructor(public cfg: MicConfig) {}

  on(l: Listener) { this.listeners.add(l); return () => { this.listeners.delete(l); }; }
  private emit(force = false) {
    const now = performance.now();
    if (!force && now - this.lastEmit < 80) return;
    this.lastEmit = now;
    this.listeners.forEach((l) => l());
  }

  async start() {
    if (this.state === 'on' || this.state === 'starting') return;
    this.state = 'starting'; this.error = ''; this.emit(true);
    try {
      this.capture = await openCapture(this.cfg.deviceId, (pcm, rms) => {
        this.level = rms;
        if (this.ws?.readyState === WebSocket.OPEN) {
          while (this.buffer.length) this.ws.send(this.buffer.shift()!);
          this.ws.send(pcm);
        } else {
          this.buffer.push(pcm);
          if (this.buffer.length > MAX_BUFFER_CHUNKS) this.buffer.shift();
        }
        this.emit();
      });
      this.connect();
      this.state = 'on';
    } catch (e) {
      this.state = 'error';
      this.error = (e as Error).message || String(e);
    }
    this.emit(true);
  }

  private connect() {
    const proto = location.protocol === 'https:' ? 'wss' : 'ws';
    const q = new URLSearchParams({ channel: this.cfg.id, label: this.cfg.label, ...(this.cfg.personId ? { person: this.cfg.personId } : {}) });
    const ws = new WebSocket(`${proto}://${location.host}/ws/audio?${q}`);
    ws.binaryType = 'arraybuffer';
    ws.onopen = () => { this.retry = 0; };
    ws.onclose = () => {
      if (this.ws !== ws || this.state !== 'on') return;
      setTimeout(() => this.state === 'on' && this.connect(), Math.min(500 * 2 ** this.retry++, 8000));
    };
    this.ws = ws;
  }

  stop() {
    this.state = 'off';
    this.capture?.stop(); this.capture = null;
    const ws = this.ws; this.ws = null; ws?.close();
    this.buffer = []; this.level = 0;
    this.emit(true);
  }

  get buffered() { return this.buffer.length / 10; }
}

// --- registry of the DM's local mics (persisted in localStorage) -----------------
const KEY = 'dmc.mics';
const mics = new Map<string, MicChannel>();
const regListeners = new Set<Listener>();

function save() {
  try { localStorage.setItem(KEY, JSON.stringify([...mics.values()].map((m) => m.cfg))); } catch { /* private mode */ }
}
function changed() { save(); regListeners.forEach((l) => l()); }

export const micRegistry = {
  load() {
    let cfgs: MicConfig[] = [];
    try { cfgs = JSON.parse(localStorage.getItem(KEY) || '[]'); } catch { /* ignore */ }
    if (!cfgs.length) cfgs = [{ id: 'laptop', label: 'Laptop mic', deviceId: '' }];
    cfgs.forEach((c) => mics.set(c.id, new MicChannel(c)));
  },
  list: () => [...mics.values()],
  add(label: string, deviceId: string) {
    const id = `mic${Date.now().toString(36)}`;
    mics.set(id, new MicChannel({ id, label, deviceId }));
    changed();
  },
  update(id: string, patch: Partial<MicConfig>) {
    const m = mics.get(id); if (!m) return;
    const wasOn = m.state === 'on';
    if (wasOn && ((patch.deviceId !== undefined && patch.deviceId !== m.cfg.deviceId)
                  || (patch.personId !== undefined && patch.personId !== m.cfg.personId))) m.stop();   // reconnect with the new owner
    m.cfg = { ...m.cfg, ...patch };
    if (wasOn && m.state === 'off') m.start();
    changed();
  },
  remove(id: string) { mics.get(id)?.stop(); mics.delete(id); changed(); },
  startAll() { mics.forEach((m) => m.start()); },
  stopAll() { mics.forEach((m) => m.stop()); },
  anyOn: () => [...mics.values()].some((m) => m.state === 'on'),
  on(l: Listener) { regListeners.add(l); return () => { regListeners.delete(l); }; },
};

export async function listInputDevices(): Promise<MediaDeviceInfo[]> {
  const all = await navigator.mediaDevices.enumerateDevices();
  return all.filter((d) => d.kind === 'audioinput');
}

/** Record a fixed-length clip (voice enrollment). Returns 16 kHz PCM16. */
export async function recordClip(deviceId: string, seconds: number, onLevel: (rms: number) => void): Promise<ArrayBuffer> {
  const chunks: ArrayBuffer[] = [];
  const cap = await openCapture(deviceId, (pcm, rms) => { chunks.push(pcm); onLevel(rms); });
  await new Promise((r) => setTimeout(r, seconds * 1000));
  cap.stop();
  const total = chunks.reduce((n, c) => n + c.byteLength, 0);
  const out = new Uint8Array(total);
  let off = 0;
  for (const c of chunks) { out.set(new Uint8Array(c), off); off += c.byteLength; }
  return out.buffer;
}
