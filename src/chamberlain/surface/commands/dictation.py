"""`dictation`: the local speech engine, to check it by hand (docs/contracts/13-dictation.md)."""

import argparse
from pathlib import Path
from typing import TextIO

from chamberlain.dictation.engine import LocalDictation
from chamberlain.schema.errors import ChamberlainError
from chamberlain.surface.commands.base import EXIT_FAILED, EXIT_OK, Command, plain_fail, rooted


def _arguments(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("status", help="runtime, model and device")
    actions.add_parser("download", help="fetch the speech model (about 640 MB, once)")
    transcribe = actions.add_parser("transcribe", help="text for a 16 kHz mono WAV")
    transcribe.add_argument("wav", type=Path)


@rooted(plain=True)
def _dictation(root: Path, args: argparse.Namespace, out: TextIO) -> int:
    engine = LocalDictation(root)
    if args.action == "download":
        engine.start_download()
        while engine.status().model == "downloading":
            engine.wait_for_download(2.0)
            progress = engine.status().progress
            if progress is not None:
                out.write(f"downloading {progress:.0%}\n")
    elif args.action == "transcribe":
        try:
            result = engine.transcribe(args.wav.read_bytes())
        except OSError:
            out.write("That file cannot be read.\n")
            return EXIT_FAILED
        except ChamberlainError as error:
            return plain_fail(out, error)
        out.write(f"{result.text}\n[{result.device}, {result.seconds:.2f}s]\n")
        return EXIT_OK
    status = engine.status()
    runtime = "installed" if status.runtime else "missing"
    out.write(
        f"{status.name} from {status.source}: {status.model}, runtime {runtime}, "
        f"{status.size_bytes / 1e6:.0f} MB\n"
    )
    if status.message:
        out.write(status.message + "\n")
    return EXIT_OK if status.model == "ready" or args.action == "status" else EXIT_FAILED


DICTATION = Command(
    "dictation",
    "local speech-to-text for voice input",
    _dictation,
    _arguments,
)
