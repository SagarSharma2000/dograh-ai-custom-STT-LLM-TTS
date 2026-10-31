"""Tests for non-billable Rumik API-key validation."""
from __future__ import annotations

from unittest import TestCase
from unittest.mock import Mock

from api.services.configuration.check_validity import UserConfigurationValidator


def test_rumik_key_validation_uses_non_billable_punctuation_text(monkeypatch):
    response = Mock(status_code=400)
    response.json.return_value = {"code": "INVALID_TEXT"}
    post = Mock(return_value=response)
    monkeypatch.setattr(
        "api.services.configuration.check_validity.httpx.post", post
    )

    assert UserConfigurationValidator()._check_rumik_api_key("mulberry", "test-key")
    assert post.call_args.kwargs["json"] == {"model": "mulberry", "text": "."}
    assert post.call_args.kwargs["headers"] == {"Authorization": "Bearer test-key"}


def test_rumik_key_validation_rejects_unauthorized_key(monkeypatch):
    response = Mock(status_code=401)
    post = Mock(return_value=response)
    monkeypatch.setattr(
        "api.services.configuration.check_validity.httpx.post", post
    )

    with TestCase().assertRaisesRegex(ValueError, "Rumik AI rejected this API key"):
        UserConfigurationValidator()._check_rumik_api_key("mulberry", "wrong-key")

