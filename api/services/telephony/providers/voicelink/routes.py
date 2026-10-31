"""VoiceLink telephony routes (call-event webhooks).

Mounted under ``/api/v1/telephony`` by ``api.routes.telephony`` via the
provider registry — see ProviderSpec.router.
"""

import asyncio
import json
from datetime import UTC, datetime

import redis.asyncio as aioredis
from fastapi import (
    APIRouter,
    HTTPException,
    Request,
    Response,
    WebSocket,
    WebSocketDisconnect,
)
from loguru import logger
from pipecat.utils.run_context import set_current_run_id

from api.constants import REDIS_URL
from api.db import db_client
from api.enums import TelephonyCallStatus, WorkflowRunState
from api.services.call_concurrency import (
    CallConcurrencyLimitError,
    WorkflowRunSlotAlreadyBoundError,
    call_concurrency,
)
from api.services.quota_service import authorize_workflow_run_start
from api.services.telephony import ws_auth
from api.services.telephony.factory import get_telephony_provider_for_run
from api.services.telephony.providers.voicelink.diagnostics import (
    capture_session_id,
    capture_ws_attempt,
    capture_ws_close,
    redact_body,
)
from api.services.telephony.providers.voicelink.provider import transferable_call
from api.services.telephony.status_processor import (
    StatusCallbackRequest,
    _process_status_update,
)
from api.services.workflow_run_failure import mark_workflow_run_failed

router = APIRouter()

_TERMINAL_STATUSES = frozenset(
    {
        TelephonyCallStatus.COMPLETED,
        TelephonyCallStatus.FAILED,
        TelephonyCallStatus.BUSY,
        TelephonyCallStatus.NO_ANSWER,
        TelephonyCallStatus.CANCELED,
        TelephonyCallStatus.ERROR,
    }
)
_TERMINAL_CLAIM_TTL_SECS = 24 * 60 * 60
_INBOUND_PENDING_TTL_SECS = 30
_INBOUND_ANSWER_TTL_SECS = 20 * 60
_INBOUND_ANSWER_WAIT_SECS = 5
_INBOUND_WS_CONNECT_TIMEOUT_SECS = 30

_redis: aioredis.Redis | None = None
_inbound_connection_watchdogs: set[asyncio.Task] = set()


async def _get_redis() -> aioredis.Redis:
    global _redis
    if _redis is None:
        _redis = aioredis.from_url(REDIS_URL, decode_responses=True)
    return _redis


def _inbound_answer_key(call_id: str) -> str:
    return f"voicelink:inbound-answer:{call_id}"


def _answer_from_cached_value(value: str) -> Response | None:
    try:
        payload = json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return None
    if payload.get("state") != "answered" or not isinstance(payload.get("body"), str):
        return None
    return Response(content=payload["body"], media_type="application/json")


async def claim_inbound_answer(call_id: str) -> tuple[bool, Response | None]:
    """Atomically elect one owner for a VoiceLink inbound call answer.

    The winner creates the workflow run. Concurrent retries wait briefly for
    its cached answer, then return that exact body (including the original
    websocket and lifecycle-webhook URLs) without consuming another slot.
    """
    if not call_id:
        return True, None
    try:
        redis = await _get_redis()
        key = _inbound_answer_key(call_id)
        claimed = await redis.set(
            key,
            json.dumps({"state": "pending"}),
            ex=_INBOUND_PENDING_TTL_SECS,
            nx=True,
        )
        if claimed:
            return True, None

        for _ in range(int(_INBOUND_ANSWER_WAIT_SECS / 0.05)):
            cached = _answer_from_cached_value(await redis.get(key))
            if cached is not None:
                return False, cached
            await asyncio.sleep(0.05)
        logger.warning("VoiceLink duplicate inbound webhook timed out awaiting answer")
        return False, None
    except Exception as e:
        # Preserve the existing availability behavior if Redis is unavailable.
        # Slot acquisition will still enforce its own Redis-backed limit.
        logger.warning(f"VoiceLink inbound idempotency unavailable: {e}")
        return True, None


async def store_inbound_answer(call_id: str, answer: Response) -> None:
    """Cache the exact successful answer for later VoiceLink webhook retries."""
    if not call_id:
        return
    try:
        await (await _get_redis()).set(
            _inbound_answer_key(call_id),
            json.dumps(
                {
                    "state": "answered",
                    "body": answer.body.decode("utf-8"),
                }
            ),
            ex=_INBOUND_ANSWER_TTL_SECS,
        )
    except Exception as e:
        logger.warning(f"Could not cache VoiceLink inbound answer: {e}")


async def discard_pending_inbound_answer(call_id: str) -> None:
    """Let a retry take ownership when the elected request could not start."""
    if not call_id:
        return
    try:
        redis = await _get_redis()
        key = _inbound_answer_key(call_id)
        cached = await redis.get(key)
        if cached:
            try:
                if json.loads(cached).get("state") == "pending":
                    await redis.delete(key)
            except json.JSONDecodeError:
                await redis.delete(key)
    except Exception as e:
        logger.warning(f"Could not clear pending VoiceLink inbound answer: {e}")


async def _fail_unconnected_inbound_run(workflow_run_id: int) -> None:
    await asyncio.sleep(_INBOUND_WS_CONNECT_TIMEOUT_SECS)
    try:
        workflow_run = await db_client.get_workflow_run_by_id(workflow_run_id)
        if (
            workflow_run
            and getattr(workflow_run, "state", None)
            == WorkflowRunState.INITIALIZED.value
            and not getattr(workflow_run, "is_completed", False)
        ):
            logger.warning(
                f"[run {workflow_run_id}] VoiceLink media websocket did not connect "
                f"within {_INBOUND_WS_CONNECT_TIMEOUT_SECS}s; releasing slot"
            )
            await mark_workflow_run_failed(
                workflow_run_id,
                "VoiceLink media websocket did not connect after inbound answer",
            )
            await call_concurrency.release_workflow_run_slot(workflow_run_id)
    except Exception as e:
        logger.warning(
            f"[run {workflow_run_id}] VoiceLink inbound websocket timeout cleanup failed: {e}"
        )


def schedule_inbound_connection_timeout(workflow_run_id: int) -> None:
    """Start the bounded wait for VoiceLink to connect its answered media WS."""
    task = asyncio.create_task(_fail_unconnected_inbound_run(workflow_run_id))
    _inbound_connection_watchdogs.add(task)
    task.add_done_callback(_inbound_connection_watchdogs.discard)


async def _claim_terminal_event(workflow_run_id: int) -> bool:
    """True for the first terminal event of a run, False for later ones.

    VoiceLink sends two or three terminal events per call (``call.failed``,
    ``call.ended``, ``call.completed``), often concurrently. Processing each one
    would publish duplicate campaign retries and double-count the call in the
    circuit breaker. Fails open: if Redis is down every event is processed, as
    before.
    """
    try:
        redis = await _get_redis()
        return bool(
            await redis.set(
                f"voicelink:terminal:{workflow_run_id}",
                "1",
                ex=_TERMINAL_CLAIM_TTL_SECS,
                nx=True,
            )
        )
    except Exception as e:
        logger.warning(
            f"[run {workflow_run_id}] Could not claim VoiceLink terminal event: {e}"
        )
        return True


async def _log_duplicate_terminal_event(
    workflow_run, workflow_run_id: int, parsed_data: dict
) -> None:
    """Keep the raw callback in the run's logs without acting on it again."""
    callbacks = (workflow_run.logs or {}).get("telephony_status_callbacks", [])
    callbacks.append(
        {
            "status": parsed_data["status"],
            "timestamp": datetime.now(UTC).isoformat(),
            "call_id": parsed_data["call_id"],
            "duration": parsed_data.get("duration"),
            "duplicate": True,
            **parsed_data.get("extra", {}),
        }
    )
    await db_client.update_workflow_run(
        run_id=workflow_run_id, logs={"telephony_status_callbacks": callbacks}
    )


@router.post("/voicelink/events/{workflow_run_id}")
async def handle_voicelink_events(
    request: Request,
    workflow_run_id: int,
):
    """Handle VoiceLink call-event webhooks.

    VoiceLink POSTs nested camelCase JSON for every call lifecycle event
    (call.initiated, call.ringing, call.answered, call.completed,
    call.ended, call.failed) to the ``webhook_url`` passed in ``add_lead``.
    VoiceLink expects a 200 for valid events — webhooks are unsigned, so
    no signature verification is possible.
    """
    set_current_run_id(workflow_run_id)

    # VoiceLink does not sign event payloads. When Dograh's telephony
    # capability secret is enabled, authenticate this callback before the
    # database lookup so sequential run ids cannot be probed.
    if ws_auth.token_configured():
        presented = request.query_params.get("token")
        if not ws_auth.verify_events_token(workflow_run_id, presented):
            logger.warning(
                f"[run {workflow_run_id}] VoiceLink events request rejected: "
                f"missing or invalid capability token "
                f"(token_present={presented is not None})"
            )
            raise HTTPException(status_code=404, detail="Workflow run not found")

    try:
        raw_body = await request.body()
        event_data = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        logger.warning(
            f"[run {workflow_run_id}] VoiceLink event body is not valid JSON: {e}"
        )
        return {"status": "error", "reason": "invalid_json"}

    event_type = event_data.get("event", "")
    logger.info(f"[run {workflow_run_id}] Received VoiceLink event: event={event_type}")
    logger.debug(
        f"[run {workflow_run_id}] VoiceLink event body: {redact_body(raw_body)}"
    )

    workflow_run = await db_client.get_workflow_run_by_id(workflow_run_id)
    if not workflow_run:
        logger.warning(
            f"[run {workflow_run_id}] Workflow run not found for VoiceLink event"
        )
        return {"status": "ignored", "reason": "workflow_run_not_found"}

    workflow = await db_client.get_workflow_by_id(workflow_run.workflow_id)
    if not workflow:
        logger.warning(f"[run {workflow_run_id}] Workflow not found")
        return {"status": "ignored", "reason": "workflow_not_found"}

    provider = await get_telephony_provider_for_run(
        workflow_run, workflow.organization_id
    )

    # Parse the nested event into the generic format
    parsed_data = provider.parse_status_callback(event_data)

    logger.debug(
        f"[run {workflow_run_id}] Parsed VoiceLink event: "
        f"call_id={parsed_data['call_id']}, status={parsed_data['status']}"
    )

    status = TelephonyCallStatus.from_raw(parsed_data["status"])
    if status in _TERMINAL_STATUSES:
        if not await _claim_terminal_event(workflow_run_id):
            logger.info(
                f"[run {workflow_run_id}] Duplicate VoiceLink terminal event "
                f"{event_type}; logged only"
            )
            await _log_duplicate_terminal_event(
                workflow_run, workflow_run_id, parsed_data
            )
            return {"status": "success"}

        # An answered call whose run never left INITIALIZED had no media
        # stream: the caller heard silence and no agent ran. Recording it as
        # "completed" leaves it with no disposition and skips the post-call
        # webhook, so record it as a failed call instead.
        if (
            status == TelephonyCallStatus.COMPLETED
            and getattr(workflow_run, "state", None)
            == WorkflowRunState.INITIALIZED.value
        ):
            logger.warning(
                f"[run {workflow_run_id}] VoiceLink call was answered but the "
                "media stream never connected; recording it as failed"
            )
            parsed_data["status"] = TelephonyCallStatus.FAILED.value

    status_update = StatusCallbackRequest(
        call_id=parsed_data["call_id"],
        status=parsed_data["status"],
        from_number=parsed_data.get("from_number"),
        to_number=parsed_data.get("to_number"),
        direction=parsed_data.get("direction"),
        duration=parsed_data.get("duration"),
        extra=parsed_data.get("extra", {}),
    )

    if status in _TERMINAL_STATUSES:
        try:
            await _process_status_update(workflow_run_id, status_update)
        finally:
            # Status processing persists the terminal run state; the VoiceLink
            # route owns the matching inbound reservation, so release it even
            # if unrelated status bookkeeping fails.
            await call_concurrency.release_workflow_run_slot(workflow_run_id)
    else:
        await _process_status_update(workflow_run_id, status_update)

    logger.info(
        f"[run {workflow_run_id}] VoiceLink event {event_type} processed successfully"
    )

    return {"status": "success"}


@router.websocket("/ws")
async def voicelink_inbound_ws(websocket: WebSocket) -> None:
    """VoiceLink WS-only INBOUND entrypoint.

    VoiceLink uses ONE media WebSocket for both directions. Outbound calls
    connect to ``/ws/{workflow_id}/{organization_id}/{workflow_run_id}`` (the
    run is pre-created by add_lead; the middle segment is the tenant, not a
    user id — see ``ws_auth.build_media_ws_url``) via the shared dispatcher,
    which routes to ``VoiceLinkProvider.handle_websocket``. INBOUND calls
    connect here instead, to the bare bot URL (``/api/v1/telephony/ws``) with
    NO run id at all, so this handler reads the ``start`` event, routes by the
    called DID, creates the run itself, and runs the pipeline directly.

    NOTE: the exact location of the called/caller number in VoiceLink's inbound
    ``start`` event is unconfirmed upstream — the full start frame is logged so
    a real inbound call reveals it; the extraction below tries the common
    locations. Adjust `pick(...)` keys once a real frame is captured.
    """
    # Lazy imports: this module is imported BY api.routes.telephony, so importing
    # its helpers at module load would be circular.
    from api.enums import WorkflowRunState
    from api.routes.telephony import _create_inbound_workflow_run
    from api.services.pipecat.run_pipeline import run_pipeline_telephony
    from api.services.telephony.base import NormalizedInboundData
    from api.utils.telephony_address import normalize_telephony_address

    await websocket.accept()
    capture_ws_attempt(websocket)
    capture_id = capture_session_id(websocket)
    workflow_run_id: int | None = None
    try:
        first_raw = await websocket.receive_text()
        first_msg = json.loads(first_raw)
        if first_msg.get("event") == "connected":
            start_raw = await websocket.receive_text()
            start_msg = json.loads(start_raw)
        else:
            start_msg = first_msg
        if start_msg.get("event") != "start":
            logger.error(
                f"VoiceLink INBOUND: expected 'start', got "
                f"{start_msg.get('event')!r}: {json.dumps(start_msg)}"
            )
            capture_ws_close(capture_id, code=4400, reason="Expected start event")
            await websocket.close(code=4400, reason="Expected start event")
            return

        # Capture the real inbound frame so the DID location can be confirmed.
        logger.info(
            f"VoiceLink INBOUND start frame (raw): "
            f"{redact_body(json.dumps(start_msg))}"
        )

        start_data = start_msg.get("start", {}) or {}
        cp = (
            start_data.get("custom_parameters")
            or start_data.get("customParameters")
            or {}
        )
        # Outbound start frames encode custom parameters as JSON. VoiceLink's
        # inbound field names are not yet documented, but accepting that shape
        # here lets a portal configuration place the called/caller values there
        # without turning the string into a dead end for ``pick`` below.
        if isinstance(cp, str):
            try:
                cp = json.loads(cp)
            except json.JSONDecodeError:
                cp = {}

        def pick(*keys):
            for src in (start_data, cp, start_msg):
                if isinstance(src, dict):
                    for k in keys:
                        v = src.get(k)
                        if v:
                            return v
            return ""

        to_raw = pick("to", "to_number", "called", "called_number", "did", "to_did")
        from_raw = pick("from", "from_number", "caller", "caller_number")
        stream_sid = pick("stream_sid", "streamSid")
        call_sid = pick("call_sid", "callSid")
        logger.info(
            f"VoiceLink INBOUND parsed: to={to_raw!r} from={from_raw!r} "
            f"stream_sid={stream_sid!r} call_sid={call_sid!r}"
        )

        if not to_raw:
            logger.error(
                "VoiceLink INBOUND: no called DID found in start frame — cannot "
                f"route. Frame: {redact_body(json.dumps(start_msg))}"
            )
            capture_ws_close(capture_id, code=4400, reason="No DID in start event")
            await websocket.close(code=4400, reason="No DID in start event")
            return

        to_norm = normalize_telephony_address(to_raw, country_hint="IN").canonical
        from_norm = (
            normalize_telephony_address(from_raw, country_hint="IN").canonical
            if from_raw
            else ""
        )

        # Route by the called DID alone. VoiceLink's inbound start frame carries
        # NO reseller/account id, so the account-keyed lookup
        # (find_inbound_route_by_account) can't be used — its empty account_id
        # trips an early `return None` guard. The DID is the authorization
        # boundary; it is globally unique in telephony_phone_numbers. This inline
        # join avoids overlaying the baked db client.
        match = await db_client.find_inbound_route_by_called_number(
            provider="voicelink", to_number=to_norm, country_hint="IN"
        )
        if not match:
            logger.error(f"VoiceLink INBOUND: no inbound route for DID {to_norm}")
            capture_ws_close(capture_id, code=4404, reason="DID not configured")
            await websocket.close(code=4404, reason="DID not configured")
            return

        config, phone_row = match
        if not phone_row.inbound_workflow_id:
            logger.error(f"VoiceLink INBOUND: DID {to_norm} has no inbound_workflow_id")
            capture_ws_close(capture_id, code=4404, reason="No workflow for DID")
            await websocket.close(code=4404, reason="No workflow for DID")
            return

        workflow_id = phone_row.inbound_workflow_id
        workflow = await db_client.get_workflow(
            workflow_id, organization_id=config.organization_id
        )
        if not workflow:
            logger.error(f"VoiceLink INBOUND: workflow {workflow_id} not found")
            capture_ws_close(capture_id, code=4404, reason="Workflow not found")
            await websocket.close(code=4404, reason="Workflow not found")
            return
        user_id = workflow.user_id

        normalized = NormalizedInboundData(
            provider="voicelink",
            call_id=call_sid or stream_sid or "",
            from_number=from_norm,
            to_number=to_norm,
            direction="inbound",
            call_status="ringing",
            account_id=None,
            from_country="IN",
            to_country="IN",
            raw_data=start_msg,
        )
        # A bare VoiceLink media socket creates the run itself, instead of
        # arriving after /inbound/run has reserved a slot. Apply the same
        # organization-wide concurrency and quota gates here before starting
        # billable media; otherwise this route would bypass platform limits.
        try:
            concurrency_slot = await call_concurrency.acquire_org_slot(
                config.organization_id,
                source="inbound:voicelink",
                timeout=0,
            )
        except CallConcurrencyLimitError:
            logger.warning(
                "VoiceLink INBOUND: concurrent-call limit reached for org {}",
                config.organization_id,
            )
            capture_ws_close(
                capture_id, code=4429, reason="Concurrent call limit reached"
            )
            await websocket.close(code=4429, reason="Concurrent call limit reached")
            return

        try:
            workflow_run_id = await _create_inbound_workflow_run(
                workflow_id,
                user_id,
                config.organization_id,
                "voicelink",
                normalized,
                telephony_configuration_id=config.id,
                from_phone_number_id=phone_row.id,
            )
            await call_concurrency.bind_workflow_run(concurrency_slot, workflow_run_id)

            quota_result = await authorize_workflow_run_start(
                workflow_id=workflow_id,
                organization_id=config.organization_id,
                workflow_run_id=workflow_run_id,
            )
            if not quota_result.has_quota:
                reason = quota_result.error_message or "Quota exceeded"
                await mark_workflow_run_failed(workflow_run_id, reason)
                await call_concurrency.release_workflow_run_slot(workflow_run_id)
                workflow_run_id = None
                logger.warning("VoiceLink INBOUND: quota rejected call: {}", reason)
                capture_ws_close(capture_id, code=4429, reason="Quota exceeded")
                await websocket.close(code=4429, reason="Quota exceeded")
                return
        except WorkflowRunSlotAlreadyBoundError:
            # A newly created run cannot normally have a slot, but fail closed
            # if a concurrent worker somehow bound it first.
            if workflow_run_id:
                await call_concurrency.release_workflow_run_slot(workflow_run_id)
                workflow_run_id = None
            else:
                await call_concurrency.release_slot(concurrency_slot)
            capture_ws_close(
                capture_id, code=4429, reason="Concurrent call limit reached"
            )
            await websocket.close(code=4429, reason="Concurrent call limit reached")
            return
        except Exception:
            if workflow_run_id:
                await mark_workflow_run_failed(
                    workflow_run_id, "Inbound VoiceLink call failed to start"
                )
                await call_concurrency.release_workflow_run_slot(workflow_run_id)
                workflow_run_id = None
            else:
                await call_concurrency.release_slot(concurrency_slot)
            raise

        set_current_run_id(workflow_run_id)
        await db_client.update_workflow_run(
            run_id=workflow_run_id, state=WorkflowRunState.RUNNING.value
        )
        logger.info(
            f"[run {workflow_run_id}] VoiceLink INBOUND routed DID {to_norm} -> workflow "
            f"{workflow_id}; starting pipeline"
        )
        async with transferable_call(websocket, workflow_run_id):
            await run_pipeline_telephony(
                websocket,
                provider_name="voicelink",
                workflow_id=workflow_id,
                workflow_run_id=workflow_run_id,
                organization_id=config.organization_id,
                call_id=call_sid or stream_sid or "",
                transport_kwargs={
                    "stream_id": stream_sid,
                    "call_id": call_sid,
                },
            )
        logger.info(f"[run {workflow_run_id}] VoiceLink INBOUND pipeline completed")

    except WebSocketDisconnect as e:
        logger.info(f"VoiceLink INBOUND ws closed: code={e.code} reason={e.reason!r}")
        capture_ws_close(capture_id, code=e.code, reason=e.reason)
    except Exception as e:
        logger.error(f"VoiceLink INBOUND ws error: {e}")
        if workflow_run_id:
            await mark_workflow_run_failed(
                workflow_run_id, f"Inbound VoiceLink call failed: {e}"
            )
            await call_concurrency.release_workflow_run_slot(workflow_run_id)
        try:
            capture_ws_close(capture_id, code=1011, reason="Internal server error")
            await websocket.close(1011, "Internal server error")
        except RuntimeError:
            pass
    finally:
        if workflow_run_id:
            await call_concurrency.release_workflow_run_slot(workflow_run_id)
        capture_ws_close(capture_id, code=None, reason=None)
