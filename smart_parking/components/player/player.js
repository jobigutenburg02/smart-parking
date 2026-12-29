// Plays the original video and draws inference results at the current playback
// time. Python owns all results; this file only displays them and reports what
// the viewer does.
const $ = id => document.getElementById(id);
const video = $('video'), stage = $('stage'), overlay = $('overlay'), track = $('track');
const COLORS = { IDLE: '#f2f5f7', READING: '#ffa800', LOCKED: '#5bcb6b', zone: '#0aa8ff' };
const MAX_GAP = 0.75;               // longest gap between results to draw across
const MAX_HOLD = 0.25;              // how long a result may stay up with none after it
const MAX_HEIGHT = 560;
const RUNNING = ['starting', 'running', 'waiting'];

let args = null, loadedUrl = null, runId = null;
let frames = [], crops = {}, events = new Map(), ack = 0;
let reached = new Set(), played = [], lastTime = null;
let commands = [], commandId = 0, lastSent = 0, urgent = false;
let bus = null, busName = null, lastLive = '', toastId = null, toastUntil = 0;
let barrier = 0, lastPaint = performance.now();
let playRefused = false;                    // the browser declined the last Play
let draft = null, vehicleKey = '';        // zone being edited; last drawn vehicle list

// Streamlit messages ---------------------------------------------------------
function post(type, extra = {}) {
  window.parent.postMessage({ isStreamlitMessage: true, type, ...extra }, '*');
}
function resize() {
  post('streamlit:setFrameHeight', { height: Math.ceil(document.body.getBoundingClientRect().height) + 2 });
}
function send() {
  urgent = false;
  lastSent = performance.now();
  post('streamlit:setComponentValue', { dataType: 'json', value: {
    run_id: runId, time: video.currentTime || 0, playing: isPlaying(), rate: video.playbackRate,
    ack, commands, reached: [...reached], sent_at: Date.now(), playback: playbackRate,
  } });
}
function command(type, extra = {}) {
  // Above everything already handled, even if this computer's clock was set back.
  commandId = Math.max(commandId + 1, Date.now(), ((args && args.command_ack) || 0) + 1);
  commands.push({ id: commandId, type, ...extra });
  urgent = true;
}
const isPlaying = () => !video.paused && !video.ended && video.readyState > 2;
const active = () => args && args.run && RUNNING.includes(args.run.state);

function schedule() {
  const waited = performance.now() - lastSent;
  const pending = commands.length || reached.size;
  if (urgent && waited > 60) send();
  else if (pending && waited > 1200) send();                    // repeat until Python confirms
  // Page updates compete with model loading, so ask rarely until it is done.
  else if (active() && waited > (args.run.state === 'starting' ? 2000 : isPlaying() ? 400 : 900)) send();
}

// Results --------------------------------------------------------------------
function receive(next) {
  const first = !args;
  const pendingLayout = commands.some(c => c.type === 'layout' && c.id > next.command_ack) && args ? args.layout : null;
  args = next;
  if (pendingLayout) args.layout = pendingLayout;    // do not flash the old zone while saving
  if (args.run_id !== runId) {
    runId = args.run_id;
    frames = []; crops = {}; events = new Map(); ack = 0; vehicleKey = '';
    reached = new Set(); played = []; lastTime = null;
  }
  const fresh = (args.frames || []).filter(f => f.n > ack);
  if (fresh.length) {
    const outOfOrder = frames.length && fresh[0].time < frames[frames.length - 1].time;
    frames.push(...fresh);
    if (outOfOrder) frames.sort((a, b) => a.time - b.time);
  }
  Object.assign(crops, args.crops || {});
  for (const e of args.events || []) events.set(e.id, e);
  ack = Math.max(ack, args.sequence || 0);
  commands = commands.filter(c => c.id > args.command_ack);
  for (const id of args.applied || []) reached.delete(id);

  if (first || args.video_url !== loadedUrl) {
    loadedUrl = args.video_url;
    played = []; lastTime = null; lastLive = '';
    if (loadedUrl) video.src = loadedUrl; else video.removeAttribute('src');
    video.load();
    const w = args.video_width || 16, h = args.video_height || 9;
    stage.style.aspectRatio = `${w} / ${h}`;
    stage.style.width = `min(100%, ${Math.round(MAX_HEIGHT * w / h)}px)`;
    stopEditing();
    message(loadedUrl ? '' : 'Choose a clip or upload a video below to begin.');
  }
  connect(args.channel);
  if (args.toast && args.toast.id !== toastId) {
    toastId = args.toast.id;
    if (!first) {
      toastUntil = performance.now() + 3500;
      $('toast').textContent = args.toast.text;
      $('toast').className = args.toast.level;
    }
  }
  refreshControls();
  resize();
}
function message(text, error = false) {
  $('message').textContent = text;
  $('message').className = error ? 'error' : '';
}

function resultAt(time) {
  let lo = 0, hi = frames.length;
  while (lo < hi) { const mid = (lo + hi) >> 1; if (frames[mid].time <= time + 0.02) lo = mid + 1; else hi = mid; }
  const now = frames[lo - 1], next = frames[lo];
  if (!now) return null;
  if (!next || next.time - now.time > MAX_GAP) return time - now.time <= MAX_HOLD ? now.boxes : null;
  const f = Math.min(1, Math.max(0, (time - now.time) / (next.time - now.time)));
  return now.boxes.map(b => {
    const to = next.boxes.find(n => n.track === b.track);
    return to ? { ...b, box: b.box.map((v, i) => v + (to.box[i] - v) * f) } : b;
  });
}

// An event counts once its moment was actually played, even if its result
// arrived a little later. Seeking past an event does not trigger it.
function addPlayed(from, to) {
  const spans = [];
  for (const [a, b] of played) {
    if (b < from - 0.05 || a > to + 0.05) spans.push([a, b]);
    else { from = Math.min(a, from); to = Math.max(b, to); }
  }
  played = [...spans, [from, to]];
}
function checkEvents() {
  const time = video.currentTime;
  if (lastTime !== null && !video.seeking && time > lastTime) addPlayed(lastTime, time);
  lastTime = video.seeking ? null : time;
  const done = new Set((args && args.applied) || []);
  for (const e of events.values()) {
    if (done.has(e.id) || reached.has(e.id)) continue;
    if (played.some(([a, b]) => a <= e.time && e.time <= b)) { reached.add(e.id); urgent = true; }
  }
}

// Live plate panel -----------------------------------------------------------
function connect(name) {
  if (!name || busName === name) return;
  if (bus) bus.close();
  busName = name;
  bus = new BroadcastChannel('parking-' + name);
  bus.onmessage = e => { if (e.data.kind === 'hello') lastLive = ''; };
}
function broadcast(boxes) {
  if (!bus) return;
  const reading = (boxes || []).filter(b => b.status === 'READING' && crops[b.track])
    .sort((a, b) => b.confidence - a.confidence)[0];
  let live = { status: 'IDLE', active: !!active() };
  if (reading) {
    const c = crops[reading.track];
    live = { ...live, status: 'READING', text: reading.text, confidence: null, image: c.image };
  } else {
    let last = null;
    for (const e of events.values()) {
      if (e.type === 'plate_locked' && e.time <= video.currentTime && (!last || e.time > last.time)) last = e;
    }
    if (last) live = { ...live, status: 'LOCKED', text: last.plate, confidence: last.confidence,
      image: (crops[last.track] || {}).image };
  }
  const key = [live.status, live.text, live.active, (live.image || '').length].join();
  if (key !== lastLive) { lastLive = key; bus.postMessage({ kind: 'live', ...live }); }
}

// Playback rate, counted from frames the browser really displayed.
let shown = null, playbackRate = null;
function measurePlayback() {
  const q = video.getVideoPlaybackQuality(), now = performance.now();
  const frames = q.totalVideoFrames - q.droppedVideoFrames;
  if (!isPlaying()) { shown = null; playbackRate = null; }
  else if (shown && frames >= shown.frames) {
    playbackRate = { fps: (frames - shown.frames) / ((now - shown.at) / 1000), dropped: q.droppedVideoFrames };
    shown = { frames, at: now };
  } else shown = { frames, at: now };
  if (bus) bus.postMessage({ kind: 'playback', ...(playbackRate || { fps: null }) });
}
setInterval(measurePlayback, 1000);

// Drawing --------------------------------------------------------------------
function fit(canvas) {
  const ratio = window.devicePixelRatio || 1, box = canvas.getBoundingClientRect();
  const w = Math.round(box.width * ratio), h = Math.round(box.height * ratio);
  if (canvas.width !== w || canvas.height !== h) { canvas.width = w; canvas.height = h; }
  const c = canvas.getContext('2d');
  c.setTransform(ratio, 0, 0, ratio, 0, 0);
  c.clearRect(0, 0, box.width, box.height);
  return [c, box.width, box.height];
}
function tag(c, text, x, y, color, W) {
  c.font = '800 13px "Segoe UI",Inter,Arial,sans-serif';
  const w = c.measureText(text).width + 18;
  x = Math.max(2, Math.min(x, W - w - 2)); y = Math.max(2, y);
  c.fillStyle = color; c.beginPath(); c.roundRect(x, y, w, 23, 6); c.fill();
  c.fillStyle = '#06131b'; c.textBaseline = 'middle'; c.fillText(text, x + 9, y + 12);
}
function edgeAt(a, b, y) {
  const f = b[1] === a[1] ? 0 : (y - a[1]) / (b[1] - a[1]);
  return a[0] + Math.max(0, Math.min(1, f)) * (b[0] - a[0]);
}
function drawBarrier(c, left, right, y, open) {
  const length = Math.max(20, right - left), angle = open * Math.PI * 78 / 180;
  c.lineWidth = 4;                                   // thin, so it never hides a plate
  for (let i = 0; i < 16; i++) {
    const a = i / 16 * length, b = (i + 1) / 16 * length;
    c.strokeStyle = i % 2 ? '#dc3f45' : '#f5f5f2';
    c.beginPath(); c.moveTo(left + a * Math.cos(angle), y - a * Math.sin(angle));
    c.lineTo(left + b * Math.cos(angle), y - b * Math.sin(angle)); c.stroke();
  }
  c.fillStyle = '#2b3135'; c.beginPath(); c.arc(left, y, 6, 0, 7); c.fill();
}
function drawOverlay(boxes, seconds) {
  const [c, W, H] = fit(overlay);
  if (!args || !args.layout || !loadedUrl || !video.videoWidth || !($('show').checked || draft)) return;
  const { zone, line_y: line } = draft || args.layout, at = ([x, y]) => [x * W, y * H];
  c.lineJoin = 'round';
  c.beginPath(); zone.map(at).forEach(([x, y], i) => i ? c.lineTo(x, y) : c.moveTo(x, y)); c.closePath();
  c.fillStyle = 'rgba(10,168,255,.13)'; c.fill();
  c.strokeStyle = COLORS.zone; c.lineWidth = 2.5; c.stroke();
  if (line != null) {
    const left = edgeAt(zone[0], zone[3], line) * W, right = edgeAt(zone[1], zone[2], line) * W, y = line * H;
    c.setLineDash([9, 6]); c.strokeStyle = '#ffd23f'; c.lineWidth = 2;
    c.beginPath(); c.moveTo(left, y); c.lineTo(right, y); c.stroke(); c.setLineDash([]);
    if (args.barrier && args.draw_barrier && !draft) {
      barrier += Math.sign((args.barrier === 'open' ? 1 : 0) - barrier) * Math.min(seconds / 0.6, 1);
      barrier = Math.max(0, Math.min(1, barrier));
      drawBarrier(c, left, right, y, barrier);
    } else barrier = 0;
  }
  const [zx, zy] = at(zone[0]);
  tag(c, 'MONITORING ZONE', zx, zy - 27, COLORS.zone, W);
  if (draft) return;
  for (const b of boxes || []) {
    const [x1, y1, x2, y2] = [b.box[0] * W, b.box[1] * H, b.box[2] * W, b.box[3] * H];
    c.strokeStyle = COLORS[b.status]; c.lineWidth = b.status === 'IDLE' ? 2 : 2.5;
    const s = Math.min(10, (x2 - x1) / 3, (y2 - y1) / 2);
    c.beginPath();
    for (const [x, y, dx, dy] of [[x1, y1, 1, 1], [x2, y1, -1, 1], [x2, y2, -1, -1], [x1, y2, 1, -1]]) {
      c.moveTo(x + dx * s, y); c.lineTo(x, y); c.lineTo(x, y + dy * s);
    }
    c.stroke();
    if (b.status === 'LOCKED') tag(c, b.text, x1, y1 - 28, COLORS.LOCKED, W);
    if (b.status === 'READING') tag(c, b.text ? b.text + '?' : 'READING', x1, y1 - 28, COLORS.READING, W);
  }
}
function drawTrack() {
  const [c, W, H] = fit(track), length = video.duration;
  const bar = (from, to, color) => {
    c.fillStyle = color; c.fillRect(from / length * W, H / 2 - 3, Math.max(1, (to - from) / length * W), 6);
  };
  c.fillStyle = '#22303a'; c.fillRect(0, H / 2 - 3, W, 6);
  if (!length) return;
  let start = null, prev = null;                       // parts that have results
  for (const f of frames) {
    if (start === null) start = f.time;
    else if (f.time - prev > MAX_GAP) { bar(start, prev, '#1c5f86'); start = f.time; }
    prev = f.time;
  }
  if (start !== null) bar(start, prev, '#1c5f86');
  bar(0, video.currentTime, '#0aa8ff');
  for (const e of events.values()) {
    if (e.type !== 'plate_locked' && e.type !== 'no_read') continue;
    c.fillStyle = e.type === 'no_read' ? '#ff5a4c' : '#5bcb6b';
    c.fillRect(e.time / length * W - 1.5, 2, 3, H - 4);
  }
  c.fillStyle = '#fff'; c.beginPath(); c.arc(Math.min(W - 6, Math.max(6, video.currentTime / length * W)), H / 2, 6, 0, 7); c.fill();
}

// Zone editing ---------------------------------------------------------------
// Handles are real buttons, so they work with a mouse, touch and the keyboard.
const clamp = (v, lo = 0, hi = 1) => Math.min(hi, Math.max(lo, v));
const NAMES = ['Top left', 'Top right', 'Bottom right', 'Bottom left'];
function placeHandles() {
  [...$('handles').children].forEach((node, i) => {
    const [x, y] = i < 4 ? draft.zone[i] : [(edgeAt(draft.zone[0], draft.zone[3], draft.line_y) + edgeAt(draft.zone[1], draft.zone[2], draft.line_y)) / 2, draft.line_y];
    node.style.left = `${x * 100}%`; node.style.top = `${y * 100}%`;
  });
}
function moveHandle(i, x, y) {
  const z = draft.zone, gap = 0.04;
  if (i < 4) {                                       // corners may not cross each other
    const [left, right] = i === 0 || i === 3 ? [0, z[i === 0 ? 1 : 2][0] - gap] : [z[i === 1 ? 0 : 3][0] + gap, 1];
    const [top, bottom] = i < 2 ? [0, z[i === 0 ? 3 : 2][1] - gap] : [z[i === 2 ? 1 : 0][1] + gap, 1];
    z[i] = [clamp(x, left, right), clamp(y, top, bottom)];
  }
  if (draft.line_y != null) {
    const top = Math.min(z[0][1], z[1][1]) + 0.02, bottom = Math.max(z[2][1], z[3][1]) - 0.02;
    draft.line_y = clamp(i === 4 ? y : draft.line_y, top, bottom);
  }
  placeHandles();
}
function startEditing(layout) {
  draft = { zone: layout.zone.map(p => [...p]), line_y: layout.line_y };
  $('handles').replaceChildren(...[...NAMES, ...(draft.line_y != null ? ['Passage line'] : [])].map((name, i) => {
    const node = document.createElement('button');
    node.type = 'button'; node.className = i < 4 ? 'handle' : 'handle line'; node.setAttribute('aria-label', name);
    node.onpointerdown = e => { node.setPointerCapture(e.pointerId); };
    node.onpointermove = e => {
      if (!node.hasPointerCapture(e.pointerId)) return;
      const box = stage.getBoundingClientRect();
      moveHandle(i, (e.clientX - box.left) / box.width, (e.clientY - box.top) / box.height);
    };
    node.onkeydown = e => {
      const step = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[e.key];
      if (!step) return;
      e.preventDefault();
      const [x, y] = i < 4 ? draft.zone[i] : [0, draft.line_y];
      moveHandle(i, x + step[0] * 0.01, y + step[1] * 0.01);
    };
    return node;
  }));
  $('handles').hidden = $('editor').hidden = false;
  video.pause(); placeHandles(); refreshControls(); resize();
}
function stopEditing() {
  draft = null;
  $('handles').hidden = $('editor').hidden = true;
  refreshControls(); resize();
}
$('edit').onclick = () => draft ? stopEditing() : startEditing(args.layout);
$('cancel').onclick = stopEditing;
$('reset').onclick = () => startEditing(args.default_layout);
$('save').onclick = () => {
  const round = v => Math.round(v * 1000) / 1000;
  const layout = { zone: draft.zone.map(p => p.map(round)), line_y: draft.line_y == null ? null : round(draft.line_y) };
  args.layout = layout;                              // show it now; Python confirms with the next update
  command('layout', layout); stopEditing();
};

// Vehicle list ---------------------------------------------------------------
function drawVehicles() {
  const run = args && args.run;
  $('vehicles').hidden = !run || run.state === 'starting';
  if (!run) return;
  const found = [...events.values()].filter(e => e.type === 'plate_locked' || e.type === 'no_read').sort((a, b) => a.time - b.time);
  const now = found.filter(e => e.time <= video.currentTime + 0.05).pop();
  const key = [run.state, now && now.id, ...found.map(e => e.id)].join();
  if (key === vehicleKey) return;
  vehicleKey = key;
  if (found.length) {
    $('list').replaceChildren(...found.map(e => {
      const node = document.createElement('button'), plate = document.createElement('b');
      node.type = 'button';
      node.className = `vehicle${e.type === 'no_read' ? ' none' : ''}${e === now ? ' now' : ''}`;
      plate.textContent = e.type === 'no_read' ? 'NO READ' : e.plate;
      node.append(plate, clock(e.time) + (e.confidence ? `, ${Math.round(e.confidence * 100)}%` : ''));
      node.title = 'Go to this moment';
      node.onclick = () => { video.currentTime = Math.max(0, e.time - 0.5); };
      return node;
    }));
  } else {
    const seen = frames.some(f => f.boxes.length), inside = frames.some(f => f.boxes.some(b => b.status !== 'IDLE'));
    $('list').textContent = active() || !frames.length ? 'None yet.' : !seen ? 'No plates were found in this video.'
      : inside ? 'Plates were found but could not be read reliably.'
        : 'Plates were found, but none entered the zone. Use Edit zone to cover their path.';
  }
  resize();
}

// Controls -------------------------------------------------------------------
const clock = s => isFinite(s) ? `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')}` : '0:00';
function statusText() {
  const run = args && args.run;
  if (playRefused && video.paused) return 'The browser did not start the video. Press Play again.';
  if (commands.some(c => c.type === 'start')) return 'Starting...';
  if (commands.some(c => c.type === 'stop')) return 'Stopping...';
  if (!run) return loadedUrl ? 'Inference is off.' : '';
  const done = `${Math.round(run.progress * 100)}% of the video analyzed`;
  const text = { starting: 'Loading models...', running: `Running. ${done}.`,
    waiting: run.mode === 'live' && !isPlaying() ? `Ready. Press Play to continue. ${done}.` : `Up to date with playback. ${done}.`,
    completed: `Complete. ${done}.`, stopped: `Stopped. ${done}.`, failed: `Failed. ${run.error || ''}` }[run.state];
  if (run.warning) return `${text} ${run.warning}`;
  if (run.state === 'failed') return text;
  return args.stale ? `${text} Settings changed: start inference again to apply them.` : text;
}
function refreshControls() {
  const ready = !!loadedUrl && video.readyState > 0 && !video.error, busy = active();
  for (const id of ['play', 'stop', 'position']) $(id).disabled = !ready;
  $('run').disabled = !loadedUrl || !!video.error || commands.length > 0;
  $('run').textContent = busy ? 'Stop inference' : 'Start inference';
  $('run').classList.toggle('on', !!busy);
  $('mode').disabled = !!busy;
  $('edit').disabled = !ready;
  $('edit').textContent = draft ? 'Close editor' : 'Edit zone';
  $('play').textContent = video.paused || video.ended ? (video.ended ? 'Replay' : 'Play') : 'Pause';
  const text = statusText();
  if ($('status').textContent !== text) $('status').textContent = text;
  $('status').className = args && args.run && args.run.state === 'failed' ? 'error' : '';
  const chip = args && args.run ? { starting: 'LOADING MODELS', running: 'INFERENCE ON', waiting: 'INFERENCE ON', failed: 'INFERENCE FAILED' }[args.run.state] : '';
  $('chip').hidden = !chip; $('chip').textContent = chip || '';
  $('gate').hidden = !(args && args.barrier);
  $('gate').textContent = args && args.barrier === 'open' ? 'BARRIER OPEN' : 'BARRIER CLOSED';
  $('gate').className = args && args.barrier === 'open' ? 'open' : '';
  $('chip').className = args && args.run && args.run.state === 'failed' ? 'failed' : '';
}
$('play').onclick = () => {
  if (!video.paused && !video.ended) return video.pause();
  // A browser may refuse, for example to save power. Say so instead of doing nothing.
  video.play().then(() => { playRefused = false; }, () => { playRefused = video.paused; }).then(refreshControls);
};
$('stop').onclick = () => { video.pause(); video.currentTime = 0; };
$('rate').onchange = () => { video.playbackRate = Number($('rate').value); urgent = true; };
$('position').oninput = () => { video.currentTime = Number($('position').value); };
$('run').onclick = () => { command(active() ? 'stop' : 'start', { mode: $('mode').value }); refreshControls(); };
for (const name of ['play', 'pause', 'seeked', 'ended']) {
  video.addEventListener(name, () => {
    if (name === 'ended' && lastTime !== null) addPlayed(lastTime, video.duration + 1);
    urgent = urgent || !!active();
    refreshControls();
  });
}
video.addEventListener('seeking', () => { lastTime = null; });
video.addEventListener('loadedmetadata', () => {
  $('position').max = video.duration;
  video.playbackRate = Number($('rate').value);
  refreshControls(); resize();
});
video.addEventListener('error', () => {
  if (loadedUrl) message('This browser could not play the video.', true);
  refreshControls();
});

function paint() {
  const now = performance.now(), seconds = Math.min(0.2, (now - lastPaint) / 1000);
  lastPaint = now;
  const boxes = resultAt(video.currentTime);
  drawOverlay(boxes, seconds); drawTrack(); broadcast(boxes);
  if (document.activeElement !== $('position') || isPlaying()) $('position').value = video.currentTime;
  const text = `${clock(video.currentTime)} / ${clock(video.duration)}`;
  if ($('time').textContent !== text) $('time').textContent = text;
  $('toast').hidden = now > toastUntil;
  requestAnimationFrame(paint);
}
setInterval(() => { checkEvents(); refreshControls(); drawVehicles(); schedule(); }, 100);
window.addEventListener('message', e => {
  if (e.source === window.parent && e.data.type === 'streamlit:render') receive(e.data.args || {});
});
new ResizeObserver(resize).observe(document.body);
post('streamlit:componentReady', { apiVersion: 1 });
requestAnimationFrame(paint);
