'use strict';
/* Data indexes, hash routes, view state.
   Hash grammar (letters, digits, hyphens only):  <route>[--<proposal>][--today]
   <route> is derived from a box id by the build (see DATA.routes); the proposal part is the
   proposal's own route name and is left out for the default proposal; "--today" turns the
   overlay off. An empty or unknown hash shows the Code view. */
const DATA = JSON.parse(document.getElementById('data').textContent);
DATA.proposals = JSON.parse(document.getElementById('plans').textContent);  // the plans ride in their own block
const TEXTS = JSON.parse(document.getElementById('texts').textContent);  // plan reports, files, record cards
const IDX = { box: {}, module: {}, stage: {}, support: {}, proposal: {}, step: {}, pkg: {}, decision: {}, route: {}, importers: {}, symbol: {}, sym: {} };
const CALLS = { out: {}, in: {}, tests: {} };  // keyed 'moduleIndex:symbolCode'

function indexData() {
  DATA.modules.forEach(m => { m.id = m.id || 'module:' + m.path; m.planned = !!m.planned; IDX.box[m.id] = m; IDX.module[m.id] = m; m.kind = 'module'; });
  DATA.modules.forEach((m, mi) => {  // functions and classes are boxes too, so they can be cited
    if (m.planned) return;
    const add = (code, e, what) => {
      const s = { id: m.id + '::' + e[0], kind: 'symbol', what, module: m, mi, code, name: e[0], lines: e[1], doc: e[2], title: e[0] };
      IDX.box[s.id] = s; IDX.symbol[s.id] = s; IDX.sym[mi + ':' + code] = s;
    };
    m.functions.forEach((f, i) => add(i, f, 'function'));
    m.classes.forEach((c, j) => add(1000 + j, c, 'class'));
  });
  if (DATA.calls) {
    const push = (map, k, v) => { (map[k] = map[k] || []).push(v); };
    DATA.calls.edges.forEach(e => {
      push(CALLS.out, e[0] + ':' + e[1], { to: e[2] + ':' + e[3], n: e[4] });
      push(CALLS.in, e[2] + ':' + e[3], { from: e[0] + ':' + e[1], n: e[4] });
    });
    DATA.calls.tests.forEach(t => { CALLS.tests[t[0] + ':' + t[1]] = t[2]; });
  }
  DATA.stages.forEach(s => { IDX.box[s.id] = s; IDX.stage[s.id] = s; s.kind = 'stage'; });
  DATA.supports.forEach(s => { IDX.box[s.id] = s; IDX.support[s.id] = s; s.kind = 'support'; });
  DATA.views.forEach(v => { IDX.box[v.id] = v; v.kind = 'view'; v.name = v.id.slice(5); });
  DATA.proposals.forEach(p => {
    p.boxId = 'proposal:' + p.id;
    p.kind = 'proposal';
    IDX.box[p.boxId] = p; IDX.proposal[p.id] = p;
    p.route = routeOf(p.id);
    p.steps.forEach(s => { s.kind = 'step'; s.proposal = p; IDX.box[s.id] = s; IDX.step[s.id] = s; });
    p.packages.forEach(k => { k.kind = 'package'; k.proposal = p; IDX.box[k.id] = k; IDX.pkg[k.id] = k; });
    p.decisions.forEach(d => { d.kind = 'decision'; d.proposal = p; IDX.box[d.id] = d; IDX.decision[d.id] = d; });
    p.touchBy = {};
    p.touches.forEach(t => { (p.touchBy[t.target] = p.touchBy[t.target] || []).push(t); });
  });
  DATA.modules.forEach((m, i) => { m.index = i; });
  DATA.modules.forEach(m => m.imports.forEach(i => {
    const t = DATA.modules[i];
    (IDX.importers[t.id] = IDX.importers[t.id] || []).push(m.id);
  }));
  Object.keys(IDX.box).forEach(id => { const r = routeOf(id); if (!IDX.route[r]) IDX.route[r] = id; });
}

function routeOf(id) { return id.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, ''); }


/* The state lives in the hash; `state` is its parsed form. */
const state = { id: 'view:code', proposal: null, mode: 'with', ctx: null };

function defaultProposal() { return DATA.proposals.length ? DATA.proposals[0].id : null; }

function parseHash() {
  const parts = location.hash.replace(/^#/, '').split('--');
  let proposal = defaultProposal(), mode = 'with';
  parts.slice(1).forEach(p => {
    if (p === 'today') mode = 'today';
    else {
      const hit = DATA.proposals.find(q => q.route === p);
      if (hit) proposal = hit.id;
    }
  });
  let id = IDX.route[parts[0]] || 'view:code';
  // a proposal's own boxes pin the proposal
  const pin = id.indexOf('proposal:') === 0 ? id.slice(9) : (IDX.step[id] || IDX.pkg[id] || IDX.decision[id] || {}).proposal;
  if (pin) proposal = typeof pin === 'string' ? pin : pin.id;
  return { id, proposal, mode };
}

function hashFor(id, over) {
  const o = Object.assign({ proposal: state.proposal, mode: state.mode }, over || {});
  let h = '#' + routeOf(id);
  if (o.proposal && o.proposal !== defaultProposal()) h += '--' + IDX.proposal[o.proposal].route;
  if (o.mode === 'today') h += '--today';
  return h;
}

/* Which view and level does a box open?  level 0: view; 1: stage/support/step; 2: module. */
function resolve(id) {
  const b = IDX.box[id];
  if (!b) return { view: 'code', level: 0 };
  switch (b.kind) {
    case 'view': return { view: b.name, level: 0 };
    case 'stage': case 'support': return { view: 'code', level: 1, unit: id };
    case 'module': return { view: 'code', level: 2, module: id };
    case 'symbol': return { view: 'code', level: 2, module: b.module.id, sym: id };
    case 'proposal': return { view: 'algorithm', level: 0 };
    case 'step': return { view: 'algorithm', level: 1, step: id };
    default: return { view: 'roadmap', level: 0, sel: id };
  }
}

function currentProposal() { return state.proposal ? IDX.proposal[state.proposal] : null; }
function overlayOn() { return state.mode === 'with' && !!currentProposal(); }

/* Touches of the current proposal for a box id (empty when the overlay is off). */
function touchesOf(id) {
  const p = currentProposal();
  return overlayOn() && p ? (p.touchBy[id] || []) : [];
}
function changeOf(id) {
  const ts = touchesOf(id);
  for (const k of ['removed', 'added', 'changed']) if (ts.some(t => t.change === k)) return k;
  return ts.length ? 'reads' : null;
}
/* Open decisions that block a package or step. */
function openDecisionsBefore(id) {
  const p = currentProposal();
  return p ? p.decisions.filter(d => d.before === id && d.status === 'open') : [];
}
/* A planned module shows only while its own proposal is laid over the code. */
function plannedHidden(m) { return m.planned && !(overlayOn() && m.proposal === state.proposal); }

function localId(id) { return id.split(':').slice(-1)[0]; }
function stageOfModule(modId) {
  // a module several stages use (pipeline.py) belongs to the stage the reader came from
  const from = state.ctx && state.ctx.unit && IDX.box[state.ctx.unit];
  if (from && from.modules && from.modules.indexOf(modId) >= 0) return from;
  const s = DATA.stages.find(x => x.modules.indexOf(modId) >= 0);
  if (s) return s;
  const p = currentProposal();
  if (p) {
    const t = p.touches.find(x => x.target === modId && x.stage);
    if (t) return IDX.stage[t.stage];
  }
  return DATA.supports.find(x => x.modules.indexOf(modId) >= 0) || null;
}
function baseName(path) { return path.split('/').slice(-1)[0]; }
