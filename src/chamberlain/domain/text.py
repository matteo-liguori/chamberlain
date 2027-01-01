"""Small text helpers: cutting to a limit, safe file names, and the end of a plan."""

import re

ELLIPSIS = "…"
_UNSAFE_IN_NAME = re.compile(r'[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069\\/:*?"<>|]+')


def shorten(text: str, limit: int) -> str:
    """At most `limit` characters; a longer text is cut and ends in an ellipsis."""
    return text if len(text) <= limit else text[: limit - 1] + ELLIPSIS


def one_line(text: str, limit: int) -> str:
    """Runs of whitespace (newlines too) squeezed to single spaces, then shortened."""
    return shorten(" ".join(text.split()), limit)


def safe_name(name: str, limit: int = 100) -> str:
    """A name safe to show and to save a file as: no control or reserved characters, and none
    that reverse the text and so disguise its ending."""
    return _UNSAFE_IN_NAME.sub("_", name).strip(" .")[:limit].rstrip(" .")


BROWSER_LINE = "Use Google Chrome for any browsing."


def keep_report_call(owner: str) -> str:
    """The call that keeps a pass's report, spelled out for the agent."""
    return f"keep {{kind: artifact, owner: {owner}, reason: why, text: the report in markdown}}"


def needs_apply(*plan: str) -> list[str]:
    """A command's plan, ending with how to carry it out."""
    return [*plan, "Add --apply to do it."]
