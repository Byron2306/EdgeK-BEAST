import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
const { PresenceController } = createRequire(import.meta.url)('../../ara_vita/static/presence.js');

const clip = (id, state, extra = {}) => ({ id, state, path: `${id}.mp4`, approved: true, weight: 1, cooldown_s: 0, ...extra });
function setup(opts = {}) {
  const timers = []; let now = 0;
  const timer = (fn, ms) => { const t = { fn, at: now + ms, dead: false }; timers.push(t); return t; };
  const clear = t => { if (t) t.dead = true; };
  const tick = ms => { now += ms; for (const t of timers.filter(x => !x.dead && x.at <= now)) { t.dead = true; t.fn(); } };
  const a = { dataset: {}, play() {}, pause() {} }; const b = { dataset: {}, play() {}, pause() {} };
  const registry = { fallback: clip('canonical-loop', 'resting'), clips: [clip('canonical-loop', 'resting'), clip('blink', 'blink')] };
  const c = new PresenceController(a, b, registry, { ...opts, now: () => now, setTimeout: timer, clearTimeout: clear, random: () => 0 });
  return { c, a, b, tick };
}

test('state changes select approved clips and fallback', () => { const { c, a, b } = setup(); c.setState('listening'); assert.equal((a.dataset.clipId || b.dataset.clipId), 'canonical-loop'); c.setState('bogus'); assert.equal(c.state, 'resting'); });
test('hidden controller does not schedule or show gestures', () => { const { c, a, b, tick } = setup(); c.setVisible(false); c.setState('resting'); tick(20000); assert.equal(a.dataset.clipId, undefined); assert.equal(b.dataset.clipId, undefined); });
test('reduced motion suppresses gesture timer', () => { const { c, a, b, tick } = setup({ reducedMotion: true }); c.setState('resting'); tick(20000); assert.equal(a.dataset.clipId || b.dataset.clipId, 'canonical-loop'); });
test('destroy pauses both layers', () => { let paused = 0; const a = { pause() { paused++; } }; const b = { pause() { paused++; } }; const c = new PresenceController(a, b, { fallback: clip('canonical-loop', 'resting'), clips: [] }); c.destroy(); assert.equal(paused, 2); });

test('incompatible boundaries hard-switch through canonical fallback', () => {
  const timers = []; let now = 0;
  const timer = (fn, ms) => { const t = { fn, at: now + ms, dead: false }; timers.push(t); return t; };
  const clear = t => { if (t) t.dead = true; };
  const a = { dataset: {}, play() {}, pause() {} }; const b = { dataset: {}, play() {}, pause() {} };
  const fallback = clip('canonical-loop', 'resting', { width: 10, height: 10, fps: 25, entry_signature: 'aaaa', exit_signature: 'bbbb' });
  const listening = clip('listening', 'listening', { width: 10, height: 10, fps: 25, entry_signature: 'cccc', exit_signature: 'dddd' });
  const c = new PresenceController(a, b, { fallback, clips: [fallback, listening] }, { now: () => now, setTimeout: timer, clearTimeout: clear });
  c.setState('resting'); c.setState('listening');
  const shown = a.dataset.clipId || b.dataset.clipId;
  assert.equal(shown, 'canonical-loop');
  assert.equal(a.dataset.transition || b.dataset.transition, 'hard');
});
