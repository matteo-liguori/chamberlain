import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";

const script = readFileSync(
  new URL("../../src/chamberlain/surface/viewer/static/owner.js", import.meta.url),
  "utf8",
);

class Element {
  constructor(tag, attrs = {}) {
    this.tag = tag;
    this.attrs = attrs;
    this.text = attrs.text || "";
    this.children = [];
    this.listeners = new Map();
    this.isConnected = true;
    if (attrs.onclick) this.listeners.set("click", attrs.onclick);
  }
  addEventListener(name, listener) { this.listeners.set(name, listener); }
  appendChild(child) { this.children.push(child); }
  insertBefore(child) { this.children.push(child); }
  replaceChildren(...children) { this.children = children; }
  remove() {}
  get firstChild() { return null; }
  all() { return [this, ...this.children.flatMap((c) => (c instanceof Element ? c.all() : []))]; }
}

function setup(cards) {
  const requests = [];
  const viewer = {
    el(tag, attrs, ...children) {
      const element = new Element(tag, attrs);
      element.children = children;
      return element;
    },
    api(method, path, payload) {
      requests.push([method, path, JSON.parse(JSON.stringify(payload || {}))]);
      if (method === "GET") return Promise.resolve({ cards, outcome_max: 500 });
      return new Promise(() => {});
    },
    hold() {},
  };
  vm.runInContext(script, vm.createContext({ window: { ChamberlainViewer: viewer }, document: {} }));
  const section = viewer.owner.mount(() => {});
  viewer.owner.refresh();
  return { section, requests };
}

test("a reminder shows one OK, seen button that marks it seen; a question keeps its answer box", async () => {
  const { section, requests } = setup([
    { handle: "act_reminder", kind: "action", ask: "reminder", title: "Bring the passport", version: 3 },
    { handle: "act_question", kind: "action", ask: "question", title: "Which date?", version: 2 },
  ]);
  await new Promise((resolve) => setImmediate(resolve));
  const [reminder, question] = section.all().filter((node) => node.tag === "article");

  const buttons = reminder.all().filter((node) => node.tag === "button");
  assert.deepEqual(buttons.map((b) => b.text), ["OK, seen"]);
  assert.equal(reminder.all().some((node) => node.tag === "textarea"), false);
  buttons[0].listeners.get("click")();
  assert.deepEqual(requests.at(-1), ["POST", "/api/owner/act_reminder/seen", { version: 3 }]);

  assert.equal(question.all().some((node) => node.tag === "textarea"), true);
});

test("a draft to someone the owner never wrote to says New recipient when its send button is hovered", async () => {
  const draft = { kind: "draft", title: "Reply", headers: "To: x", body: "Hi", content_sha256: "a".repeat(64) };
  const { section } = setup([
    { ...draft, handle: "grant_new", new_recipients: ["new@example.org"] },
    { ...draft, handle: "grant_known", new_recipients: [] },
  ]);
  await new Promise((resolve) => setImmediate(resolve));
  const sends = section.all().filter((node) => node.tag === "button" && node.text === "Hold to send");
  assert.deepEqual(sends.map((b) => b.title), ["New recipient: new@example.org", undefined]);
});
