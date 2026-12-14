'use strict';
/* The key: every symbol and colour on the page, explained in plain words. The swatches are
   drawn with the same classes as the real boxes, so they cannot drift from the page's styles. */
function keySvg(w, h, ...kids) {
  const svg = svgEl('svg', { width: w, height: h, viewBox: `0 0 ${w} ${h}`, 'aria-hidden': 'true' });
  kids.forEach(k => svg.appendChild(k));
  return svg;
}

let keySerial = 0;
function keyBox(cls, shape) {
  const g = svgEl('g', { class: 'node ' + cls });
  if (shape === 'diamond') {
    svgEl('polygon', { class: 'diamond', points: '4,14 18,1 32,14 18,27' }, g);
    svgEl('text', { class: 'qmark', x: 18, y: 18, 'text-anchor': 'middle' }, g).textContent = cls.indexOf('settled') >= 0 ? '✓' : '?';
    return keySvg(36, 28, g);
  }
  const kind = shapeKind(cls), outline = shapePath(kind, 74, 24);
  const defs = svgEl('defs');
  const clip = svgEl('clipPath', { id: 'kc-' + keySerial }, defs);
  svgEl('path', { d: outline }, clip);
  g.setAttribute('transform', 'translate(1,2)');
  svgEl('path', { class: 'box', d: outline }, g);
  svgEl('rect', { class: 'bar', width: 7, height: 24, 'clip-path': `url(#kc-${keySerial++})` }, g);
  svgEl('text', { class: 't1', x: kind === 'support' ? 24 : kind === 'stage' ? 18 : 14, y: 17 }, g).textContent = 'Name';
  return keySvg(78, 28, defs, g);
}

function keyEdge(cls) {
  const defs = svgEl('defs');
  const m = svgEl('marker', { id: 'key-arrow', viewBox: '0 0 10 10', refX: 9, refY: 5, markerWidth: 10, markerHeight: 10, markerUnits: 'userSpaceOnUse', orient: 'auto' }, defs);
  svgEl('path', { d: 'M0,0 L10,5 L0,10 z', class: 'arrowhead' }, m);
  const color = cls.indexOf('in') === 0 ? ' in' : cls.indexOf('out') === 0 ? ' out' : '';
  const p = svgEl('path', { d: 'M3,14 L58,14', class: 'edge ' + (color ? 'hot' + color : cls), 'marker-end': 'url(#key-arrow)' });
  if (color) { p.style.strokeWidth = '3.2'; p.style.opacity = '1'; p.style.stroke = color === ' in' ? 'var(--focus)' : 'var(--accent)'; }
  return keySvg(66, 28, defs, p);
}

function keyPin(cls, label) {
  const g = svgEl('g', { class: 'pin pin-' + cls });
  svgEl('rect', { x: 1, y: 6, width: 30, height: 15, rx: 4 }, g);
  svgEl('text', { x: 16, y: 17, 'text-anchor': 'middle' }, g).textContent = label;
  return keySvg(34, 28, g);
}

function keyItem(sw, text) {
  return h('div', { class: 'key-item' }, sw, h('span', {}, text));
}
function keyGroup(title) { return h('div', { class: 'key-group' }, title); }

const PIN_KEY = [
  ['d', 'D n', 'modules with no docstring'],
  ['t', 'T n', 'functions without full type hints'],
  ['i', 'I n', 'import slips'],
  ['m', 'M n', 'places that patch another module'],
];

function keyFor(scene) {
  const on = overlayOn();
  const item = keyItem;
  if (scene.view === 'code' && scene.kind === 'graph' && scene.moduleLevel) {
    return [item(keyBox('n-symbol'), 'Function or class here'), item(keyBox('n-ext'), 'In another module'), item(keyEdge('edge'), 'A uses B')];
  }
  if (scene.view === 'code') {
    return [item(keyBox('n-stage'), 'Pipeline stage'), item(keyBox('n-support'), 'Code around the flow'), item(keyBox('n-module'), 'Python file'),
      item(keyEdge('edge'), 'Next stage / A imports B'), item(keyEdge('edge e-call'), 'Imports from a stage'),
      ...(on ? [item(keyBox('k-added'), 'New'), item(keyBox('k-changed'), 'Changed'), item(keyBox('k-removed'), 'Removed'), item(keyBox('n-module sketch'), 'Planned')] : []),
      item(h('span', {}, 'Pins (n = how many in this code):'), ''), ...PIN_KEY.map(p => item(keyPin(p[0], p[1]), p[2]))];
  }
  if (scene.view === 'algorithm') {
    return [item(keyBox('n-step'), 'Step'),
      ...(state.mode === 'today' ? [item(keyBox('n-step k-removed'), 'Replaced')] : [item(keyBox('n-step k-added'), 'New')]),
      item(keyBox('n-step k-changed'), 'Changed'), item(keyBox('n-step sketch'), 'Sketch, not worked out'),
      item(keyEdge('edge'), 'Next step (a loop back = repeat)')];
  }
  return [item(keyBox('n-package s-done'), 'Done'), item(keyBox('n-package s-prog'), 'In progress'), item(keyBox('n-package s-plan'), 'Planned'),
    item(keyBox('n-package s-plan sketch'), 'Sketch'),
    item(keyBox('dm open', 'diamond'), 'Open decision'), item(keyBox('dm settled', 'diamond'), 'Answered'),
    item(keyEdge('edge'), 'A before B')];
}

function renderKey() {
  const box = document.getElementById('key');
  box.textContent = '';
  box.appendChild(h('summary', {}, 'Key'));
  box.appendChild(h('div', { class: 'key-grid' }, keyFor(scene)));
}
