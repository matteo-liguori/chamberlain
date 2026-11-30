"""`chamberlain facts`: the owner's own way to set and list facts, with no tick."""

import io
from pathlib import Path

from chamberlain.surface import cli


def run(data_root: Path, *argv: str) -> tuple[int, str]:
    out = io.StringIO()
    code = cli.main(["--data", str(data_root), "facts", *argv], out)
    return code, out.getvalue()


def test_facts_set_list_and_remove_write_the_store_directly(data_root: Path) -> None:
    code, text = run(data_root, "set", "Ada Example", "email", "ada@example.org")
    assert (code, text.split()[1]) == (cli.EXIT_OK, "added")
    handle = text.split()[0]
    assert run(data_root, "set", "ada example", "Email", "ada@example.net")[1] == (
        f"{handle} replaced\n"
    )
    assert run(data_root, "list", "example.net") == (
        cli.EXIT_OK,
        f"{handle} | ada example | Email: ada@example.net\n",
    )
    assert run(data_root, "remove", handle) == (cli.EXIT_OK, f"{handle} removed\n")
    assert run(data_root, "list") == (cli.EXIT_OK, "")
