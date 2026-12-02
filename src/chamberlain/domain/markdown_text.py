"""Text from outside, made safe to put in a line or table cell of markdown."""

_UNSAFE = "|[]*`_<>#"
_PARENS = "()"


def plain_markdown(text: str, *, keep_parens: bool = False) -> str:
    """No bar, link, emphasis or code can come out of it. Square brackets go either way, so
    parentheses alone cannot make a link; `keep_parens` leaves them in ("Sam (landlord)")."""
    unsafe = _UNSAFE if keep_parens else _UNSAFE + _PARENS
    return " ".join(text.translate({ord(c): " " for c in unsafe}).split())
