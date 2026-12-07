"""A `SecretStore` kept in a dict, so a test never touches the real credential store."""


class MemorySecrets:
    def __init__(self) -> None:
        self.items: dict[tuple[str, str], str] = {}

    def get(self, service: str, name: str) -> str | None:
        return self.items.get((service, name))

    def set(self, service: str, name: str, value: str) -> None:
        self.items[(service, name)] = value

    def delete(self, service: str, name: str) -> bool:
        return self.items.pop((service, name), None) is not None
