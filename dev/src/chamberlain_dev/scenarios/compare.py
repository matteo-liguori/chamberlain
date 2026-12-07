"""`agent-compare`: two sets of scenario results side by side, the middle value of each count."""

import json
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path
from statistics import median
from typing import Any, cast

Run = dict[str, Any]

COLUMNS = (
    ("checks", "checks passed"),
    ("errors", "errors"),
    ("retries", "retries"),
    ("workarounds", "work-arounds"),
    ("lost_sessions", "lost sessions"),
    ("start_chars", "start chars"),
    ("next_chars", "next chars"),
    ("tokens", "tokens"),
)


def load(results: Path, name: str) -> dict[tuple[str, str], list[Run]]:
    """Every run of a named result set, by (scenario, agent). `name` may be a folder path."""
    folder = Path(name) if Path(name).is_dir() else results / name
    found: dict[tuple[str, str], list[Run]] = defaultdict(list)
    for path in sorted(folder.glob("*/result.json")):
        run = json.loads(path.read_text(encoding="utf-8"))
        found[(run["scenario"], path.parent.name.split(".")[1])].append(run)
    return found


def figures(runs: list[Run]) -> dict[str, float]:
    """One run's counts, or the middle value of several."""

    def middle(get: Callable[[Run], float]) -> float:
        return median(get(r) for r in runs)

    def total(key: str) -> Callable[[Run], float]:
        return lambda r: sum(cast(dict[str, int], r.get(key, {})).values())

    def count(key: str) -> Callable[[Run], float]:
        return lambda r: r.get(key, 0)

    return {
        "checks": middle(lambda r: sum(c["ok"] for c in r["checks"])),
        "of": middle(lambda r: len(r["checks"])),
        "errors": middle(total("errors")),
        "retries": middle(count("retries")),
        "workarounds": middle(count("workarounds")),
        "lost_sessions": middle(count("lost_sessions")),
        "start_chars": middle(count("start_chars")),
        "next_chars": middle(count("next_chars")),
        "tokens": middle(total("tokens")),
    }


def _cell(key: str, a: dict[str, float] | None, b: dict[str, float] | None) -> str:
    def one(f: dict[str, float] | None) -> str:
        if f is None:
            return "-"
        return f"{f['checks']:g}/{f['of']:g}" if key == "checks" else f"{f[key]:g}"

    return one(a) if b is None and a is None else f"{one(a)} -> {one(b)}"


def render(before: str, after: str, results: Path) -> str:
    left, right = load(results, before), load(results, after)
    head = ["scenario (agent)", *(label for _, label in COLUMNS), "runs"]
    lines = [
        f"# {before} -> {after}",
        "",
        "| " + " | ".join(head) + " |",
        "|" + " --- |" * len(head),
    ]
    for key in sorted(set(left) | set(right)):
        a = figures(left[key]) if key in left else None
        b = figures(right[key]) if key in right else None
        cells = [_cell(name, a, b) for name, _ in COLUMNS]
        runs = f"{len(left.get(key, []))} -> {len(right.get(key, []))}"
        lines.append(f"| {key[0]} ({key[1]}) | " + " | ".join(cells) + f" | {runs} |")
    lines += ["", "Counts are the middle value across runs. Lower is better except checks passed."]
    return "\n".join(lines) + "\n"
