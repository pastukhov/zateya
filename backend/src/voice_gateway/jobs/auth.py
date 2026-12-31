"""Per-device bearer token mapping for voice turns."""

from __future__ import annotations

import hmac
import json
from collections.abc import Callable, Mapping


def parse_device_tokens(value: str | None) -> dict[str, str]:
    if not value:
        return {}
    try:
        decoded = json.loads(value)
    except json.JSONDecodeError as exc:
        raise ValueError("VOICE_DEVICE_TOKENS must be a JSON object") from exc
    if not isinstance(decoded, dict) or not all(
        isinstance(device, str) and isinstance(token, str) and token
        for device, token in decoded.items()
    ):
        raise ValueError("VOICE_DEVICE_TOKENS must map device IDs to non-empty tokens")
    return decoded


def owns_device(
    device_id: str,
    authorization: str | None,
    device_tokens: Mapping[str, str] | Callable[[str, str], bool],
) -> bool:
    scheme, separator, supplied = (authorization or "").partition(" ")
    if not separator or scheme.lower() != "bearer" or not supplied or not supplied.isascii():
        return False
    if callable(device_tokens):
        return device_tokens(device_id, supplied)
    expected = device_tokens.get(device_id)
    return expected is not None and hmac.compare_digest(supplied.encode(), expected.encode())
