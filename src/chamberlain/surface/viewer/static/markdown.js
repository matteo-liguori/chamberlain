"use strict";
// The viewer's markdown renderer for reports and the agent's chat replies. It builds DOM nodes
// from text and never markup: no innerHTML, and a link is made only from https, http or mailto
// text. Math is typeset by Temml (vendor/temml.min.js, native MathML), fetched the first time
// there is any; until then, or if it fails, the TeX shows as code. V.markdown(text) returns a document fragment.
(function () {
  var V = window.ChamberlainViewer;
  if (!V) return;
  var el = V.el;

  function safeLink(title, raw) {
    try {
      var url = new URL(raw);
      if (["https:", "http:", "mailto:"].indexOf(url.protocol) < 0) return document.createTextNode(title);
      var a = el("a", { text: title, target: "_blank", rel: "noopener noreferrer" });
      a.href = url.href;
      // A label can say anything: show where an outside link really goes.
      if (url.protocol === "mailto:") return a;
      var host = url.hostname;
      if (!host) return a;
      var wrap = document.createDocumentFragment();
      wrap.appendChild(a);
      wrap.appendChild(document.createTextNode(" (" + host + ")"));
      return wrap;
    } catch (_) {
      return document.createTextNode(title);
    }
  }

  // A bare URL is its own label, so it needs no host beside it.
  function autolink(raw) {
    try {
      var url = new URL(raw);
      if (url.protocol !== "https:" && url.protocol !== "http:") return document.createTextNode(raw);
      var a = el("a", { text: raw, target: "_blank", rel: "noopener noreferrer" });
      a.href = url.href;
      return a;
    } catch (_) {
      return document.createTextNode(raw);
    }
  }

  // A link whose target is exactly a message handle opens that email in the viewer (message.js).
  var MESSAGE_HANDLE = /^msg_[a-z0-9]{8,32}$/;
  function messageLink(title, handle) {
    if (!V.openMessage) return document.createTextNode(title);
    // A link and not a button, so that a long label wraps with the sentence around it.
    var link = el("a", { href: "#", class: "msg-link", text: title });
    link.addEventListener("click", function (event) {
      event.preventDefault();
      V.openMessage(handle, link);
    });
    return link;
  }

  // The end of a bare URL that starts at `from` in `text` (the trailing punctuation of a sentence
  // is not part of it), or `from` when it is not one.
  function urlEnd(text, from) {
    var rest = /^https?:\/\/[^\s<>]+/.exec(text.slice(from, from + 2000));
    if (!rest) return from;
    var url = rest[0];
    while (/[.,;:!?'"*_~]$/.test(url) || (url.slice(-1) === ")" && url.split("(").length < url.split(")").length)) url = url.slice(0, -1);
    return url.length > 8 ? from + url.length : from;
  }

  var MATH_LIMITS = { maxSize: 20, maxExpand: 200 };
  var MAX_MATH = 4000;

  var untypeset = [];
  var fetching = false;

  // Temml is as large as the rest of the page together, and few pages have math.
  function fetchTemml() {
    if (fetching) return;
    fetching = true;
    var script = el("script", { src: "/static/vendor/temml.min.js" });
    script.addEventListener("load", function () {
      untypeset.splice(0).forEach(function (redraw) { redraw(); });
    });
    script.addEventListener("error", function () { fetching = false; });
    document.head.appendChild(script);
  }

  // Typeset TeX, or show the source as code when Temml is absent or refuses it.
  function math(tex, display, source) {
    var box = el(display ? "div" : "span", { class: display ? "math-display" : "math-inline" });
    try {
      var engine = window.temml;
      if (!engine || typeof engine.render !== "function" || tex.length > MAX_MATH) throw new Error("no math");
      engine.render(tex, box, {
        displayMode: display, throwOnError: true, trust: false,
        maxSize: MATH_LIMITS.maxSize, maxExpand: MATH_LIMITS.maxExpand,
      });
      return box;
    } catch (_) {
      var code = el(display ? "pre" : "code", { class: "math-source", text: source });
      if (!window.temml && tex.length <= MAX_MATH) {
        untypeset.push(function () { code.replaceWith(math(tex, display, source)); });
        fetchTemml();
      }
      return code;
    }
  }

  var WORD = /[\p{L}\p{N}]/u;
  var PUNCT = /[!-\/:-@\[-`{-~]/;
  var SEARCH_WINDOW = 4000;
  function isWord(ch) { return !!ch && WORD.test(ch); }
  function isSpace(ch) { return !ch || /\s/.test(ch); }

  // The end of a code span opened by a run of n backticks at `from`, or -1.
  function codeEnd(text, from, n) {
    var i = from;
    while (i < text.length) {
      if (text.charAt(i) !== "`") { i++; continue; }
      var run = 0;
      while (text.charAt(i + run) === "`") run++;
      if (run === n) return i;
      i += run;
    }
    return -1;
  }

  // A closing emphasis run of exactly n marks, after an opener that ended at `from`.
  function emphasisEnd(text, from, mark, n) {
    var limit = Math.min(text.length, from + SEARCH_WINDOW);
    var i = from;
    while (i < limit) {
      var ch = text.charAt(i);
      if (ch === "\\") { i += 2; continue; }
      if (ch === "`") {
        var ticks = 0;
        while (text.charAt(i + ticks) === "`") ticks++;
        var close = codeEnd(text, i + ticks, ticks);
        i = close < 0 ? i + ticks : close + ticks;
        continue;
      }
      if (ch !== mark) { i++; continue; }
      var run = 0;
      while (text.charAt(i + run) === mark) run++;
      if (run === n && i > from && !isSpace(text.charAt(i - 1)) &&
          (mark === "~" || !isWord(text.charAt(i + run)))) return i;
      i += run;
    }
    return -1;
  }

  // The closing $ of inline math opened at `from`, by pandoc's rule, or -1.
  function dollarEnd(text, from) {
    for (var i = from; i < text.length; i++) {
      var ch = text.charAt(i);
      if (ch === "\n") return -1;
      if (ch === "\\") { i++; continue; }
      if (ch !== "$") continue;
      var before = text.charAt(i - 1);
      var after = text.charAt(i + 1);
      return i > from && !isSpace(before) && !/\d/.test(after) ? i : -1;
    }
    return -1;
  }

  function inline(node, text) {
    var out = "";
    function flush() {
      if (out) node.appendChild(document.createTextNode(out));
      out = "";
    }
    function add(child) { flush(); node.appendChild(child); }
    var i = 0;
    while (i < text.length) {
      var ch = text.charAt(i);
      var next = text.charAt(i + 1);
      if (ch === "\n") { add(el("br", {})); i++; continue; }
      if (ch === "\\" && (next === "(" || next === "[")) {
        var closer = next === "(" ? "\\)" : "\\]";
        var stop = text.indexOf(closer, i + 2);
        if (stop > i + 2) {
          add(math(text.slice(i + 2, stop).trim(), next === "[", text.slice(i, stop + 2)));
          i = stop + 2;
          continue;
        }
      }
      if (ch === "\\" && next && PUNCT.test(next)) { out += next; i += 2; continue; }
      if (ch === "`") {
        var ticks = 0;
        while (text.charAt(i + ticks) === "`") ticks++;
        var end = codeEnd(text, i + ticks, ticks);
        if (end > i + ticks) {
          var code = text.slice(i + ticks, end).replace(/\n/g, " ");
          if (code.length > 2 && code.charAt(0) === " " && code.charAt(code.length - 1) === " ") code = code.slice(1, -1);
          add(el("code", { text: code }));
          i = end + ticks;
        } else {
          out += text.slice(i, i + ticks);
          i += ticks;
        }
        continue;
      }
      if (ch === "$") {
        if (next === "$") {
          var double = text.indexOf("$$", i + 2);
          if (double > i + 2 && text.slice(i + 2, double).trim()) {
            add(math(text.slice(i + 2, double).trim(), true, text.slice(i, double + 2)));
            i = double + 2;
            continue;
          }
        } else if (next && !isSpace(next)) {
          var dollar = dollarEnd(text, i + 1);
          var body = dollar > 0 ? text.slice(i + 1, dollar) : "";
          if (body && !/^[\d.,]+$/.test(body)) {
            add(math(body, false, text.slice(i, dollar + 1)));
            i = dollar + 1;
            continue;
          }
        }
      }
      if (ch === "[") {
        // A URL may hold one level of brackets, as in https://en.wikipedia.org/wiki/Mercury_(planet).
        var link = /^\[([^\]]+)\]\(((?:[^()\s]|\([^()\s]*\))+)\)/.exec(text.slice(i, i + 2000));
        if (link) {
          add(MESSAGE_HANDLE.test(link[2]) ? messageLink(link[1], link[2]) : safeLink(link[1], link[2]));
          i += link[0].length;
          continue;
        }
      }
      if (ch === "h" && text.startsWith("http", i) && !isWord(text.charAt(i - 1))) {
        var stopAt = urlEnd(text, i);
        if (stopAt > i) {
          add(autolink(text.slice(i, stopAt)));
          i = stopAt;
          continue;
        }
      }
      if (ch === "*" || ch === "_" || ch === "~") {
        var run = 0;
        while (text.charAt(i + run) === ch) run++;
        var size = ch === "~" ? (run === 2 ? 2 : 0) : Math.min(run, 3);
        var opens = size > 0 && !isSpace(text.charAt(i + run)) && (ch === "~" || !isWord(text.charAt(i - 1)));
        var close = opens && run === size ? emphasisEnd(text, i + run, ch, size) : -1;
        if (close > 0) {
          var inner = text.slice(i + run, close);
          var tag = ch === "~" ? "del" : size === 1 ? "em" : "strong";
          var wrapper = el(tag, {});
          if (size === 3) {
            var strong = el("strong", {});
            wrapper.appendChild(strong);
            inline(strong, inner);
          } else {
            inline(wrapper, inner);
          }
          add(wrapper);
          i = close + run;
          continue;
        }
        out += text.slice(i, i + run);
        i += run;
        continue;
      }
      out += ch;
      i++;
    }
    flush();
    return node;
  }

  var FENCE = /^\s*(`{3,}|~{3,})\s*([\w+#.-]*)\s*$/;
  var RULE = /^\s{0,3}([-*_])(\s*\1){2,}\s*$/;
  var ITEM = /^(\s*)([-*+]|\d{1,9}[.)])\s+(.*)$/;
  var HEADING = /^\s{0,3}(#{1,6})\s+(.*?)(?:\s+#+)?\s*$/;
  var SEPARATOR = /^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$/;

  function bounded(line) {
    var t = line.trim();
    return t.length > 1 && t.charAt(0) === "|" && t.charAt(t.length - 1) === "|";
  }

  function cells(line) {
    var t = line.trim();
    if (t.charAt(0) === "|") t = t.slice(1);
    if (t.charAt(t.length - 1) === "|" && t.charAt(t.length - 2) !== "\\") t = t.slice(0, -1);
    return t.split(/(?<!\\)\|/).map(function (cell) { return cell.replace(/\\\|/g, "|").trim(); });
  }

  function align(cell) {
    var left = cell.charAt(0) === ":";
    var right = cell.charAt(cell.length - 1) === ":";
    return left && right ? "center" : right ? "right" : left ? "left" : "";
  }

  function indentOf(text) { return text.replace(/\t/g, "    ").length; }

  function startsBlock(line, following) {
    return FENCE.test(line) || RULE.test(line) || HEADING.test(line) || /^\s{0,3}>/.test(line) ||
      ITEM.test(line) || /^\s*(\$\$|\\\[)/.test(line) || bounded(line) ||
      (line.indexOf("|") >= 0 && following !== undefined && SEPARATOR.test(following) && following.indexOf("|") >= 0);
  }

  function blocks(lines, out) {
    var i = 0;
    while (i < lines.length) {
      var line = lines[i];
      if (!line.trim()) { i++; continue; }

      var fence = FENCE.exec(line);
      if (fence) {
        var body = [];
        i++;
        while (i < lines.length) {
          var shut = FENCE.exec(lines[i]);
          if (shut && shut[1].charAt(0) === fence[1].charAt(0) && shut[1].length >= fence[1].length && !shut[2]) break;
          body.push(lines[i]);
          i++;
        }
        i++;
        var pre = el("pre", { class: "md-code" });
        var code = el("code", { text: body.join("\n") });
        if (fence[2]) pre.appendChild(el("span", { class: "md-lang", text: fence[2] }));
        pre.appendChild(code);
        out.appendChild(pre);
        continue;
      }

      var display = /^\s*(\$\$|\\\[)/.exec(line);
      if (display) {
        var shutter = display[1] === "$$" ? "$$" : "\\]";
        var from = line.indexOf(display[1]) + display[1].length;
        var tex = [];
        var here = line.slice(from);
        var finish = here.indexOf(shutter);
        var count = i;
        while (finish < 0 && count + 1 < lines.length && count - i < 60) {
          tex.push(here);
          count++;
          here = lines[count];
          finish = here.indexOf(shutter);
        }
        if (finish >= 0 && !here.slice(finish + shutter.length).trim()) {
          tex.push(here.slice(0, finish));
          var source = tex.join("\n");
          if (source.trim()) {
            out.appendChild(math(source.trim(), true, display[1] + source + shutter));
            i = count + 1;
            continue;
          }
        }
      }

      if (RULE.test(line)) {
        out.appendChild(el("hr", {}));
        i++;
        continue;
      }

      var heading = HEADING.exec(line);
      if (heading) {
        out.appendChild(inline(el("h" + heading[1].length, {}), heading[2]));
        i++;
        continue;
      }

      if (/^\s{0,3}>/.test(line)) {
        var quoted = [];
        while (i < lines.length && /^\s{0,3}>/.test(lines[i])) {
          quoted.push(lines[i].replace(/^\s{0,3}>\s?/, ""));
          i++;
        }
        var quote = el("blockquote", {});
        blocks(quoted, quote);
        out.appendChild(quote);
        continue;
      }

      var header = line.indexOf("|") >= 0 && i + 1 < lines.length && SEPARATOR.test(lines[i + 1]) && lines[i + 1].indexOf("|") >= 0;
      if (bounded(line) || header) {
        var rows = [];
        var alignment = [];
        var piped = header;
        while (i < lines.length && lines[i].trim() && (bounded(lines[i]) || (piped && lines[i].indexOf("|") >= 0))) {
          if (SEPARATOR.test(lines[i]) && lines[i].indexOf("-") >= 0 && /^[\s:|-]+$/.test(lines[i])) {
            if (rows.length === 1 && !alignment.length) alignment = cells(lines[i]).map(align);
          } else {
            rows.push(cells(lines[i]));
          }
          i++;
        }
        var table = el("table", {});
        rows.forEach(function (values, index) {
          var row = table.insertRow();
          values.forEach(function (value, column) {
            var cell = inline(el(index === 0 ? "th" : "td", {}), value);
            if (alignment[column]) cell.className = "align-" + alignment[column];
            row.appendChild(cell);
          });
        });
        var scroll = el("div", { class: "md-table" });
        scroll.appendChild(table);
        out.appendChild(scroll);
        continue;
      }

      if (ITEM.test(line)) {
        i = list(lines, i, out);
        continue;
      }

      var paragraph = [];
      while (i < lines.length && lines[i].trim() && (paragraph.length === 0 || !startsBlock(lines[i], lines[i + 1]))) {
        paragraph.push(lines[i].trim());
        i++;
      }
      out.appendChild(inline(el("p", {}), paragraph.join("\n")));
    }
    return out;
  }

  // One list, with nested lists by indentation. Returns the index of the first line after it.
  function list(lines, start, out) {
    var stack = []; // { indent, tag, node }
    var last = null; // the most recent <li>
    var lastIndent = 0;
    var i = start;
    while (i < lines.length) {
      var line = lines[i];
      var item = ITEM.exec(line);
      if (!line.trim()) {
        // A blank line keeps the list going only when the next line is another item.
        var peek = i + 1;
        while (peek < lines.length && !lines[peek].trim()) peek++;
        if (peek < lines.length && ITEM.test(lines[peek])) { i = peek; continue; }
        break;
      }
      if (!item) {
        if (last && indentOf(line.match(/^\s*/)[0]) > lastIndent && !FENCE.test(line)) {
          last.appendChild(el("br", {}));
          inline(last, line.trim());
          i++;
          continue;
        }
        break;
      }
      var indent = indentOf(item[1]);
      var tag = /\d/.test(item[2].charAt(0)) ? "ol" : "ul";
      while (stack.length && stack[stack.length - 1].indent > indent) stack.pop();
      var top = stack[stack.length - 1];
      if (top && top.indent === indent && top.tag !== tag) {
        if (stack.length === 1) break; // a different kind of list at the top level starts a new one
        stack.pop();
        top = stack[stack.length - 1];
      }
      if (!top || top.indent < indent) {
        if (top && !last) break;
        var made = el(tag, {});
        (top ? last : out).appendChild(made);
        top = { indent: indent, tag: tag, node: made };
        stack.push(top);
      }
      var li = el("li", {});
      var text = item[3];
      var task = /^\[([ xX])\]\s+(.*)$/.exec(text);
      if (task) {
        li.className = "task";
        li.appendChild(el("span", { class: "task-box", text: task[1] === " " ? "☐" : "☑" }));
        text = task[2];
      }
      inline(li, text);
      top.node.appendChild(li);
      last = li;
      lastIndent = indent;
      i++;
    }
    return i;
  }

  // Plain text with its web addresses made links, for an email body: every other character
  // stays text, whatever it looks like.
  function linkedText(text) {
    var out = document.createDocumentFragment();
    var from = 0;
    var at = text.indexOf("http");
    while (at >= 0) {
      var stopAt = isWord(text.charAt(at - 1)) ? at : urlEnd(text, at);
      if (stopAt > at) {
        if (at > from) out.appendChild(document.createTextNode(text.slice(from, at)));
        out.appendChild(autolink(text.slice(at, stopAt)));
        from = stopAt;
      }
      at = text.indexOf("http", Math.max(stopAt, at + 1));
    }
    if (from < text.length) out.appendChild(document.createTextNode(text.slice(from)));
    return out;
  }

  function markdown(body) {
    var out = document.createDocumentFragment();
    blocks(String(body).split(/\r?\n/), out);
    return out;
  }

  V.markdown = markdown;
  V.safeLink = safeLink;
  V.linkedText = linkedText;
})();
