import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";

const script = readFileSync(new URL("../../src/chamberlain/surface/viewer/static/report.js", import.meta.url), "utf8");
const today = "2026-11-28";
const yesterday = "2026-11-27";
const started = today + "T09:00:00Z";
const morning = { run: "morning", schedule: "morning", state: "running", started_at: started };
const afternoon = { run: "afternoon", schedule: "afternoon", state: "incomplete", finished_at: today + "T14:06:00Z" };

class Element {
  constructor(tag, attrs) {
    this.tag = tag;
    this.attrs = attrs;
    this.children = [];
    this.listeners = new Map();
    this.classList = { toggle() {} };
    this.text = attrs.text || "";
  }
  get firstChild() { return this.children[0]; }
  get nextSibling() { return this.parent.children[this.parent.children.indexOf(this) + 1]; }
  get isConnected() { return this.tag === "document" || !!this.parent?.isConnected; }
  get textContent() { return this.text + this.children.map(child => child.textContent).join(""); }
  set textContent(text) { this.text = text; this.replaceChildren(); }
  addEventListener(name, handler) { this.listeners.set(name, handler); }
  emit(name) { this.listeners.get(name)(); }
  remove() {
    if (!this.parent) return;
    this.parent.children.splice(this.parent.children.indexOf(this), 1);
    this.parent = null;
  }
  insertBefore(child, sibling) {
    child.remove();
    child.parent = this;
    this.children.splice(sibling ? this.children.indexOf(sibling) : this.children.length, 0, child);
  }
  appendChild(child) { this.insertBefore(child); }
  append(...children) { children.forEach(child => this.appendChild(asElement(child))); }
  replaceChildren(...children) {
    [...this.children].forEach(child => child.remove());
    this.append(...children);
  }
  find(predicate) {
    if (predicate(this)) return this;
    for (const child of this.children) {
      const result = child.find(predicate);
      if (result) return result;
    }
  }
}

function asElement(child) { return typeof child === "string" ? new Element("text", { text: child }) : child; }

function el(tag, attrs, ...children) {
  const node = new Element(tag, attrs);
  node.append(...children);
  return node;
}

function report(title, version = 2) {
  return { report: { title, version, schedule: "morning", started_at: started,
    blocks: [{ text: "Report text", style: "plain" }] } };
}

function setup() {
  const document = el("document", {});
  const draft = el("textarea", {});
  const requests = [];
  const timers = new Map();
  let timerId = 0;
  let refreshes = 0;
  const V = {
    el,
    empty: text => el("p", { text }),
    problem: error => el("p", { text: error.message }),
    markdown: text => el("p", { text }),
    dayLabel: day => day,
    fullScreen: () => {},
    drawLargerCards: parent => parent.replaceChildren(),
    owner: { mount: () => draft, refresh: () => { refreshes++; } },
    api: (method, path) => new Promise(resolve => requests.push({ method, path, resolve })),
  };
  vm.runInNewContext(script, {
    window: { ChamberlainViewer: V }, document, queueMicrotask,
    setTimeout: (fn, delay) => { timers.set(++timerId, { fn, delay }); return timerId; },
    clearTimeout: id => timers.delete(id),
  });
  const front = V.reportFront();
  document.append(front.cards, front.reports);
  return {
    document, front, draft, requests, timers,
    refreshes: () => refreshes,
    tick: () => {
      assert.equal(timers.size, 1);
      const [[id, timer]] = timers;
      timers.delete(id);
      timer.fn();
    },
    reply: async (path, payload) => {
      const request = requests.shift();
      assert.equal(request.method, "GET");
      assert.equal(request.path, path);
      request.resolve(payload);
      await new Promise(resolve => setImmediate(resolve));
    },
  };
}

test("the mounted report follows live pass and report changes without disturbing owner input", async () => {
  const page = setup();
  const base = { today, day: today, report_days: [today, yesterday], timezone: "UTC",
    permission_tidy: [{ action: "act_keep", title: "Example" }] };
  const archived = report("Legacy report", 1);
  await Promise.resolve();
  await page.reply("/api/report", { ...base, passes: [morning], runs: [archived] });
  assert.match(page.front.reports.textContent, /Morning pass running/);

  page.draft.value = "Unsent owner edit";
  const permissionButton = page.front.cards.find(node => node.tag === "button");
  page.tick();
  page.document.hidden = true;
  page.document.emit("visibilitychange");
  page.document.hidden = false;
  page.document.emit("visibilitychange");
  assert.equal(page.requests.length, 1, "visibility changes must not start a second in-flight refresh");
  await page.reply("/api/report", { ...base, passes: [afternoon], runs: [archived, report("First daily draft")] });
  assert.doesNotMatch(page.front.reports.textContent, /Morning pass running/);
  assert.match(page.front.reports.textContent, /Afternoon pass stopped at 14:06/);
  assert.match(page.front.reports.textContent, /First daily draft/);

  const earlier = page.front.reports.find(node => node.tag === "details");
  const earlierReport = earlier.find(node => node.tag === "article");
  const status = page.front.reports.find(node => node.attrs.class === "report-status muted");
  earlier.open = true;
  page.tick();
  await page.reply("/api/report", { ...base, passes: [afternoon], runs: [archived, report("Updated in chat")] });
  assert.match(page.front.reports.textContent, /Updated in chat/);
  assert.equal(earlier.open, true);
  assert.equal(earlier.find(node => node.tag === "article"), earlierReport);
  assert.equal(page.front.reports.find(node => node.attrs.class === "report-status muted"), status);
  assert.equal(page.front.cards.find(node => node.tag === "button"), permissionButton);
  assert.equal(page.front.cards.find(node => node.tag === "textarea"), page.draft);
  assert.equal(page.draft.value, "Unsent owner edit");
  assert.equal(page.refreshes(), 1, "report polling leaves owner-card refresh to its own lifecycle");

  const selector = page.front.reports.find(node => node.tag === "select");
  selector.value = yesterday;
  selector.emit("change");
  await page.reply("/api/reports?day=" + yesterday, { day: yesterday, passes: [], runs: [report("Selected history")] });
  page.document.hidden = true;
  page.document.emit("visibilitychange");
  assert.equal(page.timers.size, 0);
  page.document.hidden = false;
  page.document.emit("visibilitychange");
  await page.reply("/api/report", { ...base, passes: [], runs: [report("New today")] });
  assert.equal(selector.value, yesterday);
  assert.match(page.front.reports.textContent, /Selected history/);
  assert.doesNotMatch(page.front.reports.textContent, /New today/);

  page.front.reports.remove();
  page.tick();
  assert.equal(page.requests.length, 0);
  assert.equal(page.timers.size, 0);
});

test("the front page shows the upkeep line and the update note only while they are set", async () => {
  const page = setup();
  const base = { today, day: today, report_days: [today], timezone: "UTC", permission_tidy: [], passes: [], runs: [] };
  const line = "Upkeep: 26 open cards · 4 not checked in 7+ days · all events this week have a category";
  const note = "Chamberlain was updated since this tool server started.";
  await Promise.resolve();
  await page.reply("/api/report", { ...base, upkeep: { line, at: started }, restart_needed: note });
  const upkeep = page.front.reports.find(node => node.attrs.class === "upkeep-line muted");
  const restart = page.front.reports.find(node => node.attrs.class === "warn" && node.tag === "p");
  assert.equal(upkeep.textContent, line);
  assert.equal(upkeep.hidden, false);
  assert.equal(restart.textContent, note);
  assert.equal(restart.hidden, false);

  page.tick();
  await page.reply("/api/report", { ...base, upkeep: null, restart_needed: null });
  assert.equal(upkeep.hidden, true);
  assert.equal(restart.hidden, true);
});
