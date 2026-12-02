"""`tools`, `schema`, `prompt` and one command per tool: the agent's face on `App.call`.

Contract: docs/contracts/02-tools.md (T-14, T-16).
"""

import argparse
import json
import os
from functools import partial
from typing import Any, TextIO

from chamberlain.schema.base import Model, ToolName
from chamberlain.schema.envelope import Reply, error_reply
from chamberlain.schema.errors import ChamberlainError, ErrorCategory, ErrorCode
from chamberlain.schema.registry import BY_NAME, STANDING_PROMPT, TOOLS, ToolSpec, get_tool
from chamberlain.schema.tools import DoctorCheck
from chamberlain.surface.commands.base import (
    EXIT_FAILED,
    EXIT_INVALID,
    EXIT_OK,
    EXIT_UNCERTAIN,
    Command,
    print_json,
)
from chamberlain.surface.runner import configured_caller, data_root

SESSION_ENV = "CHAMBERLAIN_SESSION"


def exit_code(reply: Reply[Model]) -> int:
    """0 ok, 2 invalid request, 3 uncertain, 1 otherwise (T-14)."""
    if reply.error is None:
        return EXIT_OK
    if reply.error.category is ErrorCategory.INVALID_REQUEST:
        return EXIT_INVALID
    if reply.error.category is ErrorCategory.UNCERTAIN:
        return EXIT_UNCERTAIN
    return EXIT_FAILED


def _tools_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--json", action="store_true", dest="as_json")


def _list_tools(args: argparse.Namespace, out: TextIO) -> int:
    if args.as_json:
        print_json(out, [{"name": s.name.value, "description": s.description} for s in TOOLS])
    else:
        for spec in TOOLS:
            out.write(f"{spec.name.value:<10} {spec.description}\n")
    return EXIT_OK


def _schema_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("tool", choices=sorted(BY_NAME))


def _schema(args: argparse.Namespace, out: TextIO) -> int:
    spec = get_tool(args.tool)
    print_json(out, {"request": spec.input_schema(), "response": spec.output_schema()})
    return EXIT_OK


def _prompt(args: argparse.Namespace, out: TextIO) -> int:
    out.write(STANDING_PROMPT + "\n")
    return EXIT_OK


def _tool_arguments(spec: ToolSpec, parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--json", dest="request", default="{}", help="the request as JSON")
    parser.add_argument("--session", help=f"session handle (default: ${SESSION_ENV})")
    if spec.name is ToolName.DOCTOR:
        parser.add_argument("--metrics", action="store_true", help="include the target figures")
        parser.add_argument("--check", choices=[c.value for c in DoctorCheck])


def _call_tool(args: argparse.Namespace, out: TextIO) -> int:
    """Run the tool named by the command and print its envelope."""
    try:
        raw: Any = json.loads(args.request)
        if not isinstance(raw, dict):
            raise ValueError("not an object")
    except ValueError:
        reply = error_reply(
            ChamberlainError(
                ErrorCode.REQUEST_INVALID,
                "The request is not a JSON object.",
                fix="Pass --json with one JSON object.",
            )
        )
        print_json(out, reply.model_dump(mode="json", exclude_none=True))
        return exit_code(reply)
    request: dict[str, Any] = dict(raw)  # pyright: ignore[reportUnknownArgumentType]
    if getattr(args, "metrics", False):
        request["metrics"] = True
    if getattr(args, "check", None):
        request["check"] = args.check
    session = args.session or os.environ.get(SESSION_ENV)
    if session and "session" not in request:
        request["session"] = session
    try:
        reply = configured_caller(data_root(args.data))(args.command, request)
    except ChamberlainError as error:
        reply = error_reply(error)
    print_json(out, reply.model_dump(mode="json", exclude_none=True))
    return exit_code(reply)


TOOLS_LIST = Command(
    "tools", "list the tools", _list_tools, _tools_arguments, checks_data_root=False
)

SCHEMA = Command(
    "schema", "print a tool's schema", _schema, _schema_arguments, checks_data_root=False
)

PROMPT = Command("prompt", "print the standing prompt", _prompt, checks_data_root=False)

TOOL_COMMANDS = [
    Command(spec.name.value, spec.description, _call_tool, partial(_tool_arguments, spec))
    for spec in TOOLS
]
