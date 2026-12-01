const { chromium } = require('playwright');
const fs = require('fs');
// Usage: node e2e/speech_combat.cjs <demo dir from make_demo_audio.py>   (backend running on :8000)
const X = process.argv[2], B = 'http://127.0.0.1:8000';
const j = (u, o = {}) => fetch(B + u, { headers: { 'Content-Type': 'application/json' }, ...o }).then(r => r.json());
const sleep = (ms) => new Promise(r => setTimeout(r, ms));
(async () => {
  await j('/api/settings', { method: 'PUT', body: JSON.stringify({ stt_provider: 'whisper', whisper_model: 'base.en', listener_mode: 'rules' }) });
  for (const pid of ['dm', 'marcus', 'priya', 'sam']) {
    const r = await fetch(`${B}/api/people/${pid}/enroll`, { method: 'POST', body: fs.readFileSync(`${X}/enroll_${pid}.pcm`) }).then(r => r.json());
    console.log('· enrol', pid, r.message);
  }
  const browser = await chromium.launch({ args: ['--use-fake-ui-for-media-stream', '--use-fake-device-for-media-stream', `--use-file-for-fake-audio-capture=${X}/table.wav`] });
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, permissions: ['microphone'] });
  const page = await ctx.newPage();
  const errors = []; page.on('pageerror', e => errors.push(e.message));
  await page.goto(B); await page.waitForSelector('.strip');
  const t0 = Date.now();
  await page.keyboard.press('Alt+l');
  let shot = 0;
  while (Date.now() - t0 < 122000) {
    await sleep(5000);
    if ([30000, 60000, 95000].some(t => Date.now() - t0 > t && shot < [30000, 60000, 95000].indexOf(t) + 1)) {
      shot++; await page.screenshot({ path: `${X}/speech-${shot}.png` });
    }
  }
  await page.keyboard.press('Alt+l');
  await sleep(4000);
  await page.screenshot({ path: `${X}/speech-final.png` });
  const st = await j('/api/state');
  const people = st.people;
  for (const l of await j('/api/transcript')) console.log(`#${l.id} [${people[l.speaker_id]?.name ?? 'Unknown'} ${l.speaker_source}${l.speaker_conf ? ' ' + l.speaker_conf : ''}] ${l.text}`);
  console.log('\nACTIONS');
  for (const g of await j('/api/actions?limit=100')) if (g.actor === 'auto' && g.summaries.length) console.log(`  ${g.tool === 'suggest' ? 'SUGGEST' : 'AUTO   '} ${g.summaries.join('; ')}`);
  console.log('\nSTATE');
  for (const [cid, p] of Object.entries(st.party)) console.log(`  ${st.characters[cid].name}: ${p.hp}/${p.max_hp} conc=${p.concentration?.spell ?? '-'} conds=${p.conditions.map(c => c.name)} insp=${p.inspiration} slots=${JSON.stringify(p.slots_used)}`);
  for (const c of Object.values(st.combat.combatants)) console.log(`  ${c.name}: init ${c.initiative}${c.kind === 'monster' ? ` hp ${c.hp}/${c.max_hp}` : ''}`);
  console.log('  combat active', st.combat.active, 'round', st.combat.round, 'current', st.combat.current);
  console.log('  suggestions', Object.values(st.suggestions).map(s => s.preview));
  console.log('page errors:', errors.length ? errors : 'none');
  await browser.close();
})().catch(e => { console.error('FAILED', e); process.exit(1); });
