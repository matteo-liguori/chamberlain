"""Bug reports and feature requests about Chamberlain (`keep` kind request)."""

import io
import math
from pathlib import Path
from typing import Any

import pytest
from memory_helpers import SESSION

from chamberlain.app.context import Context
from chamberlain.app.core import App
from chamberlain.limits import PAGE_CHARS
from chamberlain.memory import layout
from chamberlain.memory.sweeper import sweep
from chamberlain.ports.clock import ManualClock
from chamberlain.surface import cli

pytestmark = pytest.mark.usefixtures("session")


def keep(app: App, subject: str, text: str) -> Any:
    return app.call(
        "keep", {"session": SESSION, "kind": "request", "subject": subject, "text": text}
    )


def saved(app: App, ctx: Context, subject: str, text: str) -> Path:
    reply = keep(app, subject, text)
    assert reply.ok, reply.error
    return ctx.data_root / reply.data.path


def command(ctx: Context, *argv: str) -> str:
    out = io.StringIO()
    assert cli.main(["--data", str(ctx.data_root), "requests", *argv], out) == cli.EXIT_OK
    return out.getvalue()


def test_a_request_keeps_its_full_text_through_the_clean_up(
    app: App, ctx: Context, clock: ManualClock
) -> None:
    report = "Asked for the bin day.\n\n- called find\n- got nothing\n" + "detail " * 500
    path = saved(app, ctx, "Find misses a sender", report)

    clock.advance(hours=24 * 400)
    sweep(ctx, clock.now())

    assert report.rstrip() in path.read_text(encoding="utf-8")
    assert layout.strays(ctx.data_root, math.inf) == []


def test_the_same_title_adds_to_the_open_request(app: App, ctx: Context) -> None:
    first = saved(app, ctx, "Find misses a sender", "Seen once.")
    second = saved(app, ctx, "find misses  a SENDER", "Seen again.")

    assert second == first
    body = first.read_text(encoding="utf-8")
    assert "Seen once." in body
    assert "Seen again." in body


def test_a_title_cannot_write_outside_the_folder(app: App, ctx: Context) -> None:
    path = saved(app, ctx, "../../config/..\\connections.yaml: CON", "x")

    assert path.resolve().parent == (ctx.data_root / "requests").resolve()
    assert cli.main(["--data", str(ctx.data_root), "requests", "show", "../x"], io.StringIO())


def test_done_closes_a_request_and_the_title_then_starts_anew(app: App, ctx: Context) -> None:
    first = saved(app, ctx, "Slow report", "Old.")
    assert f"| {first.stem} | Slow report |" in command(ctx)
    command(ctx, "done", first.stem)
    assert command(ctx) == "No open requests.\n"

    again = saved(app, ctx, "Slow report", "New.")
    assert "Old." not in again.read_text(encoding="utf-8")
    command(ctx, "done", again.stem)

    kept = [p.read_text(encoding="utf-8") for p in (ctx.data_root / "requests" / "done").iterdir()]
    assert len(kept) == 2  # the second did not replace the first


def test_a_request_that_cannot_be_saved_says_what_to_do(app: App) -> None:
    missing = keep(app, " ", "x").error
    assert (missing.field, "short title" in missing.message) == ("subject", True)
    # The usual "shorten it" would cost the report its detail.
    assert "same subject" in keep(app, "Long one", "x" * (PAGE_CHARS + 1)).error.fix
