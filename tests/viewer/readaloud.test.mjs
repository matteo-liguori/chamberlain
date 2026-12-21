import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

const script = readFileSync(new URL("../../src/chamberlain/surface/viewer/static/readaloud.js", import.meta.url), "utf8");
const source = script.slice(script.indexOf("// TEXT START"), script.indexOf("// TEXT END"));
const { spoken, pieces } = new Function("MONTHS", `${source}; return { spoken, pieces };`)(["January", "February"]);

test("cutting a long passage into pieces loses no words", () => {
  const long = "One short sentence. " + "word ".repeat(40) + "end? " + "x".repeat(90) + " Last one.";
  const cut = pieces(long, 50);
  assert.ok(cut.every(piece => piece.length <= 50));
  assert.equal(cut.join("").replace(/ /g, ""), long.replace(/ /g, ""));
  assert.equal(cut[0], "One short sentence.");
});

test("a date is said as a date and a heading gets a pause", () => {
  assert.equal(spoken("Mail check 03/02/2026"), "Mail check 3 February 2026.");
  assert.equal(spoken("Is that all?"), "Is that all?");
});
