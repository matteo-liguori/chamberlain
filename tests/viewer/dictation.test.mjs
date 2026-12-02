import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";

const read = name => readFileSync(new URL("../../src/chamberlain/surface/viewer/static/" + name, import.meta.url), "utf8");
const dictation = read("dictation.js");
const chat = read("chat.js");

test("the recording the page builds is a 16 kHz mono 16-bit WAV with a correct header", () => {
  const source = dictation.slice(dictation.indexOf("// ENCODER START"), dictation.indexOf("// ENCODER END"));
  const { downmix, wavFromChunks } = new Function("SAMPLE_RATE", "MAX_SECONDS", `${source}; return { downmix, wavFromChunks };`)(16000, 1);

  // Stereo at 48 kHz: the left is 0.5, the right 0.25, and one frame is loud enough to clip.
  const frames = 4800;
  const left = new Float32Array(frames).fill(0.5);
  const right = new Float32Array(frames).fill(0.25);
  left[0] = right[0] = 3;
  const mono = downmix([left, right]);
  assert.equal(mono[1], 0.375);
  const wav = new DataView(wavFromChunks([mono.subarray(0, 2400), mono.subarray(2400)], 48000));

  const text = (at, length) => String.fromCharCode(...new Uint8Array(wav.buffer, at, length));
  const samples = frames / 3;
  assert.equal(wav.byteLength, 44 + samples * 2);
  assert.equal(text(0, 4), "RIFF");
  assert.equal(wav.getUint32(4, true), wav.byteLength - 8);
  assert.equal(text(8, 8), "WAVEfmt ");
  assert.equal(wav.getUint32(16, true), 16);
  assert.equal(wav.getUint16(20, true), 1, "PCM");
  assert.equal(wav.getUint16(22, true), 1, "mono");
  assert.equal(wav.getUint32(24, true), 16000);
  assert.equal(wav.getUint32(28, true), 32000);
  assert.equal(wav.getUint16(32, true), 2);
  assert.equal(wav.getUint16(34, true), 16);
  assert.equal(text(36, 4), "data");
  assert.equal(wav.getUint32(40, true), samples * 2);
  assert.equal(wav.getInt16(44, true), 32767, "a sample above full scale is clipped, not wrapped");
  assert.ok(Math.abs(wav.getInt16(44 + 2 * 100, true) - 0.375 * 32767) <= 1);

  // The last captured block can run past the limit (here 1 s); the recording is cut to fit it.
  const over = new Float32Array(Math.round(48000 * 1.1));
  assert.equal(wavFromChunks([over], 48000).byteLength, 44 + 16000 * 2);
});

test("a recording that never rose above room noise is called silent, and warns only after five quiet seconds", () => {
  const source = dictation.slice(dictation.indexOf("// METER START"), dictation.indexOf("// METER END"));
  const { rms, levelWatch } = new Function(`${source}; return { rms, levelWatch };`)();

  assert.equal(rms(new Float32Array(100)), 0);
  assert.ok(Math.abs(rms(new Float32Array(100).fill(-0.5)) - 0.5) < 1e-9);

  const dead = levelWatch(0);
  dead.feed(0.0005, 1000);
  assert.equal(dead.quiet(4999), false);
  assert.equal(dead.quiet(5000), true);
  assert.equal(dead.silent(), true, "no sound at all is a microphone problem");

  const spoken = levelWatch(0);
  spoken.feed(0.05, 4000);
  assert.equal(spoken.quiet(8999), false, "speech restarts the five seconds");
  assert.equal(spoken.quiet(9000), true);
  assert.equal(spoken.silent(), false, "sound with no words is a different problem");
});

class Node {
  constructor(tag, attrs = {}) {
    this.tag = tag;
    this.attrs = { ...attrs };
    this.children = [];
    this.handlers = new Map();
    this.value = "";
    this.disabled = false;
    this.hidden = false;
    this.className = attrs.class || "";
    this.selectionStart = 0;
    this.selectionEnd = 0;
    this.own = attrs.text || "";
  }
  get textContent() { return this.own + this.children.map(child => child.textContent).join(""); }
  set textContent(text) { this.own = text; this.children = []; }
  get isConnected() { return this.tag === "document" || !!this.parent?.isConnected; }
  get childElementCount() { return this.children.length; }
  setAttribute(name, value) { this.attrs[name] = String(value); }
  getAttribute(name) { return this.attrs[name]; }
  removeAttribute(name) { delete this.attrs[name]; }
  addEventListener(name, handler) { this.handlers.set(name, handler); }
  emit(name, event = {}) { this.handlers.get(name)?.({ preventDefault() {}, ...event }); }
  appendChild(child) { child.parent = this; this.children.push(child); }
  append(...children) { children.forEach(child => this.appendChild(child)); }
  replaceChildren(...children) { this.children = []; this.append(...children); }
  setSelectionRange(start, end) { this.selectionStart = start; this.selectionEnd = end; }
  focus() {}
  find(test) {
    if (test(this)) return this;
    for (const child of this.children) {
      const found = child.find(test);
      if (found) return found;
    }
  }
}

function el(tag, props = {}, ...children) {
  const node = new Node(tag);
  for (const [key, value] of Object.entries(props)) {
    if (key === "text") node.own = value;
    else if (key === "class") node.className = value;
    else if (key === "onclick") node.addEventListener("click", value);
    else node.attrs[key] = value;
  }
  children.forEach(child => node.appendChild(typeof child === "string" ? new Node("text", { text: child }) : child));
  return node;
}

class Recognition {
  static made = [];
  constructor() { Recognition.made.push(this); this.starts = 0; }
  start() { this.starts++; }
  stop() { setImmediate(() => this.onend()); }
}

const flush = () => new Promise(resolve => setImmediate(resolve));

test("dictated text lands at the cursor in the draft and is never sent", async () => {
  const requests = [];
  const document = new Node("document");
  document.addEventListener = () => {};
  const V = {
    el,
    rehearsal: false,
    preferences: { voice: "browser" },
    register: () => {},
    openView: () => {},
    api: (method, path, body) => {
      requests.push({ method, path, body });
      return Promise.resolve({ day: "2026-11-30", today: "2026-11-30", thread: "t", fallback: null, items: [], after: 0, days: [] });
    },
  };
  const storage = { getItem: () => "local", setItem: () => {} }; // the profile's choice wins over this copy
  const context = {
    window: { ChamberlainViewer: V, localStorage: storage, SpeechRecognition: Recognition }, document,
    navigator: { language: "en-GB" }, queueMicrotask, setTimeout: () => 1, clearTimeout() {},
    setInterval: () => 1, clearInterval() {}, Intl, Date, URLSearchParams,
  };
  vm.runInNewContext(dictation, context);
  vm.runInNewContext(chat, context);

  const panel = V.chat.sidebar();
  document.append(panel);
  await flush();
  const field = panel.find(node => node.tag === "textarea");
  const send = panel.find(node => node.attrs.type === "submit");
  const mic = panel.find(node => node.className.includes("chat-mic"));

  field.value = "Please check invoice";
  field.setSelectionRange(12, 12);
  field.emit("input");
  assert.equal(send.disabled, false, "typing enables Send");
  const before = requests.length;

  mic.emit("click");
  assert.equal(mic.attrs["aria-pressed"], "true");
  const [recogniser] = Recognition.made;
  assert.equal(recogniser.continuous, true);
  assert.equal(recogniser.interimResults, true);
  recogniser.onresult({ resultIndex: 0, results: [{ isFinal: true, 0: { transcript: " the" } }] });
  assert.equal(field.value, "Please check the invoice");
  assert.equal(field.selectionStart, 16);

  recogniser.onend(); // a pause ends the session; it listens again
  assert.equal(recogniser.starts, 2);
  mic.emit("click");
  await flush();
  assert.equal(mic.attrs["aria-pressed"], "false");

  // The draft state is the one Send uses, and nothing was posted to the chat.
  field.value = "";
  field.setSelectionRange(0, 0);
  mic.emit("click");
  Recognition.made[1].onresult({ resultIndex: 0, results: [{ isFinal: true, 0: { transcript: "hello" } }] });
  assert.equal(field.value, "hello");
  assert.equal(send.disabled, false);
  assert.deepEqual(requests.slice(before).filter(request => request.method === "POST"), []);
});
