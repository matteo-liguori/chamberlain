import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

const script = readFileSync(
  new URL("../../src/chamberlain/surface/viewer/static/calendar.js", import.meta.url),
  "utf8",
);
const source = script.slice(script.indexOf("function safeLink"), script.indexOf("function inline"));

const document = {
  createTextNode: (text) => ({ text }),
  createDocumentFragment: () => ({ children: [], appendChild(child) { this.children.push(child); } }),
};
const el = (tag, attrs) => ({ tag, ...attrs });
const safeLink = new Function("el", "document", `${source}; return safeLink;`)(el, document);

test("an outside link shows its real host after the label", () => {
  const shown = safeLink("Your bank", "https://evil.example/login");
  const [anchor, host] = shown.children;
  assert.equal(anchor.text, "Your bank");
  assert.equal(anchor.href, "https://evil.example/login");
  assert.equal(host.text, " (evil.example)");
});

test("a script link is plain text and a mail link needs no host", () => {
  assert.deepEqual(safeLink("Click", "javascript:alert(1)"), { text: "Click" });
  assert.equal(safeLink("Write", "mailto:someone@example.org").tag, "a");
});
