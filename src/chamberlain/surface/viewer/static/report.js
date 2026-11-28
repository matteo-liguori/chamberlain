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

  function drawPass(pass) {
    var running = pass.state === "running";
    var name = passName(pass.schedule);
    var subject = name.charAt(0).toUpperCase() + name.slice(1);
    var at = running ? pass.started_at : pass.finished_at;
    return el("p", { class: "report-status muted" },
      subject + (running ? " running, started " : " stopped at "),
      el("time", { datetime: at, text: localTime(at, pass.zone || V.zone) }),
      running ? "" : " without a report update.");
  }

  function drawAsk(ask) {
    var card = el("article", { class: "card" },
      el("h3", { text: ask.card_title }), el("p", { text: ask.title }));
    ask.held_replies.forEach(function (grant) {
      card.appendChild(el("button", { class: "act primary", text: "Review reply",
        title: grant.title, onclick: function () { V.openGrant(grant.handle); } }));
    });
    card.appendChild(el("button", { class: "act", text: "View card",
      onclick: function () { V.openCard(ask.card); } }));
    return card;
  }

  V.reportFront = function (initialDay) {
    var needs = el("div", {});
    var cards = el("section", { class: "needs-you", "aria-labelledby": "needs-you-title" },
      el("h2", { id: "needs-you-title", text: "Needs you" }), needs);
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
      var items = data.passes.map(drawPass);
      data.runs.forEach(function (run) {
        var report = run.report;
        if (!report || (report.version === 2 && !report.blocks.length)) return;
        items.push(V.drawReport(report));
      });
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
        var asks = data.needs_you.map(drawAsk);
        needs.replaceChildren.apply(needs, asks.length ? asks : [V.empty("Nothing is waiting for you.")]);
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
