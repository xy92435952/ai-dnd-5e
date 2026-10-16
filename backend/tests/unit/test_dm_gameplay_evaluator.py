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


@pytest.mark.parametrize("case_id, output", [
    ("rest_request", {"state_delta": {"time_cost_minutes": 60}}),
    ("aftermath_rescue", {"campaign_delta": {"quest_updates": [{"quest": "救出被困矿工", "status": "completed"}]}}),
    ("safe_movement", {"state_delta": {"time_cost_minutes": 10}, "campaign_delta": {"scene_vibe": {"location_id": "mine"}}}),
])
async def test_evaluator_rejects_completed_rest_or_rescue_or_wrong_destination(monkeypatch, tmp_path, case_id, output):
    async def fake_narrator(state):
        return {"llm_output": json.dumps({"narrative": "主持回应。", "needs_check": {"required": False}, **output})}
    monkeypatch.setattr(dm_agent_nodes, "explore_dm", fake_narrator)
    assert await evaluator.evaluate(tmp_path, [case_id]) is False
