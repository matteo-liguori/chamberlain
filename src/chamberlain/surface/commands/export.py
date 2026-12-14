"""`export`: one conversation as clean text plus attachments, zipped."""

import argparse
from contextlib import closing
from pathlib import Path
from typing import TextIO

from chamberlain.export.thread import export_thread, parse_ids
from chamberlain.schema.errors import ChamberlainError
from chamberlain.surface.commands.base import EXIT_FAILED, EXIT_OK, Command, plain_fail, rooted
from chamberlain.wiring.startup import open_app


def _arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("what", choices=["thread"])
    parser.add_argument("ids", nargs="*", help="Message-IDs or message handles (msg_...)")
    parser.add_argument("--file", type=Path, help="a text file of Message-IDs, one per line")
    parser.add_argument("--title", default="", help="the heading (default: the first subject)")
    parser.add_argument(
        "--keep-quotes", action="store_true", help="keep quoted history in each message"
    )


@rooted(plain=True)
def _export(root: Path, args: argparse.Namespace, out: TextIO) -> int:
    """An owner utility: one conversation as a zip under exports/ (read-only on the mail)."""
    try:
        raw = list(args.ids)
        if args.file is not None:
            raw += args.file.read_text(encoding="utf-8").splitlines()
        ids = parse_ids(raw)
        with closing(open_app(root)) as app:
            result = export_thread(
                app.context, ids, title=args.title, keep_quotes=args.keep_quotes, zone=None
            )
    except OSError as error:
        out.write(f"Cannot read {args.file}: {error.strerror or type(error).__name__}.\n")
        return EXIT_FAILED
    except ChamberlainError as error:
        return plain_fail(out, error)
    out.write("\n".join(result.lines()) + "\n")
    return EXIT_OK


EXPORT = Command(
    "export",
    "a conversation as clean text plus attachments, zipped (exports/, kept a week)",
    _export,
    _arguments,
)
