import json
from pathlib import Path

import pytest

from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.surface.agent import rollout


def _record(kind: str, **payload: object) -> bytes:
    return (json.dumps({"type": kind, "payload": payload}, ensure_ascii=False) + "\n").encode()


def _message(role: str, *text: str, phase: str | None = None) -> bytes:
    return _record(
        "response_item",
        type="message",
        role=role,
        phase=phase,
        content=[
            {"type": "output_text" if role == "assistant" else "input_text", "text": value}
            for value in text
        ],
    )


def test_reads_canonical_messages_and_summaries_across_partial_utf8_writes(tmp_path: Path) -> None:
    log = tmp_path / "rollout.jsonl"
    user_text = "Café — <draft>"
    previous = b"".join(
        (
            _message("developer", "private instructions"),
            _message("user", "# AGENTS.md instructions for a checkout", "<environment_context>"),
            _message("user", "<skill>guide text</skill>", user_text),
            _record("event_msg", type="user_message", message=user_text),
            _record(
                "event_msg",
                type="item_completed",
                item={"type": "UserMessage", "content": user_text},
            ),
            b"invalid-json\n",
        )
    )
    final = _message("assistant", "Done café\u202e\u001b", phase="final_answer")
    inside_accent = final.index("é".encode()) + 1
    log.write_bytes(previous + final[:inside_accent])
    items, offset, _ = rollout.read_page(log)
    assert [(item.kind, item.text) for item in items] == [("user", user_text)]
    assert offset == len(previous)

    tail = b"".join(
        (
            final[inside_accent:],
            _record("event_msg", type="agent_message", message="Done café"),
            _record(
                "response_item",
                type="function_call",
                name="chamberlain.find",
                arguments="sensitive arguments",
            ),
            _record(
                "response_item",
                type="function_call_output",
                output="sensitive tool result",
            ),
            _record("event_msg", type="task_complete", last_agent_message="Done café"),
        )
    )
    with log.open("ab") as stream:
        stream.write(tail)
    items, offset, _ = rollout.read_page(log, offset)
    assert [(item.kind, item.text) for item in items] == [
        ("assistant", "Done café"),
        ("tool", "Used chamberlain.find"),
        ("completion", "Turn completed"),
    ]
    assert items[0].phase == "final_answer"
    assert items[-1].status == "completed"
    assert offset == len(previous) + len(final[:inside_accent]) + len(tail)
    assert rollout.read_page(log, offset) == ([], offset, False)


def test_replies_drop_codex_app_markup_but_keep_the_owner_text(tmp_path: Path) -> None:
    log = tmp_path / "rollout.jsonl"
    reply = (
        "The check is done.\n\n<heartbeat>\n  <decision>NOTIFY</decision>\n</heartbeat>\n\n"
        '::inbox-item{title="Done" summary="All fine."}\n::browser-complete{title="Read"}'
    )
    log.write_bytes(
        _message("assistant", reply) + _message("assistant", '::inbox-item{title="Only"}')
    )
    items, _, _ = rollout.read_page(log, 0)
    assert [(i.kind, i.text) for i in items] == [("assistant", "The check is done.")]


def test_bounded_pages_make_progress_past_an_oversized_record(tmp_path: Path) -> None:
    log = tmp_path / "rollout.jsonl"
    # The prefix consumes enough space that the scanner first reaches a page
    # boundary within the oversized record. Its tail contains message-like JSON.
    ignored = _record("event_msg", type="unhandled", padding="x" * 120_000) * 7
    oversized = b"x" * (2 * 1024 * 1024) + _message("assistant", "hidden in oversized record")
    log.write_bytes(ignored + oversized + _message("assistant", "actual next message") * 40)

    offset = 0
    seen: list[rollout.ChatItem] = []
    pages = 0
    while offset < log.stat().st_size and pages < 10:
        items, current, _ = rollout.read_page(log, offset)
        assert 0 < current - offset <= 1024 * 1024
        assert len(items) <= 200
        seen.extend(items)
        offset = current
        pages += 1
    # Genuine identical messages must remain distinct.
    assert [item.text for item in seen] == ["actual next message"] * 40
    assert len({item.offset for item in seen}) == 40
    assert offset == log.stat().st_size


def test_a_long_log_is_read_to_the_end_through_more_and_offsets(tmp_path: Path) -> None:
    log = tmp_path / "rollout.jsonl"
    total = 450
    body = b"".join(_message("assistant", f"reply {n}") for n in range(total))
    log.write_bytes(body + b'{"type": "response_item", "payl')  # a record still being written

    offset, texts, pages, more = 0, [], 0, True
    while more:
        items, offset, more = rollout.read_page(log, offset)
        texts.extend(item.text for item in items)
        pages += 1
        assert pages < 10  # a half-written tail must not keep the page asking for more
    assert texts == [f"reply {n}" for n in range(total)]
    assert pages == 3
    assert offset == len(body)


def test_exact_marker_requires_the_opening_user_message(tmp_path: Path) -> None:
    log = tmp_path / "rollout.jsonl"
    log.write_bytes(
        _message("developer", "near morning")
        + _message("user", "<skill>\nnear morning\n</skill>")
        + _message("user", "Automation: daily pass\nMorning marker\nRun.")
        + _message("user", "near morning")
    )
    assert rollout.has_opening_line(log, "Morning marker")
    assert not rollout.has_opening_line(log, "Morning")
    assert not rollout.has_opening_line(log, "near morning")


def test_only_structured_chamberlain_results_supply_owner_cards(tmp_path: Path) -> None:
    log = tmp_path / "rollout.jsonl"
    tool = {
        "type": "mcp_tool_call",
        "server": "chamberlain",
        "tool": "propose",
        "result": {
            "content": [{"text": "Draft body is private"}],
            "structured_content": {"ok": True, "data": {"owner_card": "grant_abcdefgh"}},
        },
    }
    log.write_bytes(
        _record("event_msg", type="item_completed", item=tool | {"server": "another"})
        + _record("event_msg", type="item_completed", item=tool)
    )
    items, _, _ = rollout.read_page(log)
    assert [item.owner_cards for item in items] == [("grant_abcdefgh",)]
    assert [item.text for item in items] == ["Chamberlain needs your response"]


def test_only_a_short_finished_day_with_spare_context_can_continue(tmp_path: Path) -> None:
    log = tmp_path / "rollout.jsonl"
    tokens = _record(
        "event_msg",
        type="token_count",
        info={"model_context_window": 100, "last_token_usage": {"input_tokens": 40}},
    )
    opened = _record("event_msg", type="task_started")
    done = _record("event_msg", type="task_complete")
    log.write_bytes((opened + tokens + done) * 3)
    assert rollout.can_continue_quiet_day(log)
    with log.open("ab") as stream:
        stream.write(opened + tokens)
    assert not rollout.can_continue_quiet_day(log)


def test_truncated_log_expires_cursor(tmp_path: Path) -> None:
    log = tmp_path / "rollout.jsonl"
    log.write_bytes(b"")
    with pytest.raises(ChamberlainError) as caught:
        rollout.read_page(log, 20)
    assert caught.value.code is ErrorCode.CURSOR_EXPIRED


def test_schedule_model_readout_uses_only_a_complete_native_turn_context(tmp_path: Path) -> None:
    log = tmp_path / "rollout.jsonl"
    log.write_bytes(
        _record("turn_context", model="gpt-6.2-sol", effort="medium")
        + _record("response_item", type="message", role="user", model="user-supplied")
        + _record("turn_context", model="gpt-6.2-astra", effort="high")[:-1]
    )
    assert rollout.latest_turn_model(log) == {"model": "gpt-6.2-sol", "effort": "medium"}
