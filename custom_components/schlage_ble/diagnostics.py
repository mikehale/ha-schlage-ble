"""Optional capture of keypad-command replies, with codes and identifiers removed."""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from functools import wraps
from typing import Any

import cbor2
from homeassistant.core import ServiceCall
from homeassistant.exceptions import HomeAssistantError

from .vendor.pyschlage.ble import uweave

CODE_REPLIES: ContextVar[list[dict[str, Any]] | None] = ContextVar(
    "schlage_ble_code_replies", default=None
)


def _scalar(value: Any) -> Any:
    if value is None or type(value) in (int, bool):
        return value
    return "[redacted]"


def _error(value: Any) -> Any:
    if not isinstance(value, dict):
        return "[redacted]"
    return {str(key): _scalar(item) for key, item in value.items()}


def safe_reply(request: dict[str, Any], envelope: Any) -> Any:
    """Keep status and length data; never expose keypad records."""
    if not isinstance(envelope, dict):
        return "[redacted]"
    params = request.get(uweave.PARAMS)
    safe_payload = isinstance(params, dict) and (
        (params.get(0) == uweave.TRAIT_LOCK_CONFIG and params.get(1) in (14, 15))
        or (params.get(0) == uweave.TRAIT_ACCESS_CODE and params.get(1) == 6)
    )
    result: dict[str, Any] = {}
    for key, value in envelope.items():
        name = str(key)
        if key in (uweave.API_ID, uweave.METHOD_ID):
            result[name] = _scalar(value)
        elif key == uweave.ERROR:
            result[name] = _error(value)
        elif key == uweave.RESULT and isinstance(value, dict):
            command: dict[str, Any] = {}
            for command_key, item in value.items():
                if command_key in (uweave.COMMAND_STATE, 5):
                    command[str(command_key)] = _scalar(item)
                elif command_key == uweave.COMMAND_ERROR:
                    command[str(command_key)] = _error(item)
                elif command_key == uweave.RESULT and safe_payload:
                    command[str(command_key)] = _scalar(item)
                else:
                    command[str(command_key)] = "[redacted]"
            result[name] = command
        else:
            result[name] = "[redacted]"
    return result


def capture_replies(fn: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
    """Record decrypted replies for one keypad operation when requested."""

    @wraps(fn)
    async def wrapped(backend: Any, snapshot: Any) -> Any:
        replies = CODE_REPLIES.get()
        if replies is None:
            return await fn(backend, snapshot)
        session = backend._session
        original = session._round_trip

        async def round_trip(cipher: Any, record: bytes) -> bytes:
            start = time.monotonic()
            raw = await original(cipher, record)
            entry: dict[str, Any] = {"seconds": round(time.monotonic() - start, 3)}
            try:
                request = cbor2.loads(record)
                params = request.get(uweave.PARAMS, {})
                entry["trait"] = params.get(0)
                entry["attribute"] = params.get(1)
                entry["reply"] = safe_reply(request, cbor2.loads(raw))
            except Exception:  # noqa: BLE001
                # Diagnostics must never turn a completed write into a failure.
                entry["reply"] = "[unavailable]"
            replies.append(entry)
            return raw

        session._round_trip = round_trip
        try:
            return await fn(backend, snapshot)
        finally:
            del session._round_trip

    return wrapped


def diagnostics_service(
    handler: Callable[[ServiceCall], Awaitable[dict[str, Any]]],
) -> Callable[[ServiceCall], Awaitable[dict[str, Any]]]:
    """Add captured lock replies to a service response or error when requested."""

    @wraps(handler)
    async def wrapped(call: ServiceCall) -> dict[str, Any]:
        if call.data.get("include_replies") is not True:
            return await handler(call)
        replies: list[dict[str, Any]] = []
        token = CODE_REPLIES.set(replies)
        try:
            result = await handler(call)
        except HomeAssistantError as err:
            if replies:
                raise type(err)(f"{err}. Lock replies: {replies}") from None
            raise
        finally:
            CODE_REPLIES.reset(token)
        return {**result, "replies": replies}

    return wrapped
