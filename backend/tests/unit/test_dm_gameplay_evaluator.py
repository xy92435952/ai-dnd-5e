import json

import pytest

from scripts import evaluate_dm_gameplay as evaluator
from services.graphs import dm_agent_nodes


@pytest.mark.parametrize("outcome", ["ok", "wrong_check", "timeout"])
async def test_evaluator_fails_on_bad_assertion_or_provider_error(monkeypatch, tmp_path, outcome):
    monkeypatch.setattr(evaluator, "cases", lambda: [{"id": "probe", "state": {}, "action": "观察",
        "module": {}, "memory": "", "expected_check": False}])
    calls = []
    async def fake_narrator(state):
        calls.append(state)
        if outcome == "timeout":
            raise TimeoutError()
        return {"llm_output": json.dumps({"narrative": "入口清晰可见。",
            "needs_check": {"required": outcome == "wrong_check"}})}
    monkeypatch.setattr(dm_agent_nodes, "explore_dm", fake_narrator)
    passed = await evaluator.evaluate(tmp_path)
    assert passed is (outcome == "ok")
    assert len(calls) == 1
    result = json.loads((tmp_path / "probe.json").read_text(encoding="utf-8"))
    if outcome == "timeout":
        assert result["error_type"] == "TimeoutError" and result["model_output_received"] is False
