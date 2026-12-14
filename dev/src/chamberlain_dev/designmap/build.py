# pyright: basic
"""Write the single-file page: CSS, markup, JSON data and JavaScript all inline."""

import json
from pathlib import Path

from chamberlain_dev.designmap import model

HERE = Path(__file__).resolve().parent
WEB = HERE / "web"
SEARCH = (
    "A clickable map of a program's code: its parts in the order data flows through them, "
    "the modules and functions inside each, and planned changes laid over it. Switch between "
    "the code, the steps of the flow and a roadmap of work packages and open decisions. "
    "Also known as an architecture diagram or design map."
)
"""What the page is, for the Artifact host's search (``claude:search``)."""
PAGE_LIMIT = 16 * 2**20  # the Artifact host's cap on a page's content (publish_version: 16 MiB)
SCRIPTS = (
    "vendor/dagre.min.js",
    "layout.js",
    "graph.js",
    "nav.js",
    "detail.js",
    "markdown.js",
    "key.js",
    "views.js",
    "app.js",
)


def _dump(data):
    return json.dumps(data, ensure_ascii=True, separators=(",", ":")).replace("</", "<\\/")


def slim(data: dict) -> dict:
    """The data the page needs: only modules the page can reach, routes left to the browser.

    A module is reachable when a stage, a group, a step, a touch or a finding names it.
    The ids of scanned modules are ``module:<path>``, so the page rebuilds them."""
    keep = model.referenced(data) | {
        w["ref"] for w in data["warnings"] if w["ref"].startswith("module:")
    }
    kept = [m for m in data["modules"] if m["id"] in keep]
    new_index = {m["id"]: i for i, m in enumerate(kept)}
    old_ids = [m["id"] for m in data["modules"]]
    out = []
    for m in kept:
        item = dict(m)
        item["imports"] = sorted(
            new_index[old_ids[i]] for i in m["imports"] if old_ids[i] in new_index
        )
        if item["id"] == f"module:{item['path']}":
            del item["id"]
        if not item["planned"]:
            del item["planned"]
        out.append(item)
    slimmed = dict(data)
    slimmed["modules"] = out
    slimmed["meta"] = dict(data["meta"], hidden=len(data["modules"]) - len(kept))
    return slimmed


def split_texts(data):
    """``(data without the plan texts, the texts)``: reports, attachments, rules and record cards
    ride in their own block."""
    texts, plans = {}, []
    for plan in data["proposals"]:
        plan = dict(plan)
        texts.update(plan.pop("texts", {}))
        plans.append(plan)
    return dict(data, proposals=plans), texts


def page(data):
    """The complete page text for validated ``data``.

    Three data blocks: the map (``data``), the plans (``plans``) and their texts (``texts``).
    Only the whole page has a limit, ``PAGE_LIMIT`` (``write`` refuses a larger page)."""
    data, texts = split_texts(data)
    data = slim(data)
    plans = data.pop("proposals")
    title = data["meta"]["title"]
    css = "\n".join((WEB / name).read_text(encoding="utf-8") for name in ("tokens.css", "page.css"))
    body = (WEB / "body.html").read_text(encoding="utf-8")
    script = "\n".join((WEB / name).read_text(encoding="utf-8") for name in SCRIPTS)
    return (
        f"<title>{title}</title>\n"
        f'<meta name="claude:search" content="{SEARCH}">\n'
        '<meta name="claude:viewport-fit-sides" content="cover">\n'
        f"<style>\n{css}\n</style>\n{body}\n"
        f'<script type="application/json" id="data">{_dump(data)}</script>\n'
        f'<script type="application/json" id="plans">{_dump(plans)}</script>\n'
        f'<script type="application/json" id="texts">{_dump(texts)}</script>\n'
        f"<script>\n{script}\n</script>\n"
    )


STANDALONE_HEAD = (
    "<!doctype html>\n"
    '<html lang="en">\n<head>\n<meta charset="utf-8">\n'
    '<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">\n'
)


def standalone(text):
    """The page as a file you can open directly (the Artifact host adds this wrapper itself)."""
    return STANDALONE_HEAD + text + "</html>\n"


def write(out, root=None, artifact=False):
    """Build to ``out`` (parent folders created); return the size in bytes.

    ``artifact=True`` writes the bare page the Artifact tool publishes; the default adds the
    wrapper a browser needs to open the file directly."""
    data = model.load(root)
    model.check(data)
    for w in data["warnings"]:
        print(f"warning [{w['proposal'] or 'code'}/{w['kind']}]: {w['text']}")
    text = page(data)
    if not artifact:
        text = standalone(text)
    if len(text.encode("utf-8")) > PAGE_LIMIT:
        raise model.ModelError(
            f"the page is {len(text.encode('utf-8'))} bytes, over the host's {PAGE_LIMIT}"
        )
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    return len(text.encode("utf-8"))
