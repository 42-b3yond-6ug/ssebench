class Account:
    """An account of the service. As text, it is its display name."""

    def __init__(self, name: str, api_token: str) -> None:
        self.name = name
        self.api_token = api_token

    def __str__(self) -> str:
        return self.name
