// Displays measurements collected in Python, plus the playback rate measured by
// the player in this browser. A value that was not measured shows as "--".
const $ = id => document.getElementById(id);
const NS = 'http://www.w3.org/2000/svg', HISTORY_SECONDS = 120, GAP = 1;
let args = null, bus = null, busName = null, playback = null, load = [], lastReading = '';

function post(type, extra = {}) { window.parent.postMessage({ isStreamlitMessage: true, type, ...extra }, '*'); }
function resize() { post('streamlit:setFrameHeight', { height: Math.ceil(document.body.getBoundingClientRect().height) + 2 }); }
const el = (tag, text, cls) => { const n = document.createElement(tag); if (text != null) n.textContent = text; if (cls) n.className = cls; return n; };
const fmt = (v, digits = 0) => v == null ? '--' : v.toLocaleString('en', { minimumFractionDigits: digits, maximumFractionDigits: digits });
const ms = v => fmt(v, v != null && v < 10 ? 1 : 0);

function tiles() {
  const s = args.summary, live = args.mode === 'live', p = playback;
  const list = [
    ['Inference speed', fmt(s.current_fps ?? null, 1), 'fps', `average ${fmt(s.average_fps, 1)}, could sustain ${fmt(s.capacity_fps, 0)}`],
    ['Inference latency', ms(s.inference_ms.avg), 'ms', `average; P95 ${ms(s.inference_ms.p95)} ms`],
    ['End-to-end latency', ms(s.end_to_end_ms.avg), 'ms', `adds decoding and queue; P95 ${ms(s.end_to_end_ms.p95)} ms`],
    ['Video playback', p ? fmt(p.fps, 1) : '--', 'fps', p ? `source ${fmt(args.video_fps, 0)}, ${fmt(p.dropped)} lost by the browser` : `source ${fmt(args.video_fps, 0)}, not playing`],
    ['Frames analyzed', fmt(s.processed), '', `${fmt(s.sampled_out)} skipped by the sampling setting`],
    ['Frames dropped', fmt(s.dropped), '', live ? 'to stay level with playback' : 'full analysis never drops'],
    ['Total inference time', fmt(s.inference_total_s, 1), 's', `in ${fmt(s.elapsed_s, 1)} s of running`],
    ['Plate text reads', fmt(s.ocr_reads), '', `${ms(s.ocr_ms.avg)} ms each; detector ${ms(s.detector_ms.avg)} ms per frame`],
  ];
  $('tiles').replaceChildren(...list.map(([label, value, unit, note]) => {
    const tile = el('div', null, 'tile'), strong = el('strong', value);
    if (unit) strong.append(el('small', unit));
    tile.append(el('span', label), strong, el('em', note));
    return tile;
  }));
}
function meters() {
  const s = args.system, gb = v => `${fmt(v / 1024, 1)} GB`;
  const part = (a, b) => a == null || b == null ? null : a / b * 100;
  const list = [
    ['CPU, this app', s.app_cpu_percent, `${fmt(s.app_cpu_percent)}% (system ${fmt(s.system_cpu_percent)}%)`],
    ['Memory, this app', part(s.app_ram_mb, s.system_ram_total_mb), `${gb(s.app_ram_mb)} of ${gb(s.system_ram_total_mb)}`],
    ['GPU, whole device', s.gpu_percent, `${fmt(s.gpu_percent)}%`],
    ['GPU memory, whole device', part(s.vram_used_mb, s.vram_total_mb), s.vram_used_mb == null ? '' : `${gb(s.vram_used_mb)} of ${gb(s.vram_total_mb)}`],
  ];
  $('meters').replaceChildren(...list.map(([label, percent, text]) => {
    const row = el('div', null, 'meter'), head = el('div'), bar = el('div', null, percent == null ? 'bar none' : 'bar'), fill = el('i');
    head.append(el('span', label), el('b', percent == null ? 'Unavailable' : text));
    fill.style.width = `${Math.min(100, percent || 0)}%`;
    bar.append(fill); row.append(head, bar);
    return row;
  }));
}

// A small line chart: crosshair, tooltip, optional reference line, table view.
function chart(id, { points, series, x, xText, max, unit, reference }) {
  const box = $(id), svg = box.querySelector('svg'), tip = box.querySelector('.tip');
  const W = svg.clientWidth || 400, H = 190, L = 36, R = 12, T = 12, B = 22;
  const add = (tag, attrs, text) => { const n = document.createElementNS(NS, tag); for (const k in attrs) n.setAttribute(k, attrs[k]); if (text != null) n.textContent = text; svg.append(n); return n; };
  svg.setAttribute('viewBox', `0 0 ${W} ${H}`); svg.replaceChildren(); svg.setAttribute('tabindex', '0');
  const x0 = points.length ? x(points[0]) : 0, x1 = points.length ? Math.max(x(points[points.length - 1]), x0 + 1) : 1;
  const X = v => L + (v - x0) / (x1 - x0) * (W - L - R), Y = v => T + (1 - Math.min(v, max) / max) * (H - T - B);
  for (let i = 0; i <= 4; i++) {
    const v = max / 4 * i;
    add('line', { x1: L, x2: W - R, y1: Y(v), y2: Y(v), stroke: i ? 'var(--grid)' : 'var(--axis)' });
    add('text', { x: L - 6, y: Y(v) + 4, 'text-anchor': 'end' }, fmt(v));
  }
  for (const f of [0, .5, 1]) add('text', { x: X(x0 + (x1 - x0) * f), y: H - 5, 'text-anchor': ['start', 'middle', 'end'][f * 2] }, xText(x0 + (x1 - x0) * f));
  if (reference && reference.value <= max) {
    add('line', { x1: L, x2: W - R, y1: Y(reference.value), y2: Y(reference.value), stroke: 'var(--ink-2)', 'stroke-width': 1.5, 'stroke-dasharray': '6 4' });
  }
  for (const s of series) {
    let d = '', previous = null;
    for (const p of points) {
      const v = s.get(p);
      if (v == null) { previous = null; continue; }
      d += `${previous !== null && x(p) - previous <= (s.gap || GAP) ? 'L' : 'M'}${X(x(p)).toFixed(1)} ${Y(v).toFixed(1)}`;
      previous = x(p);
    }
    add('path', { d, fill: 'none', stroke: s.color, 'stroke-width': 2, 'stroke-linejoin': 'round', 'stroke-linecap': 'round' });
  }
  // Drawn last, with a halo, so the data line never runs through the text.
  if (reference && reference.value <= max) add('text', { x: W - R, y: Y(reference.value) - 6, 'text-anchor': 'end', class: 'halo' }, reference.label);
  const cross = add('line', { y1: T, y2: H - B, stroke: 'var(--ink-2)', visibility: 'hidden' });
  let index = points.length - 1;
  const show = i => {
    if (!points.length) return;
    index = Math.max(0, Math.min(points.length - 1, i));
    const p = points[index], px = X(x(p));
    cross.setAttribute('x1', px); cross.setAttribute('x2', px); cross.setAttribute('visibility', 'visible');
    tip.replaceChildren(el('div', xText(x(p), true)));
    for (const s of [...series, ...(series[0].more || [])]) {
      const row = el('div'), key = el('span', null, 'key');
      if (s.color) { key.style.setProperty('--c', s.color); row.append(key); }
      row.append(el('b', `${s.get(p) == null ? '--' : unit === 'ms' ? ms(s.get(p)) : fmt(s.get(p))} ${unit}`), ` ${s.name}`);
      tip.append(row);
    }
    if (reference) tip.append(el('div', reference.label));
    tip.hidden = false;
    tip.style.top = `${svg.offsetTop + 6}px`;
    tip.style.left = `${Math.min(box.clientWidth - tip.offsetWidth - 8, Math.max(8, px + 24))}px`;
  };
  const hide = () => { tip.hidden = true; cross.setAttribute('visibility', 'hidden'); };
  svg.onpointermove = e => {
    const at = x0 + (e.offsetX - L) / (W - L - R) * (x1 - x0);
    let best = 0;
    points.forEach((p, i) => { if (Math.abs(x(p) - at) < Math.abs(x(points[best]) - at)) best = i; });
    show(best);
  };
  svg.onpointerleave = hide; svg.onblur = hide; svg.onfocus = () => show(points.length - 1);
  svg.onkeydown = e => { const step = { ArrowLeft: -1, ArrowRight: 1 }[e.key]; if (step) { e.preventDefault(); show(index + step); } };
  const details = box.querySelector('details');
  const fill = () => {
    if (!details.open) return;
    const columns = [...series, ...(series[0].more || [])], head = el('tr');
    head.append(el('th', series[0].axis), ...columns.map(s => el('th', `${s.name} (${unit})`)));
    box.querySelector('table').replaceChildren(head, ...points.map(p => {
      const row = el('tr');
      row.append(el('td', xText(x(p), true)), ...columns.map(s => el('td', s.get(p) == null ? '--' : fmt(s.get(p), 1))));
      return row;
    }));
  };
  details.ontoggle = () => { fill(); resize(); };
  fill();
}
const niceMax = v => { const p = 10 ** Math.floor(Math.log10(Math.max(v, 1))); return [1, 2, 4, 5, 10].map(m => m * p).find(m => m >= v) || 10 * p; };
function charts() {
  if ([...document.querySelectorAll('.tip')].some(t => !t.hidden)) return;       // do not redraw under the pointer
  const rows = [...args.rows].sort((a, b) => a[0] - b[0]);
  const clock = (s, exact) => `${Math.floor(s / 60)}:${exact ? (s % 60).toFixed(1).padStart(4, '0') : String(Math.floor(s % 60)).padStart(2, '0')}`;
  const peak = Math.max(args.budget_ms * 1.1, ...rows.map(r => r[3]));
  chart('latency', { points: rows, x: r => r[0], xText: clock, unit: 'ms', max: niceMax(peak),
    reference: { value: args.budget_ms, label: `Limit for ${fmt(args.sample_fps, 1)} fps: ${fmt(args.budget_ms)} ms` },
    series: [{ name: 'inference', axis: 'Video time', color: 'var(--s1)', get: r => r[3],
      more: [{ name: 'detector', get: r => r[1] }, { name: 'text reading', get: r => r[2] }] }] });
  const gpu = load.some(p => p.gpu != null);
  const series = [{ name: 'CPU, this app', axis: 'Seconds ago', color: 'var(--s1)', gap: 5, get: p => p.cpu }];
  if (gpu) series.push({ name: 'GPU, whole device', color: 'var(--s2)', gap: 5, get: p => p.gpu });
  const end = load.length ? load[load.length - 1].t : 0;
  document.querySelector('#load .legend').replaceChildren(...series.map(s => {
    const item = el('span'), key = el('span', null, 'key'); key.style.setProperty('--c', s.color); item.append(key, s.name); return item; }));
  chart('load', { points: load, x: p => p.t, xText: t => end - t < 0.5 ? 'now' : `${Math.round(end - t)} s ago`, unit: '%', max: 100, series });
}
function draw() {
  if (!args) return;
  const ready = !!args.summary;
  $('empty').hidden = ready; $('content').hidden = !ready;
  const error = ready ? args.summary.timer_error_percent : null;
  $('devices').textContent = (ready && args.devices.detector ? `Detector: ${args.devices.detector}  |  Text reading: ${args.devices.ocr}` : '')
    + (error != null && Math.abs(error) > 1 ? `  |  This computer's timer is running ${fmt(Math.abs(error))}% ${error < 0 ? 'slow' : 'fast'}, so speeds here are too ${error < 0 ? 'high' : 'low'}.` : '');
  if (ready) { tiles(); meters(); charts(); }
  resize();
}
window.addEventListener('message', e => {
  if (e.source !== window.parent || e.data.type !== 'streamlit:render') return;
  const next = e.data.args || {};
  if (!args || next.run_id !== args.run_id) load = [];
  const changed = JSON.stringify(next) !== JSON.stringify(args);
  args = next;
  if (busName !== args.channel) {
    if (bus) bus.close();
    busName = args.channel; bus = new BroadcastChannel('parking-' + busName);
    bus.onmessage = m => { if (m.data.kind === 'playback') { playback = m.data.fps == null ? null : m.data; if (args.summary) tiles(); } };
  }
  const reading = args.system ? args.system.read_at + '' : '';
  if (reading && reading !== lastReading) {
    lastReading = reading;
    load.push({ t: args.system.read_at, cpu: args.system.app_cpu_percent, gpu: args.system.gpu_percent });
    load = load.filter(p => args.system.read_at - p.t <= HISTORY_SECONDS);
  }
  if (changed) draw();
});
let width = 0;
new ResizeObserver(() => { if (document.body.clientWidth !== width) { width = document.body.clientWidth; draw(); } }).observe(document.body);
post('streamlit:componentReady', { apiVersion: 1 });
