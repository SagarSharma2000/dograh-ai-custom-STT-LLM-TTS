import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from api.services.telephony.providers.vobiz.routes import (
    handle_vobiz_transfer_result,
    handle_vobiz_transfer_xml,
)
from api.services.telephony.transfer_event_protocol import (
    TransferContext,
    TransferEventType,
)
from fastapi import HTTPException
from pipecat.frames.frames import EndFrame
from pipecat.utils.enums import EndTaskReason

from api.services.telephony.providers.vobiz.provider import VobizProvider
from api.services.telephony.providers.vobiz.strategies import VobizConferenceStrategy


class _Response:
    status = 202

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    async def text(self):
        return json.dumps({"request_uuid": "destination-request-uuid"})


class _Session:
    def __init__(self):
        self.post_calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    def post(self, endpoint, *, json, headers):
        self.post_calls.append((endpoint, json, headers))
        return _Response()


@pytest.mark.asyncio
async def test_transfer_call_dials_destination_with_conference_callbacks():
    provider = VobizProvider(
        {
            "auth_id": "MA123",
            "auth_token": "secret",
            "from_numbers": ["+15551230001"],
        }
    )
    session = _Session()

    with (
        patch(
            "api.services.telephony.providers.vobiz.provider.get_backend_endpoints",
            new=AsyncMock(return_value=("https://backend.test", "wss://backend.test")),
        ),
        patch(
            "api.services.telephony.providers.vobiz.provider.aiohttp.ClientSession",
            return_value=session,
        ),
    ):
        result = await provider.transfer_call(
            destination="+15551230002",
            transfer_id="transfer-1",
            conference_name="conference-1",
            timeout=20,
        )

    endpoint, payload, headers = session.post_calls[0]
    assert endpoint == "https://api.vobiz.ai/api/v1/Account/MA123/Call/"
    assert payload == {
        "to": "15551230002",
        "from": "15551230001",
        "answer_url": (
            "https://backend.test/api/v1/telephony/vobiz/transfer-xml/"
            "conference-1/transfer-1"
        ),
        "answer_method": "POST",
        "hangup_url": (
            "https://backend.test/api/v1/telephony/vobiz/transfer-result/transfer-1"
        ),
        "hangup_method": "POST",
        "ring_timeout": 20,
    }
    assert headers["X-Auth-ID"] == "MA123"
    assert headers["X-Auth-Token"] == "secret"
    assert result["call_sid"] == "destination-request-uuid"
    assert provider.supports_transfers() is True


@pytest.mark.asyncio
async def test_transfer_strategy_redirects_original_leg_to_conference():
    session = _Session()
    manager = SimpleNamespace(
        find_transfer_context_for_call=AsyncMock(
            return_value=SimpleNamespace(
                conference_name="conference-1", transfer_id="transfer-1"
            )
        ),
        remove_transfer_context=AsyncMock(),
    )

    with (
        patch(
            "api.services.telephony.providers.vobiz.strategies.get_call_transfer_manager",
            new=AsyncMock(return_value=manager),
        ),
        patch(
            "api.services.telephony.providers.vobiz.strategies.get_backend_endpoints",
            new=AsyncMock(return_value=("https://backend.test", "wss://backend.test")),
        ),
        patch(
            "api.services.telephony.providers.vobiz.strategies.aiohttp.ClientSession",
            return_value=session,
        ),
    ):
        result = await VobizConferenceStrategy().execute_transfer(
            {"call_id": "caller-uuid", "auth_id": "MA123", "auth_token": "secret"}
        )

    assert result is True
    endpoint, payload, headers = session.post_calls[0]
    assert endpoint == "https://api.vobiz.ai/api/v1/Account/MA123/Call/caller-uuid/"
    assert payload == {
        "legs": "aleg",
        "aleg_url": (
            "https://backend.test/api/v1/telephony/vobiz/transfer-xml/"
            "conference-1/transfer-1?leg=aleg"
        ),
        "aleg_method": "POST",
    }
    assert headers["X-Auth-Token"] == "secret"


# ---------------------------------------------------------------------------
# Coverage ported from dograh-vobiz-transfer (written against upstream
# dograh-hq/dograh @ 5f13d59) and adapted to the implementation in this repo:
#   * the transfer leg is selected by the ``?leg=`` query parameter rather than
#     a path segment, so ``handle_vobiz_transfer_xml`` takes three arguments;
#   * the conference XML sets ``endConferenceOnExit`` but not ``stayAlone``;
#   * there is no separate hangup strategy and no serializer subclass here, so
#     the upstream hangup, unexpected-leg and serializer tests are not carried
#     over.
# ---------------------------------------------------------------------------

_UNSET = object()

_ROUTES = "api.services.telephony.providers.vobiz.routes"


class _StubResponse:
    def __init__(self, status: int, body: str):
        self.status = status
        self._body = body

    async def text(self) -> str:
        return self._body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info):
        return False


class _StubSession:
    def __init__(self, response: _StubResponse):
        self._response = response
        self.post_calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info):
        return False

    def post(self, endpoint, *, json, headers):
        self.post_calls.append((endpoint, json, headers))
        return self._response


def _stub_provider() -> VobizProvider:
    return VobizProvider(
        {
            "auth_id": "MA123",
            "auth_token": "secret",
            "from_numbers": ["+15551230001"],
        }
    )


def _transfer_context() -> TransferContext:
    return TransferContext(
        transfer_id="transfer-1",
        call_sid="destination-call-uuid",
        target_number="+15551230003",
        tool_uuid="tool-1",
        original_call_sid="original-call-uuid",
        conference_name="transfer-original-call-uuid",
        initiated_at=0,
        workflow_run_id=123,
    )


def _fake_request(leg: str | None = None):
    return SimpleNamespace(
        url="https://backend.test/api/v1/telephony/vobiz/transfer-xml/x/transfer-1",
        headers={},
        query_params={"leg": leg} if leg else {},
    )


def _stub_manager(context, claim_result: bool = True):
    return SimpleNamespace(
        get_transfer_context=AsyncMock(return_value=context),
        store_transfer_context=AsyncMock(),
        claim_transfer_step=AsyncMock(return_value=claim_result),
        publish_transfer_event=AsyncMock(),
        remove_transfer_context=AsyncMock(),
    )


def _patches(manager, callback, verify_error=None):
    verify = AsyncMock(side_effect=verify_error) if verify_error else AsyncMock()
    return (
        patch(
            f"{_ROUTES}.get_call_transfer_manager", new=AsyncMock(return_value=manager)
        ),
        patch(
            f"{_ROUTES}.parse_webhook_request",
            new=AsyncMock(return_value=(callback, b"")),
        ),
        patch(
            f"{_ROUTES}.db_client",
            new=SimpleNamespace(
                get_workflow_run_by_id=AsyncMock(
                    return_value=SimpleNamespace(workflow_id=1, organization_id=1)
                ),
                get_workflow_by_id=AsyncMock(
                    return_value=SimpleNamespace(organization_id=1)
                ),
            ),
        ),
        patch(
            f"{_ROUTES}.get_telephony_provider_for_run",
            new=AsyncMock(return_value=SimpleNamespace()),
        ),
        patch(f"{_ROUTES}._verify_vobiz_callback", new=verify),
    )


async def _invoke_transfer_xml(
    leg: str | None = None,
    *,
    conference_name: str = "transfer-original-call-uuid",
    context=_UNSET,
    claim_result: bool = True,
    verify_error=None,
):
    if context is _UNSET:
        context = _transfer_context()
    manager = _stub_manager(context, claim_result)
    callback = {"Event": "StartApp", "CallUUID": "destination-call-uuid"}
    p1, p2, p3, p4, p5 = _patches(manager, callback, verify_error)
    with p1, p2, p3, p4, p5:
        response = await handle_vobiz_transfer_xml(
            conference_name, "transfer-1", _fake_request(leg)
        )
    return response, manager


async def _invoke_transfer_result(
    callback,
    *,
    context=_UNSET,
    claim_result: bool = True,
    verify_error=None,
):
    if context is _UNSET:
        context = _transfer_context()
    manager = _stub_manager(context, claim_result)
    p1, p2, p3, p4, p5 = _patches(manager, callback, verify_error)
    with p1, p2, p3, p4, p5:
        response = await handle_vobiz_transfer_result("transfer-1", _fake_request())
    return response, manager


# --------------------------------------------------------------------------
# Provider error paths
# --------------------------------------------------------------------------


def test_supports_transfers_is_true():
    assert _stub_provider().supports_transfers() is True


@pytest.mark.asyncio
async def test_transfer_call_raises_on_api_error():
    session = _StubSession(_StubResponse(400, "bad request"))

    with (
        patch(
            "api.services.telephony.providers.vobiz.provider.get_backend_endpoints",
            new=AsyncMock(return_value=("https://backend.test", "wss://backend.test")),
        ),
        patch(
            "api.services.telephony.providers.vobiz.provider.aiohttp.ClientSession",
            return_value=session,
        ),
        pytest.raises(RuntimeError, match="400"),
    ):
        await _stub_provider().transfer_call(
            destination="+15551230003",
            transfer_id="transfer-1",
            conference_name="transfer-original-call-uuid",
        )


@pytest.mark.asyncio
async def test_transfer_call_raises_without_call_identifier():
    session = _StubSession(_StubResponse(201, '{"status": "queued"}'))

    with (
        patch(
            "api.services.telephony.providers.vobiz.provider.get_backend_endpoints",
            new=AsyncMock(return_value=("https://backend.test", "wss://backend.test")),
        ),
        patch(
            "api.services.telephony.providers.vobiz.provider.aiohttp.ClientSession",
            return_value=session,
        ),
        pytest.raises(RuntimeError, match="call identifier"),
    ):
        await _stub_provider().transfer_call(
            destination="+15551230003",
            transfer_id="transfer-1",
            conference_name="transfer-original-call-uuid",
        )


# --------------------------------------------------------------------------
# transfer-xml route
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_transfer_xml_destination_leg_publishes_destination_answered():
    response, manager = await _invoke_transfer_xml()

    assert b"<Conference" in response.body
    assert b"transfer-original-call-uuid" in response.body
    manager.publish_transfer_event.assert_awaited_once()
    event = manager.publish_transfer_event.await_args.args[0]
    assert event.type == TransferEventType.DESTINATION_ANSWERED
    assert event.transfer_call_sid == "destination-call-uuid"


@pytest.mark.asyncio
async def test_transfer_xml_original_leg_does_not_publish():
    response, manager = await _invoke_transfer_xml("aleg")

    assert b"<Conference" in response.body
    manager.publish_transfer_event.assert_not_awaited()


@pytest.mark.asyncio
async def test_transfer_xml_unknown_transfer_returns_hangup():
    response, manager = await _invoke_transfer_xml(context=None)

    assert b"<Hangup" in response.body
    manager.publish_transfer_event.assert_not_awaited()


@pytest.mark.asyncio
async def test_transfer_xml_conference_mismatch_returns_hangup():
    response, manager = await _invoke_transfer_xml(conference_name="some-other-room")

    assert b"<Hangup" in response.body
    manager.publish_transfer_event.assert_not_awaited()


@pytest.mark.asyncio
async def test_transfer_xml_does_not_republish_answer():
    response, manager = await _invoke_transfer_xml(claim_result=False)

    assert b"<Conference" in response.body
    manager.publish_transfer_event.assert_not_awaited()


@pytest.mark.asyncio
async def test_transfer_xml_rejects_invalid_signature():
    response, manager = await _invoke_transfer_xml(
        verify_error=HTTPException(status_code=403, detail="bad signature")
    )

    assert b"<Hangup" in response.body
    manager.publish_transfer_event.assert_not_awaited()


# --------------------------------------------------------------------------
# transfer-result route
# --------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("form_data", "expected_reason"),
    [
        ({"HangupCause": "USER_BUSY"}, "busy"),
        ({"HangupCause": "BUSY"}, "busy"),
        ({"HangupCause": "NO_ANSWER"}, "no_answer"),
        ({"HangupCause": "NETWORK_FAILURE"}, "call_failed"),
    ],
)
async def test_transfer_result_publishes_terminal_failure(form_data, expected_reason):
    response, manager = await _invoke_transfer_result(form_data)

    assert response == {"status": "success"}
    manager.publish_transfer_event.assert_awaited_once()
    event = manager.publish_transfer_event.await_args.args[0]
    assert event.type == TransferEventType.TRANSFER_FAILED
    assert event.reason == expected_reason
    manager.remove_transfer_context.assert_awaited_once_with("transfer-1")


@pytest.mark.asyncio
async def test_transfer_result_completed_call_cleans_up_without_failure():
    response, manager = await _invoke_transfer_result(
        {"HangupCause": "NORMAL_CLEARING"}
    )

    assert response == {"status": "success"}
    manager.publish_transfer_event.assert_not_awaited()
    manager.remove_transfer_context.assert_awaited_once_with("transfer-1")


@pytest.mark.asyncio
async def test_transfer_result_without_cause_is_pending():
    response, manager = await _invoke_transfer_result({})

    assert response == {"status": "pending"}
    manager.publish_transfer_event.assert_not_awaited()
    manager.remove_transfer_context.assert_not_awaited()


@pytest.mark.asyncio
async def test_transfer_result_unknown_transfer_is_rejected():
    response, manager = await _invoke_transfer_result({}, context=None)

    assert response == {"status": "ignored", "reason": "invalid_transfer_id"}
    manager.publish_transfer_event.assert_not_awaited()


@pytest.mark.asyncio
async def test_transfer_result_invalid_signature_is_rejected():
    response, manager = await _invoke_transfer_result(
        {"HangupCause": "USER_BUSY"},
        verify_error=HTTPException(status_code=403, detail="bad signature"),
    )

    assert response == {"status": "error", "reason": "invalid_signature"}
    manager.publish_transfer_event.assert_not_awaited()


# --------------------------------------------------------------------------
# Conference strategy
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_conference_strategy_fails_without_transfer_context():
    manager = SimpleNamespace(
        find_transfer_context_for_call=AsyncMock(return_value=None),
        remove_transfer_context=AsyncMock(),
    )

    with patch(
        "api.services.telephony.providers.vobiz.strategies.get_call_transfer_manager",
        new=AsyncMock(return_value=manager),
    ):
        result = await VobizConferenceStrategy().execute_transfer(
            {"call_id": "caller-uuid", "auth_id": "MA123", "auth_token": "secret"}
        )

    assert result is False
    manager.remove_transfer_context.assert_not_awaited()


@pytest.mark.asyncio
async def test_conference_strategy_fails_without_credentials():
    manager = SimpleNamespace(
        find_transfer_context_for_call=AsyncMock(return_value=None),
        remove_transfer_context=AsyncMock(),
    )

    with patch(
        "api.services.telephony.providers.vobiz.strategies.get_call_transfer_manager",
        new=AsyncMock(return_value=manager),
    ):
        result = await VobizConferenceStrategy().execute_transfer(
            {"call_id": "caller-uuid", "auth_id": None, "auth_token": None}
        )

    assert result is False


# --------------------------------------------------------------------------
# Serializer teardown
# --------------------------------------------------------------------------


def _serializer(strategy):
    from api.services.telephony.providers.vobiz.serializers import VobizFrameSerializer

    return VobizFrameSerializer(
        stream_id="stream-1",
        call_id="caller-uuid",
        auth_id="MA123",
        auth_token="secret",
        transfer_strategy=strategy,
    )


@pytest.mark.asyncio
async def test_serializer_leaves_call_alive_after_successful_transfer():
    strategy = SimpleNamespace(execute_transfer=AsyncMock(return_value=True))
    serializer = _serializer(strategy)
    parent = AsyncMock(return_value=None)

    with patch("pipecat.serializers.vobiz.VobizFrameSerializer.serialize", new=parent):
        result = await serializer.serialize(
            EndFrame(reason=EndTaskReason.TRANSFER_CALL)
        )

    assert result is None
    strategy.execute_transfer.assert_awaited_once()
    parent.assert_not_awaited()


@pytest.mark.asyncio
async def test_serializer_hangs_up_when_transfer_redirect_fails():
    strategy = SimpleNamespace(execute_transfer=AsyncMock(return_value=False))
    serializer = _serializer(strategy)
    parent = AsyncMock(return_value=None)

    with patch("pipecat.serializers.vobiz.VobizFrameSerializer.serialize", new=parent):
        result = await serializer.serialize(
            EndFrame(reason=EndTaskReason.TRANSFER_CALL)
        )

    assert result is None
    strategy.execute_transfer.assert_awaited_once()
    parent.assert_awaited_once()


@pytest.mark.asyncio
async def test_serializer_ignores_transfer_reason_on_ordinary_hangup():
    strategy = SimpleNamespace(execute_transfer=AsyncMock(return_value=True))
    serializer = _serializer(strategy)
    parent = AsyncMock(return_value=None)

    with patch("pipecat.serializers.vobiz.VobizFrameSerializer.serialize", new=parent):
        await serializer.serialize(EndFrame(reason=EndTaskReason.USER_HANGUP))

    strategy.execute_transfer.assert_not_awaited()
    parent.assert_awaited_once()
