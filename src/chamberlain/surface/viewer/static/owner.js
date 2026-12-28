"use strict";
(function () {
  var V = window.ChamberlainViewer;
  var el = V.el;
  var HOLD_MS = 2000;
  var focusedList = null;
  var drafts = new Map();
  var ISSUE_FORM = "https://github.com/matteo-liguori/chamberlain/issues/new";
  var ADDRESS_MAX = 7500; // GitHub refuses a longer address
  var activeDialog = null;

  function draftState(ask) {
    var old = drafts.get(ask.handle);
    if (old && old.digest === ask.content_sha256) return old;
    var state = {
      digest: ask.content_sha256,
      original: ask.body,
      normal: ask.body.replace(/\r\n?/g, "\n"),
      text: ask.body,
    };
    drafts.set(ask.handle, state);
    return state;
  }

  // The project's issue form with the report filled in. One too long for an address is copied.
  function openIssue(title, text) {
    var address = function (body) { return ISSUE_FORM + "?" + new URLSearchParams({ title: title, body: body }); };
    var full = address(text);
    if (full.length > ADDRESS_MAX) {
      navigator.clipboard.writeText(text);
      full = address("The report is too long to fill in here. It has been copied: paste it over this line.");
    }
    window.open(full, "_blank", "noopener");
  }

  function card(ask, outcomeMax, finished, close) {
    var node = el("article", { class: "card owner-card", tabindex: "-1" }, el("h3", { text: ask.title }));
    if (ask.card) {
      node.appendChild(el("button", { type: "button", class: "act", text: ask.card_title, onclick: function () {
        if (close) close();
        V.openCard(ask.card);
      } }));
    }
    var context = [ask.position].concat(ask.notes || []).filter(Boolean);
    if (context.length) {
      var details = el("details", { class: "owner-context" }, el("summary", { text: "Context" }));
      context.forEach(function (line) { details.appendChild(el("p", { text: line })); });
      node.appendChild(details);
    }
    var status = el("p", { class: "muted", role: "status" });
    var actions = el("div", { class: "owner-actions" });
    var controls = [];
    var editing = ask.handle;
    function button(text, run, primary) {
      var control = el("button", { type: "button", class: "act" + (primary ? " primary" : ""), text: text });
      if (run) control.addEventListener("click", run);
      controls.push(control);
      actions.appendChild(control);
      return control;
    }
    function submit(response, data) {
      controls.forEach(function (control) { control.disabled = true; });
      status.textContent = response === "send" ? "Sending…" : "Saving…";
      V.api("POST", "/api/owner/" + encodeURIComponent(ask.handle) + "/" + response, data).then(function (reply) {
        drafts.delete(ask.handle);
        if (V.chat) V.chat.clearEditing(editing);
        var message = reply.send ? reply.send.message : reply.message;
        if (reply.chat === "pending") message = "Response recorded. Chat is being told; if " + V.agentName + " is closed, it reads this at its next pass.";
        else if (reply.chat === "queued") message = "Response recorded and queued in Chat.";
        else if (reply.chat === "saved") message = "Response recorded for Chamberlain’s next check.";
        else if (reply.chat === "uncertain") message = "Response recorded. " + V.agentName + " did not confirm the queue.";
        finished(message);
      }, function (error) {
        status.textContent = error.message;
        controls.forEach(function (control) { control.disabled = false; });
      });
    }
    if (ask.kind === "draft") {
      var state = draftState(ask);
      var label = ask.body_format === "html" ? "Message body (HTML source)" : "Message body";
      var body = el("textarea", { class: "draft-body", "aria-label": label, spellcheck: "true" });
      body.value = state.text;
      node.appendChild(el("pre", { class: "draft-headers", text: ask.headers }));
      if (ask.card_rules) node.appendChild(el("pre", { class: "draft-headers muted", text: "Card rules:\n" + ask.card_rules }));
      if (ask.permission) node.appendChild(el("pre", { class: "draft-headers muted", text: ask.permission }));
      node.appendChild(el("label", {}, label, body));
      var readText = function () { return state.text; };
      body.addEventListener("input", function () {
        state.text = body.value === state.normal ? state.original : body.value;
        if (V.chat && V.chat.trackEditing) V.chat.trackEditing(editing, readText, ask.title);
      });
      var send = button("Hold to send", null, true);
      if (ask.new_recipients && ask.new_recipients.length) send.title = "New recipient: " + ask.new_recipients.join(", ");
      var progress = el("progress", { value: "0", max: String(HOLD_MS), "aria-label": "Send hold progress" });
      actions.appendChild(progress);
      button("Ask for changes", function () {
        if (!V.chat) { status.textContent = "Chat is unavailable."; return; }
        if (close) close();
        V.chat.edit(editing, readText, ask.title);
      });
      button("Discard", function () { submit("discard", { content_sha256: state.digest }); });
      node.appendChild(el("p", { class: "muted" }, "Hold for two seconds", el("span", { class: "keys", text: " using your pointer, Space or Enter" }), "."));
      V.hold(send, progress, HOLD_MS, function () {
        var request = { content_sha256: state.digest };
        if (state.text !== state.original) request.body = state.text;
        submit("send", request);
      });
    } else if (ask.kind === "request") {
      var report = el("textarea", { class: "draft-body", "aria-label": "Report", spellcheck: "true" });
      report.value = ask.body;
      node.appendChild(el("p", { text: "A report about Chamberlain itself. Submit opens a form on GitHub with this text filled in. Anyone can read it there, so take out anything private first." }));
      node.appendChild(el("label", {}, "Report", report));
      button("Submit", function () {
        openIssue(ask.title, report.value);
        submit("submitted", {});
      }, true);
      button("Don’t submit", function () { submit("dismissed", {}); });
    } else if (ask.ask === "reminder") {
      if (ask.start) node.appendChild(el("p", { text: "Starts " + (V.local ? V.local(ask.start) : ask.start) + "." }));
      button("OK, seen", function () { submit("seen", { version: ask.version }); }, true);
    } else {
      var answer = el("textarea", { "aria-label": "Answer", maxlength: String(outcomeMax) });
      var kept = drafts.get(ask.handle);
      if (kept && typeof kept.answer === "string") answer.value = kept.answer;
      answer.addEventListener("input", function () { drafts.set(ask.handle, { answer: answer.value }); });
      node.appendChild(el("label", {}, "Answer", answer));
      button("Send answer", function () {
        if (answer.value.trim()) submit("answer", { answer: answer.value, version: ask.version });
        else answer.focus();
      }, true);
      button("Done", function () { submit("done", { version: ask.version }); });
      button("Not doing it", function () { submit("decline", { version: ask.version }); });
    }
    node.appendChild(actions);
    node.appendChild(status);
    return node;
  }

  function mount(onUpdate) {
    var list = el("div", {});
    var status = el("p", { class: "muted", role: "status" });
    var approve = el("button", { type: "button", class: "act primary" });
    var progress = el("progress", { value: "0", max: String(HOLD_MS), "aria-label": "Approve all hold progress" });
    var everyDraft = el("div", { class: "owner-all" }, approve, progress);
    everyDraft.hidden = true;
    var held = [];
    V.hold(approve, progress, HOLD_MS, function () {
      approve.disabled = true;
      status.textContent = "Sending…";
      var items = held.map(function (ask) {
        var state = draftState(ask);
        var item = { handle: ask.handle, content_sha256: state.digest };
        if (state.text !== state.original) item.body = state.text;
        return item;
      });
      V.api("POST", "/api/owner/send-all", { drafts: items }).then(function (reply) {
        var failed = reply.results.filter(function (one) { return one.error; });
        reply.results.forEach(function (one) { if (!one.error) drafts.delete(one.handle); });
        status.textContent = (reply.results.length - failed.length) + " sent. " +
          failed.map(function (one) { return one.error; }).join(" ");
        approve.disabled = false;
        refresh();
      }, function (error) {
        status.textContent = error.message;
        approve.disabled = false;
      });
    });
    var section = el("div", {}, status, everyDraft, list);
    var pending = 0;
    var nodes = new Map();
    function refresh() {
      var request = ++pending;
      V.api("GET", "/api/owner").then(function (data) {
        if (request !== pending) return;
        held = data.cards.filter(function (ask) { return ask.kind === "draft"; });
        everyDraft.hidden = held.length < 2;
        approve.textContent = "Hold to approve all " + held.length + " drafts";
        var next = new Map();
        data.cards.forEach(function (ask) {
          var key = JSON.stringify(ask);
          var previous = nodes.get(ask.handle);
          var row = previous && previous.key === key ? previous : { key: key, node: card(ask, data.outcome_max, function (message) {
            status.textContent = message;
            refresh();
          }) };
          next.set(ask.handle, row);
        });
        nodes.forEach(function (row, handle) {
          if (!next.has(handle)) {
            drafts.delete(handle);
            if (V.chat) V.chat.clearEditing(handle);
          }
          if (!next.has(handle) || next.get(handle).node !== row.node) row.node.remove();
        });
        if (next.size) {
          var before = list.firstChild;
          next.forEach(function (row) {
            if (row.node === before) before = before.nextSibling;
            else list.insertBefore(row.node, before);
          });
          while (before) { var extra = before; before = before.nextSibling; extra.remove(); }
        }
        onUpdate(next.size > 0);
        nodes = next;
      }, function (error) {
        if (request === pending) status.textContent = error.message;
      });
    }
    focusedList = { node: section, refresh: refresh };
    return section;
  }

  function refresh() {
    if (focusedList && focusedList.node.isConnected) focusedList.refresh();
  }

  function open(handle) {
    if (activeDialog) activeDialog.close();
    var body = el("div", { text: "Loading…" });
    var dialog = el("dialog", { class: "owner-dialog", "aria-label": "Needs you" }, body,
      el("button", { type: "button", class: "act", text: "Close", onclick: function () { dialog.close(); } }));
    activeDialog = dialog;
    dialog.addEventListener("close", function () {
      if (activeDialog === dialog) activeDialog = null;
      dialog.remove();
    });
    document.body.appendChild(dialog);
    dialog.showModal();
    V.api("GET", "/api/owner/" + encodeURIComponent(handle)).then(function (data) {
      body.replaceChildren(card(data.card, data.outcome_max, function (message) {
        body.replaceChildren(el("p", { role: "status", text: message }));
        refresh();
      }, function () { dialog.close(); }));
    }, function (error) { body.replaceChildren(V.problem(error)); });
  }

  function link(handle, title) {
    return el("button", { type: "button", class: "act", text: title || "Open owner card", onclick: function () { open(handle); } });
  }

  V.owner = { mount: mount, refresh: refresh, open: open, link: link };
})();
