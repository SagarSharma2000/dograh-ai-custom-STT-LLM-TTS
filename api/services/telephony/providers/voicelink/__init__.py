"""VoiceLink telephony provider package."""

from typing import Any, Dict

from api.services.telephony.registry import (
    ProviderSpec,
    ProviderUIField,
    ProviderUIMetadata,
    register,
)

from .config import VoiceLinkConfigurationRequest, VoiceLinkConfigurationResponse
from .provider import VoiceLinkProvider
from .transport import create_transport


def _config_loader(value: Dict[str, Any]) -> Dict[str, Any]:
    # ``from_numbers`` is populated from active phone-number rows by the
    # telephony factory. Keep every card field in the normalized config so
    # edits round-trip without losing optional VoiceLink account metadata.
    return {
        "provider": "voicelink",
        "api_base": value.get("api_base"),
        "username": value.get("username"),
        "password": value.get("password"),
        "bearer_token": value.get("bearer_token"),
        "did_number": value.get("did_number"),
        "from_numbers": value.get("from_numbers", []),
        "client_id": value.get("client_id"),
    }


_UI_METADATA = ProviderUIMetadata(
    display_name="VoiceLink",
    docs_url="https://docs.dograh.com/integrations/telephony/voicelink",
    fields=[
        ProviderUIField(
            name="api_base",
            label="API Base URL",
            type="text",
            required=False,
            placeholder="https://app.voicelink.co.in/api",
            description=(
                "VoiceLink's HTTPS REST API URL. This is not the media WSS "
                "URL you configure in the VoiceLink portal."
            ),
        ),
        ProviderUIField(
            name="username",
            label="Username",
            type="text",
            required=False,
            sensitive=True,
            description=(
                "VoiceLink account username. Provide username + password so "
                "expired tokens can be refreshed automatically."
            ),
        ),
        ProviderUIField(
            name="password",
            label="Password",
            type="password",
            required=False,
            sensitive=True,
        ),
        ProviderUIField(
            name="bearer_token",
            label="Bearer Token",
            type="password",
            required=False,
            sensitive=True,
            description=(
                "Static VoiceLink bearer token. Optional when username and "
                "password are provided."
            ),
        ),
        ProviderUIField(
            name="did_number",
            label="DID Number",
            type="text",
            required=False,
            placeholder="919484959244",
            description=(
                "Fallback outbound caller ID in VoiceLink's registered form."
            ),
        ),
        ProviderUIField(
            name="from_numbers",
            label="Phone Numbers",
            type="string-array",
            required=False,
            description=(
                "Phone numbers are managed separately on the configuration page."
            ),
        ),
        ProviderUIField(
            name="client_id",
            label="Client ID",
            type="text",
            required=False,
            description="Optional VoiceLink client ID for this account.",
        ),
    ],
)


SPEC = ProviderSpec(
    name="voicelink",
    provider_cls=VoiceLinkProvider,
    config_loader=_config_loader,
    transport_factory=create_transport,
    transport_sample_rate=8000,
    config_request_cls=VoiceLinkConfigurationRequest,
    ui_metadata=_UI_METADATA,
    # No config_response_cls: current upstream (2026-09-04, dograh-hq/dograh
    # @b1fc4e51) dropped the per-provider flat response class entirely —
    # ProviderSpec no longer has that field at all, and passing it TypeErrors
    # at construction, crashing registration for every provider (not just
    # this one). Credentials are now masked generically into a plain dict
    # (TelephonyConfigurationDetail.credentials) instead of a typed response
    # model per provider. VoiceLinkConfigurationResponse still exists in
    # config.py / __all__ below as a documented masked shape; nothing wires
    # it in automatically any more.
    account_id_credential_field="username",
)


register(SPEC)


__all__ = [
    "SPEC",
    "VoiceLinkConfigurationRequest",
    "VoiceLinkConfigurationResponse",
    "VoiceLinkProvider",
    "create_transport",
]
