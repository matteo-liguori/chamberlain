"use strict";
// When the viewer restarts on new code (A-41) this page picks up the new files by itself. Every
// response carries X-Chamberlain-Code; when it changes the page reloads, but never while the owner
// has something unsent. While a restart is expected (the server says so) or has just happened, a
// failed request is "Reconnecting…"; any other failure is an outage and is reported as one.
(function () {
  var V = window.ChamberlainViewer;
  var CHECK_MS = 2000;
  var EXPECT_MS = 120000;
  var GRACE_MS = 30000;
  var known = "";
  var changed = false;
  var expectUntil = 0;
  var changedAt = 0;
  var timer = null;
  var note = null;

  function unsent() {
    if (V.chat && V.chat.unsent && V.chat.unsent()) return true;
    if (V.dictation && V.dictation.busy && V.dictation.busy()) return true;
    // Any text box holding typed words, focused or not: an answer half-written on a card counts.
    var fields = document.querySelectorAll("textarea, input");
    for (var i = 0; i < fields.length; i++) {
      var field = fields[i];
      var texty = field.tagName === "TEXTAREA" ||
        ["text", "search", "url", "email", "tel"].indexOf(field.type) >= 0;
      if (texty && (field.value || "").trim() && field.value !== field.defaultValue) return true;
    }
    return false;
  }

  function check() {
    if (!changed) return;
    if (unsent()) {
      if (!note) {
        note = V.el("p", { class: "muted", text: "Chamberlain was updated. The page will refresh when you have sent or cleared your message." });
        document.body.prepend(note);
      }
      return;
    }
    window.clearInterval(timer);
    window.location.reload();
  }

  V.update = {
    // Called with the X-Chamberlain-Code of each response.
    seen: function (code) {
      if (!code) return;
      if (known && code !== known && !changed) {
        changed = true;
        changedAt = Date.now();
        timer = window.setInterval(check, CHECK_MS);
        check();
      }
      if (!known) known = code;
    },
    // The report says the viewer is out of date: a restart is coming, so connections will fail.
    expectRestart: function (expected) {
      expectUntil = expected ? Date.now() + EXPECT_MS : 0;
    },
    // A failed request is a restart in progress while one is expected, or just after the code changed.
    reconnecting: function () {
      return Date.now() < expectUntil || (changed && Date.now() - changedAt < GRACE_MS);
    },
  };
})();
