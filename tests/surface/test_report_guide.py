"""The explicit private report guide migration preserves the old layout byte for byte."""

import json
from io import StringIO
from pathlib import Path

from chamberlain.runs.template import parse_template, private_path
from chamberlain.surface.cli import main


def test_a_private_layout_can_be_backed_up_and_upgraded(tmp_path: Path) -> None:
    root = tmp_path / "private"
    path = private_path(root)
    path.parent.mkdir(parents=True)
    old = b"version: 1\r\nslots: [{id: notes, by: agent, heading: Notes}]\r\n"
    path.write_bytes(old)
    command = ["--data", str(root), "config", "report-guide"]

    out = StringIO()
    assert main(command, out) == 0
    assert json.loads(out.getvalue())["would_upgrade"] is True
    assert path.read_bytes() == old
    assert not (root / "backups").exists()

    out = StringIO()
    assert main([*command, "--apply"], out) == 0
    result = json.loads(out.getvalue())
    assert Path(result["backup"]).read_bytes() == old
    assert parse_template(path.read_text(encoding="utf-8")).version == 2

    custom = b"version: 2\ntitle: My report\nguide: Own wording.\n"
    path.write_bytes(custom)
    assert main([*command, "--apply"], StringIO()) == 0
    assert path.read_bytes() == custom
