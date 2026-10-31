"""Unit tests for Dograh's Rumik AI TTS adapter."""

from __future__ import annotations

import sys
from types import SimpleNamespace

from api.schemas.ai_model_configuration import EffectiveAIModelConfiguration
from api.services.pipecat.audio_config import AudioConfig

from api.services.pipecat.service_factory import create_tts_service


class _FakeSettings:
    def __init__(self, **kwargs):
        self.kwargs = kwargs


class _FakeRumikTTSService:
    Settings = _FakeSettings

    def __init__(self, **kwargs):
        self.kwargs = kwargs


def test_rumik_mulberry_configuration_reaches_pipecat_service(monkeypatch):
    monkeypatch.setitem(
        sys.modules,
        "pipecat_rumik",
        SimpleNamespace(RumikTTSService=_FakeRumikTTSService),
    )
    config = EffectiveAIModelConfiguration.model_validate(
        {
            "tts": {
                "provider": "rumik",
                "api_key": "test-rumik-key",
                "model": "mulberry",
                "voice": "ira",
                "description": "warm Indian female voice with natural Hinglish diction",
                "f0_up_key": 2,
                "temperature": 0.6,
                "full_response_aggregation": False,
            }
        }
    )

    service = create_tts_service(
        config,
        AudioConfig(transport_in_sample_rate=16000, transport_out_sample_rate=16000),
    )

    assert service.kwargs["api_key"] == "test-rumik-key"
    assert service.kwargs["gateway_url"] == "https://silk-api.rumik.ai"
    assert service.kwargs["sample_rate"] == 24000
    assert service.kwargs["full_response_aggregation"] is False
    assert service.kwargs["settings"].kwargs == {
        "model": "mulberry",
        "voice": "ira",
        "description": "warm Indian female voice with natural Hinglish diction",
        "f0_up_key": 2,
        "temperature": 0.6,
    }
    assert service.kwargs["text_filters"]
    assert service.kwargs["skip_aggregator_types"] == ["recording_router", "recording"]


def test_rumik_provider_defaults_to_silk_mulberry_15():
    config = EffectiveAIModelConfiguration.model_validate(
        {"tts": {"provider": "rumik", "api_key": "test-rumik-key"}}
    )
    assert config.tts.model == "mulberry"
    assert config.tts.voice == "ira"
    assert config.tts.description
