// Shows the dashboard built in Python, plus the live plate sent by the player.
const panel = document.getElementById('panel');
let bus = null, busName = null, html = null, zone = null;
let live = { status: 'IDLE', active: false };

function post(type, extra = {}) {
  window.parent.postMessage({ isStreamlitMessage: true, type, ...extra }, '*');
}
function resize() {
  post('streamlit:setFrameHeight', { height: Math.ceil(document.body.getBoundingClientRect().height) + 2 });
}
function set(id, text) {
  const node = document.getElementById(id);
  if (node && node.textContent !== text) node.textContent = text;
}
function tick() {
  const now = new Date();
  const timeZone = zone || undefined;                 // the same zone as receipts and log
  set('clock', now.toLocaleTimeString('en-GB', { timeZone }));
  set('date', now.toLocaleDateString('en-GB', { day: '2-digit', month: 'short', year: 'numeric', timeZone }));
}
function showLive() {
  const status = document.getElementById('live-status'), box = document.getElementById('live-plate');
  if (!status || !box) return;
  status.textContent = live.status;
  status.className = 'pill ' + live.status.toLowerCase();
  const badge = document.getElementById('live');
  badge.className = live.active ? 'on' : '';
  badge.textContent = live.active ? 'LIVE' : 'OFF';
  box.replaceChildren();
  if (live.status === 'IDLE' || !live.image) {
    const empty = document.createElement('p');
    empty.textContent = 'Waiting for vehicle...';
    box.append(empty);
  } else {
    const image = new Image();
    image.src = 'data:image/jpeg;base64,' + live.image;
    image.alt = 'Cropped number plate';
    image.className = live.status.toLowerCase();
    const caption = document.createElement('small');
    caption.textContent = live.confidence ? `${live.text}   ${Math.round(live.confidence * 100)}%` : live.text || '';
    box.append(image, caption);
  }
}
window.addEventListener('message', e => {
  if (e.source !== window.parent || e.data.type !== 'streamlit:render') return;
  const args = e.data.args || {};
  zone = args.time_zone;
  if (busName !== args.channel) {
    if (bus) bus.close();
    busName = args.channel;
    bus = new BroadcastChannel('parking-' + busName);
    bus.onmessage = m => { if (m.data.kind === 'live') { live = m.data; showLive(); } };
    bus.postMessage({ kind: 'hello' });
  }
  if (args.html !== html) { html = args.html; panel.innerHTML = html; showLive(); tick(); }
  resize();
});
setInterval(tick, 1000);
new ResizeObserver(resize).observe(document.body);
post('streamlit:componentReady', { apiVersion: 1 });
