import { useEffect, useState } from 'react';
import { api, tool } from '../lib/api';
import { listInputDevices, micRegistry, recordClip } from '../lib/mic';
import { notify, setState, useStore } from '../lib/store';
import type { ChannelStatus, Person } from '../lib/types';
import { LevelMeter, useMics } from '../components/common';

const SECTIONS = [
  ['mics', 'Microphones'], ['people', 'People & voices'], ['vocab', 'Vocabulary'],
  ['providers', 'Speech, AI & cost'], ['privacy', 'Privacy & data'],
] as const;

export default function SettingsPanel() {
  const [sec, setSec] = useState<(typeof SECTIONS)[number][0]>('mics');
  return (
    <div className="settings">
      <nav className="subnav">
        {SECTIONS.map(([id, label]) => (
          <button key={id} className={sec === id ? 'active' : ''} onClick={() => setSec(id)}>{label}</button>
        ))}
      </nav>
      <div className="settings-body">
        {sec === 'mics' && <Mics />}
        {sec === 'people' && <People />}
        {sec === 'vocab' && <Vocab />}
        {sec === 'providers' && <Providers />}
        {sec === 'privacy' && <Privacy />}
      </div>
    </div>
  );
}

async function saveSettings(patch: Record<string, unknown>) {
  try {
    setState({ settings: await api.put('/api/settings', patch) });
  } catch (e) { notify((e as Error).message, 'error'); }
}

// ---------------------------------------------------------------------------------
/** Plain-language state of a phone or personal mic: is its speech reaching the transcript, and if not why. */
export function micDiagnosis(c: ChannelStatus | undefined, sttLabel: string): string {
  if (!c) return '';
  if (c.status === 'paused') return 'Listening is paused (top bar): nothing is transcribed until you resume.';
  if (c.status === 'unavailable') return `Speech-to-text can’t start: ${c.error || 'see Settings → Speech'}.`;
  if (c.status === 'retrying') return `Speech-to-text is reconnecting${c.error ? ` (${c.error})` : ''}.`;
  if ((c.lines ?? 0) > 0) return `Working: ${c.lines} line${c.lines === 1 ? '' : 's'} transcribed from this mic.`;
  if ((c.speech_s ?? 0) > 2) return `Speech is being transcribed (${Math.round(c.speech_s!)} s sent to ${sttLabel}); the first line can take up to half a minute.`;
  if ((c.peak ?? 0) < (c.gate ?? 0)) return `Too quiet so far: loudest ${(c.peak ?? 0).toFixed(3)}, needs ${(c.gate ?? 0).toFixed(3)}. Speak closer to the phone.`;
  return 'Waiting for someone to speak into it.';
}

function Mics() {
  const mics = useMics();
  const game = useStore((s) => s.game);
  const status = useStore((s) => s.status);
  const settings = useStore((s) => s.settings);
  const [devices, setDevices] = useState<MediaDeviceInfo[]>([]);
  const refresh = async () => { try { setDevices(await listInputDevices()); } catch { /* no permission yet */ } };
  useEffect(() => { refresh(); navigator.mediaDevices?.addEventListener?.('devicechange', refresh); }, []);
  const phones = status?.channels.filter((c) => c.kind === 'phone') ?? [];

  return (
    <div className="narrow">
      <h2>Microphones</h2>
      <p className="muted">The laptop mic or one room/conference mic is enough. Add more if you have them; each becomes a channel.
        Players can also join with their phone (People &amp; voices → Phone mic), which tells the copilot exactly who is talking.</p>
      {mics.map((m) => {
        const server = status?.channels.find((c) => c.id === `room:${m.cfg.id}`);
        return (
          <div key={m.cfg.id} className="mic-row">
            <input className="label" value={m.cfg.label} onChange={(e) => micRegistry.update(m.cfg.id, { label: e.target.value })} />
            <select value={m.cfg.deviceId} onChange={(e) => micRegistry.update(m.cfg.id, { deviceId: e.target.value })} onFocus={refresh}>
              <option value="">System default</option>
              {devices.map((d) => <option key={d.deviceId} value={d.deviceId}>{d.label || `Input ${d.deviceId.slice(0, 6)}`}</option>)}
            </select>
            <select value={m.cfg.personId ?? ''} title="A mic worn by or placed in front of one person: everything it hears is theirs"
                    onChange={(e) => micRegistry.update(m.cfg.id, { personId: e.target.value || undefined })}>
              <option value="">Whole table (match voices)</option>
              {Object.values(game?.people ?? {}).map((p) => <option key={p.id} value={p.id}>Only {p.name}</option>)}
            </select>
            <LevelMeter level={m.level} threshold={settings.silence_threshold} />
            <button className={`btn ${m.state === 'on' ? 'on' : ''}`} onClick={() => (m.state === 'on' ? m.stop() : m.start().then(refresh))}>
              {m.state === 'on' ? 'Stop' : m.state === 'starting' ? '…' : 'Test / start'}
            </button>
            <span className="muted small">{m.state === 'error' ? `⚠ ${m.error}` : server ? `STT: ${server.status}${server.error ? ` (${server.error})` : ''}` : ''}</span>
            {mics.length > 1 && <button className="x" onClick={() => micRegistry.remove(m.cfg.id)} aria-label="remove">×</button>}
          </div>
        );
      })}
      <button className="btn ghost" onClick={() => micRegistry.add(`Mic ${mics.length + 1}`, '')}>+ Add microphone</button>

      <h3>Silence gate</h3>
      <p className="muted small">Audio below the yellow line is never sent to speech-to-text (saves money and avoids
        transcribing room noise). Speak normally and set it just above the level the meter shows when nobody talks.</p>
      <div className="row">
        <input type="range" min={0.002} max={0.06} step={0.001} value={settings.silence_threshold ?? 0.012}
               onChange={(e) => setState((s) => ({ settings: { ...s.settings, silence_threshold: Number(e.target.value) } }))}
               onMouseUp={(e) => saveSettings({ silence_threshold: Number((e.target as HTMLInputElement).value) })}
               onKeyUp={(e) => saveSettings({ silence_threshold: Number((e.target as HTMLInputElement).value) })} />
        <span className="mono">{Number(settings.silence_threshold ?? 0).toFixed(3)}</span>
      </div>

      {phones.length > 0 && <>
        <h3>Phones connected</h3>
        {phones.map((p) => (
          <div key={p.id} className="mic-row"><span className="label">{p.label}</span><LevelMeter level={p.level} threshold={p.gate} />
            <span className="muted small">{p.status} · {micDiagnosis(p, status?.stt_label ?? 'speech-to-text')}</span></div>
        ))}
      </>}
    </div>
  );
}

// ---------------------------------------------------------------------------------
const ENROLL_PHRASE = 'The old chapel bell rang seven times as we crossed the bridge. I roll for initiative and draw my weapon, ready for whatever waits in the dark.';

function People() {
  const game = useStore((s) => s.game);
  const status = useStore((s) => s.status);
  const people = Object.values(game?.people ?? {});
  const [adding, setAdding] = useState(false);
  return (
    <div className="narrow">
      <h2>People at the table</h2>
      <p className="muted">Enrol each voice once (about 10 seconds). Speech from a phone mic is always attributed to its owner;
        on the shared room mic the copilot matches voices and leaves a line as an unnamed “Voice 1, 2…” rather than guess.</p>
      <ul className="muted small tips">
        <li><b>Enrol everyone from their own seat</b>, with the same mic you play with: distance and room echo change how a voice
          sounds, and matching is far better when enrolment sounds like the game.</li>
        <li><b>Correcting a line teaches it.</b> Every line you relabel becomes an extra sample of that person’s voice, recorded
          right there at the table; “all of Voice N” relabels a whole group at once.</li>
        <li>For anyone it keeps confusing, a <b>phone mic</b> is always exact.</li>
      </ul>
      {status && !status.voice.available && <div className="card warn">{status.voice.reason}. Phone mics and manual relabelling still work.</div>}
      {people.map((p) => <PersonRow key={p.id} p={p} samples={status?.voice.counts[p.id] ?? 0} />)}
      {adding ? <PersonForm onDone={() => setAdding(false)} /> : <button className="btn ghost" onClick={() => setAdding(true)}>+ Add person</button>}
    </div>
  );
}

function PersonForm({ p, onDone }: { p?: Person; onDone: () => void }) {
  const [f, setF] = useState({ name: p?.name ?? '', character_name: p?.character_name ?? '', role: p?.role ?? 'player', color: p?.color ?? '#8aa1ff' });
  return (
    <form className="person-form" onSubmit={async (e) => {
      e.preventDefault();
      if (!f.name.trim()) return;
      await tool('upsert_person', { ...(p ? { id: p.id } : {}), ...f });
      onDone();
    }}>
      <input placeholder="Name" value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} autoFocus />
      <input placeholder="Character" value={f.character_name} onChange={(e) => setF({ ...f, character_name: e.target.value })} />
      <select value={f.role} onChange={(e) => setF({ ...f, role: e.target.value as Person['role'] })}>
        <option value="player">Player</option><option value="dm">DM</option><option value="guest">Guest</option>
      </select>
      <input type="color" value={f.color} onChange={(e) => setF({ ...f, color: e.target.value })} />
      <button className="btn">Save</button>
      <button type="button" className="btn ghost" onClick={onDone}>Cancel</button>
    </form>
  );
}

function PersonRow({ p, samples }: { p: Person; samples: number }) {
  const [mode, setMode] = useState<'' | 'edit' | 'enroll' | 'phone'>('');
  return (
    <div className="person">
      {mode === 'edit' ? <PersonForm p={p} onDone={() => setMode('')} /> : (
        <div className="person-head">
          <span className="dot" style={{ background: p.color }} />
          <b>{p.name}</b>{p.character_name && <span className="muted"> plays {p.character_name}</span>}
          <span className="muted small"> · {p.role}</span>
          <span className={`pill ${samples ? 'ok' : ''}`}>{samples ? `voice enrolled (${samples})` : 'no voice yet'}</span>
          <span className="spacer" />
          <button className="btn ghost" onClick={() => setMode(mode === 'enroll' ? '' : 'enroll')}>Enrol voice</button>
          <button className="btn ghost" onClick={() => setMode(mode === 'phone' ? '' : 'phone')}>Phone mic</button>
          <button className="btn ghost" onClick={() => setMode('edit')}>Edit</button>
          <button className="x" title="Remove (undoable)" onClick={() => tool('remove_person', { person: p.id })}>×</button>
        </div>
      )}
      {mode === 'enroll' && <Enroll p={p} samples={samples} />}
      {mode === 'phone' && <PhoneLink p={p} />}
    </div>
  );
}

function Enroll({ p, samples }: { p: Person; samples: number }) {
  const mics = useMics();
  const [deviceId, setDeviceId] = useState(mics[0]?.cfg.deviceId ?? '');
  const [state, setStateL] = useState<'idle' | 'rec' | 'saving'>('idle');
  const [level, setLevel] = useState(0);
  const [left, setLeft] = useState(0);
  const SECONDS = 10;
  const phrase = `My name is ${p.name}${p.character_name ? ` and I play ${p.character_name}` : ''}. ${ENROLL_PHRASE}`;

  async function go() {
    setStateL('rec'); setLeft(SECONDS);
    const timer = setInterval(() => setLeft((n) => Math.max(0, n - 1)), 1000);
    try {
      const pcm = await recordClip(deviceId, SECONDS, setLevel);
      setStateL('saving');
      const r = await api.post<{ ok: boolean; message: string }>(`/api/people/${p.id}/enroll`, pcm);
      notify(r.message, r.ok ? 'info' : 'warn');
    } catch (e) { notify(`Recording failed: ${(e as Error).message}`, 'error'); }
    finally { clearInterval(timer); setStateL('idle'); setLevel(0); }
  }

  return (
    <div className="enroll">
      <p>Ask <b>{p.name}</b> to read this aloud at their normal seat, in their normal voice:</p>
      <blockquote>{phrase}</blockquote>
      <div className="row">
        <select value={deviceId} onChange={(e) => setDeviceId(e.target.value)}>
          {mics.map((m) => <option key={m.cfg.id} value={m.cfg.deviceId}>{m.cfg.label}</option>)}
        </select>
        <button className="btn" disabled={state !== 'idle'} onClick={go}>
          {state === 'rec' ? `Recording… ${left}s` : state === 'saving' ? 'Saving…' : samples ? 'Record another sample' : 'Record'}
        </button>
        <LevelMeter level={level} />
        {samples > 0 && <button className="btn ghost" onClick={() => api.del(`/api/people/${p.id}/voice`)}>Forget voice</button>}
      </div>
      <p className="muted small">Tip: a second sample recorded in character (“in a gruff voice”) helps when they do voices.</p>
    </div>
  );
}

function PhoneLink({ p }: { p: Person }) {
  type Link = { url: string; qr_svg: string; host: string; addresses: string[]; kinds?: Record<string, string>; firewall?: { on?: boolean; stealth?: boolean } };
  const phone = useStore((st) => st.status?.channels.find((c) => c.id === `phone:${p.id}`));
  const seen = useStore((st) => st.status?.phones_seen?.[p.id]);
  const stt = useStore((st) => st.status?.stt_label ?? 'speech-to-text');
  const [link, setLink] = useState<Link | null>(null);
  const [err, setErr] = useState('');
  const load = () => api.post<Link>(`/api/people/${p.id}/phone`).then(setLink).catch((e) => setErr(e.message));
  useEffect(() => { load(); }, [p.id]);  // eslint-disable-line react-hooks/exhaustive-deps
  if (err) return <div className="card warn">{err}</div>;
  if (!link) return <div className="muted">Creating link…</div>;
  return (
    <div className="phone-link">
      <div className="qr" dangerouslySetInnerHTML={{ __html: link.qr_svg }} />
      <div>
        <p><b>{p.name}</b> scans this with their phone camera (same Wi-Fi), taps <i>Start mic</i>, and keeps the page open.</p>
        <p className="muted small">The page uses a self-signed certificate so the phone may warn once: on iPhone tap “Show Details →
          visit this website”, on Android “Advanced → Proceed”. This link only accepts {p.name}’s audio and expires when you create a new one.</p>
        <code className="small">{link.url}</code>
        <div className={`phone-live ${phone ? 'on' : ''}`}>
          {phone ? <>● {p.name}’s phone is connected. <span className="muted">{micDiagnosis(phone, stt)}</span></>
            : seen !== undefined && seen < 600 ? <>◐ The phone reached this computer. Now tap <i>Start mic</i> on it and allow the microphone.</>
            : <>○ Waiting for {p.name}’s phone… (scan, open the page, tap Start mic)</>}
        </div>
        {!phone && link.firewall?.on && (
          <div className="card warn small">This Mac’s firewall is on{link.firewall.stealth ? ' in stealth mode' : ''}, which can silently block
            phones (they show a black screen). System Settings → Network → Firewall → Options: allow incoming connections for
            <b> python</b>{link.firewall.stealth ? ' and turn off stealth mode' : ''}, then quit and reopen DM Copilot.</div>
        )}
        {!phone && (seen === undefined || seen >= 600) && (
          <details className="phone-help">
            <summary>Phone shows a black or empty screen?</summary>
            <p>That means the phone can’t reach this computer (it keeps waiting for an answer). This line turns to
              “reached this computer” the moment it does. Check, in order:</p>
            <ol>
              <li>The phone is on the <b>same Wi-Fi</b> as this computer: not mobile data, not a guest network.</li>
              <li>The address in the link above starts the same way as this computer’s Wi-Fi address (usually <code>192.168.</code>).
                If not, pick another one from the list above and scan again.</li>
              <li><b>The Mac’s firewall:</b> System Settings → Network → Firewall. If it’s on, open <i>Options</i> and set
                <b>python</b> (or DM Copilot) to <i>Allow incoming connections</i>, and turn off <i>stealth mode</i>.
                Then quit DM Copilot and open it again.</li>
              <li>Some routers keep devices apart (“client isolation” / “AP isolation”). If the above is all fine, try a phone hotspot
                from another phone with both this computer and the player’s phone joined to it.</li>
            </ol>
          </details>
        )}
        {link.kinds?.[link.host] === 'vpn' && (
          <div className="card warn small">This link uses your VPN’s address, which phones on your Wi-Fi can’t reach (they show a black
            screen). Pick the Wi-Fi address below.</div>
        )}
        {link.addresses.length > 1 && (
          <label className="row tight small">Phone can’t connect? Try another address of this computer:
            <select value={link.host} onChange={async (e) => { await api.put('/api/settings', { phone_host: e.target.value }); load(); }}>
              {link.addresses.map((a) => <option key={a} value={a}>{a}{link.kinds?.[a] === 'wifi' ? ' (Wi-Fi / Ethernet)'
                : link.kinds?.[a] === 'vpn' ? ' (VPN: phones usually can’t reach this)' : ''}</option>)}
            </select>
          </label>
        )}
        <p className="muted small">Still nothing? The phone must be on the same Wi-Fi (not mobile data or a guest network), and
          the Mac’s firewall must allow DM Copilot (System Settings → Network → Firewall).</p>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------------
const CATS = ['person', 'npc', 'place', 'monster', 'spell', 'item', 'faction', 'correction', 'other'];

function Vocab() {
  const game = useStore((s) => s.game);
  const [text, setText] = useState('');
  const [cat, setCat] = useState('npc');
  const [heard, setHeard] = useState('');
  const [correct, setCorrect] = useState('');
  const vocab = Object.values(game?.vocab ?? {});
  return (
    <div className="narrow">
      <h2>Vocabulary</h2>
      <p className="muted">Names the speech recogniser should expect. Built from your people and characters, your corrections,
        and (from Phase 3) your adventure. Sent to the speech provider as a boost list.</p>
      <form className="row" onSubmit={async (e) => {
        e.preventDefault();
        const terms = text.split(',').map((t) => t.trim()).filter(Boolean);
        if (terms.length) await tool('add_vocab', { terms, category: cat });
        setText('');
      }}>
        <input value={text} onChange={(e) => setText(e.target.value)} placeholder="Add names, comma-separated…" />
        <select value={cat} onChange={(e) => setCat(e.target.value)}>{CATS.map((c) => <option key={c}>{c}</option>)}</select>
        <button className="btn">Add</button>
      </form>
      {CATS.map((c) => {
        const items = vocab.filter((v) => v.category === c);
        if (!items.length) return null;
        return (
          <div key={c} className="vocab-group">
            <h4>{c} <span className="muted small">({items.length})</span></h4>
            <div className="chips">
              {items.map((v) => (
                <span key={v.term} className="chip" title={`from ${v.source}`}>
                  {v.term}<button className="x" onClick={() => tool('remove_vocab', { term: v.term })} aria-label={`remove ${v.term}`}>×</button>
                </span>
              ))}
            </div>
          </div>
        );
      })}
      <h3>Auto-fixes</h3>
      <p className="muted small">When you correct a mis-heard name in the transcript, the copilot remembers it and fixes future lines.</p>
      {Object.entries(game?.replacements ?? {}).map(([h, c]) => (
        <div key={h} className="row small"><span className="mono">“{h}” → “{c}”</span>
          <button className="x" onClick={() => tool('remove_replacement', { heard: h })}>×</button></div>
      ))}
      <form className="row" onSubmit={async (e) => {
        e.preventDefault();
        if (heard.trim() && correct.trim()) await tool('add_replacement', { heard: heard.trim(), correct: correct.trim() });
        setHeard(''); setCorrect('');
      }}>
        <input value={heard} onChange={(e) => setHeard(e.target.value)} placeholder="Heard as (e.g. Strad)" />
        <input value={correct} onChange={(e) => setCorrect(e.target.value)} placeholder="Should be (e.g. Strahd)" />
        <button className="btn">Add</button>
      </form>
    </div>
  );
}

// ---------------------------------------------------------------------------------
function Providers() {
  const settings = useStore((s) => s.settings);
  const providers = useStore((s) => s.providers);
  const status = useStore((s) => s.status);
  const game = useStore((s) => s.game);
  const [costs, setCosts] = useState<{ session_usd: number; per_hour_usd: number; items: { kind: string; provider: string; usd: number; calls: number }[] } | null>(null);
  useEffect(() => { api.get<typeof costs>('/api/costs').then(setCosts); }, [status?.cost.session_usd]);
  const num = (k: string, v: string) => saveSettings({ [k]: Number(v) });

  return (
    <div className="narrow">
      <h2>Rules</h2>
      <div className="row">
        <label>Rules version for this campaign</label>
        <select value={game?.campaign.rules_version} onChange={(e) => tool('update_campaign', { rules_version: e.target.value })}>
          <option value="2014">2014 (5e)</option><option value="2024">2024 (5.5e)</option>
        </select>
      </div>
      <h2>Speech-to-text</h2>
      <div className="row">
        <label>Provider</label>
        <select value={settings.stt_provider} onChange={(e) => saveSettings({ stt_provider: e.target.value })}>
          {Object.entries(providers).map(([id, p]) => <option key={id} value={id}>{p.label}</option>)}
        </select>
        {status && !status.stt_ready && <span className="pill warn">Set DEEPGRAM_API_KEY in .env</span>}
        {settings.stt_provider === 'auto' && status && <span className="muted small">using {status.stt_label}</span>}
      </div>
      <p className="muted small">
        <b>Free:</b> local Whisper runs on this laptop and costs nothing; nothing leaves the laptop. It doesn't separate
        speakers by itself, so enrol everyone's voice (People &amp; voices) or use phone mics.
        <b> Paid:</b> Deepgram is more accurate on noisy tables and separates speakers; roughly $0.45 per hour of actual
        speech (silence is never sent), and new accounts usually get free credit. Change the price below if theirs differs.
      </p>
      {settings.stt_provider === 'deepgram' && (
        <div className="row"><label>Model</label>
          <select value={settings.stt_model} onChange={(e) => saveSettings({ stt_model: e.target.value })}>
            <option value="nova-3">nova-3 (best, keyterm boosting)</option><option value="nova-2">nova-2</option>
          </select></div>
      )}
      {settings.stt_provider === 'whisper' && (
        <div className="row"><label>Whisper model</label>
          <select value={settings.whisper_model} onChange={(e) => saveSettings({ whisper_model: e.target.value })}>
            {['tiny.en', 'base.en', 'small.en', 'medium.en', 'large-v3'].map((m) => <option key={m}>{m}</option>)}
          </select>
          <span className="muted small">Downloads on first use. small.en is a good laptop default; no speaker separation.</span></div>
      )}
      <div className="row"><label>Close the stream after silence (s)</label>
        <input type="number" min={5} max={300} value={settings.idle_close_s} onChange={(e) => num('idle_close_s', e.target.value)} /></div>

      <h2>Listener</h2>
      <div className="row"><label>Extract game events with</label>
        <select value={settings.listener_mode} onChange={(e) => saveSettings({ listener_mode: e.target.value })}>
          <option value="auto">Claude when available, offline rules otherwise</option>
          <option value="rules">Offline rules only (free, explicit phrasing)</option>
          <option value="off">Off (manual tracking only)</option>
        </select>
        {status?.listener?.last_error && <span className="pill warn" title={status.listener.last_error}>last call failed</span>}</div>
      <div className="row"><label>Apply automatically at confidence ≥</label>
        <input type="range" min={0.5} max={1} step={0.01} value={settings.auto_apply_confidence ?? 0.85}
               onChange={(e) => setState((s) => ({ settings: { ...s.settings, auto_apply_confidence: Number(e.target.value) } }))}
               onMouseUp={(e) => saveSettings({ auto_apply_confidence: Number((e.target as HTMLInputElement).value) })} />
        <span className="mono">{Number(settings.auto_apply_confidence ?? 0.85).toFixed(2)}</span>
        <span className="muted small">Below this, changes wait for one tap (“Apply?”). Set to 1.00 to approve everything yourself.</span></div>

      <h2>Pacing nudges</h2>
      <label className="row"><input type="checkbox" checked={!!settings.spotlight_nudges} onChange={(e) => saveSettings({ spotlight_nudges: e.target.checked })} />
        Gently point out quiet players and suggest breaks (off by default; shown only on the Live tab)</label>
      {settings.spotlight_nudges && <>
        <div className="row"><label>A player is “quiet” after (minutes)</label>
          <input type="number" min={5} max={120} value={settings.quiet_minutes} onChange={(e) => saveSettings({ quiet_minutes: Number(e.target.value) })} /></div>
        <div className="row"><label>Suggest a break every (minutes, 0 = never)</label>
          <input type="number" min={0} max={300} value={settings.break_every_minutes} onChange={(e) => saveSettings({ break_every_minutes: Number(e.target.value) })} /></div>
      </>}

      <h2>AI models</h2>
      <div className="row"><label>Live (fast)</label>
        <input value={settings.llm_live_model} onChange={(e) => setState((s) => ({ settings: { ...s.settings, llm_live_model: e.target.value } }))}
               onBlur={(e) => saveSettings({ llm_live_model: e.target.value })} />
        {status && !status.llm_ready && <span className="pill warn">Set ANTHROPIC_API_KEY in .env</span>}</div>
      <div className="row"><label>Heavy jobs (PDFs, recaps)</label>
        <input value={settings.llm_heavy_model} onChange={(e) => setState((s) => ({ settings: { ...s.settings, llm_heavy_model: e.target.value } }))}
               onBlur={(e) => saveSettings({ llm_heavy_model: e.target.value })} /></div>

      <h2>Cost</h2>
      <div className="row"><label>Spending cap per session ($)</label>
        <input type="number" min={0} step={0.5} value={settings.spend_cap_usd} onChange={(e) => num('spend_cap_usd', e.target.value)} />
        <span className="muted small">Listening pauses when reached.</span></div>
      <div className="row"><label>STT price ($/min)</label>
        <input type="number" min={0} step={0.0001} value={settings.stt_rate_per_min} onChange={(e) => num('stt_rate_per_min', e.target.value)} /></div>
      {costs && (
        <div className="cost-box">
          <div><b>${costs.session_usd.toFixed(3)}</b> this session · ~${costs.per_hour_usd.toFixed(2)}/hour</div>
          {costs.items.map((i) => <div key={i.kind + i.provider} className="muted small">{i.kind} · {i.provider}: ${i.usd.toFixed(4)} ({i.calls} entries)</div>)}
        </div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------------
function Privacy() {
  const settings = useStore((s) => s.settings);
  const [rows, setRows] = useState<{ what: string; goes_to: string; leaves_laptop: boolean }[]>([]);
  const [confirm, setConfirm] = useState(false);
  useEffect(() => { api.get<typeof rows>('/api/privacy').then(setRows); }, [settings.stt_provider, settings.keep_audio]);
  return (
    <div className="narrow">
      <h2>Where your data goes</h2>
      <table className="privacy">
        <tbody>
          {rows.map((r) => (
            <tr key={r.what}><td>{r.what}</td><td className={r.leaves_laptop ? 'warn' : 'ok'}>{r.leaves_laptop ? '↗ ' : '⌂ '}{r.goes_to}</td></tr>
          ))}
        </tbody>
      </table>
      <h3>Session audio</h3>
      <label className="row"><input type="checkbox" checked={!!settings.keep_audio} onChange={(e) => saveSettings({ keep_audio: e.target.checked })} />
        Keep raw audio on this laptop (for playback later). Off by default.</label>
      {confirm ? (
        <div className="row">
          <span>Delete all stored session audio? Transcripts are kept.</span>
          <button className="btn danger" onClick={async () => { const r = await api.del<{ files_removed: number }>('/api/audio'); notify(`Deleted ${r.files_removed} audio file(s)`); setConfirm(false); }}>Delete</button>
          <button className="btn ghost" onClick={() => setConfirm(false)}>Cancel</button>
        </div>
      ) : <button className="btn ghost" onClick={() => setConfirm(true)}>Delete session audio</button>}
      <h3>Backup</h3>
      <div className="row tight">
        <a className="btn ghost" href="/api/export">Export campaign (JSON)</a>
        <a className="btn ghost" href="/api/export.md">Export campaign notes (Markdown)</a>
      </div>
      <h3>Session</h3>
      <button className="btn ghost" onClick={async () => { await api.post('/api/session/end'); notify('Session ended. A new one has started.'); }}>End session and start the next</button>
    </div>
  );
}
