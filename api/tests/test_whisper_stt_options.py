"""Unit tests for OpenRouter and Krutrim Whisper STT integrations."""
from __future__ import annotations

from unittest import TestCase

from api.services.configuration.check_validity import UserConfigurationValidator
from api.services.configuration.registry import (
    KRUTRIM_PROVIDER,
    OPENROUTER_PROVIDER,
    KrutrimSTTConfiguration,
    OpenRouterSTTConfiguration,
    ServiceProviders,
)


def test_openrouter_stt_configuration_defaults():
    config = OpenRouterSTTConfiguration(
        provider=ServiceProviders.OPENROUTER,
        api_key="test-key",
    )
    assert config.model == "openai/whisper-large-v3"
    assert config.base_url == "https://openrouter.ai/api/v1"


def test_krutrim_stt_configuration_defaults():
    config = KrutrimSTTConfiguration(
        provider=ServiceProviders.KRUTRIM,
        api_key="test-key",
    )
    assert config.model == "openai/whisper-large-v3"
    assert config.base_url == "https://cloud.olakrutrim.com/v1"


def test_krutrim_key_validation():
    validator = UserConfigurationValidator()
    assert validator._check_krutrim_api_key("openai/whisper-large-v3", "valid-key") is True

    with TestCase().assertRaisesRegex(ValueError, "Krutrim Cloud API key is required"):
        validator._check_krutrim_api_key("openai/whisper-large-v3", "")

    with TestCase().assertRaisesRegex(ValueError, "Krutrim Cloud API key is required"):
        validator._check_krutrim_api_key("openai/whisper-large-v3", "   ")


def test_openrouter_key_validation():
    validator = UserConfigurationValidator()
    assert validator._check_openrouter_api_key("openai/whisper-large-v3", "valid-key") is True

