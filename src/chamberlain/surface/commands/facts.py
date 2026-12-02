"""`facts`: the lasting facts the agent looks up (docs/contracts/06-memory.md)."""

import argparse
from pathlib import Path
from typing import TextIO

from chamberlain.memory import facts
from chamberlain.ports.clock import SystemClock
from chamberlain.schema.errors import ChamberlainError
from chamberlain.store.migrate import open_store
from chamberlain.surface.commands.base import EXIT_OK, Command, plain_fail, rooted


def _arguments(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("list", help="every fact, or those matching QUERY").add_argument(
        "query", nargs="?"
    )
    put = actions.add_parser("set", help="add a fact or replace its value")
    put.add_argument("subject")
    put.add_argument("field")
    put.add_argument("value")
    actions.add_parser("remove", help="forget a fact").add_argument("handle")


@rooted(plain=True)
def _facts(root: Path, args: argparse.Namespace, out: TextIO) -> int:
    """The facts store, written directly: no tick, so no mail sync (docs/contracts/06-memory.md)."""
    clock = SystemClock()
    try:
        db = open_store(root, clock)
    except ChamberlainError as error:
        return plain_fail(out, error)
    try:
        if args.action == "list":
            for row in facts.search(db, args.query):
                out.write(f"{row['handle']} | {facts.line(row)}\n")
        elif args.action == "set":
            handle, replaced = facts.put(
                db,
                clock,
                subject=args.subject,
                field=args.field,
                value=args.value,
                by=facts.OWNER,
            )
            out.write(f"{handle} {'replaced' if replaced else 'added'}\n")
        else:
            facts.remove(db, args.handle)
            out.write(f"{args.handle} removed\n")
    except ChamberlainError as error:
        return plain_fail(out, error)
    finally:
        db.close()
    return EXIT_OK


FACTS = Command(
    "facts",
    "the lasting facts the agent looks up",
    _facts,
    _arguments,
)
