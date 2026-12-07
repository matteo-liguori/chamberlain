"""The viewer token sits in a folder only the current user can open."""

from pathlib import Path

from chamberlain.safety.approvals import create_token
from chamberlain.surface.viewer import server


def test_the_run_folder_is_restricted_before_the_token_is_written(tmp_path: Path) -> None:
    seen: list[tuple[Path, bool]] = []

    def restrict(folder: Path) -> None:
        seen.append((folder, (folder / "viewer.token").exists()))

    token = create_token(tmp_path, restrict=restrict)
    assert seen == [(tmp_path / "run", False)]
    assert (tmp_path / "run" / "viewer.token").read_text(encoding="utf-8") == token


def test_the_viewer_restricts_the_folder_with_the_acl_helper() -> None:
    from chamberlain.connectors.thunderbird.native_host import private_directory

    assert server.private_directory is private_directory
