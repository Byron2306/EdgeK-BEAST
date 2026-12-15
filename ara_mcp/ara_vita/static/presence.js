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
    this.currentClip = null;
    this.speakingMirror = null;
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

  _compatible(from, to) {
    if (!from || !to || from.id === to.id) return true;
    if (typeof this.registry.compatible === "function") {
      return !!this.registry.compatible(from, to, this.registry.compatibilityThreshold ?? 0);
    }
    if (["width", "height", "fps"].some(key => from[key] != null && to[key] != null && from[key] !== to[key])) return false;
    if (from.exit_signature == null || to.entry_signature == null) return true;
    return from.exit_signature === to.entry_signature;
  }

  _cancel() { if (this.timer !== null) { this.clearTimer(this.timer); this.timer = null; } this.generation += 1; }

  setState(name) {
    const allowed = ["resting", "listening", "thinking", "warm_reply", "speaking", "disconnected"];
    if (!allowed.includes(name)) name = "resting";
    if (name === this.state && this.currentClip) return this.state;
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
    const requested = clip;
    const compatible = this._compatible(this.currentClip, clip);
    if (!compatible && clip.id !== this.registry.fallback.id) clip = this.registry.fallback;
    const target = this.videos[this.active];
    this.active = 1 - this.active;
    const next = this.videos[this.active];
    if (!next) return;
    if (target && target !== next) { try { target.pause && target.pause(); } catch (_) {} }
    next.dataset.clipId = clip.id;
    next.dataset.transition = compatible && requested.id === clip.id ? "crossfade" : "hard";
    if (clip.path) next.src = clip.path;
    next.hidden = false;
    if (target && target !== next) target.hidden = true;
    try { const p = next.play && next.play(); if (p && p.catch) p.catch(() => {}); } catch (_) {}
    this.lastId = clip.id;
    this.currentClip = clip;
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
      if (gestures.length) {
        const total = gestures.reduce((n, item) => n + Math.max(0, Number(item.weight) || 1), 0) || gestures.length;
        let cursor = this.random() * total;
        let selected = gestures[gestures.length - 1];
        for (const item of gestures) { cursor -= Math.max(0, Number(item.weight) || 1); if (cursor <= 0) { selected = item; break; } }
        this._show(selected, generation);
      }
      else this._show(this._pick("resting"), generation);
    }, delay);
  }

  // Mirror an explicit MuseTalk video into the portrait layer while the
  // source player owns audio and controls. The mirror is always muted so the
  // dashboard cannot play Bella's audio twice.
  mirrorSpeaking(source) {
    if (!source || !this.visible) return;
    this._cancel();
    const target = this.videos[this.active];
    if (!target) return;
    for (const video of this.videos) {
      if (video !== target) { try { video.pause && video.pause(); } catch (_) {} video.hidden = true; }
    }
    target.pause?.();
    target.muted = true;
    target.loop = false;
    target.controls = false;
    target.src = source.currentSrc || source.src || "";
    target.dataset.clipId = "speaking-mirror";
    target.dataset.transition = "hard";
    target.hidden = false;
    this.speakingMirror = { source, target };
    try { const promise = target.play && target.play(); if (promise?.catch) promise.catch(() => {}); } catch (_) {}
  }

  stopSpeakingMirror(source) {
    if (!this.speakingMirror || (source && this.speakingMirror.source !== source)) return;
    const target = this.speakingMirror.target;
    this.speakingMirror = null;
    try { target.pause && target.pause(); } catch (_) {}
    target.removeAttribute?.("src");
    target.hidden = true;
    this.currentClip = null;
    this._cancel();
    if (this.visible) this._show(this._pick(this.state), this.generation);
  }

  destroy() { this.stopSpeakingMirror(); this._cancel(); for (const video of this.videos) { try { video.pause && video.pause(); } catch (_) {} } }
}

if (typeof module !== "undefined") module.exports = { PresenceController };
if (typeof window !== "undefined") window.PresenceController = PresenceController;
