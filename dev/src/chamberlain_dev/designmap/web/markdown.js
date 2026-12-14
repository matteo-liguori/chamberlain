'use strict';
/* A small Markdown reader for the plan's own text files: headings, paragraphs, lists, tables,
   fenced code, quotes, and inline code, bold, italic, links. Built with h(), never innerHTML.
   A plan box id written in the text (whatsapp:s1) becomes a link to the box. */
function mdInline(text) {
  const out = [];
  const re = /(`[^`]+`|\*\*[^*]+\*\*|\*[^*\s][^*]*\*|\[[^\]]+\]\([^)\s]+\)|\b[a-z][a-z0-9_]*:(?:[a-z][a-z0-9]*)\b)/g;
  let last = 0, m;
  while ((m = re.exec(text))) {
    out.push(text.slice(last, m.index));
    const t = m[0];
    if (t[0] === '`') out.push(h('code', {}, t.slice(1, -1)));
    else if (t.startsWith('**')) out.push(h('strong', {}, mdInline(t.slice(2, -2))));
    else if (t[0] === '*') out.push(h('em', {}, mdInline(t.slice(1, -1))));
    else if (t[0] === '[') {
      const k = t.indexOf('](');
      const label = t.slice(1, k), url = t.slice(k + 2, -1);
      out.push(h('a', { href: url, target: '_blank', rel: 'noopener' }, label));
    } else out.push(IDX.box[t] ? link(t, t) : t);
    last = m.index + t.length;
  }
  out.push(text.slice(last));
  return out;
}

function mdRender(text, base) {
  const lines = String(text || '').replace(/\r/g, '').split('\n');
  const root = h('div', { class: 'md' });
  const shift = base || 3;   // '#' in a file is shown as an h<shift+1> inside the side panel
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    let m;
    if (/^\s*```/.test(line)) {
      const code = [];
      i++;
      while (i < lines.length && !/^\s*```/.test(lines[i])) code.push(lines[i++]);
      i++;
      root.appendChild(h('pre', {}, h('code', {}, code.join('\n'))));
    } else if ((m = /^(#{1,6})\s+(.*?)\s*#*\s*$/.exec(line))) {
      root.appendChild(h('h' + Math.min(6, shift + m[1].length), {}, mdInline(m[2])));
      i++;
    } else if (/^\s*\|.*\|\s*$/.test(line) && i + 1 < lines.length && /^\s*\|[\s:|-]+\|\s*$/.test(lines[i + 1])) {
      const cells = l => l.trim().replace(/^\||\|$/g, '').split('|').map(c => c.trim());
      const head = cells(line);
      i += 2;
      const rows = [];
      while (i < lines.length && /^\s*\|.*\|\s*$/.test(lines[i])) rows.push(cells(lines[i++]));
      root.appendChild(h('div', { class: 'mdtable' }, h('table', {}, h('thead', {}, h('tr', {}, head.map(c => h('th', {}, mdInline(c))))), h('tbody', {}, rows.map(r => h('tr', {}, r.map(c => h('td', {}, mdInline(c)))))))));
    } else if (/^\s*([-*+]|\d+[.)])\s+/.test(line)) {
      const ordered = /^\s*\d/.test(line);
      const items = [];
      while (i < lines.length && (/^\s*([-*+]|\d+[.)])\s+/.test(lines[i]) || (/^\s+\S/.test(lines[i]) && items.length))) {
        if (/^\s*([-*+]|\d+[.)])\s+/.test(lines[i])) items.push(lines[i].replace(/^\s*([-*+]|\d+[.)])\s+/, ''));
        else items[items.length - 1] += ' ' + lines[i].trim();
        i++;
      }
      root.appendChild(h(ordered ? 'ol' : 'ul', {}, items.map(x => h('li', {}, mdInline(x)))));
    } else if (/^\s*>/.test(line)) {
      const q = [];
      while (i < lines.length && /^\s*>/.test(lines[i])) q.push(lines[i++].replace(/^\s*>\s?/, ''));
      root.appendChild(h('blockquote', {}, mdInline(q.join(' '))));
    } else if (/^\s*([-*_])\1{2,}\s*$/.test(line)) {
      root.appendChild(h('hr', {}));
      i++;
    } else if (!line.trim()) {
      i++;
    } else {
      const p = [];
      while (i < lines.length && lines[i].trim() && !/^\s*(```|#{1,6}\s|>|\|.*\|\s*$|([-*+]|\d+[.)])\s)/.test(lines[i])) p.push(lines[i++].trim());
      if (!p.length) { p.push(lines[i++]); }
      root.appendChild(h('p', {}, mdInline(p.join(' '))));
    }
  }
  return root;
}
