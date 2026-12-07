"""`agent-run` and `agent-compare`.

`agent-run` never touches the owner's data root: every run gets a new one, with fake sources,
under the results folder (outside the checkout, default `chamberlain-dev-results` beside it).
"""

import argparse
from pathlib import Path
from typing import TextIO

from chamberlain.dataroot import checkout_root
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.surface.commands.base import EXIT_FAILED, EXIT_OK, Command, plain_fail

RESULTS = "chamberlain-dev-results"


def _results(args: argparse.Namespace) -> Path:
    if args.results:
        return Path(args.results)
    checkout = checkout_root()
    return (checkout.parent if checkout else Path.home()) / RESULTS


def _run_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("scenario", help="a scenario name, or all")
    parser.add_argument("--agent", choices=["claude"], default="claude")
    parser.add_argument("--model", help="the model (default: Claude Sonnet, medium effort)")
    parser.add_argument("--runs", type=int, default=1, help="runs of each scenario (default 1)")
    parser.add_argument("--name", help="name of the result set (default: the date and time)")
    parser.add_argument("--results", help="where result sets are kept")


def _run(args: argparse.Namespace, out: TextIO) -> int:
    from chamberlain_dev.scenarios import run
    from chamberlain_dev.scenarios.catalogue import SCENARIOS

    names = list(SCENARIOS) if args.scenario == "all" else [args.scenario]
    try:
        chosen = [SCENARIOS[n] for n in names]
    except KeyError:
        return plain_fail(
            out,
            ChamberlainError(
                ErrorCode.REQUEST_INVALID, f"Scenarios: {', '.join(SCENARIOS)}, or all."
            ),
        )
    folder = _results(args) / (args.name or run.stamp_label())
    failed = 0
    for scenario in chosen:
        for n in range(1, max(1, args.runs) + 1):
            where = folder / f"{scenario.name}.{args.agent}.{n}"
            if where.exists():
                return plain_fail(
                    out, ChamberlainError(ErrorCode.REQUEST_INVALID, f"{where} exists.")
                )
            where.mkdir(parents=True)
            turns = run.ClaudeTurns(where / "root", args.model or run.DEFAULT_MODEL)
            result = run.run(scenario, turns, where, folder.name)
            ok = sum(c["ok"] for c in result["checks"])
            problem = f" PROBLEM: {result['problem']}" if result["problem"] else ""
            out.write(f"{where.name}: {ok}/{len(result['checks'])} checks{problem}\n")
            out.flush()
            failed += bool(result["problem"])
    out.write(f"Results in {folder}\n")
    return EXIT_FAILED if failed else EXIT_OK


def _compare_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("before", help="a result set name or folder")
    parser.add_argument("after", help="a result set name or folder")
    parser.add_argument("--results", help="where result sets are kept")


def _compare(args: argparse.Namespace, out: TextIO) -> int:
    from chamberlain_dev.scenarios import compare

    out.write(compare.render(args.before, args.after, _results(args)))
    return EXIT_OK


COMMANDS: tuple[Command, ...] = (
    Command(
        "agent-run",
        "drive a cheap real model through scripted days on a fake world",
        _run,
        _run_arguments,
        checks_data_root=False,
    ),
    Command(
        "agent-compare",
        "scenario results before and after a change",
        _compare,
        _compare_arguments,
        checks_data_root=False,
    ),
)
