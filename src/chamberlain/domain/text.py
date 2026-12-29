"""Small text helpers: cutting to a limit, and the end of a plan."""

ELLIPSIS = "…"


def shorten(text: str, limit: int) -> str:
    """At most `limit` characters; a longer text is cut and ends in an ellipsis."""
    return text if len(text) <= limit else text[: limit - 1] + ELLIPSIS


def one_line(text: str, limit: int) -> str:
    """Runs of whitespace (newlines too) squeezed to single spaces, then shortened."""
    return shorten(" ".join(text.split()), limit)


def needs_apply(*plan: str) -> list[str]:
    """A command's plan, ending with how to carry it out."""
    return [*plan, "Add --apply to do it."]
