import json
from types import SimpleNamespace
from unittest.mock import patch

from api.services.telephony.providers.voicelink import diagnostics


def test_capture_is_disabled_by_default(monkeypatch):
    monkeypatch.delenv("VOICELINK_CAPTURE", raising=False)

    with patch.object(diagnostics.logger, "warning") as warning:
        diagnostics.capture_inbound_run_body('{"token":"secret-token"}')

    warning.assert_not_called()


def test_capture_inbound_run_body_redacts_and_truncates_values(monkeypatch):
    monkeypatch.setenv("VOICELINK_CAPTURE", "1")
    body = json.dumps(
        {
            "call": {"id": "call-1"},
            "token": "secret-token",
            "nested": {"password": "secret-password"},
            "long_value": "x" * 50,
            "long_number": int("9" * 50),
        }
    )

    with patch.object(diagnostics.logger, "warning") as warning:
        diagnostics.capture_inbound_run_body(body)

    _, captured_body = warning.call_args.args
    assert "secret-token" not in captured_body
    assert "secret-password" not in captured_body
    assert '"long_value": "' + "x" * 37 + '..."' in captured_body
    assert '"long_number": "' + "9" * 37 + '..."' in captured_body


def test_capture_ws_attempt_logs_path_query_and_close_code(monkeypatch):
    monkeypatch.setenv("VOICELINK_CAPTURE", "1")
    diagnostics._sessions.clear()
    websocket = SimpleNamespace(
        state=SimpleNamespace(),
        url=SimpleNamespace(
            path="/api/v1/telephony/ws/7/11/123/" + "a" * 64,
            query="token=secret-token&trace=1",
        ),
        headers={},
    )

    with patch.object(diagnostics.logger, "warning") as warning:
        session_id = diagnostics.capture_ws_attempt(websocket)
        diagnostics.capture_ws_close(session_id, code=1000, reason="finished")

    assert getattr(websocket.state, "voicelink_capture_session_id") == session_id
    attempt_args = warning.call_args_list[0].args
    assert "[REDACTED]" in attempt_args[1]
    assert attempt_args[2]["token"] == "[REDACTED]"
    assert warning.call_args_list[-1].args[1:] == (1000,)
