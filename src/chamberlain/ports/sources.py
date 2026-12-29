"""Looking up what serves a configured source."""

from collections.abc import Mapping

from chamberlain.schema.errors import ChamberlainError, ErrorCode


def require_source[T](by_source: Mapping[str, T], source: str) -> T:
    """The entry for `source`, or the error for a source that is not set up."""
    found = by_source.get(source)
    if found is None:
        raise ChamberlainError(ErrorCode.SOURCE_NOT_CONFIGURED, "That source is not set up.")
    return found
