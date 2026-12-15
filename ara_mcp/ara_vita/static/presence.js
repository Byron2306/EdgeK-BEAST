/* Generated using AppDeploy UI skill */
"use strict";

// Small, deterministic browser scheduler for silent presence clips.  It owns no
// media decoding; the two supplied video elements do that work.
class PresenceController {
  constructor(videoA, videoB, registry, options = {}) {
    this.videos = [videoA, videoB];
    this.registry = registry || { fallback: { id: "canonical-loop", state: "resting" }, clips: [] };
    this.state = "resting";
    this.visible = true;
    this.reducedMotion = !!options.reducedMotion;
    this.random = options.random || Math.random;
    this.now = options.now || (() => Date.now());
    this.setTimer = options.setTimeout || setTimeout;
    this.clearTimer = options.clearTimeout || clearTimeout;
    this.timer = null;
    this.generation = 0;
    this.lastId = null;
    this.lastAt = -Infinity;
    this.cooldowns = new Map();
    this.active = 0;
  }

  _clips(state) {
    const list = (this.registry.clips || []).filter(c => c.approved !== false && c.state === state);
    return list.length ? list : [this.registry.fallback];
  }

  _pick(state) {
    const candidates = this._clips(state).filter(c => c.id !== this.lastId || this._clips(state).length === 1)
      .filter(c => this.now() >= (this.cooldowns.get(c.id) || 0));
    const pool = candidates.length ? candidates : this._clips(state);
    const total = pool.reduce((n, c) => n + Math.max(0, Number(c.weight) || 1), 0) || pool.length;
    let cursor = this.random() * total;
    for (const clip of pool) { cursor -= Math.max(0, Number(clip.weight) || 1); if (cursor <= 0) return clip; }
    return pool[pool.length - 1];
  }

  _cancel() { if (this.timer !== null) { this.clearTimer(this.timer); this.timer = null; } this.generation += 1; }

  setState(name) {
    const allowed = ["resting", "listening", "thinking", "warm_reply", "speaking", "disconnected"];
    if (!allowed.includes(name)) name = "resting";
    this.state = name;
    this._cancel();
    if (this.visible) this._show(this._pick(name), this.generation);
    return this.state;
  }

  setVisible(value) {
    this.visible = !!value;
    this._cancel();
    if (this.visible) this._show(this._pick(this.state), this.generation);
  }

  setReducedMotion(value) {
    this.reducedMotion = !!value;
    this._cancel();
    if (this.visible) this._show(this._pick(this.state), this.generation);
  }

  _show(clip, generation) {
    if (!clip || generation !== this.generation || !this.visible) return;
    const target = this.videos[this.active];
    this.active = 1 - this.active;
    const next = this.videos[this.active];
    if (!next) return;
    next.dataset.clipId = clip.id;
    if (clip.path) next.src = clip.path;
    next.hidden = false;
    if (target && target !== next) target.hidden = true;
    try { const p = next.play && next.play(); if (p && p.catch) p.catch(() => {}); } catch (_) {}
    this.lastId = clip.id;
    this.lastAt = this.now();
    this.cooldowns.set(clip.id, this.now() + Math.max(0, Number(clip.cooldown_s) || 0) * 1000);
    if (!this.reducedMotion && this.state === "resting") this._scheduleGesture(generation);
  }

  _scheduleGesture(generation) {
    const delay = 3500 + Math.floor(this.random() * 6500);
    this.timer = this.setTimer(() => {
      this.timer = null;
      if (generation !== this.generation || !this.visible || this.state !== "resting") return;
      const gestures = (this.registry.clips || []).filter(c => c.approved !== false && ["blink", "glance_left", "glance_right", "head_tilt", "soft_smile", "mouth_relaxation"].includes(c.state));
      if (gestures.length) this._show(gestures[Math.floor(this.random() * gestures.length)], generation);
      else this._show(this._pick("resting"), generation);
    }, delay);
  }

  destroy() { this._cancel(); for (const video of this.videos) { try { video.pause && video.pause(); } catch (_) {} } }
}

if (typeof module !== "undefined") module.exports = { PresenceController };
if (typeof window !== "undefined") window.PresenceController = PresenceController;
