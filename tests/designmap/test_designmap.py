"""The design map on a tiny made-up repository: folders, unplaced code, unknown paths, editing."""

from pathlib import Path

import pytest

from chamberlain_dev.designmap import edits, model

ARCHITECTURE = """
title = "Test map"
scan = ["src"]
ignore = ["__init__.py"]

[[stage]]
id = "first"
title = "First"
plain = "Everything under the package."
modules = ["src/pkg/"]

[[stage]]
id = "second"
title = "Second"
plain = "One file, claimed ahead of the folder."
modules = ["src/pkg/inner/b.py"]
"""


def _repo(tmp_path: Path, architecture: str = ARCHITECTURE) -> Path:
    for path in ("src/pkg/__init__.py", "src/pkg/a.py", "src/pkg/inner/b.py", "src/other/c.py"):
        file = tmp_path / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text('"""A module."""\n', encoding="utf-8")
    (tmp_path / "map").mkdir()
    (tmp_path / "map" / "proposals").mkdir()
    (tmp_path / "map" / "architecture.toml").write_text(architecture, encoding="utf-8")
    return tmp_path


def _load(root: Path) -> dict:
    return model.load(root, root / "map" / "architecture.toml", root / "map" / "proposals")


def test_a_folder_entry_yields_to_a_more_specific_one_and_unplaced_code_is_a_finding(
    tmp_path: Path,
) -> None:
    data = _load(_repo(tmp_path))
    first, second = data["stages"]
    assert first["modules"] == ["module:src/pkg/a.py"]
    assert second["modules"] == ["module:src/pkg/inner/b.py"]
    unmapped = [w["ref"] for w in data["warnings"] if w["kind"] == "unmapped"]
    assert unmapped == ["module:src/other/c.py"]


def test_a_module_that_does_not_exist_stops_the_build(tmp_path: Path) -> None:
    root = _repo(tmp_path, ARCHITECTURE.replace("src/pkg/inner/b.py", "src/pkg/gone.py"))
    with pytest.raises(model.ModelError, match=r"src/pkg/gone\.py"):
        _load(root)


def test_a_failing_batch_leaves_every_plan_file_as_it_was(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    proposals = root / "map" / "proposals"
    commands = edits.parse_batch(
        'new demo --title "Demo" --summary "A plan."\n'
        'add demo track T title="Track" plain="The only track."\n'
        'add demo package p1 title="One" detail=sketch track=T intent="Something." depends=p9\n'
    )
    with pytest.raises((edits.EditError, model.ModelError)):
        edits.execute(commands, proposals, root, root / "map" / "architecture.toml")
    assert not list(proposals.rglob("*"))
