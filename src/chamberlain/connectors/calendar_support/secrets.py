"""Secret storage: the operating system credential store.

Contract: docs/contracts/09-storage.md (S-17). No secret goes to the database, a
config file, a log or an artifact. A machine with no usable credential store gets
`source.unavailable` when a secret is read or written.
"""

from pathlib import Path
from typing import Protocol

import keyring
import keyring.errors

from chamberlain.schema.errors import ChamberlainError, ErrorCode


class SecretReader(Protocol):
    def get(self, service: str, name: str) -> str | None: ...


class SecretStore(SecretReader, Protocol):
    def set(self, service: str, name: str, value: str) -> None: ...

    def delete(self, service: str, name: str) -> bool: ...


class KeyringStore:
    """The OS credential store through `keyring`."""

    def get(self, service: str, name: str) -> str | None:
        try:
            return keyring.get_password(service, name)
        except keyring.errors.KeyringError as error:
            raise _unavailable(error) from None

    def set(self, service: str, name: str, value: str) -> None:
        try:
            keyring.set_password(service, name, value)
        except keyring.errors.KeyringError as error:
            raise _unavailable(error) from None

    def delete(self, service: str, name: str) -> bool:
        try:
            keyring.delete_password(service, name)
        except keyring.errors.PasswordDeleteError:
            return False
        except keyring.errors.KeyringError as error:
            raise _unavailable(error) from None
        return True


def default_store(data_root: Path) -> SecretStore:
    """The credential store. `data_root` stays so every caller keeps its shape."""
    return KeyringStore()


def _unavailable(error: Exception) -> ChamberlainError:
    return ChamberlainError(
        ErrorCode.SOURCE_UNAVAILABLE,
        "The operating system credential store did not answer.",
        detail=type(error).__name__,
    )
