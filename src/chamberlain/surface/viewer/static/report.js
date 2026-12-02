"use strict";
// The front page: the newest pass report, drawn from the blocks the server sends. Text is only ever
// set with textContent (the markdown renderer in markdown.js builds nodes, never markup). The red
// and orange callouts come from each block's `style`, which the server takes from the report
// layout, so nothing in the assistant's text or in an email can pose as one.
(function () {
  var V = window.ChamberlainViewer;
  if (!V) return;
  var el = V.el;
  var activeFront;
  var REFRESH_MS = 15000;
  var SIGN_IN_REFRESH_MS = 3000;

  document.addEventListener("visibilitychange", function () {
    if (activeFront) activeFront.visibilityChanged();
  });

  // One formatter per shape and zone: building one is slow and these run for every row drawn.
  var formatters = {};
  function formatter(shape, zone, options) {
    var key = shape + "|" + zone;
    if (!formatters[key]) formatters[key] = new Intl.DateTimeFormat("en-GB", Object.assign({ timeZone: zone }, options));
    return formatters[key];
  }

  // A stored UTC time shown in the owner's own zone (set from each API reply).
  V.local = function (stamp) {
    if (!stamp) return "never";
    try {
      return formatter("when", V.zone || "UTC", { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }).format(new Date(stamp));
    } catch (_) {
      return V.when(stamp);
    }
  };

  function localTime(stamp, zone) {
    return formatter("time", zone || "UTC", { hour: "2-digit", minute: "2-digit" }).format(new Date(stamp));
  }

  function passName(schedule) {
    return /\bpass$/i.test(schedule) ? schedule : schedule + " pass";
  }
  V.drawPermissionTidy = function (parent, items) {
    parent.replaceChildren();
    (items || []).forEach(function (item) {
      function choose(decision) {
        V.post("/api/permission-tidy/" + encodeURIComponent(item.action) + "/" + decision, {}, V.render);
      }
      var card = el("section", { class: "card", id: item.action });
      card.appendChild(el("h3", { text: "Remove permission: " + item.title + "?" }));
      if (item.summary) card.appendChild(el("p", { text: item.summary }));
      card.appendChild(el("button", { class: "act danger", text: "Remove", onclick: function () { choose("remove"); } }));
      card.appendChild(el("button", { class: "act", text: "Keep", onclick: function () { choose("keep"); } }));
      parent.appendChild(card);
    });
  };

  // Sources whose sign-in has expired. A Google account gets one button: the server starts the
  // sign-in and answers with Google's address, which goes into a tab opened at the click (so a
  // pop-up blocker lets it through). Any other source shows the command its fix names.
  V.drawSignIns = function (parent, items, changed) {
    parent.replaceChildren();
    (items || []).forEach(function (item) {
      var card = el("section", { class: "card" });
      card.appendChild(el("h3", { text: "Sign in again: " + item.sources.join(", ") }));
      if (item.can_sign_in) {
        card.appendChild(el("p", { text: "The Google sign-in for " + item.account + " has expired." }));
        if (item.message) card.appendChild(el("p", { class: item.state === "failed" ? "warn" : "muted", role: "status", text: item.message }));
        if (item.state === "waiting" && /^https:\/\//.test(item.url || "")) {
          card.appendChild(el("p", {}, el("a", { href: item.url, target: "_blank", rel: "noopener noreferrer", text: "Open the Google sign-in page" })));
        }
        var button = el("button", { class: "act", text: "Sign in again", onclick: function () {
          var tab = window.open("about:blank", "_blank");
          button.disabled = true;
          V.api("POST", "/api/sign-in", { source: item.source }).then(function (data) {
            if (tab) { tab.opener = null; tab.location.href = data.url; }
            changed();
          }, function (error) {
            if (tab) tab.close();
            button.disabled = false;
            card.appendChild(V.problem(error));
          });
        } });
        card.appendChild(button);
      } else if (item.command) {
        card.appendChild(el("p", { text: "Run this in a terminal and follow what it asks:" }));
        card.appendChild(el("div", { class: "md" }, el("p", {}, el("code", { text: item.command }))));
      } else {
        card.appendChild(el("p", { text: item.fix || "Sign in to this source again." }));
      }
      parent.appendChild(card);
    });
  };

  V.sections.needs.push(function (box) {
    var area = el("div", {});
    box.appendChild(area);
    V.api("GET", "/api/permission-tidy").then(function (data) {
      V.drawPermissionTidy(area, data.permission_tidy);
    }, function (error) { area.appendChild(V.problem(error)); });
  });

  var STYLE_WORDS = { red: "Needs your check", orange: "Needs your acknowledgement", plain: "" };

  function drawBlock(block) {
    var styled = block.style === "red" || block.style === "orange";
    var box = el("section", { class: "report-block" + (styled ? " callout callout-" + block.style : "") });
    if (styled) box.setAttribute("aria-label", block.heading);
    if (block.heading) {
      var label = (styled && block.mark ? block.mark + " " : "") + block.heading;
      box.appendChild(el("h2", { class: styled ? "callout-label" : "", text: label }));
    }
    var kind = block.id === "waiting_for_you" ? "Needs your answer or decision" : STYLE_WORDS[block.style];
    if (styled && kind) {
      box.appendChild(el("p", { class: "callout-kind", text: kind }));
    }
    if (block.markdown && V.markdown) box.appendChild(V.markdown(block.markdown));
    return box;
  }

  // Historical slot layouts keep their original labels. New reports carry the update's byline.
  V.drawReport = function (report) {
    var article = el("article", { class: "report-content" });
    article.appendChild(el("h2", { class: "report-title", text: report.title }));
    if (report.version === 2) {
      if (report.updated_at) {
        var byline = report.updated_by ? " by the " + passName(report.updated_by) : " in chat";
        article.appendChild(el("p", { class: "report-time" }, "Updated ",
          el("time", { datetime: report.updated_at, text: localTime(report.updated_at, report.zone || V.zone) }), byline));
      }
      report.blocks.forEach(function (block) {
        if (block.by === "agent" && block.markdown) article.appendChild(drawBlock(block));
      });
      return article;
    }
    var meta = [report.schedule, report.started_at ? V.local(report.started_at) : report.state];
    var line = el("p", { class: "report-time", text: meta.join(" · ") });
    if (report.partial) line.appendChild(el("span", { class: "badge attention", text: "Partial: the pass ended early" }));
    if (report.live) line.appendChild(el("span", { class: "badge", text: "Live: updates until the next pass" }));
    article.appendChild(line);
    report.blocks.forEach(function (block) {
      if (block.by === "agent" && !block.markdown) return;
      article.appendChild(drawBlock(block));
    });
    if (report.note) article.appendChild(el("p", { class: "warn", text: report.note }));
    return article;
  };

  function drawPass(pass, refresh) {
    var running = pass.state === "running";
    var name = passName(pass.schedule);
    var subject = name.charAt(0).toUpperCase() + name.slice(1);
    if (pass.state === "missed") {
      return el("p", { class: "report-status muted" }, subject + " missed. Scheduled for ",
        el("time", { datetime: pass.due_at, text: localTime(pass.due_at, pass.zone || V.zone) }), ".");
    }
    var at = running ? pass.started_at : pass.finished_at;
    var line = el("p", { class: "report-status muted" },
      subject + (running ? " running, started " : " stopped at "),
      el("time", { datetime: at, text: localTime(at, pass.zone || V.zone) }),
      running ? "" : " without a report update.");
    if (!running) {
      if (pass.write_activity === false) line.append(" Chamberlain recorded no write activity.");
      else if (pass.write_activity === true) line.append(" Review the write activity before continuing.");
      else line.append(" Check the activity timeline for writes.");
      if (pass.write_activity !== false || !pass.run_again) {
        line.appendChild(el("button", { class: "act", text: "View activity", onclick: function () {
          V.openView("timeline");
        } }));
      }
    }
    if (pass.run_again) {
      var feedback = el("span", { class: "warn", role: "status" });
      var button = el("button", { class: "act", text: "Run again", onclick: function () {
        button.disabled = true;
        feedback.textContent = "";
        V.api("POST", "/api/runs", { action: "retry", run: pass.run }).then(refresh, function (error) {
          feedback.textContent = error.message;
          button.disabled = false;
        });
      } });
      line.appendChild(button);
      line.appendChild(feedback);
    }
    return line;
  }

  V.reportFront = function (initialDay) {
    var permissions = el("div", {});
    var signIns = el("div", {});
    var empty = V.empty("Nothing is waiting for you.");
    empty.hidden = true;
    var hasPermissions = false, hasAsks = true, hasSignIns = false, signInWaiting = false;
    function showEmpty() { empty.hidden = hasAsks || hasPermissions || hasSignIns; }
    var needs = V.owner.mount(function (counted) { hasAsks = counted; showEmpty(); });
    var cards = el("section", { class: "needs-you", "aria-labelledby": "needs-you-title" },
      el("h2", { id: "needs-you-title", text: "Needs you" }), signIns, needs, permissions, empty);
    var dates = el("select", { id: "reports", "aria-label": "Select report date" });
    var restart = el("p", { class: "warn" });
    restart.hidden = true;
    var upkeep = el("p", { class: "upkeep-line muted" });
    upkeep.hidden = true;
    var status = el("div", {});
    var current = el("div", {});
    var history = el("div", {});
    var earlier = el("details", {}, el("summary", { text: "Earlier reports from this day" }), history);
    earlier.hidden = true;
    var noReport = V.empty("No report is available for this day.");
    noReport.hidden = true;
    var feedback = el("div", {});
    var body = el("div", { "aria-live": "polite" }, restart, status, upkeep, current, earlier, noReport, feedback);
    var reports = el("section", { class: "report-panel", "aria-labelledby": "reports-title" },
      el("div", { class: "calendar-heading" }, el("h2", { id: "reports-title", text: "Report" }), dates), body);
    var day = initialDay || ""; // An empty selection follows today's report.
    var latest;
    var ticket = 0;
    var pending = false;
    var refreshAgain = false;
    var timer;
    var shownDay, shownOptions, shownPermissions, shownSignIns, shownCurrent, shownHistory;
    var passRows = new Map();

    function live() { return activeFront === front && reports.isConnected; }

    function drawPasses(passes) {
      var next = new Map();
      passes.forEach(function (pass) {
        var previous = passRows.get(pass.run);
        var key = JSON.stringify(pass);
        next.set(pass.run, previous && previous.key === key ? previous : { key: key, node: drawPass(pass, refreshFront) });
      });
      passRows.forEach(function (row, run) {
        if (next.get(run) !== row) row.node.remove();
      });
      var before = status.firstChild;
      next.forEach(function (row) {
        if (row.node === before) before = before.nextSibling;
        else status.insertBefore(row.node, before);
      });
      passRows = next;
    }

    function drawDay(data) {
      var items = data.runs.map(function (run) { return run.report; }).filter(function (report) {
        return report && (report.version === 1 || report.blocks.length);
      });
      var daily = items.some(function (report) { return report.version === 2; });
      var older = daily ? items.filter(function (report) { return report.version === 1; }) : [];
      var newest = daily ? items.filter(function (report) { return report.version === 2; }) : items;
      var currentKey = JSON.stringify(newest);
      var historyKey = JSON.stringify(older);
      drawPasses(data.passes);
      if (currentKey !== shownCurrent) {
        current.replaceChildren.apply(current, newest.map(V.drawReport));
        shownCurrent = currentKey;
      }
      if (historyKey !== shownHistory) {
        history.replaceChildren.apply(history, older.map(V.drawReport));
        shownHistory = historyKey;
      }
      if (shownDay !== data.day) earlier.open = false;
      shownDay = data.day;
      earlier.hidden = !older.length;
      noReport.hidden = !!(items.length || data.passes.length);
      if (feedback.firstChild) feedback.replaceChildren();
    }

    function loadDay() {
      var request = ++ticket;
      V.api("GET", "/api/reports?day=" + encodeURIComponent(day)).then(function (data) {
        if (live() && request === ticket) drawDay(data);
      }, function (error) {
        if (live() && request === ticket) feedback.replaceChildren(V.problem(error));
      });
    }

    function drawDates(data) {
      var options = Array.from(new Set([data.today].concat(data.report_days, day ? [day] : [])));
      var key = JSON.stringify(options);
      if (key !== shownOptions) {
        dates.replaceChildren.apply(dates, options.map(function (date) {
          return el("option", { value: date, text: date === data.today ? "Today" : V.dayLabel(date) });
        }));
        shownOptions = key;
      }
      if (dates.value !== (day || data.today)) dates.value = day || data.today;
    }

    function drawFront(data) {
      var first = !latest;
      latest = data;
      V.zone = data.timezone;
      var tidy = data.permission_tidy || [];
      var key = JSON.stringify(tidy);
      if (key !== shownPermissions) {
        hasPermissions = tidy.length > 0;
        V.drawPermissionTidy(permissions, tidy);
        shownPermissions = key;
        showEmpty();
      }
      var signInList = data.sign_in || [];
      var signInKey = JSON.stringify(signInList);
      if (signInKey !== shownSignIns) {
        hasSignIns = signInList.length > 0;
        V.drawSignIns(signIns, signInList, refreshNow);
        shownSignIns = signInKey;
        showEmpty();
      }
      signInWaiting = signInList.some(function (item) { return item.state === "waiting"; });
      if (V.update) V.update.expectRestart(!!data.restart_expected);
      restart.textContent = data.restart_needed || "";
      restart.hidden = !data.restart_needed;
      upkeep.textContent = data.upkeep ? data.upkeep.line : "";
      upkeep.hidden = !data.upkeep;
      if (day === data.today) day = "";
      drawDates(data);
      if (!day) {
        ticket++;
        drawDay(data);
      } else if (first) {
        loadDay();
      }
    }

    function refresh() {
      clearTimeout(timer);
      if (!live() || document.hidden || pending) return;
      pending = true;
      V.api("GET", "/api/report").then(function (data) {
        if (live()) drawFront(data);
      }, function (error) {
        if (live() && !latest) feedback.replaceChildren(V.problem(error));
      }).finally(function () {
        pending = false;
        if (!live() || document.hidden) return;
        // While a sign-in waits in another tab, look sooner, so its card clears soon after.
        var delay = refreshAgain ? 0 : signInWaiting ? SIGN_IN_REFRESH_MS : REFRESH_MS;
        refreshAgain = false;
        timer = setTimeout(refresh, delay);
      });
    }

    function refreshNow() {
      if (pending) refreshAgain = true;
      refresh();
    }

    function refreshFront() {
      V.owner.refresh();
      if (latest && day) loadDay();
      refreshNow();
    }

    function selectDate(date) {
      day = latest && date === latest.today ? "" : date;
      if (!latest) return;
      drawDates(latest);
      if (day) {
        loadDay();
      } else {
        ticket++;
        drawDay(latest);
        refreshNow();
      }
    }

    dates.addEventListener("change", function () { selectDate(dates.value); });
    var front = {
      cards: cards, reports: reports,
      refresh: refreshFront,
      showDay: function (date) { selectDate(date); reports.scrollIntoView(); },
      visibilityChanged: function () {
        if (document.hidden) clearTimeout(timer);
        else refreshNow();
      },
      pause: function () { clearTimeout(timer); },
    };
    if (activeFront) activeFront.pause();
    activeFront = front;
    queueMicrotask(function () { if (live()) V.owner.refresh(); refresh(); });
    return front;
  };
})();
