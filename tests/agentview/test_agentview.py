"""The agent-experience toolkit, on small synthetic transcripts (never real ones)."""

import json
from datetime import UTC, datetime
from pathlib import Path

from chamberlain_dev.agentview import friction, reader, view

SECRET = "TOPSECRET-invoice-4711"
DEFAULT_FIX = "Correct the named field; see the example."


def _envelope(**fields: object) -> str:
    return json.dumps(fields)


def _error(code: str, field: str | None = None, fix: str = "Do the thing.") -> str:
    error = {"code": code, "message": f"bad {SECRET}", "fix": fix, "retryable": False}
    return _envelope(ok=False, error=error | ({"field": field} if field else {}))


def _claude(path: Path, steps: list[tuple[str, dict[str, object], str]]) -> Path:
    """One assistant line and one result line per (tool, input, result text)."""
    rows: list[dict[str, object]] = []
    for i, (tool, args, result) in enumerate(steps):
        stamp = f"2026-12-07T10:00:{i:02d}.000Z"
        block = {"type": "tool_use", "id": f"t{i}", "name": tool, "input": args}
        rows.append({"type": "assistant", "timestamp": stamp, "message": {"content": [block]}})
        answer = {"type": "tool_result", "tool_use_id": f"t{i}", "content": result}
        rows.append({"type": "user", "timestamp": stamp, "message": {"content": [answer]}})
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    return path


def test_the_view_hides_everything_but_shapes_and_the_friction_counts_what_failed(
    tmp_path: Path,
) -> None:
    content = {"origin": "msg_abcdefgh12", "kind": "mail.body", "text": SECRET}
    ok = _envelope(ok=True, data={"session": "ses_abcdefgh12", "mail": content})
    guided = json.loads(_error("session.required"))
    guided["guidance"] = [{"id": "error.not_configured", "version": 1, "text": "Pass the session"}]
    steps: list[tuple[str, dict[str, object], str]] = [
        ("mcp__chamberlain__start", {"agent": SECRET}, ok),
        ("mcp__chamberlain__find", {"query": SECRET}, json.dumps(guided)),  # lost session
        (
            "mcp__chamberlain__propose",
            {"session": "ses_abcdefgh12", "standing": SECRET},
            _error("request.invalid", "standing", DEFAULT_FIX),
        ),
        ("Bash", {"command": f"curl https://example.org/{SECRET}"}, "x"),
        ("mcp__chamberlain__propose", {"session": "ses_abcdefgh12", "standing": SECRET}, ok),
    ]
    path = _claude(tmp_path / "day.jsonl", steps)
    transcript = reader.read_transcript("claude", path)
    transcript.events.append(reader.Said("2026-12-07T10:01:00Z", f"I was unable to read {SECRET}"))

    page = view.render(transcript)
    found = friction.collect([transcript], [])
    report = friction.render(found, "test") + friction.draft(found, "test")

    assert SECRET not in page + report + json.dumps(found.as_counts())
    assert "ERROR request.invalid @standing" in page
    assert "**retry**" in page
    assert "**no session given**" in page
    assert found.errors["find session.required"] == 1  # a lost session
    assert found.errors["propose request.invalid @standing"] == 1
    assert found.generic["propose request.invalid @standing"] == 1
    assert (
        found.retries["propose request.invalid @standing"],
        found.retries_worked["propose request.invalid @standing"],
    ) == (1, 1)
    assert found.outside["curl"] == 1
    assert found.complaints == 1


def test_a_codex_call_that_appears_twice_is_counted_once(tmp_path: Path) -> None:
    item = {
        "type": "McpToolCall",
        "server": "chamberlain",
        "tool": "find",
        "arguments": {"session": "ses_abcdefgh12"},
        "duration": {"secs": 1, "nanos": 500_000_000},
        "status": "completed",
        "result": {"content": [{"type": "text", "text": _envelope(ok=True, data={})}]},
    }
    rows = [
        {
            "type": "event_msg",
            "timestamp": "2026-12-07T10:00:00Z",
            "payload": {"type": "item_completed", "item": item},
        },
        {
            "type": "response_item",
            "timestamp": "2026-12-07T10:00:00Z",
            "payload": {
                "type": "function_call",
                "name": "find",
                "namespace": "mcp__chamberlain",
                "arguments": "{}",
            },
        },
    ]
    path = tmp_path / "rollout-1.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    (call,) = reader.read_transcript("codex", path).calls
    assert (call.tool, call.ms, call.reply and call.reply.ok) == ("find", 1500, True)


def test_a_harness_row_joins_its_transcript_call_and_a_stray_one_is_still_counted(
    tmp_path: Path,
) -> None:
    path = _claude(tmp_path / "day.jsonl", [("mcp__chamberlain__find", {}, _envelope(ok=True))])
    call = reader.read_transcript("claude", path).calls[0]
    rows = [
        {
            "tool": "find",
            "at": "2026-12-07T10:00:01Z",
            "ms": 42,
            "error_code": None,
            "error_field": None,
            "reply_chars": 9,
        },
        {
            "tool": "open",
            "at": "2026-12-07T10:00:01Z",
            "ms": 7,
            "error_code": "request.unknown_handle",
            "error_field": "handle",
            "reply_chars": 9,
        },
    ]
    stray = reader.attach([call], rows)  # type: ignore[arg-type]
    assert call.ms == 42
    assert [r["tool"] for r in stray] == ["open"]
    assert friction.collect([], stray).errors["open request.unknown_handle @handle"] == 1


def test_transcripts_are_found_by_their_chamberlain_calls_only(tmp_path: Path) -> None:
    from chamberlain.review.homes import agent_homes

    projects = agent_homes().claude_transcripts / "p"
    projects.mkdir(parents=True)
    _claude(projects / "yes.jsonl", [("mcp__chamberlain__start", {}, _envelope(ok=True))])
    _claude(projects / "no.jsonl", [("Bash", {"command": "ls"}, "x")])
    found = reader.find_transcripts(agent_homes(), datetime(2020, 1, 1, tzinfo=UTC))
    assert [path.name for _, path in found] == ["yes.jsonl"]


def test_a_report_that_failed_to_keep_is_still_a_report_stage_without_one(tmp_path: Path) -> None:
    stage = _envelope(ok=True, data={"stage": "report", "work": [{}], "stage_complete": False})
    steps: list[tuple[str, dict[str, object], str]] = [
        ("mcp__chamberlain__next", {"stage": "report"}, stage),
        ("mcp__chamberlain__keep", {"owner": "run_abcdefgh12"}, _error("artifact.no_owner")),
    ]
    transcript = reader.read_transcript("claude", _claude(tmp_path / "day.jsonl", steps))
    found = friction.collect([transcript], [])
    assert list(found.stages) == ["report stage reached, no report kept under a run"]
