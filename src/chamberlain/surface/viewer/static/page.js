"use strict";
// The viewer page. It builds every element with textContent and never parses markup, so nothing
// from a mail, a calendar or a note can become markup. The token comes from the URL fragment and
// is removed from the address bar at once. It is kept in this variable and in the tab's
// sessionStorage, so a reload of the tab works; a new browser session needs the token URL again.
// On the owner's tailnet name (not 127.0.0.1) the "token" is a device key, kept in localStorage:
// `#pair=` in the address is a one-time code that this page trades for one (`pairDevice`).
// The viewer is one page: Needs you, the report, the calendar, Cards (with Timeline and
// Permissions) and the chat. Each section can fill the window (`fullScreen`); Escape or its toggle
// brings the page back. On a phone (`phone`, phone.css) a bar at the bottom shows one section at a
// time instead. report.js, calendar.js and chat.js build their sections; complex.js adds to each
// card through `window.ChamberlainViewer.sections`.
(function () {
  var TOKEN_KEY = "chamberlain.viewer.token";
  var token = "";
  var local = window.location.hostname === "127.0.0.1";

  // --- the token for this tab (kept in sessionStorage; every access may fail) -------------
  function storage() {
    return local ? window.sessionStorage : window.localStorage;
  }

  function rememberedToken() {
    try {
      return storage().getItem(TOKEN_KEY) || "";
    } catch (_) {
      return "";
    }
  }

  function rememberToken(value) {
    try {
      if (value) storage().setItem(TOKEN_KEY, value);
      else storage().removeItem(TOKEN_KEY);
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
  var pairCode = !local && /^[A-Za-z0-9_-]{16,64}$/.test(hash.get("pair") || "") ? hash.get("pair") : null;
  var pendingGrant = /^[a-z]+_[0-9a-f]+$/.test(hash.get("grant") || "") ? hash.get("grant") : null;
  history.replaceState(null, "", window.location.pathname);
  // A pairing link opened in a tab that already shows this page changes only the fragment.
  if (!local) window.addEventListener("hashchange", function () { window.location.reload(); });

  var main = document.getElementById("main");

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

  // One line drawing, shown only on a phone (phone.css). Its button carries the words.
  function icon(path) {
    var svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    var line = document.createElementNS("http://www.w3.org/2000/svg", "path");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("class", "icon");
    svg.setAttribute("aria-hidden", "true");
    line.setAttribute("d", path);
    svg.appendChild(line);
    return svg;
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
            askToken(local ? "The saved token no longer works. Paste the current one." : "This device is no longer paired.");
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
      summary.source === "outside:owner" ? null
        : el("div", { class: "muted", text: summary.kind + ", " + summary.state + ", " + (summary.sources || [summary.source]).join(", ") }),
      el("button", { class: "act", text: "Open", onclick: function () { openGrant(summary.handle); } })
    );
  }

  // A grant in a dialog over the page: exactly what would be allowed, and the owner's answer.
  function openGrant(handle) {
    api("GET", "/api/grants/" + encodeURIComponent(handle)).then(function (grant) {
      var owner = window.ChamberlainViewer.owner;
      if (grant.held_for_owner && grant.state === "proposed" && owner) {
        owner.open(handle);
        return;
      }
      if (grant.prompt) {
        promptDialog(grant);
        return;
      }
      var box = el("dialog", { class: "owner-dialog", "aria-label": grant.title });
      box.addEventListener("close", function () { box.remove(); });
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
      box.appendChild(el("p", { class: "muted" }, "Content fingerprint: ", el("code", { text: grant.content_sha256 })));
      var status = el("p", { role: "status" });
      var buttons = el("p", {});
      // An answer closes the dialog; an approved send stays open to say what happened to it.
      function answer(verb, body) {
        api("POST", "/api/grants/" + handle + "/" + verb, body || {}).then(function (result) {
          refresh();
          if (!result.send) { box.close(); return; }
          status.className = result.send.result === "sent" ? "ok" : "warn";
          status.textContent = result.send.message;
          buttons.replaceChildren(close);
        }, function (error) { status.className = "warn"; status.textContent = error.message; });
      }
      function decision(style, label, verb) {
        return el("button", { class: style, text: label, onclick: function () { answer(verb); } });
      }
      var close = el("button", { class: "act", text: "Close", onclick: function () { box.close(); } });
      if (grant.state === "proposed" && grant.rendered) {
        buttons.appendChild(el("button", { class: "act primary", text: "Confirm exactly this", onclick: function () {
          answer("confirm", { content_sha256: grant.content_sha256 });
        } }));
        buttons.appendChild(decision("act", "Decline", "decline"));
      }
      if (grant.state === "active") {
        buttons.appendChild(decision("act danger", "Revoke", "revoke"));
      }
      buttons.appendChild(close);
      box.appendChild(status);
      box.appendChild(buttons);
      document.body.appendChild(box);
      box.showModal();
    }, function (error) { main.insertBefore(problem(error), main.firstChild); });
  }

  // The owner's instruction for work outside Chamberlain: written, edited or confirmed here.
  // What the box holds when the button is pressed is exactly what the agent gets.
  function promptDialog(grant) {
    var state = grant ? grant.state : "new";
    var open = state === "new" || state === "proposed" || state === "active";
    var box = el("dialog", { class: "owner-dialog prompt-dialog", "aria-label": grant ? grant.title : "New permission" });
    box.addEventListener("close", function () { box.remove(); });
    box.appendChild(el("h2", { text: state === "new" ? "New permission" : state === "proposed" ? "Allow this?" : "Permission" }));
    if (state === "proposed") box.appendChild(el("p", { text: "The agent drafted it. Change anything." }));
    var title = el("input", { type: "text", "aria-label": "Name" });
    var prompt = el("textarea", { "aria-label": "What the agent may do", spellcheck: "true" });
    title.value = grant ? grant.title : "";
    prompt.value = grant ? grant.prompt : "";
    title.readOnly = prompt.readOnly = !open;
    box.appendChild(el("label", {}, "Name", title));
    box.appendChild(el("label", {}, "What the agent may do", prompt));
    if (grant && grant.card_title) box.appendChild(el("p", { class: "muted", text: "Only for the card: " + grant.card_title }));
    var status = el("p", { class: "warn", role: "status" });
    var buttons = el("p", {});
    function button(style, label, path, body) {
      var control = el("button", { type: "button", class: style, text: label, onclick: function () {
        control.disabled = true;
        status.textContent = "";
        api("POST", path, body()).then(function () { refresh(); box.close(); }, function (error) {
          control.disabled = false;
          status.textContent = error.message;
        });
      } });
      buttons.appendChild(control);
    }
    function written() {
      return { title: title.value, prompt: prompt.value, content_sha256: grant && grant.content_sha256 };
    }
    var base = "/api/grants" + (grant ? "/" + grant.handle : "");
    if (state === "new") button("act primary", "Save", base, written);
    if (state === "proposed") {
      button("act primary", "Confirm", base + "/confirm", written);
      button("act", "Decline", base + "/decline", Object);
    }
    if (state === "active") {
      button("act primary", "Save", base + "/edit", written);
      button("act danger", "Revoke", base + "/revoke", Object);
    }
    buttons.appendChild(el("button", { type: "button", class: "act", text: "Close", onclick: function () { box.close(); } }));
    box.appendChild(status);
    box.appendChild(buttons);
    document.body.appendChild(box);
    box.showModal();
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

  // --- full screen: one section fills the window; Escape or its own toggle brings the page back --

  var full = null;

  function setFull(section) {
    if (full) full.classList.remove("full-screen");
    full = section;
    document.body.classList.toggle("has-full-screen", !!section);
    document.querySelectorAll(".full-toggle").forEach(function (button) {
      var on = !!section && section.contains(button);
      button.setAttribute("aria-pressed", String(on));
      button.textContent = on ? "Back" : "Full screen";
    });
    if (!section) return;
    if (section.tagName === "DETAILS") section.open = true;
    section.classList.add("full-screen");
  }

  // Put the one toggle of `section` into `where` (its heading).
  function fullScreen(section, where) {
    where.appendChild(el("button", { type: "button", class: "act full-toggle", "aria-pressed": "false",
      title: "Fill the window (Escape comes back)", text: "Full screen", onclick: function (event) {
        event.preventDefault(); // inside a <summary> the click must not fold the section
        setFull(full === section ? null : section);
      } }));
    if (section.tagName === "DETAILS") {
      section.addEventListener("toggle", function () { if (!section.open && full === section) setFull(null); });
    }
  }

  // Bring `section` into view: another section in full screen gives the page back first.
  function reveal(section) {
    if (full && full !== section) setFull(null);
    if (section.dataset.tab) showTab(section.dataset.tab);
    section.scrollIntoView({ block: "nearest" });
  }

  document.addEventListener("keydown", function (event) {
    // A dialog closes itself on Escape; only then does Escape leave full screen.
    if (event.key === "Escape" && full && !document.querySelector("dialog[open]")) setFull(null);
  });

  // --- a phone: the bar at the bottom shows one tab of sections at a time (phone.css) -----------

  var phone = window.matchMedia("(max-width: 700px), (max-height: 500px) and (pointer: coarse)");
  var TABS = [
    ["today", "Today", "M6 3h12v18H6zM9 8h6M9 12h6M9 16h4"],
    ["calendar", "Calendar", "M4 6h16v14H4zM4 11h16M8 3v4M16 3v4"],
    ["cards", "Cards", "M4 4h16v7H4zM4 14h16v6H4z"],
    ["chat", "Chat", "M4 5h16v11h-9l-4 4v-4H4z"],
  ];
  var TAB_KEY = "chamberlain.viewer.tab";
  var tab = "today";
  var scrolled = {}; // where each tab was left
  try {
    tab = window.sessionStorage.getItem(TAB_KEY) || tab; // the page may reload itself on new code
  } catch (_) { /* it opens on Today */ }

  function drawTabs() {
    document.querySelectorAll(".report-chat-layout [data-tab]").forEach(function (section) {
      var shown = section.dataset.tab === tab;
      section.classList.toggle("tab-off", !shown);
      if (shown && phone.matches && section.tagName === "DETAILS") section.open = true;
    });
    document.querySelectorAll(".tabs button").forEach(function (button) {
      button.setAttribute("aria-pressed", String(button.dataset.show === tab));
    });
    document.body.dataset.shown = tab;
  }

  function showTab(next) {
    if (next === tab) return;
    scrolled[tab] = window.scrollY;
    tab = next;
    try { window.sessionStorage.setItem(TAB_KEY, tab); } catch (_) { /* only a reload forgets it */ }
    drawTabs();
    if (phone.matches) window.scrollTo(0, scrolled[tab] || 0);
  }

  function tabBar() {
    var bar = el("nav", { class: "tabs", "aria-label": "Sections" });
    TABS.forEach(function (entry) {
      bar.appendChild(el("button", { type: "button", "data-show": entry[0], onclick: function () {
        if (tab === entry[0]) window.scrollTo(0, 0); // pressed again: back to the top
        else showTab(entry[0]);
      } }, icon(entry[2]), el("span", { text: entry[1] })));
    });
    return bar;
  }

  // A phone's keyboard covers the page without resizing it, so the chat is told the space left.
  function fitKeyboard() {
    var view = window.visualViewport;
    var typing = phone.matches && view.scale < 1.05 && window.innerHeight - view.height > 120;
    document.body.classList.toggle("typing", typing);
    document.body.style.setProperty("--seen-top", view.offsetTop + "px");
    document.body.style.setProperty("--seen-height", view.height + "px");
  }
  if (window.visualViewport) {
    window.visualViewport.addEventListener("resize", fitKeyboard);
    window.visualViewport.addEventListener("scroll", fitKeyboard);
  }
  phone.addEventListener("change", function () { setFull(null); drawTabs(); });

  // --- cards, timeline and permissions: one section, folded until it is opened ----------------

  // Pieces other scripts add: `sections.card` holds functions that add to each card.
  var sections = { card: [] };
  var cardsArea = null;

  function cardsView(chosen) {
    var box = el("div", {});
    if (chosen) {
      box.appendChild(el("button", { class: "act", text: "All cards", onclick: function () { cardsArea.show("cards", null); } }));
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
        sections.card.forEach(function (build) {
          try { build(card, c); } catch (_) { /* one broken piece must not take the card down */ }
        });
        if (!chosen) card.appendChild(el("button", { class: "act", text: "Open card", "aria-label": "Open " + c.title, onclick: function () { cardsArea.show("cards", c.handle); } }));
        card.appendChild(el("div", { class: "card-date" }, el("span", { text: "Updated " + day(c.updated_at) }), c.review_at ? el("span", { class: "badge", text: "Review " + day(c.review_at) }) : null));
        grid.appendChild(card);
      });
    }, function (error) { box.replaceChild(problem(error), grid); });
    return box;
  }

  function timelineView() {
    var box = el("div", {});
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

  // The standing permissions in force: write one, or open one to edit or revoke it.
  function permissionsView() {
    return el("div", {},
      el("button", { type: "button", class: "act primary", text: "Write a permission", onclick: function () { promptDialog(null); } }),
      grantsList(["active"], "No standing permissions are in force."));
  }

  var MODES = [["cards", "Cards", cardsView], ["timeline", "Timeline", timelineView], ["permissions", "Permissions", permissionsView]];

  function cardsSection() {
    var mode = "cards";
    var chosen = null;
    var summary = el("summary", { text: "Cards " });
    var switches = el("div", { class: "view-switch", role: "group", "aria-label": "Show" });
    var body = el("div", {});
    var section = el("details", { class: "fold cards-fold" }, summary, switches, body);
    MODES.forEach(function (entry) {
      switches.appendChild(el("button", { type: "button", class: "act", "data-mode": entry[0], text: entry[1],
        onclick: function () { cardsArea.show(entry[0], null); } }));
    });
    function draw() {
      Array.prototype.forEach.call(switches.children, function (button) {
        button.setAttribute("aria-pressed", String(button.dataset.mode === mode));
      });
      body.replaceChildren(MODES.find(function (entry) { return entry[0] === mode; })[2](chosen));
    }
    section.addEventListener("toggle", function () { if (section.open) draw(); });
    fullScreen(section, summary);
    cardsArea = {
      node: section,
      show: function (next, card) {
        mode = next;
        chosen = card;
        if (section.open) draw();
        else section.open = true; // the toggle event draws it
      },
      refresh: function () { if (section.open) draw(); },
    };
    return section;
  }

  // Open Cards on `mode` (and one card), and bring it into view.
  function showCards(mode, card) {
    reveal(cardsArea.node);
    cardsArea.show(mode, card || null);
    cardsArea.node.scrollIntoView({ block: "start" });
  }

  // --- the page --------------------------------------------------------------------------------

  var front = null;

  function frontPage() {
    front = window.ChamberlainViewer.reportFront();
    var calendar = window.ChamberlainViewer.calendarSection(front);
    var chat = window.ChamberlainViewer.chat.panel();
    front.cards.dataset.tab = front.reports.dataset.tab = "today";
    calendar.dataset.tab = "calendar";
    chat.dataset.tab = "chat";
    var page = el("div", { class: "front-page" }, front.cards, front.reports, calendar, cardsSection());
    page.lastChild.dataset.tab = "cards";
    return el("div", { class: "report-chat-layout" }, page, chat, tabBar());
  }

  // After the owner answers something: what the page shows is read again, nothing is rebuilt.
  function refresh() {
    if (front) front.refresh();
    if (cardsArea) cardsArea.refresh();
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
      window.ChamberlainViewer.model = data.model || "";
      window.ChamberlainViewer.agent = data.agent;
      window.ChamberlainViewer.agents = data.agents || {};
      window.ChamberlainViewer.agentName = data.agent_name || "The agent";
      startHeartbeat();
      show(frontPage());
      drawTabs();
      if (pendingGrant) openGrant(pendingGrant);
    }, function (error) {
      if (error.status === 403) askToken(local ? "Paste the current viewer token." : "");
      else show(problem(error));
    });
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

  window.ChamberlainViewer = {
    el: el,
    icon: icon,
    phone: phone,
    hold: hold,
    api: api,
    dayLabel: dayLabel,
    failureText: failureText,
    post: post,
    // The owner's remembered choices (`voice`, `theme`) live in their profile; start() fills this.
    preferences: {},
    savePreference: savePreference,
    refresh: refresh,
    sections: sections,
    when: when,
    problem: problem,
    empty: empty,
    fullScreen: fullScreen,
    reveal: reveal,
    openGrant: openGrant,
    openCard: function (handle) { showCards("cards", handle); },
    showCards: showCards,
  };

  // A home-screen app keeps its own storage, apart from the browser that scanned the code, and its
  // system camera cannot open the link, so this page scans the code itself (scan.js) or takes the
  // link pasted. A code lives only about 20 seconds, so the name is asked first and a code read
  // here is traded at once.
  function unpaired(message) {
    var name = el("input", { type: "text", maxlength: "40", "aria-label": "Device name", placeholder: "Name this device, for example: Phone" });
    var input = el("input", { type: "text", "aria-label": "Pairing link", placeholder: "Paste the pairing link" });
    var status = el("p", { class: "warn" });
    var camera = el("div", {});
    var stop = null;
    function named() {
      if (name.value.trim()) return true;
      status.textContent = "Name this device first.";
      return false;
    }
    show(el("div", {}, el("h2", { text: "This device is not paired" }),
      el("p", { class: message ? "warn" : "muted", text: message || "" }),
      el("p", { class: "muted", text: "On the PC viewer choose Devices, then Add a device. Name this device, then scan the code shown there. The code changes every 10 seconds." }),
      name,
      el("button", { class: "act primary", text: "Scan the code", onclick: function () {
        status.textContent = "";
        if (!named()) return;
        if (stop) stop();
        stop = window.ChamberlainViewer.scanPairing(camera, function (code) { pairDevice(code, name.value); }, function (note) { status.textContent = note; });
      } }),
      camera,
      el("p", { class: "muted", text: "Or copy the link on the PC and paste it here." }),
      input,
      el("button", { class: "act", text: "Next", onclick: function () {
        var found = /(?:pair=)?([A-Za-z0-9_-]{16,64})\s*$/.exec(input.value.trim());
        if (!found) status.textContent = "That is not a pairing link. Copy the whole link from the PC viewer.";
        else pairDevice(found[1], name.value);
      } }),
      status));
  }

  // The one-time code from the address, a name for this device, and the key it is traded for. With
  // the name already given (`named`) the code is traded at once, while it is still fresh.
  function pairDevice(code, named) {
    var input = el("input", { type: "text", maxlength: "40", "aria-label": "Device name", placeholder: "For example: Phone" });
    var status = el("p", { class: "muted" });
    function trade(button) {
      // The code works once: a second press while the viewer loads would only say it expired.
      button.disabled = true;
      status.className = "muted";
      status.textContent = "Pairing…";
      api("POST", "/api/pair", { code: code, name: input.value }).then(function (reply) {
        token = reply.key;
        rememberToken(token);
        status.textContent = "Paired. Opening the viewer…";
        start();
      }, function (error) {
        button.disabled = false;
        status.className = "warn";
        status.textContent = error.message;
      });
    }
    var pair = el("button", { class: "act primary", text: "Pair", onclick: function (event) { trade(event.currentTarget); } });
    input.value = named || "";
    show(el("div", {}, el("h2", { text: "Pair this device" }),
      el("p", { class: "muted", text: "Name it so the PC viewer can list it. The name is also written to the audit log when you approve or change something from here." }),
      input, pair, status));
    if (named && named.trim()) trade(pair);
  }

  function askToken(message) {
    if (!local) { unpaired(message); return; }
    var input = el("input", { type: "password", "aria-label": "Viewer token" });
    show(el("div", {}, el("h2", { text: "Viewer token" }),
      el("p", { class: message ? "warn" : "muted", text: message || "Paste the contents of the viewer.token file from the run folder of your data folder." }),
      input,
      el("button", { class: "act primary", text: "Open", onclick: function () {
        token = input.value.trim();
        rememberToken(token);
        start();
      } })));
  }

  document.addEventListener("DOMContentLoaded", function () {
    if (pairCode) {
      pairDevice(pairCode);
    } else if (token) {
      start();
    } else {
      askToken("");
    }
  });
})();
