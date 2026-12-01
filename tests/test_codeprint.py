"""The code fingerprint reads the commit a checkout is on, in every layout Git uses."""

from pathlib import Path

import pytest

from chamberlain import codeprint
from chamberlain.codeprint import git_head

SHA = "ab" * 20
PACKED = "cd" * 20


def test_head_is_found_in_a_plain_checkout_a_linked_work_tree_and_packed_refs(
    tmp_path: Path,
) -> None:
    plain = tmp_path / "plain"
    (plain / ".git" / "refs" / "heads").mkdir(parents=True)
    (plain / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    (plain / ".git" / "refs" / "heads" / "main").write_text(SHA + "\n")
    assert git_head(plain) == SHA

    # A linked work tree: `.git` is a file; its branch lives in the shared (common) directory.
    tree = tmp_path / "tree"
    private = plain / ".git" / "worktrees" / "tree"
    private.mkdir(parents=True)
    tree.mkdir()
    (tree / ".git").write_text(f"gitdir: {private}\n")
    (private / "HEAD").write_text("ref: refs/heads/feature\n")
    (private / "commondir").write_text("../..\n")
    (plain / ".git" / "packed-refs").write_text(f"# pack-refs\n{PACKED} refs/heads/feature\n")
    assert git_head(tree) == PACKED

    (private / "HEAD").write_text(SHA + "\n")  # detached
    assert git_head(tree) == SHA
    (private / "HEAD").write_text("ref: refs/heads/gone\n")
    assert git_head(tree) is None  # unreadable now: the guard takes no view


def test_the_agent_restart_line_names_the_configured_agent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert codeprint.agent_restart_note("claude") is None  # nothing changed yet
    monkeypatch.setattr(codeprint, "STARTED", "git:old")
    monkeypatch.setattr(codeprint, "read", lambda: "git:new")
    agent_line = codeprint.agent_restart_note("claude")
    assert agent_line is not None
    assert "Claude needs restarting" in agent_line
    codex_line = codeprint.agent_restart_note("codex")
    assert codex_line is not None
    assert "Codex needs restarting" in codex_line
