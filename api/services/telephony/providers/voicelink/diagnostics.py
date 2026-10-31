"""Opt-in, redacted diagnostics for investigating VoiceLink media traffic."""

import json
import os
import re
import uuid
from collections.abc import Mapping
from urllib.parse import parse_qsl

from loguru import logger

_REDACTED = "[REDACTED]"
_MAX_CAPTURED_VALUE_CHARS = 40
_SENSITIVE_NAME = re.compile(
    r"(?:auth(?:entication)?|cookie|password|secret|token|api[_-]?key|"
    r"bearer|credential|signature|session|jwt)",
    re.IGNORECASE,
)
_QUERY_TOKEN_SEGMENT = re.compile(r"/[0-9a-f]{64}(?=/|$)", re.IGNORECASE)

_sessions: set[str] = set()


def enabled() -> bool:
    """Whether temporary capture logging is explicitly enabled at runtime."""
    return os.getenv("VOICELINK_CAPTURE", "").strip() == "1"


def _redact(value):
    if isinstance(value, Mapping):
        return {
            str(key): _REDACTED if _SENSITIVE_NAME.search(str(key)) else _redact(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact(item) for item in value]
    if isinstance(value, str) and value[:1] in {"{", "["}:
        try:
            return json.dumps(_redact(json.loads(value)), ensure_ascii=False)
        except json.JSONDecodeError:
            pass
    return value


def redact_query(query: str) -> dict[str, str]:
    """Parse and redact query values; never write capability tokens to logs."""
    return {
        key: _REDACTED if _SENSITIVE_NAME.search(key) else value
        for key, value in parse_qsl(query, keep_blank_values=True)
    }


def redact_path(path: str) -> str:
    """Mask the optional 64-hex-character media capability path segment."""
    return _QUERY_TOKEN_SEGMENT.sub(f"/{_REDACTED}", path)


def redact_body(body: str | bytes) -> str:
    """Redact JSON request bodies, with a safe fallback for non-JSON text."""
    if isinstance(body, bytes):
        body = body.decode("utf-8", errors="replace")
    try:
        return json.dumps(_redact(json.loads(body)), ensure_ascii=False)
    except (TypeError, json.JSONDecodeError):
        return re.sub(
            r"(?i)(auth(?:entication)?|cookie|password|secret|token|api[_-]?key|"
            r"bearer|credential|signature|session|jwt)"
            r"(=|:)([^&\s,]+)",
            rf"\1\2{_REDACTED}",
            body,
        )


def _redact_and_truncate_json_value(value):
    if isinstance(value, Mapping):
        return {
            str(key): (
                _REDACTED
                if _SENSITIVE_NAME.search(str(key))
                else _redact_and_truncate_json_value(item)
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact_and_truncate_json_value(item) for item in value]
    if isinstance(value, (str, int, float)):
        rendered = str(value)
        if len(rendered) > _MAX_CAPTURED_VALUE_CHARS:
            return rendered[: _MAX_CAPTURED_VALUE_CHARS - 3] + "..."
        return value
    if not isinstance(value, (str, int, float, bool)) and value is not None:
        rendered = str(value)
        return (
            rendered[: _MAX_CAPTURED_VALUE_CHARS - 3] + "..."
            if len(rendered) > _MAX_CAPTURED_VALUE_CHARS
            else rendered
        )
    return value


def capture_inbound_run_body(body: str | bytes) -> None:
    """Log the VoiceLink inbound JSON body with safe, short values only."""
    if not enabled():
        return
    if isinstance(body, bytes):
        body = body.decode("utf-8", errors="replace")
    try:
        rendered = json.dumps(
            _redact_and_truncate_json_value(json.loads(body)), ensure_ascii=False
        )
    except (TypeError, json.JSONDecodeError):
        rendered = redact_body(body)[:_MAX_CAPTURED_VALUE_CHARS]
    logger.warning(
        "VoiceLink capture inbound /run body={}",
        rendered,
    )


def capture_ws_attempt(websocket) -> str | None:
    """Record a WS upgrade attempt before provider/run validation can reject it."""
    if not enabled():
        return None
    session_id = uuid.uuid4().hex
    _sessions.add(session_id)
    websocket.state.voicelink_capture_session_id = session_id
    logger.warning(
        "VoiceLink capture WS attempt path={} query={}",
        redact_path(websocket.url.path),
        redact_query(websocket.url.query),
    )
    return session_id


def capture_ws_close(
    session_id: str | None, *, code: int | None, reason: str | None
) -> None:
    """Log the observed close outcome and free the per-connection counter."""
    if not session_id:
        return
    was_active = session_id in _sessions
    _sessions.discard(session_id)
    if was_active and enabled():
        logger.warning("VoiceLink capture WS close code={}", code)


def capture_session_id(websocket) -> str | None:
    """Return the session established at the route boundary, if capture is on."""
    return getattr(
        getattr(websocket, "state", None), "voicelink_capture_session_id", None
    )
