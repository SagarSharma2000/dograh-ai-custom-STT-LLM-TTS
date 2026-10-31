"""Vobiz frame serializer with call-transfer support.

The vendored ``pipecat`` Vobiz serializer tears the call down as soon as it sees
an ``EndFrame``. That is right for a normal hangup, but it also fires when the
pipeline ends because the Call Transfer tool ran — which drops the caller's leg
before ``VobizConferenceStrategy`` can redirect it into the transfer conference,
so the transfer never bridges.

This subclass intercepts that one case: when the pipeline ends with
``EndTaskReason.TRANSFER_CALL`` it runs the injected transfer strategy and, if
the redirect succeeded, leaves the leg alone because the carrier is now moving
it. Every other frame — including a failed redirect — falls through to
pipecat's default behaviour, so an unsuccessful transfer still hangs up instead
of leaving the caller on a live leg with no agent behind it.
"""

from typing import TYPE_CHECKING

from loguru import logger
from pipecat.frames.frames import CancelFrame, EndFrame, Frame
from pipecat.serializers.vobiz import VobizFrameSerializer as _VobizFrameSerializer
from pipecat.utils.enums import EndTaskReason

if TYPE_CHECKING:
    from pipecat.serializers.call_strategies import TransferStrategy


def _is_transfer_frame(frame: Frame) -> bool:
    """True when the pipeline is ending because the call was transferred."""
    if not isinstance(frame, (EndFrame, CancelFrame)):
        return False
    reason = getattr(frame, "reason", None)
    if reason is None:
        return False
    if isinstance(reason, EndTaskReason):
        return reason is EndTaskReason.TRANSFER_CALL
    return reason == EndTaskReason.TRANSFER_CALL.value


class VobizFrameSerializer(_VobizFrameSerializer):
    """Vobiz serializer that hands call transfer to a pluggable strategy."""

    def __init__(
        self,
        *args,
        transfer_strategy: "TransferStrategy | None" = None,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        self._transfer_strategy = transfer_strategy
        self._transfer_attempted = False
        self._transfer_succeeded = False

    def _transfer_context(self) -> dict:
        return {
            "call_id": self._call_id,
            "auth_id": self._auth_id,
            "auth_token": self._auth_token,
        }

    async def serialize(self, frame: Frame) -> str | bytes | None:
        """Run the transfer strategy before pipecat tears the call down."""
        if _is_transfer_frame(frame):
            if self._transfer_succeeded:
                return None

            if not self._transfer_attempted:
                self._transfer_attempted = True
                if not self._transfer_strategy:
                    logger.warning(
                        f"No transfer strategy configured for Vobiz call {self._call_id}"
                    )
                else:
                    success = await self._transfer_strategy.execute_transfer(
                        self._transfer_context()
                    )
                    if success:
                        self._transfer_succeeded = True
                        logger.info(
                            f"[Vobiz Transfer] Redirected caller {self._call_id} into "
                            "the transfer conference"
                        )
                        return None
                    logger.error(
                        f"Transfer strategy failed for Vobiz call {self._call_id}; "
                        "falling back to hangup"
                    )

        return await super().serialize(frame)


__all__ = ["VobizFrameSerializer"]
