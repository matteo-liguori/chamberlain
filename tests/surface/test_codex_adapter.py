import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.surface.agent import app_server, codex


def test_discovers_newest_complete_windows_package_before_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def package(version: str, *, has_cli: bool = True) -> Path:
        cli = tmp_path / f"OpenAI.Codex_{version}_x64__publisher" / "app/resources/codex.exe"
        cli.parent.mkdir(parents=True)
        if has_cli:
            cli.touch()
        return cli

    package("26.9.50.0")
    desired = package("26.11.10.0")
    package("27.0.0.0", has_cli=False)
    path_cli = tmp_path / "path/codex.exe"
    monkeypatch.setattr(codex.shutil, "which", lambda _name: str(path_cli))

    assert codex.codex_exe(windows_apps=tmp_path) == desired
    assert codex.codex_exe(windows_apps=tmp_path / "missing") == path_cli


def test_queue_passes_literal_message_and_exact_id_without_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    executable = tmp_path / "fake-codex.exe"
    home = tmp_path / ".codex"
    adapter = codex.CodexAdapter(executable=executable, home=home)
    thread = str(uuid4())
    text = '--literal "quote" & newline\n%PATH%'

    def delivery(args: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        if args[1:] == ["login", "status"]:
            return subprocess.CompletedProcess(args, 0, "", "Logged in using ChatGPT\n")
        assert args == [str(executable), "queue", "--thread", thread, f"--message={text}"]
        assert options["env"]["CODEX_HOME"] == str(home)
        for name in ("stdout", "stderr"):
            assert options[name] == subprocess.DEVNULL
        raise subprocess.TimeoutExpired(args, float(options["timeout"]))

    monkeypatch.setattr(codex.subprocess, "run", delivery)
    with pytest.raises(ChamberlainError) as caught:
        adapter.queue(thread.upper(), text)
    assert caught.value.may_have_happened
    assert text not in str(caught.value)


def test_the_day_chat_is_created_on_the_pinned_model_not_codexs_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A chat keeps the model it was created with; on 2026-12-01 an unpinned day chat took
    Codex's default from another project, and the whole pass ran on that model."""
    executable = tmp_path / "codex.exe"
    adapter = codex.CodexAdapter(executable=executable, home=tmp_path)
    thread = str(uuid4())

    def create(args: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        if args[1:] == ["login", "status"]:
            return subprocess.CompletedProcess(args, 0, "", "Logged in using ChatGPT\n")
        assert args[args.index("--model") + 1] == codex.CODEX_MODEL
        effort = args[args.index("--config") + 1]
        assert effort == f'model_reasoning_effort="{codex.CODEX_EFFORT}"'
        started = json.dumps({"type": "thread.started", "thread_id": thread})
        return subprocess.CompletedProcess(args, 0, started + "\n", "")

    monkeypatch.setattr(codex.subprocess, "run", create)
    assert adapter.create_chat(tmp_path, "Reply only: ready.") == thread


def test_queue_blocks_only_an_explicit_signed_out_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    executable = tmp_path / "codex.exe"
    adapter = codex.CodexAdapter(executable=executable, home=tmp_path)

    def signed_out(args: list[str], **_options: Any) -> subprocess.CompletedProcess[str]:
        assert args == [str(executable), "login", "status"]
        return subprocess.CompletedProcess(args, 1, "", "Warning: detail\nNot logged in\n")

    monkeypatch.setattr(codex.subprocess, "run", signed_out)
    with pytest.raises(ChamberlainError) as caught:
        adapter.queue(str(uuid4()), "Synthetic pending message")
    assert caught.value.code is ErrorCode.SOURCE_SIGN_IN_NEEDED


def _rollout(
    home: Path,
    checkout: Path,
    *,
    source: str,
    originator: str,
    thread_source: str,
    when: str = "2026-11-28T09:00:01.000Z",
) -> Path:
    thread = str(uuid4())
    folder = home / "sessions" / "2026/11/28"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"rollout-2026-11-28T09-00-01-{thread}.jsonl"
    rows = [
        {
            "type": "session_meta",
            "payload": {
                "id": thread,
                "cwd": str(checkout),
                "timestamp": when,
                "source": source,
                "originator": originator,
                "thread_source": thread_source,
            },
        },
        {
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "user",
                "content": [{"type": "input_text", "text": "Chamberlain morning prompt"}],
            },
        },
    ]
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return path


def test_project_and_creation_time_with_native_automation_provenance(tmp_path: Path) -> None:
    home = tmp_path / ".codex"
    checkout = tmp_path / "chamberlain"
    app = {"source": "vscode", "originator": "Codex Desktop"}
    automation = {**app, "thread_source": "automation"}
    expected = _rollout(home, checkout, **automation)
    _rollout(home, tmp_path / "other-checkout", **automation)
    _rollout(home, checkout, when="2026-11-27T09:00:01Z", **automation)
    _rollout(home, checkout, thread_source="user", **app)
    _rollout(home, checkout, source="exec", originator="codex_exec", thread_source="automation")

    adapter = codex.CodexAdapter(home=home)
    threads = adapter.threads_in(checkout, datetime(2026, 11, 28, tzinfo=UTC))
    assert len(threads) == 3
    matching = [
        thread
        for thread in threads
        if thread.app_owned
        and thread.thread_source == "automation"
        and thread.has_opening_line("Chamberlain morning prompt")
    ]
    assert [thread.path for thread in matching] == [expected]
    assert adapter.thread(matching[0].id) == matching[0]


@pytest.mark.parametrize("turn_times_out", [False, True])
def test_fallback_passes_token_only_via_private_file_and_client_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, turn_times_out: bool
) -> None:
    exe = tmp_path / "fake-codex.exe"
    thread = str(uuid4())
    text = "Private owner prompt"
    run = tmp_path / "run"
    real_popen = subprocess.Popen
    real_run = subprocess.run
    received = {}
    monkeypatch.setenv("BROWSER_USE_ACCESS_PIPE_PATH", "desktop-only")
    monkeypatch.setenv("BROWSER_USE_ACCESS_VERIFYING_IDENTITY", "desktop-only")

    def start(args: list[str], **options: Any) -> subprocess.Popen[Any]:
        assert args[:7] == [
            str(exe),
            "app-server",
            "--listen",
            "ws://127.0.0.1:0",
            "--ws-auth",
            "capability-token",
            "--ws-token-file",
        ]
        assert 'approval_policy="on-request"' in args
        assert 'approvals_reviewer="auto_review"' in args
        assert 'mcp_servers.chamberlain.default_tools_approval_mode="approve"' in args
        source = str(Path(app_server.__file__).resolve().parents[3])
        assert f"mcp_servers.chamberlain.env.PYTHONPATH={json.dumps(source)}" in args
        file = Path(args[7])
        assert file.is_relative_to(run)
        assert file.exists()
        if os.name != "nt":
            assert file.parent.stat().st_mode & 0o077 == 0
        token = file.read_text(encoding="ascii")
        assert token not in args
        assert token not in options["env"].values()
        assert "BROWSER_USE_ACCESS_PIPE_PATH" not in options["env"]
        assert "BROWSER_USE_ACCESS_VERIFYING_IDENTITY" not in options["env"]
        received["token"] = token
        # The fake stays alive until the adapter stops the owned child.
        script = (
            "import sys,time; "
            'sys.stderr.write("  listening on: ws://127.0.0.1:32407\\n"); '
            "sys.stderr.flush(); time.sleep(30)"
        )
        proc = real_popen([sys.executable, "-c", script], **options)
        received["server"] = proc
        return proc

    def resume(args: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        # The Windows private-directory helper still runs the real icacls.
        if args[0] != str(exe):
            return real_run(args, **options)
        # Let real_run run the Windows ACL helper before replacing Popen.
        assert received["server"].poll() is None
        assert args == [
            str(exe),
            "exec",
            "--remote",
            "ws://127.0.0.1:32407",
            "--remote-auth-token-env",
            "CHAMBERLAIN_CODEX_CAPABILITY_TOKEN",
            "resume",
            thread,
            "-",
        ]
        assert options["input"] == text
        assert options["env"]["CHAMBERLAIN_CODEX_CAPABILITY_TOKEN"] == received["token"]
        assert options["stdout"] == options["stderr"] == subprocess.DEVNULL
        if turn_times_out:
            raise subprocess.TimeoutExpired(args, options["timeout"])
        return subprocess.CompletedProcess(args, 0)

    def popen(args: list[str], **options: Any) -> subprocess.Popen[Any]:
        return start(args, **options) if args[0] == str(exe) else real_popen(args, **options)

    monkeypatch.setattr(app_server.subprocess, "Popen", popen)
    monkeypatch.setattr(app_server.subprocess, "run", resume)
    if turn_times_out:
        with pytest.raises(ChamberlainError) as caught:
            app_server.run_remote(exe, tmp_path, run, text, thread_id=thread)
        assert caught.value.code is ErrorCode.OPERATION_UNCERTAIN
        assert received["token"] not in str(caught.value)
    else:
        app_server.run_remote(exe, tmp_path, run, text, thread_id=thread)
    assert received["server"].poll() is not None
    assert not list(run.iterdir())
