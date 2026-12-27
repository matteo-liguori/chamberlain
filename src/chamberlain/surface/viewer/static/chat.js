"use strict";
// The chat beside the report: today's conversation, earlier days from the date list, and the
// unsent text and draft context the owner's cards hand to it.
(function () {
  var V = window.ChamberlainViewer;
  var el = V.el;
  var active;
  var draft = "";
  var draftVersion = 0;
  var editing = null;
  var sending = false;
  var sendStatus = "";
  var sendFailed = false;
  var sendCode = "";

  function historyText(item) {
    return item.text || (item.status === "completed" ? "Turn complete." : item.status || "Turn ended.");
  }

  var codexChat = true; // false when Claude runs the passes: there is no Codex chat to open

  function deliveryText(item) {
    if (item.state === "sending") return codexChat ? "Sending to Codex…" : "Sending…";
    if (item.state === "queued") return item.message || (codexChat ? "Queued in Codex." : "Queued.");
    if (item.state === "waiting") return "Waiting for Codex to open this chat.";
    if (item.state === "saved" || item.state === "failed") return item.message;
    return "";
  }

  function chatPanel() {
    var day = null;
    var today = null;
    var selection = ""; // An empty selection follows the server's current day.
    var thread = null;
    var after = 0;
    var lastItem = 0;
    var toolGroup = null;
    var shownCards = new Set();
    var dateOptions = "";
    var fallback = null;
    var delivery = null;
    var chatNotice = ""; // the server's notice about today's chat
    var dispatchProblem = null;
    var readError = "";
    var sendingAllowed = false;
    var generation = 0;
    var pending = false;
    var timer;
    var more = false; // the server has another full page already waiting

    var dates = el("select", { "aria-label": "Conversation date" });
    var heading = el("h2", { text: "Chat" });
    var desktop = el("a", { class: "chat-desktop-link", text: "Open in Codex" });
    desktop.hidden = true;
    var status = el("p", { class: "chat-status muted", role: "status" });
    var waitLink = el("a", { class: "chat-status", text: "Open this chat in Codex" });
    waitLink.hidden = true;
    var signIn = el("a", { class: "chat-status", href: "codex://settings", text: "Open Codex to sign in" });
    var log = el("div", { class: "chat-log", role: "log", "aria-label": "Conversation", tabindex: "0" });
    var messages = el("div", { class: "chat-messages" });
    log.appendChild(messages);
    // The newest message stays in view when the log is shown or a phone's keyboard shortens it.
    var atEnd = true;
    function nearEnd() { return log.scrollHeight - log.scrollTop - log.clientHeight < 48; }
    log.addEventListener("scroll", function () { atEnd = nearEnd(); });
    new ResizeObserver(function () { if (atEnd) log.scrollTop = log.scrollHeight; }).observe(log);
    var contextLine = el("p", { class: "chat-context muted", "aria-live": "polite" });
    var contextLabel = el("span", {});
    var clearContext = el("button", { class: "act", type: "button", text: "Clear context",
      onclick: function () { V.chat.clearEditing(); } });
    contextLine.append(contextLabel, clearContext);
    var input = el("textarea", { rows: "3", "aria-label": "Message", placeholder: V.phone.matches ? "Message" : "Write a message… (Ctrl+Enter to send)" });
    input.value = draft;
    var send = el("button", { class: "act primary chat-send", type: "submit", "aria-label": "Send message" },
      V.icon("M12 20V5M6 11l6-6 6 6"), el("span", { text: "Send message" }));
    var notice = el("p", { class: "muted", role: "status" });
    // Dictated text goes in where the cursor is, as typing would. Nothing here sends it.
    var voice = V.dictation.control({ insert: insertDictated });
    var form = el("form", { class: "chat-compose" }, contextLine, input,
      el("div", { class: "chat-send-row" }, notice, voice.root, send), voice.line);
    var actions = el("div", { class: "chat-heading-actions" }, desktop, dates);
    var agentLine = el("p", { class: "chat-agent muted" });
    var node = el("aside", { class: "chat-panel", "aria-label": "Chat" },
      el("header", { class: "chat-heading" }, heading, actions), agentLine, status, waitLink, signIn, log, form);

    // Which agent runs the passes, and the switch to the other one (`chamberlain agent <name>`).
    function drawAgent(problem) {
      agentLine.replaceChildren(el("span", { text: "Agent:" }));
      Object.keys(V.agents || {}).forEach(function (id) {
        agentLine.appendChild(el("button", { type: "button", class: "act", "aria-pressed": String(id === V.agent),
          text: V.agents[id], onclick: function () { if (id !== V.agent) switchAgent(id); } }));
      });
      if (V.model) agentLine.appendChild(el("span", { text: " " + V.model }));
      if (problem) agentLine.appendChild(el("span", { class: "warn", text: " " + problem }));
    }

    function switchAgent(id) {
      V.api("POST", "/api/agent", { agent: id }).then(function (data) {
        V.agent = data.agent;
        V.agentName = data.agent_name;
        V.model = data.model;
        drawAgent();
        poll();
      }, function (error) { drawAgent(error.message); });
    }
    drawAgent();
    V.fullScreen(node, actions);

    function live() {
      return active === panel && node.isConnected;
    }

    function canSend() {
      return sendingAllowed && day === today && !selection;
    }

    function updateComposer() {
      form.hidden = !!selection;
      contextLine.hidden = !editing;
      if (editing) contextLabel.textContent = editing.label ? "You’re editing: " + editing.label : "You’re editing a draft.";
      if (input.value !== draft) input.value = draft;
      send.disabled = !canSend() || sending || !draft.trim();
      notice.className = sendFailed ? "warn" : "muted";
      if (notice.textContent !== sendStatus) notice.textContent = sendStatus;
      signIn.hidden = !!selection || (sendCode !== "source.sign_in_needed" &&
        !(delivery && delivery.code === "source.sign_in_needed") &&
        (!dispatchProblem || dispatchProblem.code !== "source.sign_in_needed"));
    }

    function updateStatus() {
      desktop.hidden = !codexChat || !thread || !/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(thread);
      if (desktop.hidden) desktop.removeAttribute("href");
      else desktop.href = "codex://threads/" + thread;
      var text = "";
      var warning = false;
      if (readError) {
        text = readError;
        warning = true;
      } else if (fallback) {
        warning = fallback !== "running" && fallback !== "finished";
        text = fallback === "running" ? "The fallback is running. Browser control is unavailable." :
          fallback === "finished" ? "The fallback run has finished." : fallback;
      } else if (!selection && delivery && deliveryText(delivery)) {
        text = deliveryText(delivery);
        warning = delivery.state === "waiting" || delivery.state === "failed" || delivery.state === "saved";
      } else if (dispatchProblem) {
        text = dispatchProblem.message;
        warning = true;
      } else if (chatNotice) {
        text = chatNotice;
        warning = true;
      } else if (!day) {
        text = "Loading conversation…";
      } else if (!thread) {
        text = selection ? "No conversation for this day." : "No conversation yet today. Your first message starts it.";
      } else if (!messages.childElementCount) {
        text = "No messages yet.";
      }
      var waiting = !selection && !!delivery && delivery.state === "waiting" && !desktop.hidden;
      waitLink.hidden = !waiting;
      if (waiting) waitLink.href = "codex://threads/" + thread;
      else waitLink.removeAttribute("href");
      if (status.textContent !== text) status.textContent = text;
      status.className = "chat-status " + (warning ? "warn" : "muted");
      status.hidden = !text;
    }

    function updateDates(days) {
      var options = Array.from(new Set(days.concat(selection || []))).filter(function (date) {
        return date !== today;
      }).sort().reverse();
      var key = today + "/" + options.join(",");
      if (key === dateOptions) return;
      dateOptions = key;
      dates.replaceChildren(el("option", { value: "", text: "Today" }));
      options.forEach(function (date) {
        dates.appendChild(el("option", { value: date, text: V.dayLabel(date) }));
      });
      dates.value = selection;
    }

    function resetTranscript() {
      after = 0;
      lastItem = 0;
      toolGroup = null;
      shownCards.clear();
      messages.replaceChildren();
    }

    function appendTool(item) {
      if (!toolGroup) {
        var summary = el("summary", {});
        var items = el("ul", {});
        messages.appendChild(el("details", { class: "chat-tools" }, summary, items));
        toolGroup = { summary: summary, items: items };
      }
      toolGroup.items.appendChild(el("li", { text: item.text }));
      var count = toolGroup.items.childElementCount;
      toolGroup.summary.textContent = count + (count === 1 ? " tool step · " : " tool steps · ") + item.text;
      if (!V.owner || !Array.isArray(item.owner_cards)) return;
      item.owner_cards.forEach(function (card) {
        if (!card || typeof card.handle !== "string" || !/^[a-z0-9_]+$/.test(card.handle) ||
            shownCards.has(card.handle)) return;
        var label = typeof card.title === "string" ? card.title : "";
        if (!toolGroup.cards) {
          toolGroup.cards = el("div", { class: "chat-owner-links" });
          messages.appendChild(toolGroup.cards);
        }
        toolGroup.cards.appendChild(V.owner.link(card.handle, label));
        shownCards.add(card.handle);
      });
    }

    function appendItem(item) {
      if (item.kind === "tool") {
        appendTool(item);
        return;
      }
      toolGroup = null;
      if (item.kind === "completion") {
        var failed = /^(failed|interrupted|cancelled|canceled|aborted|error)$/.test(item.status);
        messages.appendChild(el("p", { class: "chat-completion " + (failed ? "warn" : "muted"), text: historyText(item) }));
      } else if (item.kind === "user" || item.kind === "assistant") {
        messages.appendChild(el("article", { class: "chat-message chat-" + item.kind },
          el("h3", { text: item.kind === "user" ? "You" : "Chamberlain" }),
          item.kind === "assistant" ? el("div", { class: "chat-text md" }, V.markdown(item.text)) : el("p", { text: item.text })));
      }
    }

    function receive(data) {
      var stickToEnd = nearEnd();
      var changed = data.day !== day || data.thread !== thread || data.after < after;
      var refetch = changed && after > 0;
      if (changed) resetTranscript();
      day = data.day;
      today = data.today;
      if (selection === today) selection = "";
      thread = data.thread;
      codexChat = data.agent !== "claude";
      fallback = data.fallback;
      delivery = data.delivery || null;
      chatNotice = data.notice || "";
      if (!refetch) {
        data.items.forEach(function (item) {
          if (item.offset <= after || item.offset <= lastItem) return;
          appendItem(item);
          lastItem = item.offset;
        });
        after = data.after;
        if (changed || stickToEnd) log.scrollTop = log.scrollHeight;
      }
      dispatchProblem = data.dispatch_problem || null;
      updateDates(data.days);
      sendingAllowed = !refetch;
      return refetch;
    }

    function poll() {
      clearTimeout(timer);
      if (pending || !live() || document.hidden) return;
      pending = true;
      var ticket = generation;
      var refresh = false;
      more = false;
      var query = new URLSearchParams({ after: String(after) });
      if (selection) query.set("day", selection);

      V.api("GET", "/api/chat?" + query).then(function (data) {
        if (!live() || ticket !== generation) return;
        readError = "";
        refresh = receive(data);
        more = !refresh && data.more === true;
      }, function (error) {
        if (!live() || ticket !== generation) return;
        sendingAllowed = false;
        if (error.code === "cursor.expired" && after > 0) {
          resetTranscript();
          refresh = true;
        } else {
          readError = V.failureText(error, "Couldn’t load the conversation.");
        }
      }).finally(function () {
        pending = false;
        if (!live()) return;
        updateStatus();
        updateComposer();
        if (!document.hidden) timer = setTimeout(poll, refresh || more || ticket !== generation ? 0 : 1500);
      });
    }

    dates.addEventListener("change", function () {
      selection = dates.value;
      generation++;
      day = thread = fallback = delivery = dispatchProblem = null;
      chatNotice = "";
      readError = "";
      sendingAllowed = false;
      resetTranscript();
      updateStatus();
      updateComposer();
      poll();
    });

    function typed() {
      draft = input.value;
      draftVersion++;
      updateComposer();
    }

    function insertDictated(text) {
      var end = typeof input.selectionEnd === "number" ? input.selectionEnd : input.value.length;
      var start = typeof input.selectionStart === "number" ? input.selectionStart : end;
      var placed = V.dictation.splice(input.value, start, end, text);
      input.value = placed.value;
      input.setSelectionRange(placed.caret, placed.caret);
      typed();
      input.focus();
    }

    input.addEventListener("input", typed);

    // Ctrl+Enter (Cmd+Enter on a Mac) sends, like the button; plain Enter keeps a new line.
    input.addEventListener("keydown", function (event) {
      if (event.key !== "Enter" || !(event.ctrlKey || event.metaKey) || event.isComposing) return;
      event.preventDefault();
      if (!send.disabled) form.requestSubmit(send);
    });

    form.addEventListener("submit", function (event) {
      event.preventDefault();
      if (!canSend() || sending || !draft.trim()) return;
      var version = draftVersion;
      var body = { day: day, text: draft };
      if (editing) {
        try {
          var currentText = editing.read();
          if (typeof currentText !== "string") throw new Error("Couldn’t read the draft you’re editing.");
          body.editing = { action: editing.action, current_text: currentText };
        } catch (error) {
          sendStatus = error.message;
          sendFailed = true;
          updateComposer();
          return;
        }
      }
      sending = true;
      sendFailed = false;
      sendCode = "";
      sendStatus = "Sending…";
      updateComposer();

      V.api("POST", "/api/chat", body).then(function (result) {
        if (!result.queued && !result.pending) {
          sendFailed = true;
          sendStatus = result.fallback || "The message was not queued.";
          return;
        }
        if (draftVersion === version) draft = "";
        // The live delivery status above the conversation reports progress from here on.
        sendStatus = "";
      }, function (error) {
        sendFailed = true;
        sendCode = error.code || "";
        sendStatus = error.status ? error.message : "Couldn’t confirm whether the message was queued.";
      }).finally(function () {
        sending = false;
        if (!active.node.isConnected) return;
        active.updateComposer();
        active.poll();
      });
    });

    var panel = {
      node: node,
      poll: poll,
      pause: function () { clearTimeout(timer); },
      updateComposer: updateComposer,
      focus: function () {
        if (selection) {
          dates.value = "";
          dates.dispatchEvent(new Event("change"));
        }
        if (!form.hidden) input.focus();
      },
    };
    if (active) active.pause();
    active = panel;
    updateStatus();
    updateComposer();
    queueMicrotask(poll);
    return node;
  }

  document.addEventListener("visibilitychange", function () {
    if (!active) return;
    if (document.hidden) active.pause();
    else active.poll();
  });

  function trackEditing(action, readCurrentText, displayLabel) {
    editing = { action: action, read: readCurrentText, label: displayLabel };
    if (active) active.updateComposer();
  }

  V.chat = {
    panel: chatPanel,
    trackEditing: trackEditing,
    // Something typed and not sent: a message, or a draft being edited (the page then holds back a reload).
    unsent: function () { return !!draft.trim() || !!editing; },
    edit: function (action, readCurrentText, displayLabel) {
      trackEditing(action, readCurrentText, displayLabel);
      V.reveal(active.node);
      active.focus();
    },
    clearEditing: function (action) {
      if (!editing || (action && action !== editing.action)) return;
      editing = null;
      if (active) active.updateComposer();
    },
  };
})();
