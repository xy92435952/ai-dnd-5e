"""Optional provider settings must not change the default compatibility contract."""
from unittest.mock import Mock

import pytest

from services import llm
from services.llm import get_llm as real_get_llm


@pytest.mark.parametrize("effort", ["", "   "])
def test_unspecified_reasoning_is_omitted(monkeypatch, effort):
    factory = Mock()
    monkeypatch.setattr(llm, "ChatOpenAI", factory)
    monkeypatch.setattr(llm.settings, "llm_reasoning_effort", effort)
    result = real_get_llm(temperature=0.25, max_tokens=350)
    assert result is factory.return_value
    kwargs = factory.call_args.kwargs
    assert "reasoning_effort" not in kwargs
    assert kwargs["temperature"] == 0.25
    assert kwargs["max_tokens"] == 350
    assert kwargs["model"] == llm.settings.llm_model


def test_opted_in_reasoning_is_sent_without_changing_model_or_endpoint(monkeypatch):
    factory = Mock()
    monkeypatch.setattr(llm, "ChatOpenAI", factory)
    monkeypatch.setattr(llm.settings, "llm_reasoning_effort", " low ")
    real_get_llm()
    kwargs = factory.call_args.kwargs
    assert kwargs["reasoning_effort"] == "low"
    assert kwargs["model"] == llm.settings.llm_model
    assert kwargs["base_url"] == llm.settings.llm_base_url
