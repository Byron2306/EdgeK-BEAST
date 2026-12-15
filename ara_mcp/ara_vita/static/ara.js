"use strict";

const element = (id) => document.getElementById(id);
const unlock = element("unlock");
const tokenField = element("token");
const dialogue = element("dialogue");
const timeline = element("timeline");
const composer = element("composer");
const input = element("message");
const attachment = element("attachment");
const send = element("send");
const idle = element("idle");
const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
const rows = new Map();
const spoken = new Set();
const labels = {
  queued: "Turn queued",
  validating: "Checking attachment",
  listening: "Listening",
  seeing: "Seeing",
  listening_and_seeing: "Listening and seeing",
  integrating: "Integrating observations",
  remembering: "Remembering",
  thinking: "Thinking",
  synthesizing: "Preparing Ara’s voice",
  rendering: "Preparing speaking video",
};
const stageLabels = {
  media_validation: "Media validation",
  media_decode: "Media decoding",
  hearing_cpu: "Acoustic analysis",
  hearing_asr: "Speech recognition",
  sight_selection: "Frame selection",
  sight_semantic: "Scene understanding",
  sight_depth: "Depth",
  sight_attention: "Visual attention",
  sight_fusion: "Visual integration",
};
const errors = {
  TOKEN_REQUIRED: "Enter the dashboard access token.",
  TURN_IN_PROGRESS: "Ara is still working on a turn.",
  REQUEST_ID_CONFLICT: "This submission ID already belongs to a different turn.",
  MEDIA_TOO_LARGE: "This attachment exceeds the upload limit.",
  REQUEST_TOO_LARGE: "This attachment exceeds the upload limit.",
  MEDIA_DURATION_EXCEEDED: "Audio and video must be 12 seconds or shorter.",
  MIME_MAGIC_MISMATCH: "This file does not match its reported format.",
  UNSUPPORTED_MEDIA_TYPE: "Choose a supported image, audio, or video file.",
  UNSUPPORTED_MEDIA_CODEC: "This audio or video uses an unsupported codec.",
  CORRUPT_MEDIA: "Ara could not read this media file.",
  IMAGE_DIMENSIONS_EXCEEDED: "This image’s dimensions exceed the upload limit.",
  EMPTY_MEDIA: "The attachment is empty.",
  TURN_FAILED: "Ara could not complete this turn.",
};
const extensions = {
  jpg: "image/jpeg", jpeg: "image/jpeg", png: "image/png", webp: "image/webp",
  wav: "audio/wav", mp3: "audio/mpeg", ogg: "audio/ogg", webm: "video/webm", mp4: "video/mp4",
};
const supported = new Set([...Object.values(extensions), "audio/webm"]);
let token = sessionStorage.getItem("ara-vita-token") || "";
let pending = null;
let messageRevision = 0;
let retryDraft = null;
let busy = false;
let connected = false;
let submitting = false;
let pollTimer;
let idleRequested = false;
let activePlayback;
let presenceController;
let presenceLoaded = false;

async function loadPresence() {
  try {
    const response = await authorized("/api/presence");
    const registry = await response.json();
    if (typeof window.PresenceController !== "function") return;
    presenceController?.destroy();
    presenceController = new window.PresenceController(element("presence-a"), element("presence-b"), registry, {
      reducedMotion: reducedMotion.matches,
    });
    presenceLoaded = true;
    presenceController.setState("resting");
  } catch (_) {
    presenceLoaded = false;
  }
}

function presenceState(phase) {
  if (["validating", "listening", "seeing", "listening_and_seeing"].includes(phase)) return "listening";
  if (["integrating", "remembering", "thinking"].includes(phase)) return "thinking";
  if (["synthesizing", "rendering"].includes(phase)) return "speaking";
  if (phase === "complete") return "warm_reply";
  if (phase === "failed") return "disconnected";
  return "resting";
}

function updateText(node, value) {
  if (node.textContent !== value) node.textContent = value;
}

function notice(id, value) {
  const node = element(id);
  updateText(node, value);
  node.hidden = !value;
}

function problem(error) {
  return errors[error.message] || "The local dashboard request failed.";
}

async function authorized(path, options = {}) {
  const result = await fetch(path, {
    cache: "no-store",
    ...options,
    headers: {Authorization: "Bearer " + token, ...options.headers},
  });
  if (!result.ok) {
    const {error} = await result.json().catch(() => ({}));
    const failure = new Error(error || "REQUEST_FAILED");
    failure.status = result.status;
    throw failure;
  }
  return result;
}

function updateSend() {
  updateText(send, retryDraft ? "Retry previous turn" : "Send");
  send.disabled = !connected || submitting || (!retryDraft && (busy || !(input.value.trim() || pending)));
}

function removeAttachment() {
  if (pending) URL.revokeObjectURL(pending.url);
  pending = null;
  attachment.value = "";
  element("preview-media").replaceChildren();
  element("preview").hidden = true;
  updateSend();
}

function preview(file) {
  removeAttachment();
  notice("composer-error", "");
  if (!file) return;
  const extension = file.name.split(".").at(-1)?.toLowerCase();
  const detected = file.type === "audio/x-wav" ? "audio/wav" : file.type;
  const mime = supported.has(detected) ? detected : extensions[extension];
  if (!mime) {
    notice("composer-error", "Choose JPEG, PNG, WebP, WAV, MP3, Ogg, WebM, or MP4.");
    return;
  }
  const kind = mime.split("/")[0];
  const limit = (kind === "image" ? 12 : 16) * 1024 * 1024;
  if (!file.size || file.size > limit) {
    notice("composer-error", file.size ? errors.MEDIA_TOO_LARGE : errors.EMPTY_MEDIA);
    return;
  }
  const url = URL.createObjectURL(file.slice(0, file.size, mime));
  pending = {file, mime, url};
  const media = document.createElement(kind === "image" ? "img" : kind);
  if (kind === "image") {
    media.alt = "Selected image preview";
  } else {
    media.controls = true;
    media.preload = "metadata";
    media.setAttribute("aria-label", "Selected " + kind + " preview");
  }
  media.src = url;
  element("preview-media").replaceChildren(media);
  updateText(element("preview-name"), file.name);
  element("preview").hidden = false;
  updateSend();
}

function encode(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.addEventListener("load", () => resolve(reader.result.split(",", 2)[1]), {once: true});
    reader.addEventListener("error", reject, {once: true});
    reader.readAsDataURL(file);
  });
}

function makeRow() {
  const group = document.createElement("article");
  group.className = "turn";
  const heading = document.createElement("h2");
  heading.textContent = "Ara";
  const prompt = document.createElement("p");
  prompt.className = "prompt";
  const reply = document.createElement("p");
  const note = document.createElement("p");
  note.className = "note";
  const media = document.createElement("div");
  media.className = "reply-media";
  group.append(heading, prompt, reply, note, media);
  timeline.append(group);
  return {group, heading, prompt, reply, note, media, playback: new Map()};
}

function removePlayback(row, kind) {
  const item = row.playback.get(kind);
  if (!item) return;
  item.node.remove();
  item.controls?.pause();
  if (item.blob) URL.revokeObjectURL(item.blob);
  row.playback.delete(kind);
}

async function installPlayer(row, item, kind, play) {
  if (item.loading || item.controls) return;
  item.loading = true;
  let blob;
  try {
    const response = await authorized(item.path);
    blob = await response.blob();
  } catch (error) {
    notice("composer-error", problem(error));
  } finally {
    item.loading = false;
  }
  if (!blob || row.playback.get(kind) !== item) return;
  const player = document.createElement(kind);
  player.controls = true;
  player.preload = "metadata";
  player.setAttribute("aria-label", kind === "audio" ? "Ara’s spoken reply" : "Ara’s speaking video");
  if (kind === "video") player.playsInline = true;
  item.blob = URL.createObjectURL(blob);
  player.src = item.blob;
  player.addEventListener("play", () => {
    if (activePlayback !== player) activePlayback?.pause();
    activePlayback = player;
    idle.pause();
    if (kind === "video") presenceController?.mirrorSpeaking(player);
  });
  player.addEventListener("ended", () => {
    if (kind === "video") presenceController?.stopSpeakingMirror(player);
    resumeIdle();
  });
  player.addEventListener("pause", () => {
    if (kind === "video") presenceController?.stopSpeakingMirror(player);
    if (activePlayback === player) resumeIdle();
  });
  item.node.replaceWith(player);
  item.node = player;
  item.controls = player;
  if (play) player.play().catch(() => {});
}

function showPlayback(row, kind, path, autoplay = false) {
  const existing = row.playback.get(kind);
  if (existing?.path === path) return;
  removePlayback(row, kind);
  if (!path) return;
  const node = document.createElement("button");
  node.className = "secondary";
  node.type = "button";
  node.textContent = kind === "audio" ? "Play audio" : "Play video";
  const item = {node, path};
  node.addEventListener("click", () => installPlayer(row, item, kind, true));
  row.playback.set(kind, item);
  row.media.append(node);
  if (autoplay) installPlayer(row, item, kind, true);
}

function showTurns(turns) {
  const current = new Set(turns.map((turn) => turn.id));
  for (const [id, row] of rows) {
    if (current.has(id)) continue;
    removePlayback(row, "audio");
    removePlayback(row, "video");
    row.group.remove();
    rows.delete(id);
    spoken.delete(id);
  }
  for (const turn of turns) {
    if (!turn.reply && !turn.error) continue;
    const row = rows.get(turn.id) || makeRow();
    rows.set(turn.id, row);
    updateText(row.heading, turn.reply ? "Ara" : "Turn failed");
    updateText(row.prompt, [turn.text, turn.attachment ? "Attached " + turn.attachment : ""].filter(Boolean).join(" · "));
    updateText(row.reply, turn.reply);
    const degradation = turn.degraded.map((name) => name.replaceAll("_", " ")).join(", ");
    updateText(row.note, turn.error ? (errors[turn.error] || errors.TURN_FAILED)
      : degradation ? "Degraded · " + degradation : "");
    showPlayback(row, "audio", turn.audio, spoken.has(turn.id));
    showPlayback(row, "video", turn.video);
  }
}

function resumeIdle() {
  if (!idle.hidden && !reducedMotion.matches && (!activePlayback || activePlayback.paused || activePlayback.ended)) {
    idle.play().catch(() => {});
  }
}

async function showIdle(path) {
  if (!path || idleRequested) return;
  idleRequested = true;
  try {
    const response = await authorized(path);
    const blob = await response.blob();
    if (token) {
      idle.src = URL.createObjectURL(blob);
      idle.hidden = false;
      resumeIdle();
    }
  } catch {
    idleRequested = false;
  }
}

function display(snapshot) {
  busy = Boolean(snapshot.active);
  const current = snapshot.turns.find((turn) => turn.id === snapshot.active);
  const continuity = {
    shared: "Memory shared with Telegram",
    unlinked: "Telegram continuity unavailable",
    unavailable: "Memory status unavailable",
  };
  updateText(element("continuity"), continuity[snapshot.continuity] || "Local dashboard");
  updateText(element("phase"), labels[current?.phase] || "Available");
  if (presenceLoaded) presenceController.setState(presenceState(current?.phase));
  notice("stages", current?.stages.map((name) => stageLabels[name] || name).join(" · ") || "");
  showTurns(snapshot.turns);
  showIdle(snapshot.idle);
  updateSend();
}

function lock() {
  token = "";
  connected = false;
  sessionStorage.removeItem("ara-vita-token");
  unlock.hidden = false;
  dialogue.hidden = true;
  showTurns([]);
  spoken.clear();
  if (idle.src.startsWith("blob:")) URL.revokeObjectURL(idle.src);
  idle.pause();
  idle.removeAttribute("src");
  idle.hidden = true;
  idleRequested = false;
  presenceController?.setState("disconnected");
  updateText(element("continuity"), "Local dashboard");
  updateText(element("phase"), "Locked");
  notice("stages", "");
  tokenField.focus();
}

async function poll() {
  window.clearTimeout(pollTimer);
  if (!token) return;
  try {
    const snapshot = await (await authorized("/api/state")).json();
    const firstConnection = unlock.hidden === false;
    connected = true;
    sessionStorage.setItem("ara-vita-token", token);
    unlock.hidden = true;
    dialogue.hidden = false;
    notice("unlock-error", "");
    display(snapshot);
    if (!presenceLoaded) loadPresence();
    if (firstConnection) input.focus();
  } catch (error) {
    if (error.message === "TOKEN_REQUIRED" || !unlock.hidden) {
      lock();
      notice("unlock-error", problem(error));
    } else {
      connected = false;
      updateText(element("phase"), "Disconnected");
      notice("stages", "");
      updateSend();
    }
  }
  if (token) pollTimer = window.setTimeout(poll, busy ? 650 : 1500);
}

unlock.addEventListener("submit", (event) => {
  event.preventDefault();
  token = tokenField.value.trim();
  tokenField.value = "";
  poll();
});
input.addEventListener("input", () => {
  messageRevision += 1;
  updateSend();
});
attachment.addEventListener("change", () => preview(attachment.files[0]));
element("remove").addEventListener("click", () => {
  removeAttachment();
  attachment.focus();
});
reducedMotion.addEventListener("change", () => {
  if (reducedMotion.matches) idle.pause();
  else resumeIdle();
  presenceController?.setReducedMotion(reducedMotion.matches);
});
composer.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (send.disabled) return;
  notice("composer-error", "");
  const draft = retryDraft || {
    id: crypto.randomUUID().replaceAll("-", ""),
    text: input.value.trim(),
    revision: messageRevision,
    attachment: pending,
  };
  submitting = true;
  updateSend();
  let posted = false;
  try {
    const payload = {request_id: draft.id, text: draft.text};
    const selected = draft.attachment;
    if (selected) payload.attachments = [{mime: selected.mime, base64: await encode(selected.file)}];
    posted = true;
    const response = await authorized("/api/turn", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify(payload),
    });
    const turn = await response.json();
    if (turn.id !== draft.id) throw new Error("REQUEST_FAILED");
    spoken.add(turn.id);
    busy = true;
    retryDraft = null;
    if (messageRevision === draft.revision) input.value = "";
    if (selected && pending === selected) removeAttachment();
    updateText(element("phase"), labels.queued);
    if (connected) poll();
  } catch (error) {
    const uncertain = posted && (!error.status || error.status >= 500);
    const retryBlocked = retryDraft && ["TURN_IN_PROGRESS", "TOKEN_REQUIRED"].includes(error.message);
    retryDraft = uncertain || retryBlocked ? draft : null;
    notice("composer-error", uncertain
      ? "The dashboard did not confirm this turn. Retry to submit the same message and attachment."
      : problem(error));
  } finally {
    submitting = false;
    updateSend();
  }
});
if (token) poll();
