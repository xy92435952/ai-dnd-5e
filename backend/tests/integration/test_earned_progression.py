import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from api.auth import create_token
from schemas.gameplay import MilestoneDefinition, MilestoneRequirement, WorldFact
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.progression_service import evaluate_milestones, initialize_module_progression

pytestmark = pytest.mark.integration


def auth(user):
    return {"Authorization": f"Bearer {create_token(user.id, user.username)}"}


async def install_milestone(db, session, character, *, reached=False):
    state = read_gameplay_state(session)
    state.progression.milestones["rescue"] = MilestoneDefinition(
        id="rescue", title="救出信使", target_level=2,
        requirements=[MilestoneRequirement(kind="fact", subject_id="messenger-safe")],
    )
    if reached:
        state.world.facts["messenger-safe"] = WorldFact(id="messenger-safe", subject_id="messenger", text="The messenger is safe.")
    write_gameplay_state(session, state)
    evaluate_milestones(session, [character])
    await db.commit()


async def test_bound_character_cannot_level_without_earned_milestone(client, sample_session, sample_character, sample_user, db_session):
    response = await client.post(f"/characters/{sample_character.id}/level-up", headers=auth(sample_user), json={"use_average_hp": True})
    assert response.status_code == 409, response.text
    await db_session.refresh(sample_character)
    assert sample_character.level == 1
    detail = await client.get(f"/characters/{sample_character.id}", headers=auth(sample_user))
    assert detail.json()["advancement"] == {"mode": "milestone", "session_id": sample_session.id, "available": False, "level_cap": 1, "milestone_ids": [], "configured": False, "can_import": False}


async def test_authored_world_fact_unlocks_level_and_concurrent_retries_upgrade_once(client, sample_session, sample_character, sample_user, db_session, monkeypatch):
    from services.langgraph_client import langgraph_client
    await install_milestone(db_session, sample_session, sample_character)
    dm = AsyncMock(return_value={"success": True, "result": json.dumps({
        "narrative": "The messenger reaches safety.", "needs_check": {"required": False},
        "state_delta": {"world_changes": {"facts": [{"id": "messenger-safe", "subject_id": "messenger", "text": "The messenger is safe."}]}},
    })})
    monkeypatch.setattr(langgraph_client, "call_dm_agent", dm)
    action = await client.post("/game/action", headers=auth(sample_user), json={"session_id": sample_session.id, "action_text": "Escort the messenger home."})
    assert action.status_code == 200, action.text
    detail = await client.get(f"/characters/{sample_character.id}", headers=auth(sample_user))
    assert detail.json()["advancement"]["available"] is True
    url = f"/characters/{sample_character.id}/level-up"
    payload = {"expected_level": 1, "request_id": "level-1-to-2", "use_average_hp": True}
    responses = await asyncio.gather(*(client.post(url, headers=auth(sample_user), json=payload) for _ in range(3)))
    assert all(r.status_code == 200 for r in responses), [r.text for r in responses]
    assert all(r.json() == responses[0].json() for r in responses)
    await db_session.refresh(sample_character)
    assert sample_character.level == 2
    assert sample_character.hit_dice_remaining == 2
    denied = await client.post(url, headers=auth(sample_user), json={**payload, "expected_level": 2, "request_id": "unearned-next"})
    assert denied.status_code == 409
    await db_session.refresh(sample_session)
    state = read_gameplay_state(sample_session)
    assert len(state.progression.awards) == 1
    assert len(state.progression.level_up_results) == 1


@pytest.mark.parametrize("pending", ["combat", "check", "reaction"])
async def test_earned_level_cannot_interrupt_active_resolution(client, sample_session, sample_character, sample_user, db_session, declare_check, pending):
    await install_milestone(db_session, sample_session, sample_character, reached=True)
    if pending == "combat":
        sample_session.combat_active = True
    elif pending == "check":
        await declare_check(sample_session)
    else:
        sample_session.game_state = {**sample_session.game_state, "pending_exploration_reaction": {"id": "fall"}}
    await db_session.commit()
    response = await client.post(f"/characters/{sample_character.id}/level-up", headers=auth(sample_user), json={"expected_level": 1, "request_id": "blocked"})
    assert response.status_code == 409, response.text
    await db_session.refresh(sample_character)
    assert sample_character.level == 1


async def test_pending_check_cannot_earn_proposed_milestone(client, sample_session, sample_character, sample_user, db_session, monkeypatch):
    from services.langgraph_client import langgraph_client
    await install_milestone(db_session, sample_session, sample_character)
    monkeypatch.setattr(langgraph_client, "call_dm_agent", AsyncMock(return_value={"success": True, "result": json.dumps({
        "narrative": "You try to rescue the messenger.", "needs_check": {"required": True, "check_type": "运动", "dc": 15},
        "state_delta": {"world_changes": {"facts": [{"id": "messenger-safe", "subject_id": "messenger", "text": "Too early!"}]}},
    })}))
    response = await client.post("/game/action", headers=auth(sample_user), json={"session_id": sample_session.id, "action_text": "Attempt a rescue"})
    assert response.status_code == 200, response.text
    await db_session.refresh(sample_session)
    assert not read_gameplay_state(sample_session).progression.awards


async def test_unbound_character_retains_creation_workflow(client, sample_character, sample_user, db_session):
    from tests.level_up_helpers import level_up_intent
    response = await client.post(f"/characters/{sample_character.id}/level-up", headers=auth(sample_user), json=level_up_intent(sample_character, {"use_average_hp": True}))
    assert response.status_code == 200, response.text
    assert response.json()["character"]["advancement"]["mode"] == "character_creation"


async def test_legacy_quest_status_requirement_matches_campaign_records(sample_session, sample_character, db_session):
    initialize_module_progression(sample_session, {"gameplay_milestones": [{
        "id": "quest-clear", "title": "清除威胁", "target_level": 2,
        "requirements": [{"kind": "quest_status", "subject_id": "Clear the crossing", "value": "completed"}],
    }]}, [sample_character])
    sample_session.campaign_state = {"quest_log": [{"quest": "Clear the crossing", "status": "active"}]}
    assert evaluate_milestones(sample_session, [sample_character]) == []
    sample_session.campaign_state = {"quest_log": [{"quest": "Clear the crossing", "status": "completed"}]}
    assert len(evaluate_milestones(sample_session, [sample_character])) == 1
    assert evaluate_milestones(sample_session, [sample_character]) == []


async def test_legacy_save_explicitly_imports_authored_milestones_once(client, sample_session, sample_module, sample_character, sample_user, db_session):
    sample_module.parsed_content = {**sample_module.parsed_content, "gameplay_milestones": [{
        "id": "crossing", "title": "修复渡口", "target_level": 2,
        "requirements": [{"kind": "quest_status", "subject_id": "Repair the crossing", "value": "completed"}],
    }]}
    sample_session.campaign_state = {"quest_log": [{"quest": "Repair the crossing", "status": "completed"}]}
    await db_session.commit()
    detail = await client.get(f"/characters/{sample_character.id}", headers=auth(sample_user))
    assert detail.json()["advancement"]["can_import"] is True
    endpoint = f"/game/sessions/{sample_session.id}/progression/import"
    response = await client.post(endpoint, headers=auth(sample_user))
    assert response.status_code == 200, response.text
    assert response.json()["imported"] is True
    repeated = await client.post(endpoint, headers=auth(sample_user))
    assert repeated.json()["imported"] is False
    detail = await client.get(f"/characters/{sample_character.id}", headers=auth(sample_user))
    assert detail.json()["level"] == 1
    assert detail.json()["advancement"]["level_cap"] == 2
