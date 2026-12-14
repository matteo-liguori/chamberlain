'use strict';
/* The side panel: a plain-words explanation of one box, its citable id, links to neighbours. */
function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  Object.keys(attrs || {}).forEach(k => {
    if (k === 'class') el.className = attrs[k];
    else if (attrs[k] != null) el.setAttribute(k, attrs[k]);
  });
  kids.flat().forEach(k => {
    if (k == null || k === false) return;
    el.appendChild(typeof k === 'string' ? document.createTextNode(k) : k);
  });
  return el;
}

const KIND_LABEL = { view: 'View', stage: 'Pipeline stage', support: 'Code around the flow', module: 'Module', proposal: 'Proposal', step: 'Algorithm step', package: 'Work package', decision: 'Decision' };
const CHANGE_LABEL = { added: 'Added', changed: 'Changed', removed: 'Removed', reads: 'Read only' };
const STATUS_CLASS = { 'done': 't-done', 'in progress': 't-progress', 'planned': 't-planned' };

function link(id, text, cls) {
  return h('a', { href: hashFor(id), class: cls || '' }, text || idLabel(id));
}

function idLabel(id) {
  const b = IDX.box[id];
  if (!b) return id;
  if (b.kind === 'module') return b.path;
  return b.title || id;
}

function tag(text, cls) { return h('span', { class: 'tag ' + (cls || '') }, text); }
function changeTag(c) { return c && c !== 'reads' ? tag(CHANGE_LABEL[c].toUpperCase(), 't-' + c) : null; }
function sketchTag(x) { return x.detail === 'sketch' ? tag('NOT YET DETAILED', '') : null; }
function statusTag(s) { return tag(s.toUpperCase(), STATUS_CLASS[s]); }

/* Prose with package mentions and repository paths turned into links. */
function linkify(text) {
  if (!text) return [];
  const p = currentProposal();
  const re = /(package (\d)|[\w./-]+\.py)/g;
  const out = [];
  let last = 0, m;
  while ((m = re.exec(text))) {
    out.push(text.slice(last, m.index));
    let target = null;
    if (m[2] && p) target = p.id + ':p' + m[2];
    else if (!m[2]) target = 'module:' + m[0];
    out.push(target && IDX.box[target] ? link(target, m[0]) : m[0]);
    last = m.index + m[0].length;
  }
  out.push(text.slice(last));
  return out;
}

/* A section of the side panel. A long list folds away behind its heading, so the panel stays short. */
const FOLD_OVER = 5;
function section(title, ...kids) {
  const body = kids.flat().filter(k => k != null && k !== false);
  if (!body.length) return [];
  const long = body.some(k => k.tagName === 'UL' && k.children.length > FOLD_OVER);
  if (long) return [h('details', { class: 'fold' }, h('summary', {}, title), ...body)];
  return [h('h3', {}, title), ...body];
}
function para(text) { return text ? h('p', {}, linkify(text)) : null; }
function list(items) { return items.length ? h('ul', {}, items.map(x => h('li', {}, x))) : null; }


/* The written material of a plan node (see material.py): its end-of-work report, the files
   attached to it, the rules that apply to it and its branch card. Long texts open on demand. */
function lazyDetails(label, make, cls) {
  const d = h('details', { class: 'fold doc ' + (cls || '') }, h('summary', {}, label));
  d.addEventListener('toggle', () => {
    if (d.open && !d.dataset.shown) { d.dataset.shown = '1'; d.appendChild(make()); }
  });
  return d;
}
function boxOf(t) {
  const p = currentProposal();
  return IDX.box[t] ? t : p && IDX.box[p.id + ':' + t] ? p.id + ':' + t : null;
}
function ruleChips(rule) {
  const named = rule.targets.filter(t => t !== 'all' && boxOf(t));
  return h('p', { class: 'note' }, 'Applies to: ', rule.targets.indexOf('all') >= 0 ? 'the whole plan ' : null,
    named.map(t => [link(boxOf(t), t), ' ']));
}
function ruleDetails(rule) {
  return lazyDetails(rule.title, () => h('div', {}, ruleChips(rule), mdRender(TEXTS['file:' + rule.key])), 'rule');
}
function reportSection(node) {
  const layers = TEXTS['report:' + node.id];
  if (!layers) {
    return node.kind === 'package' && node.status === 'done'
      ? section('End-of-work report', h('p', { class: 'note nodoc' }, 'None yet: a finished package needs one (report ' + node.id + ' FILE).'))
      : [];
  }
  return section('End-of-work report',
    h('h4', {}, 'In plain words'), mdRender(layers.plain, 4),
    h('h4', {}, 'Headline results'), mdRender(layers.results, 4),
    lazyDetails('Technical explanation', () => mdRender(layers.technical, 4), 'tech'));
}
function recordSection(b) {
  if (!b.record) return [];
  const text = TEXTS['record:' + b.record];
  return text ? section('Branch card', lazyDetails(b.record.split('/').pop(), () => mdRender(text), 'card')) : [];
}
function materialBlock(node) {
  const p = currentProposal();
  const own = (node.docs || []).map(d => lazyDetails([d[1], h('span', { class: 'path' }, ' ' + d[0].split(':')[1].replace(/^docs\//, ''))], () => mdRender(TEXTS['file:' + d[0]])));
  const rules = p ? p.rules.filter(r => (node.rules || []).indexOf(r.key) >= 0).map(ruleDetails) : [];
  return [reportSection(node),
    own.length ? section('Attached material (' + own.length + ')', own) : null,
    rules.length ? section('Rules that apply here (' + rules.length + ')', rules) : null,
    recordSection(node)];
}
function stageRules(id) {
  const p = currentProposal();
  const hits = p ? p.rules.filter(r => r.targets.indexOf(id) >= 0) : [];
  return hits.length ? section('Rules that apply to this stage (' + hits.length + ')', hits.map(ruleDetails)) : [];
}

const NO_DOC = 'No description in the code.';
function docLine(m) {
  if (m.doc) return h('div', { class: 'note' }, linkify(m.doc));
  return m.doc === null && !m.planned ? h('div', { class: 'note nodoc' }, NO_DOC) : null;
}

/* Where code falls short of the code-shape rules, in words. */
function ruleSection(rules) {
  const lines = RULE_PINS.filter(r => rules && rules[r[0]]).map(r => rules[r[0]] + ' ' + r[2]);
  return section('Code shape', lines.length ? list(lines) : h('p', { class: 'note' }, 'Nothing to fix.'));
}

function archivedNote(p) {
  return p.archived ? h('p', { class: 'note' }, 'Archived: kept to be read. Its module paths are not checked against the code, and nothing new is added to it.') : null;
}

function plannedTag(m) {
  if (m.sketch) return tag('PLANNED, NAME NOT DECIDED', '');
  if (m.branch) return tag('ONLY ON A BRANCH', '');
  return m.planned ? tag('PLANNED', '') : null;
}

function moduleItem(id) {
  const m = IDX.module[id];
  const c = changeOf(id);
  return [link(id, m.path), ' ', changeTag(c), ' ', plannedTag(m), docLine(m)];
}

function idRow(id) {
  const code = h('code', {}, id);
  const msg = h('span', { class: 'msg', role: 'status' }, '');
  const btn = h('button', { type: 'button', class: 'btn', 'aria-label': 'Copy id ' + id }, 'Copy id');
  const fallback = () => {
    try {
      const r = document.createRange();
      r.selectNodeContents(code);
      const s = window.getSelection();
      s.removeAllRanges(); s.addRange(r);
      msg.textContent = document.execCommand('copy') ? 'Copied' : 'Selected: press Ctrl+C';
    } catch (e) { msg.textContent = 'Selected: press Ctrl+C'; }
  };
  btn.addEventListener('click', () => {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(id).then(() => { msg.textContent = 'Copied'; }, fallback);
    } else fallback();
  });
  return h('div', { class: 'idrow' }, code, btn, msg);
}

/* A hand-written explanation older than the code it is about, and its record link. */
function staleLine(b) {
  if (!b.stale) return null;
  const s = b.stale;
  const when = s.commit ? 'Code changed since this was written: commit ' + s.commit + ' on ' + s.date + '.' : 'Cannot tell how old this is: ' + s.why + '.';
  return h('p', { class: 'stale', role: 'note' }, when + ' Re-read it against the code, then run ', h('code', {}, 'python3 -m tools.designmap confirm ' + b.id), '.');
}
function recordLine(b) {
  return b.record ? h('p', { class: 'note' }, 'Record: ', h('code', {}, b.record)) : null;
}

function head(id, title, tags) {
  const b = IDX.box[id];
  return [h('div', { class: 'kind' }, b.kind === 'symbol' ? (b.what === 'class' ? 'Class' : 'Function') : KIND_LABEL[b.kind] || ''), h('h2', {}, title, ' ', tags), idRow(id), staleLine(b), recordLine(b)];
}

/* Modules the current proposal plans for a stage (shown only with the overlay on). */
function plannedIn(stageId) {
  const p = currentProposal();
  return overlayOn() && p ? p.touches.filter(t => t.new && t.stage === stageId).map(t => t.target) : [];
}

/* Packages (current proposal) that touch any of the given module ids or stage id. */
function packagesTouching(ids) {
  const p = currentProposal();
  if (!p) return [];
  const seen = new Set();
  ids.forEach(id => (p.touchBy[id] || []).forEach(t => t.packages.forEach(k => seen.add(k))));
  return p.packages.filter(k => seen.has(k.id));
}
function pkgChips(pkgs) {
  return pkgs.length ? h('div', { class: 'chips' }, pkgs.map(k => link(k.id, k.local + ' ' + k.title, 'chip'))) : null;
}
function touchBlock(id) {
  const ts = touchesOf(id);
  const p = currentProposal();
  if (!p) return [];
  if (!ts.length) return overlayOn() ? [] : [];
  return section('What the proposal does here', ts.map(t => [
    changeTag(t.change) || tag('READ ONLY', ''), ' ',
    t.note ? para(t.note) : null,
    t.after ? para('With the proposal: ' + t.after) : null,
    t.today ? para('Today: ' + t.today) : null,
    t.packages.length ? h('div', { class: 'note' }, 'Packages: ', t.packages.flatMap((k, i) => [i ? ', ' : '', link(k, localId(k))])) : null,
  ]));
}
function hintTouched(id) {
  const p = currentProposal();
  if (p && !overlayOn() && (p.touchBy[id] || []).length) {
    return h('p', { class: 'note' }, 'The proposal "' + p.title + '" touches this box. Switch to "With this proposal" to see how.');
  }
  return null;
}

/* Function-level facts from the call snapshot. */
function symbolList(keys) {
  return keys.length ? list(keys.map(k => [link(IDX.sym[k].id, symLabel(k)), ' ', ])) : null;
}

const DETAIL = {
  symbol(id) {
    const s = IDX.symbol[id];
    const key = s.mi + ':' + s.code;
    const callers = [...new Set((CALLS.in[key] || []).map(x => x.from))];
    const uses = [...new Set((CALLS.out[key] || []).map(x => x.to))];
    const tests = CALLS.tests[key] || 0;
    return [...head(id, s.name, null),
      s.doc ? para(s.doc) : h('p', { class: 'note nodoc' }, NO_DOC),
      h('p', { class: 'note' }, s.lines + ' lines, in ', link(s.module.id, s.module.path), '.'),
      DATA.calls ? [
        section('Used by (' + callers.length + ')', symbolList(callers), tests ? h('p', { class: 'note' }, tests + ' places in tests use it.') : null),
        section('Uses (' + uses.length + ')', symbolList(uses)),
        DATA.calls.changed.indexOf(s.mi) >= 0 ? h('p', { class: 'stale' }, 'This module changed after the call snapshot was taken, so these lists may be out of date: python3 -m tools.designmap calls') : null,
      ] : h('p', { class: 'note' }, 'No call snapshot: python3 -m tools.designmap calls'),
    ];
  },
  view(id) {
    const b = IDX.box[id];
    const t = {
      code: ['Code', 'Where things live: the harness as it is today, with the code around it. Click a box to go one level down.'],
      algorithm: ['Harness steps', 'The steps from a tick to the report, as the chosen proposal describes them: each step opens the modules that do it.'],
      roadmap: ['Roadmap', 'The proposal as work packages and decisions, in lanes by track, coloured by status.'],
    }[b.name];
    const p = currentProposal();
    return [...head(id, t[0]), para(t[1]),
      b.name !== 'code' && !p ? para('No proposal files were found in docs/designmap/proposals/.') : null,
      p && b.name !== 'code' ? [h('h3', {}, 'Proposal'), para(p.title), archivedNote(p), para(p.summary)] : null];
  },
  stage(id) {
    const s = IDX.stage[id];
    const ts = touchesOf(id);
    const steps = (currentProposal() ? currentProposal().steps : []).filter(x => x.stage === id);
    const calling = DATA.supports.filter(x => x.calls.indexOf(id) >= 0);
    return [...head(id, s.title, changeTag(changeOf(id))), para(s.plain),
      ts.length ? section('Today', para(ts[0].today)) : null,
      ts.length ? section('With this proposal', para(ts[0].after)) : null,
      hintTouched(id),
      section('Modules (' + s.modules.length + ')', list(s.modules.map(moduleItem))),
      section('Planned modules', list(plannedIn(id).map(moduleItem))),
      ruleSection(sumRules(s.modules.map(x => IDX.module[x]))),
      section('Packages touching it', pkgChips(packagesTouching([id, ...s.modules]))),
      section('Algorithm steps here', list(steps.map(x => link(x.id, x.title)))),
      section('Called by', list(calling.map(x => link(x.id, x.title)))),
      stageRules(id)];
  },
  support(id) {
    const s = IDX.support[id];
    return [...head(id, s.title), para(s.plain),
      section('Calls stages', list(s.calls.map(x => link(x, idLabel(x))))),
      ruleSection(sumRules(s.modules.map(x => IDX.module[x]))),
      section('Modules (' + s.modules.length + ')', list(s.modules.map(moduleItem))),
      section('Packages touching it', pkgChips(packagesTouching(s.modules)))];
  },
  module(id) {
    const m = IDX.module[id];
    const p = currentProposal();
    const st = stageOfModule(id);
    const sup = DATA.supports.filter(x => x.modules.indexOf(id) >= 0);
    const stages = DATA.stages.filter(x => x.modules.indexOf(id) >= 0);
    const imports = m.imports.map(i => DATA.modules[i].id);
    const by = IDX.importers[id] || [];
    const steps = p ? p.steps.filter(x => x.modules.indexOf(id) >= 0) : [];
    return [...head(id, baseName(m.path), [changeTag(changeOf(id)), ' ', plannedTag(m)]),
      m.sketch ? h('p', { class: 'note' }, 'Planned by the proposal; the file name is not decided.') : h('p', {}, h('code', {}, m.path), m.branch ? ' (exists only on branch ' + m.branch + ')' : m.planned ? ' (planned; not in the code today)' : ''),
      m.doc ? para(m.doc) : docLine(m),
      m.lines ? h('p', { class: 'note' }, m.lines + ' lines; ' + (m.counts ? m.counts[0] + ' classes, ' + m.counts[1] + ' functions' : m.classes.length + ' classes, ' + m.functions.length + ' functions') + '.') : null,
      touchBlock(id), hintTouched(id),
      m.planned ? null : ruleSection(m.rules),
      section('Stages and code groups', list([...stages, ...sup].map(x => link(x.id, x.title))), !stages.length && !sup.length && st ? list([link(st.id, st.title)]) : null),
      section('Packages touching it', pkgChips(packagesTouching([id]))),
      section('Algorithm steps using it', list(steps.map(x => link(x.id, x.title)))),
      section('Imports (' + imports.length + ')', list(imports.map(x => link(x, IDX.module[x].path)))),
      section('Imported by (' + by.length + ')', list(by.slice(0, 40).map(x => link(x, IDX.module[x].path))), by.length > 40 ? h('p', { class: 'note' }, 'and ' + (by.length - 40) + ' more') : null)];
  },
  step(id) {
    const s = IDX.step[id];
    const kind = { new: 'New with the proposal', replaced: 'Replaced by the proposal', changed: 'Changed by the proposal', same: 'Not changed' }[s.kind];
    return [...head(id, s.title, [s.kind === 'same' ? null : tag(s.kind.toUpperCase(), 't-' + s.kind), ' ', sketchTag(s)]), para(s.plain),
      h('p', { class: 'note' }, kind + '. ', s.stage ? ['Stage: ', link(s.stage, idLabel(s.stage)), '.'] : null),
      section('Waits on an open decision', list(openDecisionsBefore(id).map(d => link(d.id, d.title)))),
      s.needs.length || s.gives.length ? section('Data flow', s.needs.length ? h('p', {}, 'Needs: ' + s.needs.join(', ') + '.') : null, s.gives.length ? h('p', {}, 'Gives: ' + s.gives.join(', ') + '.') : null) : null,
      s.today ? section('Today', para(s.today)) : null,
      s.after ? section('With this proposal', para(s.after)) : null,
      section('Built by packages', pkgChips(s.packages.map(k => IDX.pkg[k]))),
      section('Modules (' + s.modules.length + ')', list(s.modules.filter(m => !plannedHidden(IDX.module[m])).map(moduleItem))),
      materialBlock(s)];
  },
  package(id) {
    const k = IDX.pkg[id];
    const p = k.proposal;
    const lane = p.tracks.find(t => t.id === k.track);
    const unlocks = p.packages.filter(x => x.depends.indexOf(id) >= 0);
    const mods = p.touches.filter(t => t.target.indexOf('module:') === 0 && t.packages.indexOf(id) >= 0);
    const steps = p.steps.filter(s => s.packages.indexOf(id) >= 0);
    return [...head(id, k.local + ': ' + k.title, [statusTag(k.status), ' ', sketchTag(k)]),
      para(k.work),
      k.commit ? h('p', { class: 'note' }, 'Recorded commit: ', h('code', {}, k.commit)) : null,
      section('Waits on an open decision', list(openDecisionsBefore(id).map(d => link(d.id, d.title)))),
      section('Decisions before it', list(p.decisions.filter(d => d.before === id && d.status === 'settled').map(d => [link(d.id, d.title), ' (settled)']))),
      section('Evidence it must produce', para(k.evidence)),
      section('Risks', para(k.risks)),
      section('Track', para(lane.title + '. ' + lane.plain)),
      section('Depends on', pkgChips(k.depends.map(d => IDX.pkg[d]))),
      section('Unlocks', pkgChips(unlocks)),
      section('Algorithm steps it builds', list(steps.map(s => link(s.id, s.title)))),
      section('Modules it touches (' + mods.length + ')', list(mods.map(t => [link(t.target, IDX.module[t.target].path), ' ', changeTag(t.change), t.new ? tag('NEW', 't-new') : null, t.note ? h('div', { class: 'note' }, linkify(t.note)) : null]))),
      materialBlock(k)];
  },
  decision(id) {
    const d = IDX.decision[id];
    const b = IDX.box[d.before];
    return [...head(id, d.title, tag(d.status === 'open' ? 'OPEN' : 'SETTLED', d.status === 'open' ? 't-new' : 't-done')),
      para(d.question),
      h('p', { class: 'note' }, 'Decided by: ' + d.decides + '. Blocks: ', link(d.before, b.kind === 'package' ? b.local + ': ' + b.title : b.title), '.'),
      d.status === 'settled' ? section('Settled', h('p', {}, h('strong', {}, d.chosen + '. '), d.reason)) : section('Still open', para('Nothing downstream can start until this is settled.')),
      section('Options', list(d.options.map(o => [h('strong', {}, o.label + ': '), o.effect]))),
      materialBlock(d)];
  },
  proposal(id) {
    const p = IDX.box[id];
    const counts = {};
    p.packages.forEach(k => { counts[k.status] = (counts[k.status] || 0) + 1; });
    return [...head(id, p.title), para(p.summary),
      archivedNote(p),
      section('Packages', h('p', {}, Object.keys(counts).map(s => counts[s] + ' ' + s).join(', '))),
      section('Tracks', list(p.tracks.map(t => [h('strong', {}, t.title + '. '), t.plain]))),
      section('Rules and procedure (' + p.rules.length + ')', p.rules.map(ruleDetails)),
      recordSection(p)];
  },
};

function renderDetail(id) {
  const box = document.getElementById('detail');
  const b = IDX.box[id];
  box.textContent = '';
  const fn = DETAIL[b.kind] || DETAIL.package;
  [fn(id)].flat(Infinity).forEach(n => { if (n) box.appendChild(typeof n === 'string' ? document.createTextNode(n) : n); });
}
