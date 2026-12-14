'use strict';
/* Draw a layered graph as inline SVG. Boxes are focusable buttons that can be dragged.
   spec nodes: {id, title, sub, badge, cls, href, layer?, lane?}
   spec edges: {from, to, cls?}      opts: layout options plus laneLabels: [string], key: string
   handlers: {onPreview(id|null)} ; activation sets location.hash to node.href.
   Moved boxes are remembered per `opts.key` until the page is closed; `resetLayout(key)`
   forgets them. Pointing at (or focusing) a box makes its arrows in and out bold and dims
   the others. */
const SVGNS = 'http://www.w3.org/2000/svg';
const MOVED = {};
let nodeSerial = 0;  // key -> {id: {x, y}}

function svgEl(tag, attrs, parent) {
  const el = document.createElementNS(SVGNS, tag);
  Object.keys(attrs || {}).forEach(k => el.setAttribute(k, attrs[k]));
  if (parent) parent.appendChild(el);
  return el;
}

/* Text is measured with the browser itself (a hidden SVG with the same classes), so boxes are
   sized by what is really drawn, not by a character count. */
let METER = null;
const WIDTHS = {};
function meter() {
  if (!METER) {
    const svg = svgEl('svg', { width: 0, height: 0, 'aria-hidden': 'true', style: 'position:absolute;visibility:hidden' });
    METER = svgEl('g', { class: 'node' }, svg);
    document.body.appendChild(svg);
  }
  return METER;
}
function textLen(text, cls) {
  const k = cls + '|' + text;
  if (WIDTHS[k] == null) {
    const el = svgEl('text', { class: cls }, meter());
    el.textContent = text;
    WIDTHS[k] = el.getComputedTextLength();
    meter().removeChild(el);
  }
  return WIDTHS[k];
}

/* Break text into lines no wider than max pixels; cut with an ellipsis after maxLines. */
function wrapPx(text, cls, max, maxLines) {
  const fit = s => textLen(s, cls) <= max;
  const lines = [];
  let cur = '';
  String(text).split(/\s+/).filter(Boolean).forEach(word => {
    while (!fit(word)) {  // a single word wider than the box (a long path): break it
      let k = word.length;
      while (k > 1 && !fit(word.slice(0, k))) k--;
      if (cur) { lines.push(cur); cur = ''; }
      lines.push(word.slice(0, k));
      word = word.slice(k);
    }
    if (!cur) cur = word;
    else if (fit(cur + ' ' + word)) cur += ' ' + word;
    else { lines.push(cur); cur = word; }
  });
  if (cur) lines.push(cur);
  if (lines.length > maxLines) {
    lines.length = maxLines;
    let last = lines[maxLines - 1];
    while (last.length > 1 && !fit(last + '…')) last = last.slice(0, -1);
    lines[maxLines - 1] = last.replace(/\s+$/, '') + '…';
  }
  return lines;
}

/* The outline of a box by its kind, so a stage, a group of supporting code and a Python file
   cannot be mistaken for one another: stage = heavy rounded rectangle, supporting code =
   hexagon, file = rectangle with a folded corner, everything else = plain rounded rectangle. */
function shapeKind(cls) {
  const c = ' ' + (cls || '') + ' ';
  return c.indexOf(' n-stage ') >= 0 ? 'stage' : c.indexOf(' n-support ') >= 0 ? 'support' : c.indexOf(' n-module ') >= 0 ? 'module' : 'plain';
}

function shapePath(kind, w, h) {
  if (kind === 'support') { const c = 16; return `M${c},0 H${w - c} L${w},${h / 2} L${w - c},${h} H${c} L0,${h / 2} Z`; }
  if (kind === 'module') return `M0,0 H${w} V${h - 12} L${w - 12},${h} H0 Z`;
  const r = kind === 'stage' ? 13 : 4;
  return `M${r},0 H${w - r} A${r},${r} 0 0 1 ${w},${r} V${h - r} A${r},${r} 0 0 1 ${w - r},${h} H${r} A${r},${r} 0 0 1 0,${h - r} V${r} A${r},${r} 0 0 1 ${r},0 Z`;
}

const BOX = { maxW: 250, minW: 150, padRight: 14, title: [4, 16], sub: [2, 13], badge: [2, 12] };

function measureNode(n) {
  n.textX = n.shape === 'diamond' ? 40 : shapeKind(n.cls) === 'support' ? 24 : shapeKind(n.cls) === 'stage' ? 18 : 14;
  const room = BOX.maxW - n.textX - BOX.padRight;
  const parts = [['t1', n.title, BOX.title], ['t2', n.sub, BOX.sub], ['t3', n.badge, BOX.badge]];
  n.rows = [];
  let y = 10, widest = 0;
  parts.forEach(([cls, text, spec], i) => {
    if (!text) return;
    if (i) y += cls === 't2' ? 3 : 4;
    wrapPx(text, cls, room, spec[0]).forEach(line => {
      y += spec[1];
      n.rows.push({ cls, text: line, y: y - (cls === 't1' ? 3 : 2) });
      widest = Math.max(widest, textLen(line, cls));
    });
  });
  n.w = Math.round(Math.min(BOX.maxW, Math.max(BOX.minW, widest + n.textX + BOX.padRight)));
  n.h = Math.max(n.shape === 'diamond' ? 44 : 0, y + 9);
  n.full = [n.title, n.sub, n.badge].filter(Boolean).join(' - ');
}

function portPath(a, b) {
  const ax = a.x + a.w / 2, ay = a.y + a.h / 2, bx = b.x + b.w / 2, by = b.y + b.h / 2;
  let p, q, horizontal;
  if (b.x > a.x + a.w - 1) { p = [a.x + a.w, ay]; q = [b.x, by]; horizontal = true; }
  else if (b.x + b.w < a.x + 1) { p = [a.x, ay]; q = [b.x + b.w, by]; horizontal = true; }
  else if (by < ay - 1 && by + b.h <= a.y + 1 && Math.abs(ax - bx) < Math.max(a.w, b.w)) {
    // a back edge in a top-down flow: loop out on the right-hand side
    const cx = Math.max(a.x + a.w, b.x + b.w) + 46;
    return `M${a.x + a.w},${ay} C${cx},${ay} ${cx},${by} ${b.x + b.w},${by}`;
  } else if (by >= ay) { p = [ax, a.y + a.h]; q = [bx, b.y]; horizontal = false; }
  else { p = [ax, a.y]; q = [bx, b.y + b.h]; horizontal = false; }
  const k = 0.5;
  const c1 = horizontal ? [p[0] + (q[0] - p[0]) * k, p[1]] : [p[0], p[1] + (q[1] - p[1]) * k];
  const c2 = horizontal ? [q[0] - (q[0] - p[0]) * k, q[1]] : [q[0], q[1] - (q[1] - p[1]) * k];
  return `M${p[0]},${p[1]} C${c1[0]},${c1[1]} ${c2[0]},${c2[1]} ${q[0]},${q[1]}`;
}

function resetLayout(key) { delete MOVED[key]; }
function hasMoved(key) { return !!MOVED[key] && Object.keys(MOVED[key]).length > 0; }

function arrowMarker(defs, id, size, cls) {
  const m = svgEl('marker', { id, viewBox: '0 0 10 10', refX: 9, refY: 5, markerWidth: size, markerHeight: size, markerUnits: 'userSpaceOnUse', orient: 'auto-start-reverse' }, defs);
  svgEl('path', { d: 'M0,0 L10,5 L0,10 z', class: cls }, m);
}

function drawGraph(container, nodes, edges, opts, handlers) {
  opts = opts || {};
  container.textContent = '';
  nodes.forEach(measureNode);
  const lay = layoutGraph(nodes, edges, opts);
  const saved = (MOVED[opts.key] = MOVED[opts.key] || {});
  const box = {};
  nodes.forEach(n => {
    const s = saved[n.id] || lay.pos[n.id];
    box[n.id] = { x: s.x, y: s.y, w: n.w, h: n.h };
  });
  let width = lay.width, height = lay.height;
  const svg = svgEl('svg', { width, height, viewBox: `0 0 ${width} ${height}`, role: 'group', 'aria-label': opts.label || 'Diagram' });
  const defs = svgEl('defs', {}, svg);
  arrowMarker(defs, 'arrow', 10, 'arrowhead');
  arrowMarker(defs, 'arrow-in', 20, 'arrowhead in');
  arrowMarker(defs, 'arrow-out', 20, 'arrowhead out');

  (lay.bands || []).forEach((b, i) => {
    const r = lay.down
      ? svgEl('rect', { x: b.start, y: 0, width: b.size, height: lay.height, class: 'lane-band' }, svg)
      : svgEl('rect', { x: 0, y: b.start, width: lay.width, height: b.size, class: 'lane-band' }, svg);
    const label = (opts.laneLabels || [])[i];
    if (label) {
      const t = svgEl('text', lay.down ? { x: b.start + 6, y: 12, class: 'lane-label' } : { x: 6, y: b.start + 12, class: 'lane-label' }, svg);
      t.textContent = label;
    }
    r.setAttribute('aria-hidden', 'true');
  });

  const edgeLayer = svgEl('g', { class: 'edges' }, svg);
  const links = [];
  edges.forEach(e => {
    if (!box[e.from] || !box[e.to]) return;
    const el = svgEl('path', { d: portPath(box[e.from], box[e.to]), class: 'edge ' + (e.cls || ''), 'marker-end': 'url(#arrow)' }, edgeLayer);
    links.push({ el, from: e.from, to: e.to });
  });

  const groups = {};
  const light = id => {
    svg.classList.toggle('hovering', !!id);
    links.forEach(l => {
      const out = !!id && l.from === id, inn = !!id && l.to === id;
      l.el.classList.toggle('hot', out || inn);
      l.el.classList.toggle('out', out);
      l.el.classList.toggle('in', inn && !out);
    });
    Object.keys(groups).forEach(k => {
      const near = !!id && k !== id && links.some(l => (l.from === id && l.to === k) || (l.to === id && l.from === k));
      groups[k].classList.toggle('near', near);
    });
  };
  const moveTo = (id, x, y) => {
    box[id].x = Math.max(0, Math.round(x));
    box[id].y = Math.max(0, Math.round(y));
    saved[id] = { x: box[id].x, y: box[id].y };
    if (handlers.onMoved) handlers.onMoved();
    groups[id].setAttribute('transform', `translate(${box[id].x},${box[id].y})`);
    links.forEach(l => { if (l.from === id || l.to === id) l.el.setAttribute('d', portPath(box[l.from], box[l.to])); });
    const w = Math.max(width, box[id].x + box[id].w + 12), h = Math.max(height, box[id].y + box[id].h + 12);
    if (w !== width || h !== height) {
      width = w; height = h;
      svg.setAttribute('width', width); svg.setAttribute('height', height);
      svg.setAttribute('viewBox', `0 0 ${width} ${height}`);
    }
  };

  nodes.forEach(n => {
    const b = box[n.id];
    const g = svgEl('g', { class: 'node ' + (n.cls || ''), tabindex: 0, role: 'button', 'aria-label': [n.title, n.sub, n.badge].filter(Boolean).join(', ') + '. Enter opens it; arrow keys move it.', transform: `translate(${b.x},${b.y})` }, svg);
    groups[n.id] = g;
    const kind = shapeKind(n.cls), outline = shapePath(kind, n.w, n.h);
    if (n.shape !== 'diamond') svgEl('path', { class: 'ring', d: outline }, g);  // focus halo, under the box
    svgEl('path', { class: 'box', d: outline }, g);
    if (n.shape === 'diamond') {
      const cy = n.h / 2;
      svgEl('polygon', { class: 'diamond', points: `4,${cy} 18,${cy - 15} 32,${cy} 18,${cy + 15}` }, g);
      svgEl('text', { class: 'qmark', x: 18, y: cy + 4, 'text-anchor': 'middle' }, g).textContent = n.mark || '?';
    } else {
      const clip = svgEl('clipPath', { id: 'clip-' + nodeSerial }, defs);  // the colour bar follows the outline
      svgEl('path', { d: outline }, clip);
      svgEl('rect', { class: 'bar', width: 7, height: n.h, 'clip-path': `url(#clip-${nodeSerial++})` }, g);
    }
    if (n.shape === 'diamond') svgEl('rect', { class: 'ring', x: -3, y: -3, width: n.w + 6, height: n.h + 6, rx: 6 }, g);
    (n.pins || []).forEach((p, i) => {  // rule pins on the top edge, right-aligned
      const label = p.sym + ' ' + p.n, w = 14 + label.length * 5.5;
      const x = n.w - 8 - (i + 1) * 4 - (n.pins.slice(0, i + 1).reduce((s, q) => s + 14 + (q.sym + ' ' + q.n).length * 5.5, 0));
      const pg = svgEl('g', { class: 'pin pin-' + p.cls, transform: `translate(${x},-8)` }, g);
      svgEl('rect', { width: w, height: 15, rx: 4 }, pg);
      svgEl('text', { x: w / 2, y: 11, 'text-anchor': 'middle' }, pg).textContent = label;
      svgEl('title', {}, pg).textContent = p.tip;
    });
    n.rows.forEach(r => { svgEl('text', { class: r.cls, x: n.textX, y: r.y }, g).textContent = r.text; });
    svgEl('title', {}, g).textContent = n.full;  // the whole text on hover, in case a line was cut

    let drag = null, dragged = false, last = null;
    // the box follows the pointer, also when the view scrolls under it (edge panning)
    const follow = () => {
      if (!drag || !dragged) return;
      moveTo(n.id, drag.x + last.x - drag.px + container.scrollLeft - drag.sl, drag.y + last.y - drag.py + container.scrollTop - drag.st);
    };
    g.addEventListener('pointerdown', ev => {
      if (ev.pointerType === 'touch' || ev.button !== 0) return;  // touch keeps scrolling the page
      drag = { px: ev.clientX, py: ev.clientY, x: box[n.id].x, y: box[n.id].y, sl: container.scrollLeft, st: container.scrollTop };
      last = { x: ev.clientX, y: ev.clientY };
      dragged = false;
      g.setPointerCapture(ev.pointerId);  // keep the drag when the pointer outruns the box
    });
    g.addEventListener('pointermove', ev => {
      if (!drag) return;
      last = { x: ev.clientX, y: ev.clientY };
      if (!dragged && Math.hypot(last.x - drag.px, last.y - drag.py) < 5) return;
      if (!dragged) { dragged = true; g.classList.add('dragging'); container._follow = follow; }
      follow();
    });
    const end = () => { drag = null; container._follow = null; g.classList.remove('dragging'); };
    g.addEventListener('pointerup', end);
    g.addEventListener('pointercancel', end);
    g.addEventListener('click', () => {
      if (dragged) { dragged = false; return; }  // a drag is not a click
      location.hash = n.href;
    });
    g.addEventListener('keydown', ev => {
      if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); location.hash = n.href; return; }
      const step = ev.shiftKey ? 48 : 12;
      const d = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, -step], ArrowDown: [0, step] }[ev.key];
      if (d) { ev.preventDefault(); moveTo(n.id, box[n.id].x + d[0], box[n.id].y + d[1]); }
    });
    const on = () => { light(n.id); if (handlers.onPreview) handlers.onPreview(n.id); };
    const off = () => { light(null); if (handlers.onPreview) handlers.onPreview(null); };
    g.addEventListener('focus', on);
    g.addEventListener('blur', off);
    g.addEventListener('mouseenter', on);
    g.addEventListener('mouseleave', off);
  });
  container.appendChild(svg);
  enableEdgePan(container);
  showMore(container);
  return svg;
}

/* A graph bigger than its window scrolls by itself while the mouse is near the edge, faster the
   nearer it is (also while dragging a box). Touch keeps its own scrolling. */
const PAN = { zone: 70, speed: 16 };

function showMore(box) {
  const m = (on, cls) => (box.parentNode || box).classList.toggle(cls, on);
  m(box.scrollLeft > 2, 'more-left');
  m(box.scrollLeft + box.clientWidth < box.scrollWidth - 2, 'more-right');
  m(box.scrollTop > 2, 'more-up');
  m(box.scrollTop + box.clientHeight < box.scrollHeight - 2, 'more-down');
}

function enableEdgePan(box) {
  if (box._pan) { return; }
  box._pan = true;
  let at = null, frame = 0;
  const push = (pos, size) => (pos < PAN.zone ? -PAN.speed * (1 - Math.max(0, pos) / PAN.zone) : pos > size - PAN.zone ? PAN.speed * (1 - Math.max(0, size - pos) / PAN.zone) : 0);
  const tick = () => {
    frame = 0;
    if (!at) return;
    const r = box.getBoundingClientRect();
    const dx = box.scrollWidth > box.clientWidth ? push(at.x - r.left, box.clientWidth) : 0;
    const dy = box.scrollHeight > box.clientHeight ? push(at.y - r.top, box.clientHeight) : 0;
    if (!dx && !dy) return;
    const before = [box.scrollLeft, box.scrollTop];
    box.scrollLeft += dx;
    box.scrollTop += dy;
    if (box.scrollLeft !== before[0] || box.scrollTop !== before[1]) {
      if (box._follow) box._follow();
      showMore(box);
      frame = requestAnimationFrame(tick);
    }
  };
  box.addEventListener('pointermove', ev => {
    if (ev.pointerType === 'touch') return;
    at = { x: ev.clientX, y: ev.clientY };
    if (!frame) frame = requestAnimationFrame(tick);
  });
  box.addEventListener('pointerleave', () => { at = null; });
  box.addEventListener('scroll', () => showMore(box), { passive: true });
  // The wheel scrolls along the one direction the graph overflows; when it overflows both ways, along
  // the longer one. At the end of that direction (or when it fits) the page scrolls as usual.
  box.addEventListener('wheel', ev => {
    if (ev.ctrlKey) return;  // pinch-zoom of the browser
    const over = { x: box.scrollWidth - box.clientWidth, y: box.scrollHeight - box.clientHeight };
    const axis = over.x > 1 && over.y > 1 ? (over.x >= over.y ? 'x' : 'y') : over.x > 1 ? 'x' : over.y > 1 ? 'y' : null;
    if (!axis) return;
    const unit = ev.deltaMode === 1 ? 16 : ev.deltaMode === 2 ? box.clientHeight : 1;
    const amount = (Math.abs(ev.deltaY) >= Math.abs(ev.deltaX) ? ev.deltaY : ev.deltaX) * unit;
    const key = axis === 'x' ? 'scrollLeft' : 'scrollTop';
    const max = axis === 'x' ? over.x : over.y;
    if ((amount < 0 && box[key] <= 0) || (amount > 0 && box[key] >= max - 1)) return;
    ev.preventDefault();
    box[key] += amount;
    if (box._follow) box._follow();
    showMore(box);
  }, { passive: false });
}
