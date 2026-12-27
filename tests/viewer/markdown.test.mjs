import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";

const script = readFileSync(
  new URL("../../src/chamberlain/surface/viewer/static/markdown.js", import.meta.url),
  "utf8",
);

class Node {
  constructor(tag, text = "") {
    this.tag = tag;
    this.text = text;
    this.attrs = {};
    this.children = [];
    this.className = "";
  }
  appendChild(child) {
    if (child.tag === "#fragment") this.children.push(...child.children);
    else this.children.push(child);
    return child;
  }
  setAttribute(name, value) { this.attrs[name] = value; }
  addEventListener(name, handler) { this["on" + name] = handler; }
  replaceWith(node) { this.replaced = node; }
  set textContent(value) { this.text = value; }
  insertRow() { return this.appendChild(new Node("tr")); }
  // A compact tree: <tag.class>children</tag>, text as itself.
  show() {
    if (this.tag === "#text") return this.text;
    const inner = this.text + this.children.map((child) => child.show()).join("");
    const name = this.tag + (this.className ? "." + this.className.replace(/ /g, ".") : "");
    return this.tag === "#fragment" ? inner : `<${name}>${inner}</${this.tag}>`;
  }
  all(tag) {
    return [this, ...this.children.flatMap((child) => child.all(tag))].filter((node) => node.tag === tag);
  }
}

const document = {
  head: new Node("head"),
  createElement: (tag) => new Node(tag),
  createTextNode: (text) => new Node("#text", text),
  createDocumentFragment: () => new Node("#fragment"),
};

function el(tag, props, ...rest) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props || {})) {
    if (key === "text") node.text = value;
    else if (key === "class") node.className = value;
    else node.setAttribute(key, value);
  }
  rest.forEach((child) => node.appendChild(typeof child === "string" ? document.createTextNode(child) : child));
  return node;
}

function load(temml, extra = {}) {
  const window = { ChamberlainViewer: { el, ...extra }, temml };
  vm.runInNewContext(script, { window, document, URL, Math, String, console });
  return (text) => window.ChamberlainViewer.markdown(text).show();
}

function loaded(extra) {
  const window = { ChamberlainViewer: { el, ...extra } };
  vm.runInNewContext(script, { window, document, URL, Math, String, console });
  return window.ChamberlainViewer;
}

const render = load(undefined);

test("emphasis types render, and stray markers or words with underscores stay text", () => {
  assert.equal(
    render("*a* _b_ **c** ***d*** ~~e~~ `f`"),
    "<p><em>a</em> <em>b</em> <strong>c</strong> <strong><strong>d</strong></strong> <del>e</del> <code>f</code></p>",
  );
  assert.equal(render("snake_case_name and 2*3*4 and **open"), "<p>snake_case_name and 2*3*4 and **open</p>");
  assert.equal(render("`**x** $y$`"), "<p><code>**x** $y$</code></p>");
});

test("a table keeps its column alignment and a nested list nests", () => {
  const table = render("| a | b | c |\n|:--|:-:|--:|\n| 1 | 2 | 3 |");
  assert.equal(
    table,
    "<div.md-table><table><tr><th.align-left>a</th><th.align-center>b</th><th.align-right>c</th></tr>" +
      "<tr><td.align-left>1</td><td.align-center>2</td><td.align-right>3</td></tr></table></div>",
  );
  assert.equal(
    render("- one\n  - inner\n- two\n\n1. x"),
    "<ul><li>one<ul><li>inner</li></ul></li><li>two</li></ul><ol><li>x</li></ol>",
  );
});

test("a fenced block keeps markdown and math literal", () => {
  assert.equal(
    render("```js\n**not bold** $x$\n```"),
    "<pre.md-code><span.md-lang>js</span><code>**not bold** $x$</code></pre>",
  );
});

test("a script link is plain text and raw html never becomes an element", () => {
  const link = render("[go](javascript:void) and [ok](https://example.org/a)");
  assert.equal(link, "<p>go and <a>ok</a> (example.org)</p>");
  // A bracket inside the URL belongs to it, so no stray ")" is left after the link.
  const wiki = render("[w](https://en.wikipedia.org/wiki/Mercury_(planet)).");
  assert.equal(wiki, "<p><a>w</a> (en.wikipedia.org).</p>");
  const html = render('<img src=x onerror=alert(1)> <b>hi</b>');
  assert.equal(html, "<p><img src=x onerror=alert(1)> <b>hi</b></p>");
});

test("money stays text and math reaches the renderer with its display flag", () => {
  const calls = [];
  const temml = {
    render(tex, box, options) {
      calls.push([tex, options.displayMode, options.trust]);
      if (tex === "bad") throw new Error("parse");
      box.appendChild(new Node("math", tex));
    },
  };
  const withMath = load(temml);
  assert.equal(withMath("It costs $5 and $10 today"), "<p>It costs $5 and $10 today</p>");
  assert.deepEqual(calls, []);
  assert.equal(withMath("so $x^2$ here"), "<p>so <span.math-inline><math>x^2</math></span> here</p>");
  assert.equal(withMath("$$\na+b\n$$"), "<div.math-display><math>a+b</math></div>");
  assert.deepEqual(calls, [["x^2", false, false], ["a+b", true, false]]);
  assert.equal(withMath(String.raw`\(bad\)`), "<p><code.math-source>" + String.raw`\(bad\)` + "</code></p>");
  assert.equal(render("$x$ without a typesetter"), "<p><code.math-source>$x$</code> without a typesetter</p>");
});

test("the typesetter is fetched once, for the first math, and then replaces the source", () => {
  document.head = new Node("head");
  const window = { ChamberlainViewer: { el } };
  vm.runInNewContext(script, { window, document, URL, Math, String, console });
  const { markdown } = window.ChamberlainViewer;
  markdown("costs $5 and $10");
  assert.equal(document.head.children.length, 0);
  const codes = ["$x$", "$y$"].map((text) => markdown(text).all("code")[0]);
  assert.equal(document.head.children.length, 1);
  window.temml = { render: (tex, box) => box.appendChild(new Node("math", tex)) };
  document.head.children[0].onload();
  assert.deepEqual(codes.map((code) => code.replaced.show()),
    ["<span.math-inline><math>x</math></span>", "<span.math-inline><math>y</math></span>"]);
});

test("a link to exactly a message handle opens the email, and nothing else does", () => {
  const V = loaded({ openMessage() {} });
  const render = (text) => V.markdown(text).show();
  assert.equal(render("see [the reply](msg_0123456789abcdef)"), "<p>see <a.msg-link>the reply</a></p>");
  // Only the bare handle counts: a longer target or a web address keeps the usual behaviour.
  assert.equal(render("[x](msg_0123456789abcdef/more) [y](https://example.org/msg_0123456789abcdef)"),
    "<p>x <a>y</a> (example.org)</p>");
  assert.equal(loaded({}).markdown("[the reply](msg_0123456789abcdef)").show(), "<p>the reply</p>");
});

test("an email body keeps every character as text except its web addresses", () => {
  const V = loaded({});
  const shown = V.linkedText("<b>Hi</b> see https://example.org/a, then javascript:alert(1)").show();
  assert.equal(shown, "<b>Hi</b> see <a>https://example.org/a</a>, then javascript:alert(1)");
});
