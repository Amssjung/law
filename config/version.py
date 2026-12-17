"""Service identity published by M0. Desktop builds must stay within this range."""

SERVICE_VERSION = "0.1.0"
MIN_CLIENT_VERSION = "0.1.0"
API_VERSION = "v1"


def parse_version(value: str) -> tuple[int, ...] | None:
    parts = value.strip().split(".")
    if not parts or any(not part.isdigit() for part in parts):
        return None
    return tuple(int(part) for part in parts)


def version_at_least(client: str, minimum: str) -> bool:
    parsed_client = parse_version(client)
    parsed_minimum = parse_version(minimum)
    if parsed_client is None or parsed_minimum is None:
        return False
    width = max(len(parsed_client), len(parsed_minimum))
    parsed_client = parsed_client + (0,) * (width - len(parsed_client))
    parsed_minimum = parsed_minimum + (0,) * (width - len(parsed_minimum))
    return parsed_client >= parsed_minimum
