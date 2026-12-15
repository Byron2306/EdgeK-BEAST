import test from 'node:test';
import assert from 'node:assert/strict';
import { PresenceController } from '../../ara_vita/static/presence.js';

function video() {
  return { hidden: true, dataset: {}, paused: true, playCount: 0, pauseCount: 0,
    src: '', muted: false, removeAttribute(name) { if (name === 'src') this.src = ''; },
    play() { this.paused = false; this.playCount += 1; return Promise.resolve(); },
    pause() { this.paused = true; this.pauseCount += 1; } };
}

test('presence handoff pauses idle, plays explicit speaking once, and returns neutral', () => {
  const a = video(); const b = video();
  const registry = { fallback: { id: 'canonical-loop', state: 'resting', approved: true, path: '/asset/presence/canonical-loop' },
    clips: [
      { id: 'canonical-loop', state: 'resting', approved: true, path: '/asset/presence/canonical-loop', width: 1, height: 1, fps: 25, entry_signature: 'aa', exit_signature: 'aa', weight: 1 },
      { id: 'speaking-neutral', state: 'speaking', approved: true, path: '/asset/presence/speaking-neutral', width: 1, height: 1, fps: 25, entry_signature: 'aa', exit_signature: 'aa', weight: 1 },
    ] };
  const controller = new PresenceController(a, b, registry, { reducedMotion: true });
  controller.setState('resting');
  const idleVideo = controller.videos[controller.active];
  controller.setState('speaking');
  assert.equal(idleVideo.hidden, true);
  assert.equal(idleVideo.paused, true, 'idle media is paused while speaking takes over');
  const speakingVideo = controller.videos[controller.active];
  assert.equal(speakingVideo.dataset.clipId, 'speaking-neutral');
  const plays = speakingVideo.playCount;
  controller.setState('speaking');
  assert.equal(speakingVideo.playCount, plays, 'repeated phase updates do not replay speaking media');
  controller.setState('resting');
  assert.equal(controller.videos[controller.active].dataset.clipId, 'canonical-loop');
  controller.destroy();
});

test('speaking video is mirrored silently and restores presence on pause', () => {
  const a = video(); const b = video();
  const registry = { fallback: { id: 'canonical-loop', state: 'resting', approved: true, path: '/idle.mp4' }, clips: [] };
  const controller = new PresenceController(a, b, registry, { reducedMotion: true });
  controller.setState('resting');
  const source = video(); source.src = 'blob:speaking'; source.currentSrc = source.src;
  controller.mirrorSpeaking(source);
  const mirror = controller.videos[controller.active];
  assert.equal(mirror.src, source.src);
  assert.equal(mirror.muted, true);
  assert.equal(mirror.dataset.clipId, 'speaking-mirror');
  controller.stopSpeakingMirror(source);
  assert.equal(controller.currentClip.id, 'canonical-loop');
  assert.equal(mirror.src, '');
});
