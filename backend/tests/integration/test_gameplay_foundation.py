import json

import pytest

from api.auth import create_token
from models import Session
from schemas.gameplay import GameplayState, WorldFact, FactVisibility
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.state_applicator import StateApplicator

pytestmark = pytest.mark.integration


def headers(user):
    return {"Authorization": f"Bearer {create_token(user.id, user.username)}"}


async def test_new_solo_save_persists_rules_and_human_controller(client,db_session,sample_user,sample_module,sample_character):
    response = await client.post("/game/sessions",headers=headers(sample_user),json={
        "module_id":sample_module.id,"player_character_id":sample_character.id,"companion_ids":[],
        "rules":{"house_rules":{"ability_check_critical_outcomes":True}},
    })
    assert response.status_code == 200,response.text
    saved = await db_session.get(Session,response.json()["session_id"])
    core = read_gameplay_state(saved)
    assert core.rules.house_rules.ability_check_critical_outcomes is True
    assert core.controllers[sample_character.id].user_id == sample_user.id
    assert core.world.clock.elapsed_minutes == 0


async def test_multiplayer_room_uses_same_rules_contract(client,db_session,sample_user,sample_module):
    response = await client.post("/game/rooms/create",headers=headers(sample_user),json={
        "module_id":sample_module.id,"max_players":2,
        "rules":{"house_rules":{"ability_check_critical_outcomes":True}},
    })
    assert response.status_code == 200,response.text
    saved = await db_session.get(Session,response.json()["session_id"])
    assert read_gameplay_state(saved).rules.house_rules.ability_check_critical_outcomes is True


async def test_restore_projects_legacy_rules_without_rewriting_save(client,db_session,sample_session,sample_user):
    before = dict(sample_session.game_state)
    response = await client.get(f"/game/sessions/{sample_session.id}",headers=headers(sample_user))
    assert response.status_code == 200,response.text
    assert response.json()["game_state"]["gameplay"]["rules"]["ruleset_id"] == "dnd5e-2014"
    await db_session.refresh(sample_session)
    assert sample_session.game_state == before


async def test_restore_never_exposes_dm_world_fact(client,db_session,sample_session,sample_user):
    core = GameplayState()
    core.world.facts["secret"] = WorldFact(id="secret",subject_id="gate",text="SECRET_AUDIT_MARKER",visibility=FactVisibility(scope="dm"))
    write_gameplay_state(sample_session,core)
    await db_session.commit()
    response = await client.get(f"/game/sessions/{sample_session.id}",headers=headers(sample_user))
    assert response.status_code == 200,response.text
    assert "SECRET_AUDIT_MARKER" not in response.text
    await db_session.refresh(sample_session)
    assert read_gameplay_state(sample_session).world.facts["secret"].text == "SECRET_AUDIT_MARKER"


async def test_state_writer_cannot_commit_dependent_effects_before_check(db_session,sample_session,sample_character):
    scene_before = sample_session.current_scene
    payload = {
        "narrative":"你尝试推开门，请先检定。",
        "needs_check":{"required":True,"check_type":"运动","dc":20},
        "state_delta":{"scene_advance":True,"new_scene_hint":"密室","characters":[{"id":sample_character.id,"hp_change":-4}]},
        "campaign_delta":{"quest_updates":[{"quest":"开门","status":"completed"}],"world_flags_set":{"gate_open":True}},
    }
    applied = await StateApplicator(db_session).apply(sample_session,json.dumps(payload),[sample_character])
    await db_session.commit()
    await db_session.refresh(sample_session)
    await db_session.refresh(sample_character)
    assert applied.needs_check["required"] is True
    assert sample_session.current_scene == scene_before
    assert not (sample_session.campaign_state or {}).get("world_flags",{}).get("gate_open")
    assert not (sample_session.campaign_state or {}).get("quest_log")
    assert sample_character.hp_current == 12


async def test_unsupported_edition_is_rejected_at_creation(client,sample_user,sample_module,sample_character):
    response = await client.post("/game/sessions",headers=headers(sample_user),json={
        "module_id":sample_module.id,"player_character_id":sample_character.id,"companion_ids":[],
        "rules":{"ruleset_id":"dnd5e-2024"},
    })
    assert response.status_code == 422
