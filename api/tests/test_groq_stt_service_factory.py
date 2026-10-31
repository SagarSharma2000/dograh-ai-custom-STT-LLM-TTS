from types import SimpleNamespace
from unittest.mock import patch

from pipecat.transcriptions.language import Language
from pydantic import TypeAdapter

from api.services.configuration.model_connections import model_connection_catalog
from api.services.configuration.registry import (
    GROQ_STT_MODELS,
    REGISTRY,
    GroqSTTConfiguration,
    ServiceProviders,
    ServiceType,
    STTConfig,
)
from api.services.pipecat.service_factory import create_stt_service


def test_groq_stt_configuration_defaults_and_registry():
    config = GroqSTTConfiguration(api_key="gsk_test")

    assert config.provider == ServiceProviders.GROQ
    assert config.model == "whisper-large-v3"
    assert config.language == "en"
    assert config.model in GROQ_STT_MODELS
    assert REGISTRY[ServiceType.STT][ServiceProviders.GROQ] is GroqSTTConfiguration


def test_groq_stt_configuration_parses_from_stt_union():
    config = TypeAdapter(STTConfig).validate_python(
        {
            "provider": ServiceProviders.GROQ.value,
            "api_key": "gsk_test",
            "language": "hi",
        }
    )

    assert isinstance(config, GroqSTTConfiguration)
    assert config.language == "hi"


def test_groq_stt_is_exposed_by_provider_connection_catalog():
    groq = model_connection_catalog()["services"]["stt"]["groq"]

    assert groq["title"] == "Groq"
    assert "api_key" in groq["credential_fields"]
    assert groq["settings_schema"]["properties"]["model"]["default"] == (
        "whisper-large-v3"
    )


def test_create_groq_whisper_large_v3_service():
    user_config = SimpleNamespace(
        stt=SimpleNamespace(
            provider=ServiceProviders.GROQ.value,
            api_key="gsk_test",
            model="whisper-large-v3",
            language="hi",
        )
    )
    audio_config = SimpleNamespace(transport_in_sample_rate=16000)

    with patch("api.services.pipecat.service_factory.GroqSTTService") as mock_service:
        create_stt_service(user_config, audio_config)

    assert mock_service.call_count == 1
    kwargs = mock_service.call_args.kwargs
    assert kwargs["api_key"] == "gsk_test"
    assert kwargs["sample_rate"] == 16000
    assert kwargs["settings"].model == "whisper-large-v3"
    assert kwargs["settings"].language == Language.HI
    assert kwargs["should_interrupt"] is False
