"""Vobiz call-control actions invoked when the media pipeline ends."""

from typing import Any

import aiohttp
from loguru import logger
from pipecat.serializers.call_strategies import TransferStrategy

from api.services.telephony.call_transfer_manager import get_call_transfer_manager
from api.utils.common import get_backend_endpoints


class VobizConferenceStrategy(TransferStrategy):
    """Redirect the original Vobiz leg into its answered transfer conference."""

    async def execute_transfer(self, context: dict[str, Any]) -> bool:
        call_uuid = context["call_id"]
        auth_id = context["auth_id"]
        auth_token = context["auth_token"]
        if not call_uuid or not auth_id or not auth_token:
            logger.error("[Vobiz Transfer] Missing call ID or credentials")
            return False

        manager = await get_call_transfer_manager()
        transfer = await manager.find_transfer_context_for_call(call_uuid)
        if not transfer:
            logger.error(
                "[Vobiz Transfer] No active transfer context for call {}", call_uuid
            )
            return False

        backend_endpoint, _ = await get_backend_endpoints()
        conference_url = (
            f"{backend_endpoint}/api/v1/telephony/vobiz/transfer-xml/"
            f"{transfer.conference_name}/{transfer.transfer_id}?leg=aleg"
        )
        endpoint = f"https://api.vobiz.ai/api/v1/Account/{auth_id}/Call/{call_uuid}/"
        payload = {
            "legs": "aleg",
            "aleg_url": conference_url,
            "aleg_method": "POST",
        }
        headers = {
            "X-Auth-ID": auth_id,
            "X-Auth-Token": auth_token,
            "Content-Type": "application/json",
        }

        try:
            async with aiohttp.ClientSession() as session:
                async with session.post(
                    endpoint, json=payload, headers=headers
                ) as response:
                    if response.status not in (200, 201, 202):
                        logger.error(
                            "[Vobiz Transfer] Caller redirect failed: HTTP {}",
                            response.status,
                        )
                        await manager.remove_transfer_context(transfer.transfer_id)
                        return False
        except aiohttp.ClientError as exc:
            logger.error(
                "[Vobiz Transfer] Caller redirect failed: {}", type(exc).__name__
            )
            await manager.remove_transfer_context(transfer.transfer_id)
            return False

        logger.info(
            "[Vobiz Transfer] Redirected caller into conference {}",
            transfer.conference_name,
        )
        return True
