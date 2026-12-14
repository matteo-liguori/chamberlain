'use strict';
/* Build the scene (nodes, edges, trail, legend) of the current route, for each view and level. */
const BADGE = { added: 'ADDED', changed: 'CHANGED', removed: 'REMOVED' };

/* Rule pins: small markers in the corner of a box where code falls short of the code-shape rules. */
let PINS_ON = true;
const RULE_PINS = [
  ['d', 'D', 'modules with no docstring'],
  ['t', 'T', 'public functions without full type hints'],
  ['i', 'I', 'import-style slips (star, dynamic, via a package __init__)'],
  ['m', 'M', 'places that patch a project module'],
];
function sumRules(mods) {
  const total = {};
  mods.forEach(m => Object.keys(m.rules || {}).forEach(k => { total[k] = (total[k] || 0) + m.rules[k]; }));
  return total;
}
function pinsFor(rules) {
  if (!PINS_ON) return [];
  return RULE_PINS.filter(r => rules && rules[r[0]]).map(r => ({ sym: r[1], n: rules[r[0]], cls: r[0], tip: rules[r[0]] + ' ' + r[2] }));
}

function withStale(badge, unit) {
  return unit && unit.stale ? (badge ? badge + ' - ' : '') + 'CODE CHANGED SINCE WRITTEN' : badge;
}

function pkgBadge(label, ids) {
  const locals = ids.map(k => localId(k)).join(' ');
  return label + (locals ? '  ' + locals : '');
}

function moduleNode(id) {
  const m = IDX.module[id];
  const c = changeOf(id);
  const dir = m.path.split('/').slice(0, -1).join('/');
  const touches = touchesOf(id);
  const pk = [...new Set(touches.flatMap(t => t.packages))];
  let sub = dir + ' - ' + m.lines + ' lines';
  if (m.sketch) sub = 'planned - name not decided';
  else if (m.planned) sub = dir + ' - ' + (m.branch ? 'only on a branch' : 'planned');
  return {
    id, title: baseName(m.path), sub,
    badge: c && c !== 'reads' ? pkgBadge(BADGE[c], pk) : '', pins: pinsFor(m.rules),
    cls: 'n-module ' + (c && c !== 'reads' ? 'k-' + c : '') + (m.sketch ? ' sketch' : ''), href: hashFor(id),
  };
}

function moduleGraph(ids) {
  const set = new Set(ids);
  const edges = [];
  ids.forEach(id => IDX.module[id].imports.forEach(i => {
    const to = DATA.modules[i].id;
    if (set.has(to)) edges.push({ from: id, to });
  }));
  return { nodes: ids.map(moduleNode), edges, opts: { dir: 'right', maxPerCol: 7, label: 'Modules and their imports' } };
}

function unitModules(unit) {
  let ids = unit.modules.slice();
  const p = currentProposal();
  if (overlayOn() && p && unit.kind === 'stage') {
    p.touches.forEach(t => { if (t.new && t.stage === unit.id && ids.indexOf(t.target) < 0) ids.push(t.target); });
  }
  return ids.filter((id, i) => ids.indexOf(id) === i && !plannedHidden(IDX.module[id]));
}

function codeLegend() {
  return [];  // the key panel explains the symbols
}

function sceneCode0() {
  const stages = DATA.stages;
  const nodes = stages.map((s, i) => {
    const c = changeOf(s.id);
    const pk = [...new Set(touchesOf(s.id).flatMap(t => t.packages))];
    return { id: s.id, title: s.title, sub: s.modules.length + ' modules', badge: withStale(c ? pkgBadge(BADGE[c] || 'CHANGED', pk) : '', s), pins: pinsFor(sumRules(s.modules.map(id => IDX.module[id]))), cls: 'n-stage ' + (c ? 'k-' + (c === 'reads' ? 'changed' : c) : ''), href: hashFor(s.id), layer: i, lane: 0 };
  });
  const layerOf = {};
  stages.forEach((s, i) => { layerOf[s.id] = i; });
  let prev = -1;
  const ordered = DATA.supports.map(s => ({ s, mean: s.calls.reduce((a, c) => a + layerOf[c], 0) / Math.max(1, s.calls.length) })).sort((a, b) => a.mean - b.mean);
  ordered.forEach(o => {
    const layer = Math.max(Math.round(o.mean), prev + 1);
    prev = layer;
    nodes.push({ id: o.s.id, title: o.s.title, sub: o.s.modules.length + ' modules', badge: withStale('', o.s), pins: pinsFor(sumRules(o.s.modules.map(id => IDX.module[id]))), cls: 'n-support', href: hashFor(o.s.id), layer, lane: 1 });
  });
  const edges = [];
  for (let i = 0; i + 1 < stages.length; i++) edges.push({ from: stages[i].id, to: stages[i + 1].id });
  DATA.supports.forEach(s => s.calls.forEach(c => edges.push({ from: s.id, to: c, cls: 'e-call' })));
  return { kind: 'graph', nodes, edges, opts: { dir: 'down', lanes: 2, laneLabels: ['From a tick to the report', 'Code around the flow'], label: 'The harness flow and the code around it' }, legend: codeLegend(), trail: [{ id: 'view:code', label: 'Code' }] };
}

function sceneCode1(id) {
  const unit = IDX.box[id];
  const trail = [{ id: 'view:code', label: 'Code' }, { id, label: unit.title }];
  if (!unitModules(unit).length) return { kind: 'message', text: 'No module: this capability is down until a later stage rebuilds it.', legend: [], trail };
  const g = moduleGraph(unitModules(unit));
  return Object.assign({ kind: 'graph', legend: codeLegend(), trail }, g);
}

/* Function-level view of one module: who uses what, from the language-server snapshot. */
let CALLS_VIEW = 'calls';   // 'calls' | 'list'
let CALLS_SHOW = 'both';    // 'inside' | 'callers' | 'callees' | 'both'
const EXTERNAL_CAP = 12;

function symLabel(key) { const s = IDX.sym[key]; return s ? s.module.path.split('/').pop() + ' : ' + s.name : key; }

function sceneCalls(m, sel, trail) {
  const mi = m.index;
  const mine = k => +k.split(':')[0] === mi;
  const own = new Set(), ins = {}, outs = {}, edges = [], nodes = [];
  DATA.calls.edges.forEach(e => {
    const a = e[0] + ':' + e[1], b = e[2] + ':' + e[3];
    if (e[0] === mi && e[2] === mi) { own.add(a); own.add(b); edges.push({ from: a, to: b }); }
    else if (e[2] === mi && (CALLS_SHOW === 'both' || CALLS_SHOW === 'callers')) { own.add(b); ins[a] = (ins[a] || 0) + e[4]; (ins.__e = ins.__e || []).push([a, b]); }
    else if (e[0] === mi && (CALLS_SHOW === 'both' || CALLS_SHOW === 'callees')) { own.add(a); outs[b] = (outs[b] || 0) + e[4]; (outs.__e = outs.__e || []).push([a, b]); }
  });
  const sid = k => IDX.sym[k].id;
  own.forEach(k => {
    const s = IDX.sym[k];
    nodes.push({ id: s.id, title: s.name, sub: s.lines + ' lines' + (s.what === 'class' ? ' - class' : ''), badge: '', cls: 'n-symbol' + (s.id === sel ? ' sel' : ''), href: hashFor(s.id) });
  });
  const external = (counts, list, incoming) => {
    const keys = Object.keys(counts).filter(k => k !== '__e').sort((x, y) => counts[y] - counts[x]);
    const shown = new Set(keys.slice(0, EXTERNAL_CAP));
    shown.forEach(k => {
      const s = IDX.sym[k];
      nodes.push({ id: 'ext:' + k, title: s.name, sub: s.module.path.split('/').pop(), badge: counts[k] > 1 ? counts[k] + ' references' : '', cls: 'n-ext', href: hashFor(s.id) });
    });
    const rest = keys.length - shown.size;
    if (rest > 0) nodes.push({ id: 'more:' + (incoming ? 'in' : 'out'), title: '+' + rest + (incoming ? ' more callers elsewhere' : ' more things it uses'), sub: '', badge: '', cls: 'n-ext', href: hashFor(m.id) });
    (list || []).forEach(([a, b]) => {
      const ext = incoming ? a : b;
      const id = shown.has(ext) ? 'ext:' + ext : 'more:' + (incoming ? 'in' : 'out');
      const edge = incoming ? { from: id, to: sid(b) } : { from: sid(a), to: id };
      if (!edges.some(x => x.from === edge.from && x.to === edge.to)) edges.push(edge);
    });
  };
  external(ins, ins.__e, true);
  external(outs, outs.__e, false);
  const idle = m.functions.length + m.classes.length - own.size;
  const stale = DATA.calls.changed.indexOf(mi) >= 0;
  const legend = [];
  if (idle > 0) legend.push({ cls: '', text: idle + ' definitions with no recorded use are left out (see List).' });
  if (stale) legend.push({ cls: '', text: 'This module changed after the call snapshot, so its arrows may be out of date.' });
  return { kind: 'graph', nodes, edges, moduleLevel: true, legend, trail, opts: { dir: 'right', maxPerCol: 9, label: 'What the functions of ' + m.path + ' use and are used by' } };
}

function callCounts(key) {
  const inn = new Set((CALLS.in[key] || []).map(x => x.from)), out = new Set((CALLS.out[key] || []).map(x => x.to));
  return [inn.size, out.size, CALLS.tests[key] || 0];
}

function sceneModule(id, sel) {
  const m = IDX.module[id];
  let trail;
  if (state.ctx && state.ctx.step && IDX.step[state.ctx.step] && IDX.step[state.ctx.step].modules.indexOf(id) >= 0) {
    const s = IDX.step[state.ctx.step];
    trail = [{ id: 'view:algorithm', label: 'Harness steps' }, { id: s.id, label: s.title }];
  } else {
    const st = stageOfModule(id);
    trail = [{ id: 'view:code', label: 'Code' }];
    if (st) trail.push({ id: st.id, label: st.title });
  }
  trail.push({ id, label: baseName(m.path) });
  if (sel) trail.push({ id: sel, label: IDX.symbol[sel].name });
  if (DATA.calls && CALLS_VIEW === 'calls' && !m.planned) return sceneCalls(m, sel, trail);
  return { kind: 'table', module: m, moduleLevel: true, legend: [], trail, sel };
}

function stepNodeSpec(s, today) {
  let badge = '', cls = 'n-step';
  if (!today) {
    if (s.kind === 'new') { badge = 'NEW'; cls += ' k-added'; }
    else if (s.kind === 'changed') { badge = 'CHANGED'; cls += ' k-changed'; }
  } else if (s.kind === 'replaced') { badge = 'REPLACED'; cls += ' k-removed'; }
  else if (s.kind === 'changed') { badge = 'CHANGES'; cls += ' k-changed'; }
  const wait = openDecisionsBefore(s.id).length;
  if (wait) badge = (badge ? badge + ' - ' : '') + 'WAITS ON A DECISION';
  badge = withStale(badge, s);
  if (s.detail === 'sketch') cls += ' sketch';
  if (wait) cls += ' wait';
  return { id: s.id, title: s.title, sub: s.detail === 'sketch' ? 'not yet detailed' : idLabel(s.stage), badge, cls, href: hashFor(s.id) };
}

function needProposal(view) {
  return { kind: 'message', text: 'The ' + view + ' view shows a proposed design. No proposal file was found in docs/designmap/proposals/; the Code view is the base map.', legend: [], trail: [{ id: 'view:' + view, label: view[0].toUpperCase() + view.slice(1) }] };
}

function sceneAlgorithm0() {
  const p = currentProposal();
  if (!p) return needProposal('algorithm');
  const today = state.mode === 'today';
  const flow = today ? p.flow.today : p.flow.proposal;
  const ok = s => s.in === 'both' || s.in === (today ? 'today' : 'proposal');
  const steps = p.steps.filter(ok);
  const edges = flow.map(e => ({ from: e[0], to: e[1] }));
  return { kind: 'graph', nodes: steps.map(s => stepNodeSpec(s, today)), edges, opts: { dir: 'down', label: 'Algorithm flowchart' }, legend: [], trail: [{ id: 'view:algorithm', label: 'Harness steps' }] };
}

function sceneAlgorithm1(id) {
  const s = IDX.step[id];
  const g = moduleGraph(s.modules.filter(m => !plannedHidden(IDX.module[m])));
  return Object.assign({ kind: 'graph', legend: codeLegend(), trail: [{ id: 'view:algorithm', label: 'Harness steps' }, { id, label: s.title }] }, g);
}

function sceneRoadmap(sel) {
  const p = currentProposal();
  if (!p) return needProposal('roadmap');
  const today = state.mode === 'today';
  const lane = {};
  p.tracks.forEach((t, i) => { lane[t.id] = i; });
  const cls = { 'done': 's-done', 'in progress': 's-prog', 'planned': 's-plan' };
  const trackName = k => p.tracks.find(t => t.id === k.track).title.split(':')[0];
  const nodes = p.packages.map(k => {
    const wait = openDecisionsBefore(k.id).length;
    return {
      id: k.id, title: k.local + ': ' + k.title, sub: trackName(k) + (k.detail === 'sketch' ? ' - not yet detailed' : ''),
      badge: withStale(k.status.toUpperCase() + (wait ? ' - WAITS ON A DECISION' : ''), k),
      cls: 'n-package ' + cls[k.status] + (k.detail === 'sketch' ? ' sketch' : '') + (wait ? ' wait' : '') + (today && k.status !== 'done' ? ' dim' : '') + (k.id === sel ? ' sel' : ''),
      href: hashFor(k.id), lane: lane[k.track],
    };
  });
  const edges = [];
  const byPkg = {};
  p.decisions.forEach(d => { if (IDX.pkg[d.before]) (byPkg[d.before] = byPkg[d.before] || []).push(d); });
  p.decisions.forEach(d => {
    const k = IDX.pkg[d.before];
    if (!k) return;
    nodes.push({
      id: d.id, title: d.title, sub: d.status === 'open' ? d.decides + ' decides' : d.chosen, badge: d.status === 'open' ? 'OPEN DECISION' : 'SETTLED',
      shape: 'diamond', mark: d.status === 'open' ? '?' : '\u2713', cls: 'n-decision dm ' + d.status + (d.id === sel ? ' sel' : ''), href: hashFor(d.id), lane: lane[k.track],
    });
    k.depends.forEach(dep => edges.push({ from: dep, to: d.id }));
    edges.push({ from: d.id, to: k.id });
  });
  p.packages.forEach(k => { if (!byPkg[k.id]) k.depends.forEach(d => edges.push({ from: d, to: k.id })); });
  const trail = [{ id: 'view:roadmap', label: 'Roadmap' }];
  if (sel) { const b = IDX.box[sel]; trail.push({ id: sel, label: b.kind === 'package' ? b.local + ': ' + b.title : b.title }); }
  return {
    kind: 'graph', nodes, edges, opts: { dir: 'right', lanes: p.tracks.length, laneLabels: p.tracks.map(t => t.title), label: 'Work packages and their dependencies' },
    legend: [],
    trail,
  };
}

function buildScene(id) {
  const r = resolve(id);
  let scene;
  if (r.view === 'code') scene = r.level === 0 ? sceneCode0() : r.level === 1 ? sceneCode1(r.unit) : sceneModule(r.module, r.sym);
  else if (r.view === 'algorithm') scene = r.level === 0 ? sceneAlgorithm0() : sceneAlgorithm1(r.step);
  else scene = sceneRoadmap(r.sel || null);
  scene.view = r.view;
  scene.id = id;
  return scene;
}

function renderModuleTable(container, m) {
  container.textContent = '';
  const wrap = h('div', { class: 'tablewrap' });
  if (m.sketch) wrap.appendChild(h('p', { class: 'msgbox' }, 'The proposal plans a module here, but its file name is not decided yet.'));
  else if (m.branch) wrap.appendChild(h('p', { class: 'msgbox' }, 'This file exists only on the branch ' + m.branch + ', not on main.'));
  else if (m.planned) wrap.appendChild(h('p', { class: 'msgbox' }, 'This module is planned by the proposal; it is not in the code today.'));
  const rows = [];
  m.classes.forEach((c, j) => rows.push(['class', c, 1000 + j]));
  m.functions.forEach((f, i) => rows.push(['function', f, i]));
  if (!rows.length && m.counts) {
    wrap.appendChild(h('p', { class: 'msgbox' }, 'Not included in this build: ' + m.counts[0] + ' classes and ' + m.counts[1] + ' functions (the page leaves out the definitions of modules that no stage, step or proposal names, to stay small).'));
  } else if (rows.length) {
    const calls = !!DATA.calls && !m.planned;
    const head = ['Kind', 'Name', 'Lines'].map((x, i) => h('th', { class: i === 2 ? 'num' : '' }, x));
    if (calls) head.push(h('th', { class: 'num', title: 'how many other functions or classes use this' }, 'Used by'), h('th', { class: 'num', title: 'how many functions or classes this uses' }, 'Uses'), h('th', { class: 'num', title: 'places in tests that use it' }, 'Tests'));
    head.push(h('th', {}, 'What it does'));
    wrap.appendChild(h('table', { class: 'defs' },
      h('thead', {}, h('tr', {}, head)),
      h('tbody', {}, rows.map(r => {
        const cells = [h('td', {}, r[0]), h('td', { class: 'name' }, link(m.id + '::' + r[1][0], r[1][0])), h('td', { class: 'num' }, String(r[1][1]))];
        if (calls) callCounts(m.index + ':' + r[2]).forEach(n => cells.push(h('td', { class: 'num' }, n ? String(n) : '')));
        cells.push(h('td', r[1][2] === null ? { class: 'nodoc' } : {}, r[1][2] === null ? NO_DOC : r[1][2] || ''));
        return h('tr', {}, cells);
      }))));
  } else if (!m.planned) wrap.appendChild(h('p', { class: 'msgbox' }, 'No top-level classes or functions.'));
  container.appendChild(wrap);
}
