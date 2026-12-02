import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";

const script = readFileSync(new URL("../../src/chamberlain/surface/viewer/static/update.js", import.meta.url), "utf8");

function setup() {
  const page = { reloads: 0, notes: [], intervals: [], draft: false, recording: false, fields: [] };
  const V = {
    el: (tag, attrs) => ({ tag, text: attrs.text }),
    chat: { unsent: () => page.draft },
    dictation: { busy: () => page.recording },
  };
  const window = {
    ChamberlainViewer: V,
    location: { reload: () => { page.reloads++; } },
    setInterval: fn => { page.intervals.push(fn); return page.intervals.length; },
    clearInterval: () => { page.intervals.length = 0; },
  };
  const document = { body: { prepend: node => page.notes.push(node.text) }, querySelectorAll: () => page.fields };
  vm.runInNewContext(script, { window, document, Date });
  page.update = V.update;
  page.tick = () => page.intervals.forEach(fn => fn());
  return page;
}

test("the page reloads for new code only when nothing the owner typed is unsent", () => {
  const page = setup();
  page.update.seen("aaa");
  page.update.seen("aaa");
  assert.equal(page.reloads, 0, "the same code is no reason to reload");

  page.draft = true;
  page.update.seen("bbb");
  page.tick();
  assert.equal(page.reloads, 0, "a chat draft holds the reload");
  assert.equal(page.notes.length, 1);
  assert.match(page.notes[0], /will refresh when you have sent or cleared your message/);

  page.draft = false;
  page.recording = true;
  page.tick();
  assert.equal(page.reloads, 0, "a recording holds it");
  page.recording = false;
  // An answer typed on a card holds it even after the owner clicks away from the box.
  page.fields = [{ tagName: "TEXTAREA", type: "textarea", value: "half a note", defaultValue: "" }];
  page.tick();
  assert.equal(page.reloads, 0, "typed text in any field holds it");

  page.fields = [{ tagName: "TEXTAREA", type: "textarea", value: "  ", defaultValue: "" },
    { tagName: "INPUT", type: "text", value: "preset", defaultValue: "preset" }];
  page.tick();
  assert.equal(page.reloads, 1, "reloads as soon as it is clear");
  assert.equal(page.notes.length, 1, "the note was shown once");
});

test("only an announced restart reads as Reconnecting; a plain outage is an error", () => {
  const page = setup();
  page.update.seen("aaa");
  assert.equal(page.update.reconnecting(), false, "an answer a moment ago is not a restart");
  page.update.expectRestart(true);
  assert.equal(page.update.reconnecting(), true, "the server said a restart is coming");
  page.update.expectRestart(false);
  assert.equal(page.update.reconnecting(), false);
  page.update.seen("bbb");
  assert.equal(page.update.reconnecting(), true, "just after the code changed");
});
