"""VoiceLink telephony configuration schemas."""

from typing import List, Literal, Optional
from urllib.parse import urlparse

from pydantic import BaseModel, Field, field_validator, model_validator

DEFAULT_VOICELINK_API_BASE = "https://app.voicelink.co.in/api"


class VoiceLinkConfigurationRequest(BaseModel):
    """Request schema for VoiceLink configuration.

    The Settings → Telephony card collects the VoiceLink account details.
    ``from_numbers`` remains display-only there because DIDs are managed as
    ``telephony_phone_numbers`` rows on the configuration detail page.
    """

    provider: Literal["voicelink"] = Field(default="voicelink")
    api_base: str = Field(
        default=DEFAULT_VOICELINK_API_BASE,
        description="VoiceLink API base URL",
    )
    username: Optional[str] = Field(
        default=None,
        description=(
            "VoiceLink account username. Used together with password to "
            "obtain (and refresh) bearer tokens via /v1/auth/login."
        ),
    )
    password: Optional[str] = Field(
        default=None, description="VoiceLink account password"
    )
    bearer_token: Optional[str] = Field(
        default=None,
        description=(
            "Static VoiceLink bearer token. Optional when username/password "
            "are provided — those allow automatic re-login on token expiry."
        ),
    )
    did_number: Optional[str] = Field(
        default=None,
        description=(
            "Caller-id fallback in VoiceLink's registered form, for example "
            "919484959244. Add the DID below as a phone-number row as well "
            "when you need inbound routing or per-number outbound selection."
        ),
    )
    from_numbers: List[str] = Field(
        default_factory=list,
        description=(
            "DID addresses for this config. Not a card field — the telephony "
            "factory fills this from the active telephony_phone_numbers rows."
        ),
    )
    client_id: Optional[str] = Field(
        default=None,
        description=(
            "Optional VoiceLink client ID. Dograh stores it with this account "
            "for administrative and future VoiceLink account operations."
        ),
    )

    @field_validator("api_base")
    @classmethod
    def _validate_api_base(cls, value: str) -> str:
        """Keep the REST endpoint distinct from VoiceLink's media WSS URL."""
        normalized = value.strip().rstrip("/")
        parsed = urlparse(normalized)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("api_base must be an absolute http:// or https:// URL")
        return normalized

    @model_validator(mode="after")
    def _require_credentials(self) -> "VoiceLinkConfigurationRequest":
        if not self.bearer_token and not (self.username and self.password):
            raise ValueError(
                "VoiceLink configuration requires either bearer_token or "
                "both username and password"
            )
        return self


class VoiceLinkConfigurationResponse(BaseModel):
    """Response schema for VoiceLink configuration with masked sensitive fields."""

    provider: Literal["voicelink"] = Field(default="voicelink")
    api_base: str = DEFAULT_VOICELINK_API_BASE
    username: Optional[str] = None  # Masked
    password: Optional[str] = None  # Masked
    bearer_token: Optional[str] = None  # Masked
    did_number: Optional[str] = None
    from_numbers: List[str] = Field(default_factory=list)
    client_id: Optional[str] = None
