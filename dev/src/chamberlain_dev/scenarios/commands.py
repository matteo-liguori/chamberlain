"""`agent-snapshot`, `agent-run` and `agent-compare`.

`agent-run` never writes to the owner's data root: every run gets a new one, with fake sources,
under the results folder (outside the checkout, default `chamberlain-dev-results` beside it).
Real-mail cases (`real`, or `real:NAME`) are built from `agent-snapshot`'s copy of the owner's
mail and keep their results in `chamberlain-dev-real/results` beside the data root, whatever
`--results` says.
"""

import argparse
from pathlib import Path
from typing import TextIO

from chamberlain.dataroot import checkout_root, data_root_arg
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.surface.commands.base import EXIT_FAILED, EXIT_OK, Command, plain_fail, rooted

RESULTS = "chamberlain-dev-results"


def _results(args: argparse.Namespace) -> Path:
    if args.results:
        return Path(args.results)
    checkout = checkout_root()
    return (checkout.parent if checkout else Path.home()) / RESULTS


def _run_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "scenario", help="a scenario name, all, real (every real-mail case) or real:NAME"
    )
    parser.add_argument("--agent", choices=["claude", "codex"], default="claude")
    parser.add_argument(
        "--model", help="the model (default: Sonnet, or Codex's day-chat model; medium effort)"
    )
    parser.add_argument("--runs", type=int, default=1, help="runs of each scenario (default 1)")
    parser.add_argument("--name", help="name of the result set (default: the date and time)")
    parser.add_argument("--results", help="where result sets are kept")


def _run(args: argparse.Namespace, out: TextIO) -> int:
    from chamberlain_dev.scenarios import real, run
    from chamberlain_dev.scenarios.catalogue import SCENARIOS

    scenarios, results = SCENARIOS, None
    if args.scenario == "real" or args.scenario.startswith("real:"):
        try:
            live = data_root_arg(args.data)
            wanted = args.scenario.removeprefix("real").removeprefix(":")
            chosen = [c for c in real.cases(live) if wanted in ("", c.name)]
            scenarios = real.scenarios(real.load(live), chosen)
            results = real.folder(live) / "results"
            if not chosen:
                raise ChamberlainError(
                    ErrorCode.REQUEST_INVALID,
                    f"No real-mail case {wanted or 'at all'} in {real.folder(live) / real.CASES}.",
                )
        except ChamberlainError as error:
            return plain_fail(out, error)
        except FileNotFoundError:
            return plain_fail(
                out, ChamberlainError(ErrorCode.REQUEST_INVALID, "Run agent-snapshot first.")
            )
    real_set = results is not None
    names = list(scenarios) if args.scenario == "all" or real_set else [args.scenario]
    try:
        chosen = [scenarios[n] for n in names]
    except KeyError:
        return plain_fail(
            out,
            ChamberlainError(
                ErrorCode.REQUEST_INVALID,
                f"Scenarios: {', '.join(scenarios)}, all, or real[:NAME].",
            ),
        )
    folder = (results or _results(args)) / (args.name or run.stamp_label())
    failed = 0
    for scenario in chosen:
        for n in range(1, max(1, args.runs) + 1):
            where = folder / f"{scenario.name}.{args.agent}.{n}"
            if where.exists():
                return plain_fail(
                    out, ChamberlainError(ErrorCode.REQUEST_INVALID, f"{where} exists.")
                )
            where.mkdir(parents=True)
            agent = run.CodexTurns if args.agent == "codex" else run.ClaudeTurns
            turns = agent(where / "root", args.model or run.DEFAULT_MODELS[args.agent])
            result = run.run(scenario, turns, where, folder.name)
            ok = sum(c["ok"] for c in result["checks"])
            problem = f" PROBLEM: {result['problem']}" if result["problem"] else ""
            out.write(f"{where.name}: {ok}/{len(result['checks'])} checks{problem}\n")
            out.flush()
            failed += bool(result["problem"])
    out.write(f"Results in {folder}\n")
    return EXIT_FAILED if failed else EXIT_OK


def _snapshot_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--days", type=int, default=30, help="how far back (default 30)")


@rooted(plain=True)
def _snapshot(root: Path, args: argparse.Namespace, out: TextIO) -> int:
    from chamberlain_dev.scenarios import real

    snap = real.take(root, max(1, args.days))
    path = real.save(root, snap)
    out.write(real.counts(snap) + f"Written to {path}\n")
    return EXIT_OK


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
        "agent-snapshot",
        "copy the owner's recent mail, calendars and contacts for real-mail cases (read-only)",
        _snapshot,
        _snapshot_arguments,
    ),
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
