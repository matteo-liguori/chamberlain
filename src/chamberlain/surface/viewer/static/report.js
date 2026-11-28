"use strict";
// The front page: the newest pass report, drawn from the blocks the server sends. Text is only ever
// set with textContent (the markdown renderer in calendar.js builds nodes, never markup). The red
// and orange callouts come from each block's `style`, which the server takes from the report
// layout, so nothing in the assistant's text or in an email can pose as one.
(function () {
  var V = window.ChamberlainViewer;
  if (!V) return;
  var el = V.el;

  // A stored UTC time shown in the owner's own zone (set from each API reply).
  V.local = function (stamp) {
    if (!stamp) return "never";
    try {
      return new Intl.DateTimeFormat("en-GB", { timeZone: V.zone || "UTC", weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }).format(new Date(stamp));
    } catch (_) {
      return V.when(stamp);
    }
  };

  function localTime(stamp, zone) {
    return new Intl.DateTimeFormat("en-GB", {
      timeZone: zone || "UTC", hour: "2-digit", minute: "2-digit",
    }).format(new Date(stamp));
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
    var empty = V.empty("Nothing is waiting for you.");
    empty.hidden = true;
    var hasPermissions = false, hasAsks = true;
    function showEmpty() { empty.hidden = hasAsks || hasPermissions; }
    var needs = V.owner.mount(function (counted) { hasAsks = counted; showEmpty(); });
    var cards = el("section", { class: "needs-you", "aria-labelledby": "needs-you-title" },
      el("h2", { id: "needs-you-title", text: "Needs you" }), needs, permissions, empty);
    var dates = el("select", { id: "reports", "aria-label": "Select report date" });
    var body = el("div", { "aria-live": "polite" });
    var reports = el("section", { class: "report-panel", "aria-labelledby": "reports-title" },
      el("div", { class: "calendar-heading" }, el("h2", { id: "reports-title", text: "Report" }), dates), body);
    var day = initialDay;
    var ticket = 0;
    var dateFormat = new Intl.DateTimeFormat("en-GB", {
      weekday: "short", day: "numeric", month: "short", year: "numeric", timeZone: "UTC",
    });

    function drawDay(data) {
      var items = data.passes.map(function (pass) { return drawPass(pass, refresh); });
      var daily = data.runs.some(function (run) { return run.report && run.report.version === 2 && run.report.blocks.length; });
      var earlier = el("details", {}, el("summary", { text: "Earlier reports from this day" }));
      data.runs.forEach(function (run) {
        var report = run.report;
        if (!report || (report.version === 2 && !report.blocks.length)) return;
        var shown = V.drawReport(report);
        if (daily && report.version === 1) earlier.appendChild(shown);
        else items.push(shown);
      });
      if (earlier.childElementCount > 1) items.push(earlier);
      body.replaceChildren.apply(body, items.length ? items : [V.empty("No report is available for this day.")]);
    }

    function loadDay(date) {
      day = date;
      var request = ++ticket;
      V.api("GET", "/api/reports?day=" + encodeURIComponent(date)).then(function (data) {
        if (request === ticket) drawDay(data);
      }, function (error) { if (request === ticket) body.replaceChildren(V.problem(error)); });
    }

    function refresh() {
      V.api("GET", "/api/report").then(function (data) {
        V.zone = data.timezone;
        var tidy = data.permission_tidy || [];
        hasPermissions = tidy.length > 0;
        V.drawPermissionTidy(permissions, tidy);
        V.owner.refresh();
        showEmpty();
        var options = Array.from(new Set([data.today].concat(data.report_days)));
        if (options.indexOf(day) < 0) day = null;
        dates.replaceChildren.apply(dates, options.map(function (date) {
          return el("option", { value: date, text: date === data.today ? "Today" : dateFormat.format(new Date(date + "T00:00:00Z")) });
        }));
        dates.value = day || data.today;
        if (dates.value === data.day) {
          ticket++;
          drawDay(data);
        } else {
          loadDay(dates.value);
        }
      }, function (error) { body.replaceChildren(V.problem(error)); });
    }

    dates.addEventListener("change", function () { loadDay(dates.value); });
    refresh();
    return { cards: cards, reports: reports, refresh: refresh, showDay: function (date) {
      dates.value = date;
      loadDay(date);
      reports.scrollIntoView();
    } };
  };
})();
