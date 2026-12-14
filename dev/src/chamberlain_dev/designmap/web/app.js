'use strict';
/* Wire everything: read the hash, build the scene, draw it, keep the side panel in step. */
indexData();

const VIEW_TITLE = { code: 'Code', algorithm: 'Harness steps', roadmap: 'Roadmap' };
const VIEW_NOTE = {
  code: 'Where things live: stages, modules, functions.',
  algorithm: 'What happens from a tick to the report, in order, as the proposal describes it.',
  roadmap: 'Who does what and when: work packages and decisions.',
};
let scene = null;

function renderTabs() {
  const nav = document.getElementById('tabs');
  nav.textContent = '';
  DATA.views.forEach(v => {
    const a = h('a', { href: hashFor(v.id) }, VIEW_TITLE[v.name]);
    if (scene.view === v.name) a.setAttribute('aria-current', 'page');
    nav.appendChild(a);
  });
  document.getElementById('tabnote').textContent = VIEW_NOTE[scene.view];
}

function renderControls() {
  const box = document.getElementById('controls');
  box.textContent = '';
  if (!DATA.proposals.length) {
    box.appendChild(h('span', { class: 'note' }, 'No proposal files in docs/designmap/proposals/: showing the code as it is.'));
    return;
  }
  const sel = h('select', { id: 'proposal', 'aria-label': 'Proposal' }, DATA.proposals.map(p => {
    const o = h('option', { value: p.id }, p.title);
    if (p.id === state.proposal) o.selected = true;
    return o;
  }));
  sel.addEventListener('change', () => {
    const b = IDX.box[state.id];
    const pinned = b.proposal || b.kind === 'proposal';
    location.hash = hashFor(pinned ? 'view:' + resolve(state.id).view : state.id, { proposal: sel.value });
  });
  const seg = h('span', { class: 'seg', role: 'group', 'aria-label': 'Overlay' });
  [['today', 'Today'], ['with', 'With this proposal']].forEach(m => {
    const btn = h('button', { type: 'button', 'aria-pressed': String(state.mode === m[0]) }, m[1]);
    btn.addEventListener('click', () => { location.hash = hashFor(state.id, { mode: m[0] }); });
    seg.appendChild(btn);
  });
  box.appendChild(h('span', {}, h('label', { for: 'proposal' }, 'Proposal'), sel));
  box.appendChild(seg);
  const pins = h('input', { type: 'checkbox', id: 'pins' });
  pins.checked = PINS_ON;
  pins.addEventListener('change', () => { PINS_ON = pins.checked; render(); });
  if (scene.moduleLevel && DATA.calls) {
    const mode = h('span', { class: 'seg', role: 'group', 'aria-label': 'Module view' });
    [['calls', 'Calls'], ['list', 'List']].forEach(m => {
      const b = h('button', { type: 'button', 'aria-pressed': String(CALLS_VIEW === m[0]) }, m[1]);
      b.addEventListener('click', () => { CALLS_VIEW = m[0]; render(); });
      mode.appendChild(b);
    });
    box.appendChild(mode);
    if (CALLS_VIEW === 'calls') {
      const show = h('select', { id: 'callsshow', 'aria-label': 'Which calls to show' }, [['both', 'Callers and what it uses'], ['callers', 'Only who uses it'], ['callees', 'Only what it uses'], ['inside', 'Only inside this module']].map(o => {
        const op = h('option', { value: o[0] }, o[1]);
        if (CALLS_SHOW === o[0]) op.selected = true;
        return op;
      }));
      show.addEventListener('change', () => { CALLS_SHOW = show.value; render(); });
      box.appendChild(show);
    }
  }
  box.appendChild(h('span', {}, pins, ' ', h('label', { for: 'pins', title: 'Small markers on a box where its code falls short of the code-shape rules' }, 'Rule pins')));
}

function renderCrumbs() {
  const nav = document.getElementById('crumbs');
  nav.textContent = '';
  scene.trail.forEach((c, i) => {
    if (i) nav.appendChild(h('span', { class: 'sep', 'aria-hidden': 'true' }, '>'));
    if (i === scene.trail.length - 1) nav.appendChild(h('span', { 'aria-current': 'location' }, c.label));
    else nav.appendChild(h('a', { href: hashFor(c.id) }, c.label));
  });
}

/* The box to explain for a hovered graph box: other modules' functions stand in for the real one. */
function previewId(id) {
  if (!id) return null;
  if (id.indexOf('ext:') === 0) return IDX.sym[id.slice(4)] ? IDX.sym[id.slice(4)].id : null;
  return IDX.box[id] ? id : null;
}

function layoutKey() { return scene.id + '|' + state.proposal + '|' + state.mode; }

function renderLegend() {
  const box = document.getElementById('legend');
  box.textContent = '';
  scene.legend.filter(l => !l.cls).forEach(l => box.appendChild(h('span', {}, l.text)));
  if (scene.kind === 'graph' && hasMoved(layoutKey())) {  // only once a box has been moved
    const reset = h('button', { type: 'button', class: 'linkbtn' }, 'Reset layout');
    reset.addEventListener('click', () => { resetLayout(layoutKey()); render(); });
    box.appendChild(reset);
  }
}

function renderRules() {
  const box = document.getElementById('rules');
  box.textContent = '';
  const p = currentProposal();
  const rules = p ? p.rules : [];
  box.appendChild(h('summary', {}, 'Rules and procedure (' + rules.length + ')'));
  box.appendChild(h('p', { class: 'note' }, 'Rules and procedure of this plan that are not about one stage or package, each linked to what it affects. Stage-specific derivations and specs are on their own boxes.'));
  if (!rules.length) box.appendChild(h('p', {}, 'None yet (a file in rules/ with an "Applies to:" line).'));
  rules.forEach(r => box.appendChild(ruleDetails(r)));
}

function renderChecks() {
  const box = document.getElementById('checks');
  box.textContent = '';
  const p = currentProposal();
  const list = DATA.warnings.filter(w => !w.proposal || (p && w.proposal === p.id));
  box.appendChild(h('summary', {}, 'Checks (' + list.length + ')'));
  const groups = [
    ['stale', 'Explanations older than the code they are about'],
    ['unconfirmed', 'Explanations never checked against the code'],
    ['unanchored', 'Explanations that name no module'],
    ['unmapped', 'Code that is in no stage and no group'],
    ['undocumented', 'Modules with no docstring'],
    ['untyped', 'Public functions without full type hints'],
    ['imports', 'Import-style slips'],
    ['patching', 'Patching of project modules'],
    ['needs', 'Data a step needs that nothing earlier gives'],
    ['tracks', 'Modules changed from both tracks'],
    ['evidence', 'Detailed packages with no evidence'],
    ['commit', 'Done packages with no commit recorded'],
    ['noreport', 'Done packages with no end-of-work report'],
    ['layers', 'Reports missing one of their three layers'],
    ['oldreport', 'Reports of packages that are not done'],
    ['unattached', 'Plan files that belong to no node'],
    ['dangling', 'Links to something that does not exist'],
    ['owner', 'Open decisions that name nobody who decides'],
  ];
  box.appendChild(h('p', { class: 'note' }, 'The findings below are warnings only: they never stop the build.'));
  groups.forEach(g => {
    const items = list.filter(w => w.kind === g[0]);
    if (!items.length) return;
    box.appendChild(h('h4', {}, g[1] + ' (' + items.length + ')'));
    box.appendChild(h('ul', {}, items.map(w => h('li', {}, w.text + ' ', link(w.ref, 'open')))));
  });
  if (!list.length) box.appendChild(h('p', {}, 'No findings.'));
}

function renderFoot() {
  const shown = DATA.modules.filter(m => !m.planned).length;
  const fresh = DATA.meta.freshness === 'skipped' ? ' The check for explanations older than the code was skipped (no git).' : '';
  document.getElementById('foot').textContent = 'Read from the code: ' + (shown + DATA.meta.hidden) + ' Python modules, ' + shown + ' on the map (package __init__ files left off).' + fresh;
}

function render() {
  const wasNode = document.activeElement && document.activeElement.closest && document.activeElement.closest('.node');
  const parsed = parseHash();
  state.id = parsed.id; state.proposal = parsed.proposal; state.mode = parsed.mode;
  const r = resolve(state.id);
  if (r.step) state.ctx = { step: r.step };
  else if (r.unit) state.ctx = { unit: r.unit };
  else if (!r.module) state.ctx = null;
  scene = buildScene(state.id);
  renderTabs(); renderControls(); renderCrumbs(); renderLegend(); renderRules(); renderChecks(); renderKey(); renderFoot();
  const graph = document.getElementById('graph');
  const panelId = scene.trail[scene.trail.length - 1].id;
  const showDefault = () => renderDetail(IDX.box[panelId] ? panelId : state.id);
  if (scene.kind === 'graph') {
    drawGraph(graph, scene.nodes, scene.edges, Object.assign({ key: layoutKey() }, scene.opts), { onMoved: renderLegend, onPreview: id => { const shown = previewId(id); if (shown) renderDetail(shown); else showDefault(); } });
  } else if (scene.kind === 'table') {
    renderModuleTable(graph, scene.module);
  } else {
    graph.textContent = '';
    graph.appendChild(h('p', { class: 'msgbox' }, scene.text));
  }
  showDefault();
  if (wasNode) {
    const first = graph.querySelector('.node');
    if (first) first.focus({ preventScroll: true });
  }
}

window.addEventListener('hashchange', render);
render();
