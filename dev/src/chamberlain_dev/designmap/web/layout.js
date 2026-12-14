'use strict';
/* Place the boxes of a small directed graph (tens of nodes).
   nodes: [{id, w, h, layer?, lane?}]   edges: [{from, to}]
   opt:   {dir: 'right'|'down', gapMain, gapCross, laneGap, maxPerCol, lanes, laneLabels}
   Returns {pos: {id: {x, y}}, width, height, bands: [{start, size, inner}], down}.

   The layers and the order of the boxes inside them come from the dagre library (vendored,
   see web/vendor/README.md), which keeps arrows short and crossings few. Three cases:
   - nodes with a fixed `layer` (the stage columns of the code map): that layer, in input order;
   - `lanes` (the roadmap's tracks): dagre's layers and order, stacked inside fixed lane bands;
   - otherwise dagre's own coordinates, unless a layer is taller than `maxPerCol` boxes, in
     which case it is cut into several columns. */
function layoutGraph(nodes, edges, opt) {
  opt = Object.assign({ dir: 'right', gapMain: 56, gapCross: 16, laneGap: 36, maxPerCol: 0, lanes: 0 }, opt || {});
  const down = opt.dir === 'down';
  const byId = {};
  nodes.forEach((n, i) => { byId[n.id] = n; n.index = i; });
  const real = edges.filter(e => byId[e.from] && byId[e.to] && e.from !== e.to);
  const laneOf = id => (byId[id].lane || 0);
  const main = n => (down ? n.h : n.w);
  const cross = n => (down ? n.w : n.h);
  const pad = 12;

  const fixed = nodes.some(n => n.layer != null);
  const placed = fixed ? fixedLayers(nodes) : dagreLayers(nodes, real, opt, down);
  let columns = placed.cols;
  const tall = opt.maxPerCol && columns.some(c => c.length > opt.maxPerCol);

  if (!fixed && !opt.lanes && !tall) {
    // dagre's own coordinates: straight arrows, compact
    const pos = {};
    let minX = Infinity, minY = Infinity, maxX = 0, maxY = 0;
    nodes.forEach(n => {
      const c = placed.center[n.id];
      pos[n.id] = { x: c.x - n.w / 2, y: c.y - n.h / 2 };
      minX = Math.min(minX, pos[n.id].x); minY = Math.min(minY, pos[n.id].y);
    });
    nodes.forEach(n => {
      pos[n.id].x += pad - minX; pos[n.id].y += pad - minY;
      maxX = Math.max(maxX, pos[n.id].x + n.w); maxY = Math.max(maxY, pos[n.id].y + n.h);
    });
    return { pos, bands: [], down, width: maxX + pad, height: maxY + pad };
  }

  if (tall && !opt.lanes) {
    columns = [];
    placed.cols.forEach(c => {
      for (let i = 0; i < Math.max(1, c.length); i += opt.maxPerCol) columns.push(c.slice(i, i + opt.maxPerCol));
    });
  }

  const labelPad = opt.laneLabels ? 18 : 0;  // room for the lane names above the boxes
  const pos = {};
  const mainOff = [];
  let m = down ? labelPad : 0;
  columns.forEach(c => {
    mainOff.push(m);
    m += Math.max(0, ...c.map(id => main(byId[id]))) + opt.gapMain;
  });
  const mainTotal = Math.max(0, m - opt.gapMain);

  const place = (id, a, b) => { pos[id] = down ? { x: b, y: a } : { x: a, y: b }; };
  let crossTotal = 0;
  const bands = [];
  if (opt.lanes) {
    const extent = new Array(opt.lanes).fill(0);
    columns.forEach(c => {
      for (let l = 0; l < opt.lanes; l++) {
        const ids = c.filter(id => laneOf(id) === l);
        const e = ids.reduce((s, id) => s + cross(byId[id]), 0) + Math.max(0, ids.length - 1) * opt.gapCross;
        extent[l] = Math.max(extent[l], e);
      }
    });
    let off = 0;
    for (let l = 0; l < opt.lanes; l++) {
      const lp = down ? 0 : labelPad;
      bands.push({ start: off, size: extent[l] + 16 + lp, inner: lp });
      off += extent[l] + 16 + lp + opt.laneGap;
    }
    crossTotal = off - opt.laneGap;
    columns.forEach((c, i) => {
      for (let l = 0; l < opt.lanes; l++) {
        let o = bands[l].start + 8 + bands[l].inner;
        c.filter(id => laneOf(id) === l).forEach(id => {
          place(id, mainOff[i], o);
          o += cross(byId[id]) + opt.gapCross;
        });
      }
    });
  } else {
    const ext = c => c.reduce((s, id) => s + cross(byId[id]), 0) + Math.max(0, c.length - 1) * opt.gapCross;
    crossTotal = Math.max(0, ...columns.map(ext));
    columns.forEach((c, i) => {
      let o = (crossTotal - ext(c)) / 2;
      c.forEach(id => { place(id, mainOff[i], o); o += cross(byId[id]) + opt.gapCross; });
    });
  }
  Object.keys(pos).forEach(id => { pos[id].x += pad; pos[id].y += pad; });
  bands.forEach(b => { b.start += pad; });
  return {
    pos, bands, down,
    width: (down ? crossTotal : mainTotal) + 2 * pad,
    height: (down ? mainTotal : crossTotal) + 2 * pad,
  };
}

/* Layers given by the caller: column i holds the nodes with layer i, in input order. */
function fixedLayers(nodes) {
  const top = Math.max(0, ...nodes.map(n => n.layer || 0));
  const cols = [];
  for (let i = 0; i <= top; i++) cols.push(nodes.filter(n => (n.layer || 0) === i).map(n => n.id));
  return { cols, center: {} };
}

/* Layers and in-layer order from dagre. Returns {cols: [[id]], center: {id: {x, y}}}. */
function dagreLayers(nodes, edges, opt, down) {
  const g = new dagre.graphlib.Graph();
  g.setGraph({ rankdir: down ? 'TB' : 'LR', nodesep: opt.gapCross, ranksep: opt.gapMain, edgesep: 10, marginx: 0, marginy: 0 });
  g.setDefaultEdgeLabel(() => ({}));
  nodes.forEach(n => g.setNode(n.id, { width: n.w, height: n.h }));
  edges.forEach(e => g.setEdge(e.from, e.to));
  dagre.layout(g);
  const center = {};
  nodes.forEach(n => { const p = g.node(n.id); center[n.id] = { x: p.x, y: p.y }; });
  const along = id => (down ? center[id].y : center[id].x);
  const across = id => (down ? center[id].x : center[id].y);
  const keys = [...new Set(nodes.map(n => Math.round(along(n.id))))].sort((a, b) => a - b);
  const cols = keys.map(k => nodes.filter(n => Math.round(along(n.id)) === k).map(n => n.id).sort((a, b) => across(a) - across(b)));
  return { cols, center };
}
