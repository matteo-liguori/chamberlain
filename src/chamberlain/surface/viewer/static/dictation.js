"use strict";
// Voice input for the chat box. The owner picks once where speech becomes text: on this
// computer (the recording goes to this viewer, which hands it to a local speech model) or in
// the browser's own online recogniser. The text lands in the message box like typing and is
// never sent by anything here. chat.js builds one control per chat panel with `V.dictation.control`.
(function () {
  var V = window.ChamberlainViewer;
  var el = V.el;
  var SAMPLE_RATE = 16000;
  var MAX_SECONDS = 600; // chamberlain.dictation.MAX_SECONDS
  var CHOICE_KEY = "chamberlain.viewer.voice";
  var TRANSCRIBE_TIMEOUT_MS = 20 * 60 * 1000;

  // ENCODER START
  // Mono 16 kHz 16-bit PCM WAV from what Web Audio captured. No other tool is involved.
  function downmix(channels) {
    var count = channels.length;
    var out = new Float32Array(channels[0].length);
    for (var i = 0; i < out.length; i++) {
      var sum = 0;
      for (var c = 0; c < count; c++) sum += channels[c][i];
      out[i] = sum / count;
    }
    return out;
  }

  function resample(samples, from, to) {
    if (from === to) return samples;
    var ratio = from / to;
    var out = new Float32Array(Math.floor(samples.length / ratio));
    for (var i = 0; i < out.length; i++) {
      if (ratio > 1) { // averaging the samples an output sample covers keeps high pitches from folding down
        var start = Math.floor(i * ratio);
        var end = Math.min(samples.length, Math.max(start + 1, Math.floor((i + 1) * ratio)));
        var sum = 0;
        for (var j = start; j < end; j++) sum += samples[j];
        out[i] = sum / (end - start);
      } else {
        var at = i * ratio;
        var low = Math.floor(at);
        var next = samples[Math.min(low + 1, samples.length - 1)];
        out[i] = samples[low] + (next - samples[low]) * (at - low);
      }
    }
    return out;
  }

  function encodeWav(samples, rate) {
    var bytes = new ArrayBuffer(44 + samples.length * 2);
    var view = new DataView(bytes);
    function text(at, value) {
      for (var i = 0; i < value.length; i++) view.setUint8(at + i, value.charCodeAt(i));
    }
    text(0, "RIFF");
    view.setUint32(4, 36 + samples.length * 2, true);
    text(8, "WAVE");
    text(12, "fmt ");
    view.setUint32(16, 16, true);
    view.setUint16(20, 1, true); // PCM
    view.setUint16(22, 1, true); // mono
    view.setUint32(24, rate, true);
    view.setUint32(28, rate * 2, true); // bytes per second
    view.setUint16(32, 2, true); // bytes per frame
    view.setUint16(34, 16, true); // bits per sample
    text(36, "data");
    view.setUint32(40, samples.length * 2, true);
    for (var i = 0; i < samples.length; i++) {
      var clipped = Math.max(-1, Math.min(1, samples[i]));
      view.setInt16(44 + i * 2, Math.round(clipped < 0 ? clipped * 0x8000 : clipped * 0x7fff), true);
    }
    return bytes;
  }

  // `chunks` are mono Float32Arrays captured at `rate`.
  function wavFromChunks(chunks, rate) {
    var total = 0;
    chunks.forEach(function (chunk) { total += chunk.length; });
    var joined = new Float32Array(total);
    var at = 0;
    chunks.forEach(function (chunk) { joined.set(chunk, at); at += chunk.length; });
    // The last captured block can run past the limit; the viewer refuses a longer recording.
    return encodeWav(resample(joined, rate, SAMPLE_RATE).subarray(0, MAX_SECONDS * SAMPLE_RATE), SAMPLE_RATE);
  }
  // ENCODER END

  // METER START
  // How loud the microphone is, so the owner can see whether their voice arrives.
  var SOUND_RMS = 0.006; // above room noise, below quiet speech
  var DEAD_RMS = 0.002; // a recording that never rose above this carried no sound at all
  var QUIET_MS = 5000;

  function rms(samples) {
    var sum = 0;
    for (var i = 0; i < samples.length; i++) sum += samples[i] * samples[i];
    return samples.length ? Math.sqrt(sum / samples.length) : 0;
  }

  // 0..1 for the meter; the square root makes ordinary speech move it visibly.
  function meterLevel(value) {
    return Math.min(1, Math.sqrt(value) * 3);
  }

  // Follows one recording: has sound arrived lately, and did any arrive at all?
  function levelWatch(now) {
    var peak = 0;
    var lastSound = now;
    return {
      feed: function (value, at) {
        if (value > peak) peak = value;
        if (value >= SOUND_RMS) lastSound = at;
      },
      quiet: function (at) { return at - lastSound >= QUIET_MS; },
      silent: function () { return peak < DEAD_RMS; },
    };
  }
  // METER END

  // Where `text` goes in `value`: over the selection, with a space on a side that needs one.
  function splice(value, start, end, text) {
    var before = value.slice(0, start);
    var after = value.slice(end);
    var lead = before && !/\s$/.test(before) ? " " : "";
    var trail = after && !/^\s/.test(after) ? " " : "";
    var added = lead + text + trail;
    return { value: before + added + after, caret: before.length + added.length };
  }

  // --- the owner's choice, kept in one place ----------------------------------------------
  // The owner's profile holds the choice (it survives a new viewer launch, which is a new origin);
  // localStorage is only a cache for when the profile has none.
  function valid(value) {
    return value === "local" || value === "browser" ? value : "";
  }

  function choice() {
    var saved = valid(V.preferences.voice);
    if (saved) return saved;
    try {
      return valid(window.localStorage.getItem(CHOICE_KEY));
    } catch (_) {
      return "";
    }
  }

  function setChoice(value) {
    try {
      window.localStorage.setItem(CHOICE_KEY, value);
    } catch (_) {
      /* the profile still keeps it */
    }
    V.savePreference("voice", value).catch(function (error) {
      // Recording may already have started: say it without changing what the control is doing.
      state.message = "Couldn’t save the voice input choice. " + error.message;
      state.warn = true;
      notify();
    });
  }

  function recognition() {
    return window.SpeechRecognition || window.webkitSpeechRecognition || null;
  }

  function megabytes(bytes) {
    return bytes >= 1e9 ? (bytes / 1e9).toFixed(1) + " GB" : Math.max(1, Math.round(bytes / 1e6)) + " MB";
  }

  function clock(seconds) {
    var whole = Math.floor(seconds);
    return Math.floor(whole / 60) + ":" + String(whole % 60).padStart(2, "0");
  }

  // --- the one recording, shared by every chat panel ---------------------------------------
  var state = { mode: "idle", elapsed: 0, message: "", warn: false, interim: "", level: 0 };
  var controls = [];
  var sink = null;
  var ticker = null;
  var local = null;
  var speech = null;
  var heard = false;
  var watch = null; // the level watch of the recording in progress
  var meter = null; // the browser engine's own microphone tap, which only measures
  var quiet = false;
  var inputName = "";
  var recordingNote = "";

  function notify() {
    controls = controls.filter(function (c) { return !c.wasConnected || c.root.isConnected; });
    controls.forEach(function (c) { c.render(); });
  }

  function set(mode, message, warn) {
    state.mode = mode;
    state.message = message || "";
    state.warn = !!warn;
    if (mode !== "recording") {
      state.interim = "";
      state.level = 0;
    }
    notify();
  }

  function startClock() {
    var began = Date.now();
    state.elapsed = 0;
    clearInterval(ticker);
    ticker = setInterval(function () {
      state.elapsed = (Date.now() - began) / 1000;
      notify();
    }, 250);
  }

  function beginWatch(note, name) {
    watch = levelWatch(Date.now());
    quiet = false;
    inputName = name || "";
    recordingNote = note;
    state.level = 0;
  }

  // Called with each loudness reading: moves the meter and raises or clears the silence warning.
  function heardLevel(value) {
    if (!watch || state.mode !== "recording") return;
    var now = Date.now();
    watch.feed(value, now);
    var level = meterLevel(value);
    state.level = Math.max(level, state.level * 0.8);
    var isQuiet = watch.quiet(now);
    if (isQuiet === quiet) {
      notify();
      return;
    }
    quiet = isQuiet;
    set("recording", quiet ? "I’m not hearing anything — check the microphone." +
      (inputName ? " Using: " + inputName + "." : "") : recordingNote, quiet);
  }

  // Ends the watch and says whether the microphone carried any sound.
  function endWatch() {
    var none = !!watch && watch.silent();
    watch = null;
    quiet = false;
    return none;
  }

  // The browser recogniser gives no samples, so a second tap on the microphone measures them.
  function startMeter() {
    var Context = window.AudioContext || window.webkitAudioContext;
    if (!Context || !navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) return;
    var mine = { stopped: false, stream: null, ctx: null, timer: null };
    meter = mine;
    navigator.mediaDevices.getUserMedia({ audio: true }).then(function (stream) {
      if (mine.stopped) {
        stream.getTracks().forEach(function (track) { track.stop(); });
        return;
      }
      var ctx = new Context();
      var analyser = ctx.createAnalyser();
      analyser.fftSize = 2048;
      var samples = new Float32Array(analyser.fftSize);
      ctx.createMediaStreamSource(stream).connect(analyser);
      mine.stream = stream;
      mine.ctx = ctx;
      var track = stream.getAudioTracks()[0];
      inputName = track && track.label ? track.label : "";
      if (ctx.state === "suspended") ctx.resume();
      mine.timer = setInterval(function () {
        analyser.getFloatTimeDomainData(samples);
        heardLevel(rms(samples));
      }, 100);
    }, function () { /* no meter; the recogniser reports its own microphone trouble */ });
  }

  function stopMeter() {
    var mine = meter;
    meter = null;
    if (!mine) return;
    mine.stopped = true;
    clearInterval(mine.timer);
    if (mine.stream) mine.stream.getTracks().forEach(function (track) { track.stop(); });
    if (mine.ctx) mine.ctx.close();
  }

  function deliver(text) {
    text = (text || "").trim();
    if (!text || !sink) return false;
    sink(text);
    heard = true;
    return true;
  }

  function micProblem(error) {
    var name = error && error.name;
    if (name === "NotAllowedError" || name === "SecurityError") {
      return "The microphone is blocked. Allow it for this page in the browser’s site settings, then try again.";
    }
    if (name === "NotFoundError") return "No microphone was found.";
    return "Couldn’t start the microphone. " + (error && error.message ? error.message : "");
  }

  var ADDED = "Added to your message. Check it, then send it yourself.";

  // On this computer: capture, encode and send to the viewer.
  function startLocal() {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      set("idle", "This browser can’t record from the microphone here.", true);
      return;
    }
    heard = false;
    set("recording", "Starting the microphone…");
    navigator.mediaDevices.getUserMedia({ audio: true }).then(function (stream) {
      var Context = window.AudioContext || window.webkitAudioContext;
      var ctx = new Context();
      var source = ctx.createMediaStreamSource(stream);
      var processor = ctx.createScriptProcessor(4096, 2, 1);
      var recording = { stream: stream, ctx: ctx, source: source, processor: processor, chunks: [], frames: 0, rate: ctx.sampleRate };
      processor.onaudioprocess = function (event) {
        var input = event.inputBuffer;
        var channels = [];
        for (var c = 0; c < input.numberOfChannels; c++) channels.push(input.getChannelData(c));
        var mono = downmix(channels);
        recording.chunks.push(mono);
        recording.frames += input.length;
        heardLevel(rms(mono));
        if (recording.frames >= MAX_SECONDS * recording.rate) finishLocal(true);
      };
      source.connect(processor);
      processor.connect(ctx.destination); // silent: the processor writes no output
      local = recording;
      if (ctx.state === "suspended") ctx.resume();
      var track = stream.getAudioTracks()[0];
      beginWatch("Recording. Click Dictate again to stop.", track && track.label);
      set("recording", recordingNote);
      startClock();
    }, function (error) {
      set("idle", micProblem(error), true);
    });
  }

  function finishLocal(limit) {
    var recording = local;
    if (!recording) return;
    local = null;
    clearInterval(ticker);
    recording.processor.onaudioprocess = null;
    recording.source.disconnect();
    recording.processor.disconnect();
    recording.stream.getTracks().forEach(function (track) { track.stop(); });
    recording.ctx.close();
    var noSound = endWatch();
    if (!recording.frames) {
      set("idle", "Nothing was recorded.", true);
      return;
    }
    var wav = wavFromChunks(recording.chunks, recording.rate);
    recording.chunks = [];
    var note = limit ? "Stopped at the " + MAX_SECONDS / 60 + " minute limit. " : "";
    set("transcribing", note + "Turning the recording into text on this computer…");
    V.api("POST", "/api/dictation/transcribe", new Blob([wav], { type: "audio/wav" }),
      { type: "audio/wav", timeout: TRANSCRIBE_TIMEOUT_MS }).then(function (result) {
      var added = deliver(result.text);
      set("idle", added ? note + ADDED : note + (noSound ? "The microphone picked up no sound." : "No speech was heard."), !added);
    }, function (error) {
      set("idle", note + "Couldn’t turn the recording into text. " + (error.status ? error.message : "The viewer did not answer."), true);
    });
  }

  // In the browser: its own recogniser, kept running across pauses until the owner stops.
  function startBrowser() {
    var Recognition = recognition();
    if (!Recognition) {
      set("idle", "This browser has no speech recognition.", true);
      return;
    }
    heard = false;
    var run = new Recognition();
    run.continuous = true;
    run.interimResults = true;
    run.lang = navigator.language;
    var stopped = false;
    speech = { run: run, stop: function () { stopped = true; run.stop(); } };
    run.onresult = function (event) {
      var interim = "";
      for (var i = event.resultIndex; i < event.results.length; i++) {
        var result = event.results[i];
        if (result.isFinal) deliver(result[0].transcript);
        else interim += result[0].transcript;
      }
      state.interim = interim;
      notify();
    };
    run.onerror = function (event) {
      if (event.error === "no-speech" || event.error === "aborted") return;
      stopped = true;
      var blocked = event.error === "not-allowed" || event.error === "service-not-allowed";
      finishBrowser(blocked ? "The microphone or browser speech is blocked for this page." :
        "Browser speech stopped: " + event.error + ".", true);
    };
    run.onend = function () {
      if (!speech || speech.run !== run) return;
      if (stopped) {
        finishBrowser("", false);
        return;
      }
      try {
        run.start(); // a pause ends the session; keep listening until the owner stops
      } catch (_) {
        finishBrowser("Browser speech stopped.", true);
      }
    };
    try {
      run.start();
    } catch (error) {
      speech = null;
      set("idle", "Couldn’t start browser speech. " + error.message, true);
      return;
    }
    beginWatch("Listening. Click Dictate again to stop.", "");
    set("recording", recordingNote);
    startClock();
    startMeter();
  }

  function finishBrowser(message, warn) {
    if (!speech) return;
    speech = null;
    clearInterval(ticker);
    stopMeter();
    var noSound = endWatch();
    if (!message && !heard) {
      message = noSound ? "The microphone picked up no sound." : "No speech was heard.";
      warn = true;
    }
    set("idle", message || (heard ? ADDED : ""), warn);
  }

  function stop() {
    if (local) finishLocal(false);
    else if (speech) speech.stop();
  }

  function begin() {
    var picked = choice();
    if (picked === "browser" && recognition()) {
      startBrowser();
    } else if (picked === "local") {
      V.api("GET", "/api/dictation").then(function (status) {
        if (status.available && status.runtime && status.model === "ready") startLocal();
        else choose();
      }, function (error) {
        set("idle", "Couldn’t reach voice input. " + error.message, true);
      });
    } else {
      choose();
    }
  }

  function toggle() {
    if (state.mode === "recording") stop();
    else if (state.mode === "idle") begin();
  }

  // --- the dialog that asks which voice input to use ----------------------------------------
  var dialogOpen = false;

  function choose() {
    if (dialogOpen) return;
    dialogOpen = true;
    var dialog = el("dialog", { class: "voice-dialog", "aria-labelledby": "voice-title" });
    var localBox = el("div", { class: "voice-local" });
    var timer = null;
    var current = choice();

    function done(picked) {
      clearTimeout(timer);
      dialog.close();
      if (!picked) return;
      setChoice(picked);
      if (state.mode !== "idle") return;
      if (picked === "local") startLocal();
      else startBrowser();
    }

    function showLocal(status) {
      clearTimeout(timer);
      var parts = [];
      if (status.name) {
        parts.push(el("p", { text: "Model: " + status.name }));
        if (status.size_bytes) parts.push(el("p", { class: "muted", text: "Download: " + megabytes(status.size_bytes) + (status.source ? " from " + status.source : "") }));
      }
      var usable = status.available && status.runtime;
      var ready = usable && status.model === "ready";
      if (status.message) parts.push(el("p", { class: ready ? "muted" : "warn", text: status.message }));
      if (usable && status.model === "downloading") {
        var fraction = typeof status.progress === "number" ? status.progress : 0;
        parts.push(el("progress", { max: "1", value: String(fraction), "aria-label": "Download progress" }),
          el("p", { class: "muted", role: "status", text: "Downloading… " + Math.round(fraction * 100) + "%" }));
        timer = setTimeout(refresh, 1000);
      } else if (usable && !ready) {
        var size = status.size_bytes ? " (" + megabytes(status.size_bytes) + ")" : "";
        parts.push(el("button", { type: "button", class: "act", text: (status.model === "failed" ? "Try the download again" : "Download") + size,
          onclick: function () {
            // This click is the owner's agreement to the download.
            V.api("POST", "/api/dictation/download", {}).then(showLocal, function (error) {
              showLocal(Object.assign({}, status, { message: error.message, model: "failed" }));
            });
          } }));
      }
      if (ready) {
        parts.push(el("button", { type: "button", class: "act primary", text: current === "local" ? "Keep using this" : "Use this",
          onclick: function () { done("local"); } }));
      }
      localBox.replaceChildren.apply(localBox, parts);
    }

    function refresh() {
      V.api("GET", "/api/dictation").then(showLocal, function (error) {
        localBox.replaceChildren(el("p", { class: "warn", text: "Couldn’t reach voice input. " + error.message }));
      });
    }

    var sections = [
      el("h2", { id: "voice-title", text: "Voice input" }),
      el("p", { class: "muted", text: "Choose how your voice becomes text. The text is added to your message; nothing is sent until you send it." }),
      el("section", {}, el("h3", { text: "On this computer (private)" + (current === "local" ? " – current" : "") }),
        el("p", { text: "Your voice stays on this computer. A speech model is downloaded once." }), localBox),
    ];
    if (recognition()) {
      sections.push(el("section", {}, el("h3", { text: "Browser speech (online)" + (current === "browser" ? " – current" : "") }),
        el("p", { text: "Your audio is sent to Google if this is Chrome, or to Microsoft if this is Edge. Nothing to download. Less accurate." }),
        el("button", { type: "button", class: "act", text: current === "browser" ? "Keep using this" : "Use browser speech",
          onclick: function () { done("browser"); } })));
    }
    sections.push(el("button", { type: "button", class: "act", text: "Close", onclick: function () { done(""); } }));
    sections.forEach(function (node) { dialog.appendChild(node); });
    dialog.addEventListener("close", function () {
      clearTimeout(timer);
      dialogOpen = false;
      dialog.remove();
    });
    document.body.appendChild(dialog);
    dialog.showModal();
    refresh();
  }

  // --- the control chat.js puts beside "Send message" -----------------------------------------
  function control(options) {
    sink = options.insert;
    var time = el("span", { class: "voice-time", "aria-hidden": "true" });
    var label = el("span", { "aria-hidden": "true", text: "Dictate" });
    var button = el("button", { type: "button", class: "act chat-mic", "aria-pressed": "false",
      "aria-label": "Dictate message by voice", onclick: toggle }, el("span", { class: "voice-dot", "aria-hidden": "true" }), label, time);
    var change = el("button", { type: "button", class: "voice-change", text: "Voice input", onclick: choose });
    var interim = el("span", { class: "voice-interim muted", "aria-hidden": "true" });
    var status = el("p", { class: "voice-status muted", role: "status" });
    var level = el("meter", { class: "voice-meter", min: "0", max: "1", value: "0", "aria-hidden": "true", hidden: "" });
    var root = el("div", { class: "chat-voice" }, button, level, change);
    var line = el("div", { class: "chat-voice-line" }, status, interim);
    var self = {
      root: root,
      line: line,
      wasConnected: false,
      render: function () {
        if (root.isConnected) self.wasConnected = true;
        var recording = state.mode === "recording";
        button.setAttribute("aria-pressed", recording ? "true" : "false");
        button.className = "act chat-mic" + (recording ? " recording" : "");
        button.disabled = state.mode === "transcribing";
        label.textContent = recording ? "Stop" : state.mode === "transcribing" ? "Transcribing…" : "Dictate";
        level.hidden = !recording;
        level.setAttribute("value", String(state.level));
        time.textContent = recording && state.elapsed ? clock(state.elapsed) : "";
        change.disabled = state.mode !== "idle";
        if (status.textContent !== state.message) status.textContent = state.message;
        status.className = "voice-status " + (state.warn ? "warn" : "muted");
        interim.textContent = state.interim;
      },
    };
    controls.push(self);
    self.render();
    return self;
  }

  V.dictation = { control: control, splice: splice, busy: function () { return state.mode !== "idle"; } };
})();
