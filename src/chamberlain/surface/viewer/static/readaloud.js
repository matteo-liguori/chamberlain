"use strict";
// Read aloud on the report. The page sends the text it is showing to this viewer a passage at a
// time; a voice on this computer (Cori, or the owner's own speech server) turns it into sound,
// which plays here. report.js puts the control under the report's heading with
// `V.readAloud.control(node)` and stops it when the day changes.
(function () {
  var V = window.ChamberlainViewer;
  if (!V) return;
  // An external voice may take up to 90 seconds before the built-in one reads the passage
  // instead (readaloud/server.py), which takes some seconds more, plus a margin.
  var SPEAK_TIMEOUT_MS = 150000;
  var el = V.el;
  var CHUNK_CHARS = 400; // short pieces start quickly; chamberlain.readaloud.MAX_CHARS is the limit
  // A big external voice is quicker per word on longer text, so it gets a minute or two of speech
  // at a time (chamberlain.readaloud.EXTERNAL_MAX_CHARS is the limit), a shorter first passage so
  // that it starts soon, and the next ones asked for one at a time while one plays. Each wait
  // must stay inside the voice's 90 seconds, so its requests never overlap.
  var PASSAGE_CHARS = 1500;
  var FIRST_PASSAGE_CHARS = 700;
  var AHEAD_EXTERNAL = 2;
  var MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August",
    "September", "October", "November", "December"];

  // TEXT START
  // What is said for one element: its words, without nested lists (read as passages of their
  // own) or the site name shown after a link.
  function words(node) {
    if (node.nodeType === 3) {
      var before = node.previousSibling;
      // markdown.js writes " (example.org)" after a link; it is not read.
      return before && before.tagName === "A" && before.className !== "msg-link" &&
        /^ \([^ ()]+\)$/.test(node.nodeValue) ? "" : node.nodeValue;
    }
    var tag = node.tagName;
    if (tag === "UL" || tag === "OL") return "";
    var text = Array.prototype.map.call(node.childNodes, words).join("");
    if (tag === "A" && /^https?:\/\//.test(text)) return "link";
    return text;
  }

  // Dates as they are said, one space between words, and a stop so the voice pauses.
  function spoken(text) {
    text = text.replace(/\b(\d{1,2})\/(\d{1,2})\/(\d{4})\b/g, function (all, day, month, year) {
      return MONTHS[month - 1] ? Number(day) + " " + MONTHS[month - 1] + " " + year : all;
    }).replace(/\s+/g, " ").trim();
    return !text || /[.!?:;,]$/.test(text) ? text : text + ".";
  }

  // `text` in pieces of at most `limit` characters, cut after a sentence where one ends.
  function pieces(text, limit) {
    var out = [];
    while (text.length > limit) {
      var head = text.slice(0, limit + 1);
      var cut = Math.max(head.lastIndexOf(". "), head.lastIndexOf("? "), head.lastIndexOf("! ")) + 1;
      if (cut <= 0) cut = head.lastIndexOf(" ");
      if (cut <= 0) cut = limit;
      out.push(text.slice(0, cut).trim());
      text = text.slice(cut).trim();
    }
    if (text) out.push(text);
    return out;
  }
  // TEXT END

  // Consecutive pieces joined, a line apart, into passages of at most `limit` characters, the
  // first at most `first` (a piece is never split; 0 keeps each alone). A passage's `nodes` are
  // the paragraphs it covers.
  function grouped(list, first, limit) {
    var out = [];
    var last = null;
    list.forEach(function (piece) {
      if (last && last.text.length + 1 + piece.text.length <= (out.length === 1 ? first : limit)) {
        last.text += "\n" + piece.text;
        if (last.nodes[last.nodes.length - 1] !== piece.node) last.nodes.push(piece.node);
      } else {
        last = { nodes: [piece.node], text: piece.text };
        out.push(last);
      }
    });
    return out;
  }

  function passages(root) {
    var out = [];
    var nodes = root.querySelectorAll("h2, h3, h4, h5, h6, p, li, tr");
    Array.prototype.forEach.call(nodes, function (node) {
      if (node.className === "report-time") return;
      if (node.tagName === "P" && node.closest("li, tr")) return; // said with its item
      var text = node.tagName === "TR"
        ? Array.prototype.map.call(node.children, function (cell) { return words(cell).trim(); }).join(", ")
        : words(node);
      pieces(spoken(text), CHUNK_CHARS).forEach(function (piece) { out.push({ node: node, text: piece }); });
    });
    return out;
  }

  function decode(audio) {
    var bytes = window.atob(audio);
    var buffer = new Uint8Array(bytes.length);
    for (var i = 0; i < bytes.length; i++) buffer[i] = bytes.charCodeAt(i);
    return buffer.buffer;
  }

  function control(report) {
    var state = "idle"; // idle, loading, playing, paused
    var turn = 0; // a new one at every start and stop, so late replies are dropped
    var context = null;
    var source = null;
    var marked = [];

    var play = el("button", { type: "button", class: "act", onclick: toggle });
    var stopButton = el("button", { type: "button", class: "act", text: "Stop", onclick: stop });
    var speed = el("select", { "aria-label": "Voice speed" },
      el("option", { value: "slow", text: "Slower" }),
      el("option", { value: "normal", text: "Normal" }),
      el("option", { value: "fast", text: "Faster" }));
    var voice = el("select", { "aria-label": "Voice" },
      el("option", { value: "cori", text: "Cori" }),
      el("option", { value: "server", text: "External" }));
    var voiceLabel = el("label", {}, "Voice ", voice);
    var status = el("p", { class: "muted", role: "status" });
    var node = el("div", { class: "read-bar" }, play, stopButton, el("label", {}, "Speed ", speed), voiceLabel, status);
    node.hidden = true;
    speed.value = V.preferences.reading_speed || "normal";
    speed.addEventListener("change", function () {
      V.savePreference("reading_speed", speed.value).catch(function (error) {
        say("Couldn’t save the reading speed. " + error.message, true);
      });
    });
    // An external voice is offered only when the owner's profile names one.
    voiceLabel.hidden = !V.preferences.read_aloud_server;
    voice.value = !voiceLabel.hidden && V.preferences.read_aloud === "server" ? "server" : "cori";
    voice.addEventListener("change", function () {
      V.savePreference("read_aloud", voice.value).catch(function (error) {
        say("Couldn’t save the voice choice. " + error.message, true);
      });
    });

    function say(message, warn) {
      status.textContent = message;
      status.className = warn ? "warn" : "muted";
    }

    function draw(next) {
      state = next;
      play.textContent = state === "playing" || state === "loading" ? "Pause" : state === "paused" ? "Resume" : "Read aloud";
      stopButton.hidden = state === "idle";
      node.classList.toggle("active", state !== "idle");
    }

    function mark(nodes) {
      marked.forEach(function (node) { node.classList.remove("reading"); });
      marked = nodes;
      marked.forEach(function (node) { node.classList.add("reading"); });
      if (marked.length) marked[0].scrollIntoView({ block: "nearest" });
    }

    function stop() {
      turn++;
      if (source) {
        source.onended = null;
        source.stop();
        source = null;
      }
      mark([]);
      say("");
      draw("idle");
    }

    function fail(message) {
      stop();
      say(message, true);
    }

    // Called at a click, so the browser lets the sound play.
    function wake() {
      var Context = window.AudioContext || window.webkitAudioContext;
      context = context || new Context();
      context.resume();
    }

    function read() {
      stop();
      wake();
      var external = voice.value === "server";
      var list = grouped(passages(report), external ? FIRST_PASSAGE_CHARS : 0, external ? PASSAGE_CHARS : 0);
      if (!list.length) {
        say("There is no report to read.");
        return;
      }
      var mine = ++turn;
      var asked = []; // the requests, by passage; a passage is dropped once it plays
      var next = 0; // the next passage to ask for
      var playing = 0;
      var busy = false;
      var ahead = external ? AHEAD_EXTERNAL : 1; // passages kept ready beyond the one playing
      draw("loading");
      say("Getting the voice ready…");

      // One request at a time, so each wait covers only its own passage. A failed one is
      // reported when its turn comes, and nothing more is asked for.
      function pump() {
        if (busy || mine !== turn || next >= list.length || next > playing + ahead) return;
        var i = next++;
        var ask = JSON.stringify({ text: list[i].text, speed: speed.value, voice: external ? "server" : "cori" });
        busy = true;
        asked[i] = V.api("POST", "/api/read-aloud/speak", ask, { type: "application/json", timeout: SPEAK_TIMEOUT_MS })
          .then(function (reply) {
            return context.decodeAudioData(decode(reply.audio)).then(function (sound) {
              return { sound: sound, notice: reply.notice };
            });
          });
        asked[i].then(function () { busy = false; pump(); }, function () { /* reported when its turn comes */ });
      }

      // Play passage `i` when its sound arrives.
      function step(i) {
        pump();
        asked[i].then(function (piece) {
          if (mine !== turn) return;
          asked[i] = null;
          playing = i;
          pump();
          source = context.createBufferSource();
          source.buffer = piece.sound;
          source.connect(context.destination);
          source.onended = function () {
            if (mine !== turn) return;
            if (i + 1 < list.length) step(i + 1);
            else stop();
          };
          mark(list[i].nodes);
          if (state === "loading") draw("playing");
          say(piece.notice || "", !!piece.notice);
          source.start(); // while paused this waits for Resume
        }).catch(function (error) {
          if (mine === turn) fail("Couldn’t read the report aloud. " + error.message);
        });
      }
      step(0);
    }

    function pause() {
      context.suspend();
      draw("paused");
    }

    function toggle() {
      if (state === "playing" || state === "loading") pause();
      else if (state === "paused") {
        context.resume();
        draw(source ? "playing" : "loading");
      } else if (voice.value === "server") {
        read(); // needs no download here
      } else {
        wake();
        V.api("GET", "/api/read-aloud").then(function (built) {
          if (built.available && built.runtime && built.model === "ready") read();
          else offer(read);
        }, function (error) { say("Couldn’t reach read aloud. " + error.message, true); });
      }
    }

    // The voice would be picked up by the microphone while the owner dictates.
    document.addEventListener("click", function (event) {
      if ((state === "playing" || state === "loading") && event.target.closest && event.target.closest(".chat-mic")) pause();
    });

    draw("idle");
    return { node: node, stop: stop };
  }

  // --- the dialog that offers the one-time voice download -------------------------------------
  function offer(then) {
    if (document.querySelector("dialog.voice-download")) return;
    var box = el("div", {});
    var dialog = el("dialog", { class: "voice-dialog voice-download", "aria-labelledby": "read-title" },
      el("h2", { id: "read-title", text: "Read aloud" }),
      el("p", { text: "A voice on this computer reads the report. Nothing is sent anywhere. The voice is downloaded once." }),
      box,
      el("button", { type: "button", class: "act", text: "Close", onclick: function () { dialog.close(); } }));
    var timer = null;

    function show(voice) {
      clearTimeout(timer);
      var parts = [];
      if (voice.name) {
        parts.push(el("p", { text: "Voice: " + voice.name }),
          el("p", { class: "muted", text: "Download: " + Math.round(voice.size_bytes / 1e6) + " MB from " + voice.source }));
      }
      var usable = voice.available && voice.runtime;
      if (voice.message) parts.push(el("p", { class: "warn", text: voice.message }));
      if (usable && voice.model === "ready") {
        parts.push(el("button", { type: "button", class: "act primary", text: "Read the report",
          onclick: function () { dialog.close(); then(); } }));
      } else if (usable && voice.model === "downloading") {
        parts.push(el("progress", { max: "1", value: String(voice.progress || 0), "aria-label": "Download progress" }),
          el("p", { class: "muted", role: "status", text: voice.progress < 1 ? "Downloading… " + Math.round((voice.progress || 0) * 100) + "%" : "Unpacking…" }));
        timer = setTimeout(refresh, 1000);
      } else if (usable) {
        // This click is the owner's agreement to the download.
        parts.push(el("button", { type: "button", class: "act primary",
          text: voice.model === "failed" ? "Try the download again" : "Download",
          onclick: function () {
            V.api("POST", "/api/read-aloud/download", {}).then(show, problem);
          } }));
      }
      box.replaceChildren.apply(box, parts);
    }

    function problem(error) {
      box.replaceChildren(el("p", { class: "warn", text: "Couldn’t reach read aloud. " + error.message }));
    }

    function refresh() {
      V.api("GET", "/api/read-aloud").then(show, problem);
    }

    dialog.addEventListener("close", function () {
      clearTimeout(timer);
      dialog.remove();
    });
    document.body.appendChild(dialog);
    dialog.showModal();
    refresh();
  }

  V.readAloud = { control: control };
})();
