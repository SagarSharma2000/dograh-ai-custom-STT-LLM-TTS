import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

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
