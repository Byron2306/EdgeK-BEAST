const $ = (q) => document.querySelector(q);
let sessionId, audioPayload = null, imagePayload = null, activeStream = null, recorder = null;

function stopTracks() {
  if (activeStream) activeStream.getTracks().forEach((track) => track.stop());
  activeStream = null;
  $('#preview').hidden = true;
}

function append(role, text) {
  const row = document.createElement('article');
  row.className = role;
  row.textContent = text;
  $('#transcript').append(row);
  row.scrollIntoView({behavior: 'smooth'});
}

function toBase64(blob) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = reject;
    reader.onload = () => resolve(reader.result.split(',', 2)[1]);
    reader.readAsDataURL(blob);
  });
}

async function ensureSession() {
  if (!sessionId) sessionId = (await (await fetch('/api/session', {method: 'POST'})).json()).session_id;
}

$('#talk').addEventListener('click', async () => {
  if (recorder?.state === 'recording') { recorder.stop(); return; }
  activeStream = await navigator.mediaDevices.getUserMedia({audio: true});
  const chunks = [];
  recorder = new MediaRecorder(activeStream);
  recorder.ondataavailable = (event) => chunks.push(event.data);
  recorder.onstop = async () => {
    const blob = new Blob(chunks, {type: recorder.mimeType || 'audio/webm'});
    audioPayload = {base64: await toBase64(blob), mime: blob.type.split(';')[0], source: 'live_capture'};
    $('#talk').textContent = 'Voice captured';
    stopTracks();
  };
  recorder.start();
  $('#talk').textContent = 'Stop recording';
});

$('#camera').addEventListener('click', async () => {
  activeStream = await navigator.mediaDevices.getUserMedia({video: true});
  const video = $('#preview'); video.srcObject = activeStream; video.hidden = false; await video.play();
  const canvas = document.createElement('canvas'); canvas.width = video.videoWidth; canvas.height = video.videoHeight;
  canvas.getContext('2d').drawImage(video, 0, 0);
  const blob = await new Promise((resolve) => canvas.toBlob(resolve, 'image/jpeg', .9));
  imagePayload = {base64: await toBase64(blob), mime: 'image/jpeg', source: 'live_capture'};
  $('#camera').textContent = 'Snapshot captured';
  stopTracks();
});

$('#composer').addEventListener('submit', async (event) => {
  event.preventDefault(); await ensureSession();
  const text = $('#text').value.trim();
  if (!text && !audioPayload && !imagePayload) return;
  const turnId = ++latestTurn;
  resetPlayback();
  if ($("#speak").checked && $("#animate").checked) $("#play-state").textContent = "Preparing reply…";
  if (text) append('you', text);
  const response = await fetch('/api/turn', {method: 'POST', headers: {'content-type': 'application/json'}, body: JSON.stringify({
    session_id: sessionId, request_id: crypto.randomUUID(), text, audio: audioPayload, image: imagePayload,
    speak: $("#speak").checked, animate: $("#animate").checked, allow_appearance: $('#appearance').checked
  })});
  const result = await response.json();
  if (turnId === latestTurn) $("#play-state").textContent = "";
  if (!response.ok) append('error', `Runtime: ${result.error}`); else {
    append('ara', result.reply);
    if (result.speech?.base64 && result.speech?.mime && turnId === latestTurn) playReply(result);
    if (result.observation) append('evidence', `Current visual evidence: ${result.observation}`);
    if (result.appearance_job) { $('#render-card').hidden = false; $('#render-status').textContent = 'Candidate queued'; }
  }
  $('#text').value = ''; audioPayload = null; imagePayload = null;
  $('#talk').textContent = 'Push to talk'; $('#camera').textContent = 'Camera snapshot'; stopTracks();
});

window.addEventListener('pagehide', stopTracks);

const portrait = $('#ara-portrait');
const portraitState = $('#portrait-state');

function updatePortrait() {
  const ok = portrait.naturalWidth > 0;
  portrait.hidden = !ok;
  portraitState.textContent = ok
    ? 'Verified canonical portrait'
    : 'Verified portrait unavailable';
}

portrait.addEventListener('load', updatePortrait);
portrait.addEventListener('error', updatePortrait);
if (portrait.complete) updatePortrait();

async function refreshRuntimeHealth() {
  const status = $('#runtime-state');
  try {
    const response = await fetch('/health', {cache:'no-store'});
    const result = await response.json();
    const ok = response.ok && result.ok &&
      result.identity_usable && result.event_chain_usable;
    status.dataset.ok = String(Boolean(ok));
    status.textContent = ok
      ? 'Local runtime ready'
      : 'Runtime degraded: check service health';
  } catch {
    status.dataset.ok = 'false';
    status.textContent = 'Local runtime unavailable';
  }
}

refreshRuntimeHealth();

let latestTurn = 0;

function resetPlayback() {
  for (const player of [$('#speaking'), $('#voice')]) {
    player.onerror = player.onended = null;
    player.pause();
    player.hidden = true;
    player.removeAttribute('src');
    player.load();
  }
  portrait.style.display = '';
  $('#play-state').textContent = '';
}

function playReply(result) {
  const video = $('#speaking'), audio = $('#voice'), status = $('#play-state');
  const id = latestTurn;
  function play(player) {
    player.hidden = false;
    player.onended = resetPlayback;
    player.play().catch(() => {
      if (id === latestTurn && !player.hidden) status.textContent = 'Press play to hear Ara.';
    });
  }
  function speak() {
    if (id !== latestTurn || !audio.hidden) return;
    video.onerror = null;
    video.pause();
    video.hidden = true;
    portrait.style.display = '';
    if (result.animation_status) status.textContent = 'Animation unavailable · audio only';
    audio.src = `data:${result.speech.mime};base64,${result.speech.base64}`;
    play(audio);
  }
  if (!result.animation) return speak();
  portrait.style.display = 'none';
  video.onerror = speak;
  video.src = 'data:video/mp4;base64,' + result.animation;
  play(video);
}
