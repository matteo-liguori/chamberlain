"""The rehearsal operator command and its isolated Codex process."""

import json
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from typing import TextIO

from chamberlain.connections import open_app
from chamberlain.connections.rehearsal import copy_path, reset, start
from chamberlain.dataroot import REHEARSAL_SUFFIX, checkout_root, rehearsal_info
from chamberlain.domain.grants import GrantState
from chamberlain.domain.intents import MailSend
from chamberlain.domain.timefmt import ts
from chamberlain.memory import repo as memory_repo
from chamberlain.ports.clock import SystemClock
from chamberlain.runs import plan, rehearsal, stages, staging
from chamberlain.runs.models import RunState
from chamberlain.runs.reports import read_reports
from chamberlain.runs.schedule import REHEARSAL_AGENT, pass_opening
from chamberlain.runs.tuning import MAIL_BATCH
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.surface.agent.codex import CODEX_MODEL, codex_exe
from chamberlain.writes import held
from chamberlain.writes import repo as writes_repo
from chamberlain.writes.rehearsal import list_intents

DEFAULT_MODEL = CODEX_MODEL
DEFAULT_EFFORT = "medium"
_RUN_GUARD = "codex-running"


def _main_checkout() -> Path:
    here = checkout_root() or Path.cwd()
    found = subprocess.run(
        ["git", "-C", str(here), "rev-parse", "--path-format=absolute", "--git-common-dir"],
        capture_output=True,
        text=True,
        check=False,
    )
    return Path(found.stdout.strip()).parent if found.returncode == 0 else here


def _command(binary: str, root: Path, checkout: Path, model: str, effort: str) -> list[str]:
    config = {
        "model_reasoning_effort": effort,
        "approval_policy": "never",
        "web_search": "disabled",
        "mcp_servers.chamberlain.command": sys.executable,
        "mcp_servers.chamberlain.args": [
            "-m",
            "chamberlain.surface.mcp_server",
            "--data",
            str(root),
        ],
        "mcp_servers.chamberlain.cwd": str(root),
        "mcp_servers.chamberlain.env.PYTHONPATH": str(Path(__file__).resolve().parents[2]),
        "mcp_servers.chamberlain.default_tools_approval_mode": "approve",
        "mcp_servers.chamberlain.required": True,
        "mcp_servers.chamberlain.startup_readiness": "catalog",
    }
    command = [
        binary,
        "exec",
        "-C",
        str(checkout),
        "-m",
        model,
        "--sandbox",
        "read-only",
        "--ephemeral",
        "--ignore-user-config",
        "--json",
        "--color",
        "never",
    ]
    for feature in (
        "plugins",
        "hooks",
        "shell_tool",
        "computer_use",
        "browser_use",
        "browser_use_external",
        "remote_plugin",
    ):
        command.extend(("--disable", feature))
    for key, value in config.items():
        command.extend(("-c", f"{key}={json.dumps(value)}"))
    return [*command, "-"]


def run(root: Path, out: TextIO, *, selection: str | None, model: str, effort: str) -> int:
    binary = str(codex_exe())
    checkout = _main_checkout()
    copy = copy_path(root)
    if not copy.exists():
        copy = start(root)
    info = rehearsal_info(copy)
    assert info is not None
    runtime = copy / "run"
    runtime.mkdir(exist_ok=True)
    guard = runtime / _RUN_GUARD
    try:
        guard.touch(exist_ok=False)
    except FileExistsError:
        raise ChamberlainError(
            ErrorCode.REQUEST_INVALID,
            "A Codex rehearsal is already running in this copy.",
        ) from None
    try:
        with closing(open_app(copy)) as app:
            selected, prepared = rehearsal.prepare(app.context, selection)
            # One `codex exec` is one turn, so a rehearsal works its stages in that single turn.
            staged = staging.plan_for(app.context, inline=True)
        opening = pass_opening(selected.name, selected.kind.value, selected.zone, day=prepared.day)
        prompt = (
            stages.first_prompt(opening, staged, MAIL_BATCH)
            + f" Set the start agent to {REHEARSAL_AGENT} and omit resume on the first start. "
            "Use only the connected Chamberlain tools. Process the real cached mail and "
            "calendar context normally in this copy. Follow normal approval behavior and leave "
            "held replies for the owner. Skip any outside action. Never switch connections or "
            "use another client. Keep the report with Chamberlain before ending the pass."
        )
        out.write(f"Rehearsing the {selected.name} pass.\n")
        out.flush()
        timeout = max(1.0, (info.expires_at - SystemClock().now()).total_seconds())
        with (
            (runtime / "transcript.jsonl").open("xb") as transcript,
            (runtime / "codex.stderr.log").open("xb") as stderr,
        ):
            try:
                completed = subprocess.run(
                    _command(binary, copy, checkout, model, effort),
                    input=prompt.encode("utf-8"),
                    stdout=transcript,
                    stderr=stderr,
                    timeout=timeout,
                    check=False,
                )
            except (OSError, subprocess.TimeoutExpired):
                raise ChamberlainError(
                    ErrorCode.SOURCE_UNAVAILABLE,
                    "Codex could not complete the rehearsal. Inspect its private logs in the copy.",
                ) from None
        if completed.returncode != 0:
            raise ChamberlainError(
                ErrorCode.SOURCE_UNAVAILABLE,
                f"Codex exited with status {completed.returncode}. "
                "Inspect its private logs in the copy.",
            )
        with closing(open_app(copy)) as app:
            plan.plan_runs(app.context)
            finished = rehearsal.latest(app.context)
            if finished is None or finished.state is not RunState.FINISHED:
                raise ChamberlainError(
                    ErrorCode.SOURCE_UNAVAILABLE,
                    "Codex stopped before it finished the rehearsal report.",
                    fix="Inspect the transcript and use rehearsal summary.",
                )
        out.write(f"Rehearsal completed. The report and transcript are in {copy}.\n")
        return 0
    finally:
        guard.unlink(missing_ok=True)


def summary(copy: Path, out: TextIO) -> None:
    info = rehearsal_info(copy)
    if info is None:
        raise ChamberlainError(ErrorCode.REQUEST_INVALID, "Give a rehearsal copy.")
    with closing(open_app(copy)) as app:
        ctx = app.context
        out.write("Rehearsal\n")
        intents = list_intents(ctx.db)
        if intents:
            for entry in intents:
                out.write(f"- {entry['summary']}\n")
        else:
            out.write("No connector writes were simulated.\n")
        actions = memory_repo.actions_created_since(ctx.db, ts(info.started_at))
        if actions:
            out.write(f"Would have created {actions} {'action' if actions == 1 else 'actions'}.\n")
        for grant in writes_repo.grants_in_states(ctx.db, (GrantState.PROPOSED,)):
            if grant.proposed_at < info.started_at:
                continue
            draft = held.pending_draft(ctx, grant)
            if draft is not None and isinstance(intent := draft.intent(), MailSend):
                out.write(f"- Held for approval: {intent.subject}\n")
        run_row = rehearsal.latest(ctx)
        if run_row is not None:
            reports = (
                read_reports(ctx, run_row.report_owner or run_row.handle)
                if run_row.report_day is None or run_row.report_kept_at is not None
                else []
            )
            if reports:
                out.write(f"\nRehearsal report\n\n{reports[-1].text}\n")
            else:
                out.write(f"\nPass is {run_row.state.value}. No report was kept yet.\n")


def operate(
    root: Path,
    action: str,
    out: TextIO,
    *,
    selection: str | None,
    model: str,
    effort: str,
) -> int:
    if action == "start":
        out.write(f"{start(root)}\n")
    elif action == "run":
        return run(root, out, selection=selection, model=model, effort=effort)
    else:
        copy = root if root.name.casefold().endswith(REHEARSAL_SUFFIX) else copy_path(root)
        if action == "summary":
            summary(copy, out)
        else:
            reset(copy)
            out.write(f"Reset {copy}.\n")
    return 0
