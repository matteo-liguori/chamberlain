"use strict";
// The viewer page. It builds every element with textContent and never parses markup, so nothing
// from a mail, a calendar or a note can become markup. The token comes from the URL fragment and
// is removed from the address bar at once. It is kept in this variable and in the tab's
// sessionStorage, so a reload of the tab works; a new browser session needs the token URL again.
// calendar.js adds the calendar page through `window.ChamberlainViewer.register`; complex.js adds
// to the Needs you and Cards pages through `window.ChamberlainViewer.sections`.
(function () {
  var TOKEN_KEY = "chamberlain.viewer.token";
  var token = "";

  // --- the token for this tab (kept in sessionStorage; every access may fail) -------------
  function rememberedToken() {
    try {
      return window.sessionStorage.getItem(TOKEN_KEY) || "";
    } catch (_) {
      return "";
    }
  }

  function rememberToken(value) {
    try {
      if (value) window.sessionStorage.setItem(TOKEN_KEY, value);
      else window.sessionStorage.removeItem(TOKEN_KEY);
    } catch (_) {
      /* storage may be blocked: the page still works until it is reloaded */
    }
  }

  var hash = new URLSearchParams(window.location.hash.replace(/^#/, ""));
  if (hash.get("token")) {
    token = hash.get("token");
    rememberToken(token);
  } else {
    token = rememberedToken();
  }
  // `grant=` names a reply held for the owner's click: open it once the page is drawn.
  var pendingGrant = /^[a-z]+_[0-9a-f]+$/.test(hash.get("grant") || "") ? hash.get("grant") : null;
  history.replaceState(null, "", window.location.pathname);

  var main = document.getElementById("main");
  var tabsBar = document.getElementById("tabs");
  var current = "needs";
  var selectedCard = null;

  function el(tag, props) {
    var node = document.createElement(tag);
    var rest = Array.prototype.slice.call(arguments, 2);
    Object.keys(props || {}).forEach(function (key) {
      if (key === "text") node.textContent = props[key];
      else if (key === "class") node.className = props[key];
      else if (key === "onclick") node.addEventListener("click", props[key]);
      else node.setAttribute(key, props[key]);
    });
    rest.forEach(function (child) {
      if (child === null || child === undefined) return;
      node.appendChild(typeof child === "string" ? document.createTextNode(child) : child);
    });
    return node;
  }

  var API_TIMEOUT_MS = 45000;
  // A request that never answers would otherwise leave buttons disabled and polling stopped
  // for good. After the timeout it fails like any network error, without a status.

  // `raw` ({ type, timeout }) sends `body` as it is with that content type, for a recording.
  function api(method, path, body, raw) {
    var abort = new AbortController();
    var timer = setTimeout(function () { abort.abort(); }, raw && raw.timeout || API_TIMEOUT_MS);
    var options = { method: method, headers: { "X-Chamberlain-Token": token }, signal: abort.signal };
    if (method === "POST" && raw) {
      options.headers["Content-Type"] = raw.type;
      options.body = body;
    } else if (method === "POST") {
      options.headers["Content-Type"] = "application/json";
      options.body = JSON.stringify(body || {});
    }
    return fetch(path, options).then(function (response) {
      var update = window.ChamberlainViewer.update;
      if (update) update.seen(response.headers.get("X-Chamberlain-Code"));
      return response.json().then(function (data) {
        if (!response.ok) {
          var failure = new Error(data.message || "That did not work.");
          failure.status = response.status;
          failure.code = data.error;
          if (response.status === 403 && rememberedToken()) {
            // The viewer was restarted: the saved token is old. Forget it and ask again.
            rememberToken("");
            askToken("The saved token no longer works. Paste the current one.");
          }
          throw failure;
        }
        return data;
      });
    }, function (error) {
      var update = window.ChamberlainViewer.update;
      // The viewer is restarting itself: a refused connection for a moment is expected.
      if (update && update.reconnecting()) throw Object.assign(new Error("Reconnecting…"), { reconnecting: true });
      throw error;
    }).finally(function () { clearTimeout(timer); });
  }

  function clear() {
    while (main.firstChild) main.removeChild(main.firstChild);
  }

  function show(node) {
    clear();
    main.appendChild(node);
  }

  // What to show for a failed request: a restart in progress says only so, anything else gets `lead`.
  function failureText(error, lead) {
    return error.reconnecting ? error.message : lead + " " + error.message;
  }

  function problem(error) {
    return el("p", { class: "warn", text: error.message });
  }

  function when(stamp) {
    return stamp ? stamp.replace("T", " ").replace("Z", " UTC") : "never";
  }

  var dayFormat = new Intl.DateTimeFormat("en-GB", {
    weekday: "short", day: "numeric", month: "short", year: "numeric", timeZone: "UTC",
  });

  // A calendar day ("2026-07-04") as the owner reads it ("Sat, 4 Jul 2026").
  function dayLabel(day) {
    return dayFormat.format(new Date(day + "T00:00:00Z"));
  }

  function day(stamp) {
    return stamp ? stamp.slice(0, 10) : "";
  }

  function post(path, body, done) {
    api("POST", path, body).then(done, function (error) {
      main.insertBefore(problem(error), main.firstChild);
    });
  }

  function empty(text) {
    return el("div", { class: "empty", text: text });
  }

  // --- grants ----------------------------------------------------------------------------

  function grantCard(summary) {
    return el(
      "section",
      { class: "card" },
      el("h3", { text: summary.title }),
      el("div", { class: "muted", text: summary.kind + ", " + summary.state + ", " + (summary.sources || [summary.source]).join(", ") }),
      summary.review_at ? el("div", { class: "muted", text: "Review due: " + when(summary.review_at) }) : null,
      el("button", { class: "act", text: "Open", onclick: function () { openGrant(summary.handle); } })
    );
  }

  function openGrant(handle) {
    api("GET", "/api/grants/" + encodeURIComponent(handle)).then(function (grant) {
      var owner = window.ChamberlainViewer.owner;
      if (grant.held_for_owner && grant.state === "proposed" && owner) {
        owner.open(handle);
        return;
      }
      var box = el("section", { class: "panel" });
      box.appendChild(el("h2", { text: grant.title }));
      box.appendChild(
        el("p", { class: "muted", text: grant.kind + ", " + grant.state + ", needs " + grant.requirement + ", " + ((grant.sources || []).length > 1 ? "sources " : "source ") + (grant.sources || [grant.source]).join(", ") })
      );
      if (grant.why_a_click && grant.state === "proposed") {
        box.appendChild(el("p", { class: "muted", text: "A click is needed for: " + grant.why_a_click + "." }));
      }
      box.appendChild(
        el("p", { text: grant.state === "proposed" ? "This is exactly what you would be allowing:" : "This is what it allows:" })
      );
      box.appendChild(
        el("pre", { text: grant.rendered || (grant.state === "proposed" ? "(nothing to show: do not confirm)" : "(no details stored)") })
      );
      if (grant.uses && grant.uses.length) {
        box.appendChild(el("p", { text: "Used so far (the assistant did these outside Chamberlain; Chamberlain did not check them):" }));
        var used = el("ul", {});
        grant.uses.forEach(function (use) {
          used.appendChild(el("li", { text: when(use.at) + " - " + use.what + " - " + use.state + (use.reported ? ". It said: " + use.reported : "") }));
        });
        box.appendChild(used);
      }
      box.appendChild(el("p", { class: "muted" }, "Content fingerprint: ", el("code", { text: grant.content_sha256 })));
      var buttons = el("p", {});
      function decision(style, label, verb) {
        return el("button", { class: style, text: label, onclick: function () {
          post("/api/grants/" + handle + "/" + verb, {}, render);
        } });
      }
      if (grant.state === "proposed" && grant.rendered) {
        buttons.appendChild(
          el("button", {
            class: "act primary",
            text: "Confirm exactly this",
            onclick: function () {
              post("/api/grants/" + handle + "/confirm", { content_sha256: grant.content_sha256 }, function (result) {
                render();
                // An approved send goes at once; say what happened to it.
                if (result && result.send) {
                  main.insertBefore(el("p", { class: result.send.result === "sent" ? "ok" : "warn", text: result.send.message }), main.firstChild);
                }
              });
            },
          })
        );
        buttons.appendChild(decision("act", "Decline", "decline"));
      }
      if (grant.state === "active" || grant.state === "suspended") {
        if (grant.can_review) buttons.appendChild(decision("act", "Keep (reviewed)", "keep"));
        buttons.appendChild(decision("act danger", "Revoke", "revoke"));
      }
      buttons.appendChild(el("button", { class: "act", text: "Back", onclick: render }));
      box.appendChild(buttons);
      show(box);
    }, function (error) { show(problem(error)); });
  }

  function grantsList(states, emptyText) {
    var box = el("div", {});
    var queries = states.map(function (state) { return api("GET", "/api/grants?state=" + state); });
    Promise.all(queries).then(function (results) {
      var rows = [];
      results.forEach(function (result) { rows = rows.concat(result.grants); });
      if (!rows.length) box.appendChild(el("p", { class: "muted", text: emptyText }));
      rows.forEach(function (row) { box.appendChild(grantCard(row)); });
    }, function (error) { box.appendChild(problem(error)); });
    return box;
  }

  // --- uncertain operations ---------------------------------------------------------------

  var KIND_NAMES = {
    "mail.send": "Email send",
    "mail.draft_save": "Draft save",
    "mail.draft_update": "Draft update",
    "mail.draft_discard": "Draft discard",
    "mail.move": "Email move",
    "mail.trash": "Email trash",
    "mail.mark_read": "Mark read",
    "calendar.create": "Calendar event created",
    "calendar.update": "Calendar event changed",
    "calendar.delete": "Calendar event deleted",
    "calendar.respond": "Calendar invitation answered",
  };

  // What the one look after a day found, and the resend that replaced or will replace the send.
  function resendLines(op) {
    var lines = [];
    if (op.recheck) lines.push(el("p", { text: "Looked again at " + when(op.rechecked_at) + ": " + op.recheck + "." }));
    if (op.redo_of) lines.push(el("p", { class: "muted", text: "This is a second try of " + op.redo_of + "." }));
    if (op.resend) lines.push(el("p", { class: "muted", text: "Sending it again is in hand: " + op.resend.handle + " (" + op.resend.state + ")." }));
    return lines;
  }

  function uncertainCard(op) {
    var title = KIND_NAMES[op.kind] || op.kind;
    var card = el("section", { class: "card" }, el("h3", { text: title }));
    card.appendChild(el("div", { class: "muted", text: title + " on " + op.source + " (" + op.state + ")" }));
    if (op.attempted_at) card.appendChild(el("p", { text: "Tried at " + when(op.attempted_at) + "." }));
    if (op.rendered) card.appendChild(el("pre", { text: op.rendered }));
    card.appendChild(el("p", { class: "advice", text: op.advice }));
    resendLines(op).forEach(function (line) { card.appendChild(line); });
    return card;
  }

  function uncertainCards(box) {
    api("GET", "/api/uncertain").then(function (data) {
      if (!data.operations.length) return;
      box.appendChild(el("h2", { text: "Unsettled writes" }));
      data.operations.forEach(function (op) { box.appendChild(uncertainCard(op)); });
    }, function (error) { box.appendChild(problem(error)); });
  }

  // --- views -----------------------------------------------------------------------------

  // Pieces other scripts add to a page: `sections.needs` and `sections.card` hold functions.
  var sections = { needs: [], card: [] };

  function runSections(name, node, data) {
    sections[name].forEach(function (build) {
      try {
        build(node, data);
      } catch (_) {
        /* one broken section must not take the page down */
      }
    });
  }

  function needsView() {
    var box = el("div", {});
    box.appendChild(el("h2", { text: "Waiting for your decision" }));
    runSections("needs", box);
    box.appendChild(grantsList(["proposed"], "Nothing is waiting for you to confirm."));
    box.appendChild(el("h2", { text: "Overview" }));
    api("GET", "/api/overview").then(function (data) {
      box.appendChild(
        el("p", { class: "muted", text:
          data.counts.active_grants + " active grants, " + data.counts.open_cards + " open cards, " +
          (data.needs_you.grants_to_review ? data.needs_you.grants_to_review + " grants to review. " : "") + "Version " + data.version + "." })
      );
      var sources = Object.keys(data.known_recipients || {});
      if (sources.length) {
        box.appendChild(
          el("p", { class: "muted", text: "Known recipients: " + sources.map(function (s) {
            var c = data.known_recipients[s];
            return s + " " + (c["confirmed-grant"] + c["sent-history"] + c.own) + " (" + c["sent-history"] + " from Sent history)";
          }).join("; ") + "." })
        );
      }
    });
    return box;
  }

  function grantsView() {
    var box = el("div", {});
    box.appendChild(el("h2", { text: "Grants in force" }));
    box.appendChild(grantsList(["active", "suspended"], "No grants are in force."));
    box.appendChild(el("h2", { text: "Recently ended" }));
    box.appendChild(grantsList(["spent", "revoked", "expired", "declined", "lapsed"], "None."));
    return box;
  }

  function withdrawNote(id) {
    post("/api/notes/" + id + "/withdraw", {}, render);
  }

  function cardNotes(card) {
    var notes = el("section", { class: "card-notes action-preview" }, el("h3", { text: "Notes for the assistant" }));
    card.owner_notes.forEach(function (note) {
      notes.appendChild(el("div", { class: "action-line" },
        el("p", { class: "owner-note-text", text: note.text }),
        el("span", { class: "muted", text: when(note.created_at) }),
        el("button", { class: "act", text: "Withdraw", onclick: function () { withdrawNote(note.id); } })
      ));
    });
    var input = el("textarea", { rows: "3", maxlength: String(card.owner_note_max), "aria-label": "Note for the assistant" });
    notes.appendChild(input);
    notes.appendChild(el("button", { class: "act primary", text: "Send note", onclick: function () {
      post("/api/notes", { text: input.value, card: card.handle }, render);
    } }));
    return notes;
  }

  function cardsView() {
    var box = el("div", {});
    var chosen = selectedCard;
    box.appendChild(el("h2", { text: chosen ? "Card" : "Open cards" }));
    if (chosen) {
      box.appendChild(el("button", { class: "act", text: "All cards", onclick: function () { selectedCard = null; render(); } }));
    }
    var grid = el("div", { class: "grid" });
    box.appendChild(grid);
    api("GET", "/api/cards" + (chosen ? "?card=" + encodeURIComponent(chosen) : "")).then(function (data) {
      if (!data.cards.length) { box.replaceChild(empty(chosen ? "This card is no longer open." : "No open cards."), grid); return; }
      data.cards.forEach(function (c) {
        var strip = c.status === "over its size cap" ? "cap" : c.status === "action overdue" ? "overdue" : c.status === "review due" ? "review" : "";
        var card = el("section", { class: "thread-card" }, el("span", { class: "colour-strip " + strip }));
        card.appendChild(el("div", { class: "card-top" }, el("span", { class: "status-label", text: c.status }), el("span", { text: c.open_actions + (c.open_actions === 1 ? " action" : " actions") })));
        card.appendChild(el("span", { class: "thread-title", text: c.title }));
        if (c.goal) card.appendChild(el("span", { class: "purpose", text: c.goal }));
        if (c.position) card.appendChild(el("span", { class: "purpose", text: c.position }));
        if (c.actions.length) {
          var preview = el("div", { class: "action-preview" });
          c.actions.forEach(function (a) {
            var line = el("div", { class: "action-line" + (a.for_owner ? " for-owner" : "") });
            if (a.for_owner) line.appendChild(el("span", { class: "badge attention", text: "Waiting for you" }));
            line.appendChild(document.createTextNode((a.for_owner ? " " : "") + (a.due_at ? day(a.due_at) + ": " : "") + a.title));
            preview.appendChild(line);
          });
          if (c.open_actions > c.actions.length) preview.appendChild(el("span", { class: "more", text: "and " + (c.open_actions - c.actions.length) + " more" }));
          card.appendChild(preview);
        }
        runSections("card", card, c);
        if (chosen) card.appendChild(cardNotes(c));
        else card.appendChild(el("button", { class: "act", text: "Open card", "aria-label": "Open " + c.title, onclick: function () { selectedCard = c.handle; render(); } }));
        card.appendChild(el("div", { class: "card-date" }, el("span", { text: "Updated " + day(c.updated_at) }), c.review_at ? el("span", { class: "badge", text: "Review " + day(c.review_at) }) : null));
        grid.appendChild(card);
      });
    }, function (error) { box.replaceChild(problem(error), grid); });
    return box;
  }

  function timelineView() {
    var box = el("div", {});
    box.appendChild(el("h2", { text: "Timeline" }));
    var list = el("div", { class: "timeline" });
    box.appendChild(list);
    api("GET", "/api/timeline?days=14").then(function (data) {
      if (!data.days.length) { list.appendChild(empty("Nothing happened in the last two weeks.")); return; }
      var names = new Intl.DateTimeFormat("en-GB", { weekday: "long", day: "numeric", month: "short", timeZone: "UTC" });
      data.days.forEach(function (d) {
        var items = el("div", { class: "day-items" });
        d.items.forEach(function (item) {
          items.appendChild(
            el("div", { class: "event " + item.kind },
              el("div", { class: "event-top" }, el("span", { class: "kind", text: item.kind === "action" ? "Action closed" : item.kind === "outside" ? "Outside action" : "Harness" }), el("span", { text: when(item.at) })),
              el("h3", { text: item.title }),
              el("div", { class: "event-bottom" }, el("span", { text: item.detail }), item.card ? el("span", { text: item.card }) : null))
          );
        });
        list.appendChild(el("div", { class: "day" }, el("div", { class: "day-title" }, el("strong", { text: names.format(new Date(d.day + "T00:00:00Z")) })), items));
      });
    }, function (error) { list.appendChild(problem(error)); });
    uncertainCards(box);
    return box;
  }

  function runsView() {
    var box = el("div", {});
    function control(label, body) {
      var button = el("button", { class: "act", text: label, onclick: function () {
        button.disabled = true;
        api("POST", "/api/runs", body).then(render, function (error) {
          box.prepend(problem(error));
          button.disabled = false;
        });
      } });
      return button;
    }
    api("GET", "/api/runs").then(function (data) {
      box.appendChild(el("h2", { text: "Schedule" }));
      var dispatch = data.dispatch || {};
      if (dispatch.enabled) {
        var claudeRuns = dispatch.agent === "claude";
        box.appendChild(el("p", { class: "muted", text: dispatch.busy || (claudeRuns ?
          "Chamberlain runs passes with " + window.ChamberlainViewer.agentName + " (" + (window.ChamberlainViewer.model || "Sonnet") + "). Change the agent with `chamberlain agent codex`, then restart the viewer." :
          "Chamberlain queues passes in the Codex day chat using that chat’s model.") }));
        if (dispatch.problem) {
          var signIn = dispatch.problem.code === "source.sign_in_needed" ?
            el("a", { href: "codex://settings", text: "Open Codex to sign in" }) : "";
          box.appendChild(el("p", { class: "warn", role: "status" }, dispatch.problem.message, " ", signIn));
        }
        if (dispatch.notice) box.appendChild(el("p", { class: "warn", role: "status", text: dispatch.notice }));
        if (dispatch.outcome) box.appendChild(el("p", { class: "warn", role: "status", text: dispatch.outcome.message }));
        // Run now and Retry start Codex in the background; look again until it has answered.
        if (dispatch.starting) setTimeout(function () { if (current === "runs") render(); }, 2000);
        if (dispatch.new_chat) {
          box.appendChild(el("p", { class: "muted" },
            el("a", { href: dispatch.new_chat, text: "Open today’s chat in Codex" }),
            ", choose " + (window.ChamberlainViewer.model || "the Chamberlain model") + " at medium, and send the prefilled opening line."));
        }
        if (dispatch.native_chat) {
          var latestModel = dispatch.last_model;
          var modelLine = latestModel ? "Today’s chat last used " + latestModel.model +
            (latestModel.effort ? " at " + latestModel.effort + " reasoning" : "") + ". " : "";
          box.appendChild(el("p", { class: "muted" }, modelLine,
            el("a", { href: dispatch.native_chat, text: "Choose the model in Codex" })));
        }
      } else {
        box.appendChild(el("p", { class: "muted", text: "Codex automations manage these passes and their model settings." }));
      }
      if (!data.schedules.length) box.appendChild(el("p", { class: "muted", text: "No passes are scheduled." }));
      data.schedules.forEach(function (s) {
        var line = el("p", { text: s.name + ": " + s.kind + " at " + s.at_local + " " + s.zone + (s.enabled ? (s.paused ? " (paused)" : "") : " (off)") });
        if (dispatch.enabled && s.enabled) {
          line.appendChild(control(s.paused ? "Resume" : "Pause", { action: s.paused ? "resume" : "pause", schedule: s.name }));
          var runNow = control("Run now", { action: "run_now", schedule: s.name });
          runNow.disabled = !s.run_now;
          line.appendChild(runNow);
        }
        box.appendChild(line);
      });
      box.appendChild(el("h2", { text: "Recent passes" }));
      data.runs.forEach(function (r) {
        var card = el("section", { class: "card" }, el("h3", { text: r.schedule + " on " + r.day }), el("div", { class: r.state === "finished" ? "ok" : "muted", text: r.state }));
        (r.previous_attempts || []).forEach(function (attempt) {
          card.appendChild(el("p", { class: "muted", text: "Previous attempt stopped at " + window.ChamberlainViewer.local(attempt.finished_at) + "." }));
        });
        if (r.report_day || r.reports || r.state === "missed") {
          card.appendChild(el("button", { class: "act", text: "Show this day", onclick: function () { window.ChamberlainViewer.pendingDay = r.report_day || r.day; current = "calendar"; render(); } }));
        }
        if (window.ChamberlainViewer.openDayChat) {
          card.appendChild(el("button", { class: "act", text: "Open day chat",
            onclick: function () { window.ChamberlainViewer.openDayChat(r.report_day || r.day); } }));
        }
        if (r.run_again) card.appendChild(control("Run again", { action: "retry", run: r.handle }));
        box.appendChild(card);
      });
    }, function (error) { box.appendChild(problem(error)); });
    return box;
  }

  function storageView() {
    var box = el("div", {});
    api("GET", "/api/storage").then(function (s) {
      box.appendChild(el("h2", { text: "Storage" }));
      var table = el("table", {});
      [
        ["Stored items", s.artifacts_live],
        ["Stored bytes", s.artifact_bytes],
        ["Items nobody owns", s.artifacts_without_owner],
        ["Unknown files set aside", s.orphans_quarantined],
        ["Database bytes", s.db_bytes],
        ["Viewer browser profile bytes", s.viewer_browser_bytes],
        ["Data folder bytes", s.data_root_bytes],
        ["Open cards", s.open_cards],
        ["Over budget", s.over_budget === "0" ? "no" : s.over_budget],
      ].forEach(function (row) {
        table.appendChild(el("tr", {}, el("th", { text: row[0] }), el("td", { text: String(row[1]) })));
      });
      box.appendChild(table);
    }, function (error) { box.appendChild(problem(error)); });
    return box;
  }

  function notesView() {
    var box = el("div", {});
    box.appendChild(el("h2", { text: "Leave a note for the assistant" }));
    var input = el("input", { type: "text", maxlength: "150", "aria-label": "Note", placeholder: "One short line (150 characters)" });
    box.appendChild(input);
    box.appendChild(el("button", { class: "act primary", text: "Send note", onclick: function () {
      post("/api/notes", { text: input.value }, render);
    } }));
    api("GET", "/api/notes").then(function (data) {
      data.notes.forEach(function (n) {
        var card = el("section", { class: "card" }, el("div", { text: n.text }), el("div", { class: "muted", text: when(n.created_at) + ", " + n.state }));
        if (n.state === "open") {
          card.appendChild(el("button", { class: "act", text: "Withdraw", onclick: function () { withdrawNote(n.id); } }));
        }
        box.appendChild(card);
      });
    }, function (error) { box.appendChild(problem(error)); });
    return box;
  }

  var VIEWS = [
    ["needs", "Needs you", needsView],
    ["cards", "Cards", cardsView],
    ["timeline", "Timeline", timelineView],
    ["grants", "Grants", grantsView],
    ["runs", "Schedule", runsView],
    ["storage", "Storage", storageView],
    ["notes", "Notes", notesView],
  ];

  function render() {
    clear();
    VIEWS.forEach(function (entry) {
      if (entry[0] === current) main.appendChild(entry[2]());
    });
    Array.prototype.forEach.call(tabsBar.children, function (button) {
      button.setAttribute("aria-current", button.dataset.view === current ? "true" : "false");
    });
  }

  // --- one window: tell the viewer this page is alive; it may answer with a reply to open ----
  var beating = false;
  var baseTitle = document.title;
  var flashing = null;
  var flashText = "";
  var ownerPassCount = 0;
  var seenPasses = [];
  var seenPassKey = "chamberlain.viewer.seenPasses";
  try {
    seenPasses = JSON.parse(window.sessionStorage.getItem(seenPassKey) || "[]");
    if (!Array.isArray(seenPasses)) seenPasses = [];
  } catch (_) { /* this window can still track which passes it has shown */ }
  var replyAlert = el("span", { class: "reply-alert", role: "status" });
  document.querySelector(".brand").appendChild(replyAlert);

  function attentionText(count) {
    return count === 1 ? "1 thing needs you" : count + " things need you";
  }

  function drawAttention() {
    var text = ownerPassCount ? attentionText(ownerPassCount) : flashText;
    if (replyAlert.textContent === text) return;
    replyAlert.replaceChildren();
    if (text) replyAlert.appendChild(el("span", { class: "reply-alert-text", text: text }));
  }

  function flashTitle(text) {
    clearInterval(flashing);
    flashText = text;
    drawAttention();
    var turns = 0;
    flashing = setInterval(function () {
      turns += 1;
      document.title = turns % 2 ? "\u25CF " + flashText : baseTitle;
      if (turns >= 12) {
        clearInterval(flashing);
        flashing = null;
        flashText = "";
        document.title = baseTitle;
        drawAttention();
      }
    }, 1000);
  }

  function updatePassAttention(passes) {
    var recent = Object.keys(passes);
    var newCount = 0;
    ownerPassCount = 0;
    recent.forEach(function (run) {
      ownerPassCount += passes[run];
      if (!seenPasses.includes(run)) newCount += passes[run];
    });
    if (recent.join() !== seenPasses.join()) {
      seenPasses = recent;
      try {
        window.sessionStorage.setItem(seenPassKey, JSON.stringify(recent));
      } catch (_) { /* the current window still remembers the passes */ }
    }
    drawAttention();
    return newCount;
  }

  function beat() {
    if (!token) return;
    var owner = window.ChamberlainViewer.owner;
    if (owner && !document.hidden) owner.refresh();
    api("POST", "/api/presence", {}).then(function (reply) {
      if (window.ChamberlainViewer.update) window.ChamberlainViewer.update.expectRestart(!!reply.restart_expected);
      var count = updatePassAttention(reply.owner_passes || {});
      if (reply && /^[a-z]+_[0-9a-f]+$/.test(reply.grant || "")) {
        openGrant(reply.grant);
        try { window.focus(); } catch (ignored) { /* a browser may refuse */ }
        flashTitle(count ? attentionText(count) : "Reply waiting for you");
      } else if (count) {
        flashTitle(attentionText(count));
      }
    }).catch(function () { /* the viewer is gone or the token is old: nothing to do */ });
  }

  function startHeartbeat() {
    if (beating) return;
    beating = true;
    beat();
    setInterval(beat, 15000);
    // Closing the window: tell the viewer, so the next session opens a new one at once.
    window.addEventListener("pagehide", function () {
      if (!token) return;
      try {
        fetch("/api/presence", { method: "POST", keepalive: true, headers: { "X-Chamberlain-Token": token, "Content-Type": "application/json" }, body: JSON.stringify({ closed: true }) });
      } catch (ignored) { /* nothing to do */ }
    });
  }

  // Save one remembered choice in the owner's profile. It applies here at once; the promise
  // fails if the profile could not be written.
  function savePreference(name, value) {
    var body = {};
    body[name] = value;
    window.ChamberlainViewer.preferences[name] = value;
    return api("POST", "/api/preferences", body);
  }

  function start() {
    api("GET", "/api/startup").then(function (data) {
      window.ChamberlainViewer.preferences = data.preferences || {};
      document.dispatchEvent(new CustomEvent("chamberlain:preferences"));
      window.ChamberlainViewer.rehearsal = data.rehearsal;
      window.ChamberlainViewer.model = data.model || "";
      window.ChamberlainViewer.agentName = data.agent_name || "The agent";
      if (data.rehearsal) {
        document.body.prepend(el("div", { class: "rehearsal-banner", text: "Rehearsal" }));
        document.title = "Rehearsal | " + baseTitle;
      } else {
        startHeartbeat();
      }
      showViews();
    }, function (error) {
      if (error.status === 403) askToken("Paste the current viewer token.");
      else show(problem(error));
    });
  }

  function showViews() {
    VIEWS.forEach(function (entry) {
      var button = el("button", { text: entry[1], "data-view": entry[0], onclick: function () { selectedCard = null; current = entry[0]; render(); } });
      tabsBar.appendChild(button);
    });
    render();
    if (pendingGrant) openGrant(pendingGrant);
  }

  // Hold-to-confirm: a click alone does nothing. Hold `button` for `ms` with the pointer, Space or
  // Enter, filling `progress` (max `ms`), then call `send`. Releasing, leaving the button, losing focus
  // or hiding the tab cancels.
  function hold(button, progress, ms, send) {
    var input = null;
    var animation = 0;
    function cancel() {
      if (!input) return;
      input.events.abort();
      input = null;
      cancelAnimationFrame(animation);
      progress.value = 0;
    }
    function begin(pointer, key) {
      if (input || button.disabled) return;
      var events = new AbortController();
      var start = performance.now();
      input = { pointer: pointer, key: key, events: events };
      window.addEventListener("blur", cancel, { signal: events.signal });
      document.addEventListener("visibilitychange", function () {
        if (document.hidden) cancel();
      }, { signal: events.signal });
      function tick(now) {
        if (!input) return;
        if (!button.isConnected || document.hidden) { cancel(); return; }
        progress.value = Math.min(now - start, ms);
        if (now - start < ms) { animation = requestAnimationFrame(tick); return; }
        cancel();
        send();
      }
      animation = requestAnimationFrame(tick);
    }
    button.addEventListener("pointerdown", function (event) {
      if (!event.isPrimary || event.button !== 0 || input) return;
      event.preventDefault();
      button.focus();
      try { button.setPointerCapture(event.pointerId); } catch (_) { /* pointer already released */ }
      begin(event.pointerId, null);
    });
    button.addEventListener("pointermove", function (event) {
      if (!input || input.pointer !== event.pointerId) return;
      var bounds = button.getBoundingClientRect();
      if (event.clientX < bounds.left || event.clientX > bounds.right ||
          event.clientY < bounds.top || event.clientY > bounds.bottom) cancel();
    });
    ["pointerup", "pointercancel", "pointerleave", "lostpointercapture"].forEach(function (type) {
      button.addEventListener(type, function (event) {
        if (input && input.pointer === event.pointerId) cancel();
      });
    });
    button.addEventListener("keydown", function (event) {
      if (event.key !== " " && event.key !== "Enter") return;
      event.preventDefault();
      if (!event.repeat) begin(null, event.key);
    });
    button.addEventListener("keyup", function (event) {
      if (input && input.key === event.key) cancel();
    });
    button.addEventListener("blur", cancel);
  }
  // end hold

  // calendar.js registers its page here, after the second tab (`after` names the tab before it).
  window.ChamberlainViewer = {
    el: el,
    hold: hold,
    api: api,
    dayLabel: dayLabel,
    failureText: failureText,
    post: post,
    // The owner's remembered choices (`voice`, `theme`) live in their profile; start() fills this.
    preferences: {},
    savePreference: savePreference,
    render: function () { render(); },
    sections: sections,
    when: when,
    problem: problem,
    empty: empty,
    openGrant: openGrant,
    openCard: function (handle) { selectedCard = handle; current = "cards"; render(); },
    openView: function (id) { selectedCard = null; current = id; render(); },
    register: function (id, title, build, after) {
      if (after === "first") {
        // The report is the front page: it comes first and is the page the viewer opens on.
        VIEWS.unshift([id, title, build]);
        current = id;
        return;
      }
      var at = VIEWS.findIndex(function (entry) { return entry[0] === after; });
      VIEWS.splice(at < 0 ? VIEWS.length : at + 1, 0, [id, title, build]);
    },
  };

  function askToken(message) {
    var input = el("input", { type: "password", "aria-label": "Viewer token" });
    show(el("div", {}, el("h2", { text: "Viewer token" }),
      el("p", { class: message ? "warn" : "muted", text: message || "Paste the contents of the viewer.token file from the run folder of your data folder." }),
      input,
      el("button", { class: "act primary", text: "Open", onclick: function () {
        token = input.value.trim();
        rememberToken(token);
        tabsBar.textContent = "";
        start();
      } })));
  }

  document.addEventListener("DOMContentLoaded", function () {
    if (token) {
      start();
    } else {
      askToken("");
    }
  });
})();
