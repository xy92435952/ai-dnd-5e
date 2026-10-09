"""A controller can play and recover every owned sheet without leaking other sheets."""
from unittest.mock import AsyncMock

import pytest

from api.auth import create_token
from api.combat._shared import _project_combat_event_for_user
from api.deps import assert_can_act
from fastapi import HTTPException
from models import Character, CombatState
from services.character_control_service import set_character_control
from services.gameplay_domain import initialize_gameplay, write_gameplay_state
from schemas.gameplay import WorldFact, FactVisibility

pytestmark = pytest.mark.integration


def auth(user):
    return {"Authorization": f"Bearer {create_token(user.id, user.username)}"}


@pytest.fixture
async def second_hero(db_session, sample_session, sample_character, sample_user):
    hero = Character(id="second-hero", name="Second", race="Human", char_class="Fighter", level=2,
                     session_id=sample_session.id, is_player=False, hp_current=3,
                     ability_scores=sample_character.ability_scores,
                     derived={**sample_character.derived, "hp_max": 20}, class_resources={})
    db_session.add(hero)
    sample_session.combat_active = True
    sample_session.game_state = {**sample_session.game_state, "companion_ids": [hero.id], "enemies": [{
        "id": "enemy", "name": "Enemy", "hp_current": 100, "derived": {"hp_max": 100, "ac": 10},
        "actions": [{"name": "Bite"}], "tactics": "Hidden tactics", "resistances": ["fire"],
        "knowledge_state": {"by_character": {
            hero.id: {"revealed_stats": ["actions"]}, sample_character.id: {"revealed_stats": ["resistances"]},
            "foreign": {"revealed_stats": ["tactics"]},
        }},
    }]}
    initialize_gameplay(sample_session, [sample_character, hero])
    set_character_control(sample_session, hero, user_id=sample_user.id)
    combat = CombatState(session_id=sample_session.id, current_turn_index=0, round_number=1,
                         turn_order=[{"character_id": hero.id, "is_player": False, "name": hero.name},
                                     {"character_id": sample_character.id, "is_player": True},
                                     {"character_id": "enemy", "is_enemy": True}],
                         entity_positions={hero.id: {"x": 5, "y": 5}, "enemy": {"x": 6, "y": 5}},
                         turn_states={})
    db_session.add(combat)
    await db_session.commit()
    return hero, combat


async def test_solo_current_hero_uses_own_action_and_feature(client, db_session, sample_session, sample_character, sample_user, second_hero, monkeypatch):
    hero, combat = second_hero
    from api.combat import class_features
    monkeypatch.setattr(class_features, "narrate_action", AsyncMock(return_value="Second wind"))
    response = await client.post(f"/game/combat/{sample_session.id}/class-feature", headers=auth(sample_user),
                                 json={"feature_name": "second_wind"})
    assert response.status_code == 200, response.text
    await db_session.refresh(hero)
    await db_session.refresh(sample_character)
    assert hero.hp_current > 3 and hero.class_resources["second_wind_used"]
    assert not (sample_character.class_resources or {}).get("second_wind_used")
    response = await client.post(f"/game/combat/{sample_session.id}/action", headers=auth(sample_user),
                                 json={"action_text": "dodge"})
    assert response.status_code == 200, response.text
    await db_session.refresh(combat)
    assert combat.turn_states[hero.id]["action_used"]
    assert not combat.turn_states.get(sample_character.id, {}).get("action_used")


async def test_solo_noncurrent_owned_hero_cannot_take_regular_action(db_session, sample_session, sample_character, sample_user, second_hero):
    hero, _ = second_hero
    await assert_can_act(sample_session, sample_user.id, hero.id, db_session)
    with pytest.raises(HTTPException) as failure:
        await assert_can_act(sample_session, sample_user.id, sample_character.id, db_session)
    assert failure.value.status_code == 403
    await assert_can_act(sample_session, sample_user.id, sample_character.id, db_session, require_current_turn=False)


async def test_snapshot_restores_second_hero_private_state_and_unions_only_owned_knowledge(client, db_session, sample_session, sample_character, sample_user, second_hero):
    hero, combat = second_hero
    prompt = {"trigger": "spell_cast", "caster_id": "enemy", "reactor_character_id": hero.id}
    combat.turn_states = {hero.id: {"pending_spell_reaction": prompt}, "foreign": {"pending_attack": {"secret": True}}}
    await db_session.commit()
    response = await client.get(f"/game/combat/{sample_session.id}", headers=auth(sample_user))
    assert response.status_code == 200, response.text
    snapshot = response.json()
    assert snapshot["turn_order"][0]["is_player"] is True
    restored = snapshot["turn_states"][hero.id]["pending_spell_reaction"]
    assert {key: restored[key] for key in prompt} == prompt
    assert restored["pending_reaction_id"].startswith("legacy-")
    assert restored["combat_id"] == str(combat.id)
    # A fighter's orphaned legacy trigger stays visible to its owner without
    # presenting an unavailable spell or blocking everyone else's actions.
    assert restored["can_react"] is False and restored["options"] == []
    await db_session.refresh(combat)
    assert combat.turn_states[hero.id]["pending_spell_reaction"] == prompt
    assert "pending_attack" not in snapshot["turn_states"]["foreign"]
    enemy = snapshot["entities"]["enemy"]
    assert enemy["actions"] == [{"name": "Bite"}] and enemy["resistances"] == ["fire"]
    assert "tactics" not in enemy
    state = initialize_gameplay(sample_session)
    state.world.facts["second-knows"] = WorldFact(id="second-knows", subject_id="gate", text="Second hero secret", visibility=FactVisibility(scope="characters", character_ids=[hero.id]))
    state.world.facts["foreign-knows"] = WorldFact(id="foreign-knows", subject_id="gate", text="Foreign secret", visibility=FactVisibility(scope="characters", character_ids=["foreign"]))
    write_gameplay_state(sample_session, state)
    await db_session.commit()
    session_snapshot = await client.get(f"/game/sessions/{sample_session.id}", headers=auth(sample_user))
    assert session_snapshot.status_code == 200, session_snapshot.text
    assert set(session_snapshot.json()["game_state"]["gameplay"]["world"]["facts"]) == {"second-knows"}


async def test_multiplayer_private_reaction_moves_to_current_controller(db_session, sample_session, sample_character, sample_user, second_hero):
    from models import SessionMember, User
    from datetime import datetime
    hero, _ = second_hero
    guest = User(id="controller-guest", username="controller-guest", password_hash="unused")
    db_session.add(guest)
    sample_session.is_multiplayer = True
    sample_session.host_user_id = sample_user.id
    db_session.add_all([
        SessionMember(session_id=sample_session.id, user_id=sample_user.id, character_id=sample_character.id, role="host", last_seen_at=datetime.utcnow()),
        SessionMember(session_id=sample_session.id, user_id=guest.id, role="player", last_seen_at=datetime.utcnow()),
    ])
    payload = {"reaction_prompt": {"reactor_character_id": hero.id, "trigger": "incoming_attack"}}
    await db_session.commit()
    assert (await _project_combat_event_for_user(db_session, sample_session, sample_user.id, payload))["reaction_prompt"]
    assert (await _project_combat_event_for_user(db_session, sample_session, guest.id, payload))["reaction_prompt"] is None
    set_character_control(sample_session, hero, user_id=guest.id)
    await db_session.commit()
    assert (await _project_combat_event_for_user(db_session, sample_session, sample_user.id, payload))["reaction_prompt"] is None
    assert (await _project_combat_event_for_user(db_session, sample_session, guest.id, payload))["reaction_prompt"]
    # A formerly AI sheet must also be offered its new human's optional save resource.
    from services.combat_bardic_spell_save_reaction_service import build_pending_bardic_spell_save_reaction
    hero.class_resources = {"bardic_inspiration": {"die": "d8", "uses_remaining": 1}}
    prompt = await build_pending_bardic_spell_save_reaction(
        db_session, session=sample_session, caster=sample_character, caster_entity_id=sample_character.id,
        pending={"target_ids": [hero.id], "spell_name": "Burning Hands", "spell_level": 1},
        spell={"save": "dex"}, damage_values=None, requesting_user_id=sample_user.id,
    )
    assert prompt and prompt["reactor_character_id"] == hero.id


async def test_second_hero_can_end_turn_with_legacy_initiative_flag(combat_turn_intent, client, sample_session, sample_user, second_hero):
    response = await client.post(f"/game/combat/{sample_session.id}/end-turn", headers=auth(sample_user), json=await combat_turn_intent(sample_session.id, {}))
    assert response.status_code == 200, response.text
    assert response.json()["next_turn_index"] == 1


async def test_second_hero_paladin_spends_own_smite_slot(combat_smite_intent, client, db_session, sample_session, sample_character, sample_user, second_hero, monkeypatch):
    from api.combat import smites
    hero, combat = second_hero
    hero.char_class = "Paladin"
    hero.level = max(2, hero.level)
    hero.spell_slots = {"1st": 1}
    combat.turn_states = {hero.id: {"pending_smite": {"target_id": "enemy", "is_crit": False}}}
    await db_session.commit()
    monkeypatch.setattr(smites, "narrate_action", AsyncMock(return_value="Smite"))
    response = await client.post(f"/game/combat/{sample_session.id}/smite", headers=auth(sample_user),
                                 json=await combat_smite_intent(sample_session.id, {'character_id': hero.id, 'target_id': 'enemy', 'slot_level': 1}))
    assert response.status_code == 200, response.text
    await db_session.refresh(hero)
    assert hero.spell_slots["1st"] == 0
    await db_session.refresh(combat)
    assert not combat.turn_states.get(sample_character.id, {}).get("pending_smite")


async def test_second_hero_gets_damage_reaction_and_recovers_it_after_refresh(combat_reaction_intent, client, db_session, sample_session, sample_user, second_hero, monkeypatch):
    from api.combat import ai_turn_attack, reactions
    from services import ai_combat_agent
    from services.combat_service import AttackResult
    hero, combat = second_hero
    hero.char_class = "Rogue"
    hero.level = 5
    hero.hp_current = 12
    combat.current_turn_index = 2
    await db_session.commit()
    monkeypatch.setattr(ai_combat_agent, "get_ai_decision", AsyncMock(return_value={
        "action_type": "attack", "target_id": hero.id, "action_name": "Bite", "reason": "target second hero"}))
    monkeypatch.setattr(ai_turn_attack.svc, "resolve_melee_attack", lambda *a, **kw: AttackResult(
        attack_roll={"hit": True, "is_crit": False, "is_fumble": False, "attack_total": 20, "target_ac": 10},
        damage=9, damage_roll={"formula": "1d8+1", "rolls": [8], "total": 9}, narration="hit"))
    monkeypatch.setattr(reactions, "narrate_action", AsyncMock(return_value="Dodge"))
    response = await client.post(f"/game/combat/{sample_session.id}/ai-turn", headers=auth(sample_user))
    assert response.status_code == 200, response.text
    assert response.json()["reaction_prompt"]["reactor_character_id"] == hero.id
    snapshot = await client.get(f"/game/combat/{sample_session.id}", headers=auth(sample_user))
    assert snapshot.json()["turn_states"][hero.id]["pending_attack_reaction"]
    response = await client.post(f"/game/combat/{sample_session.id}/reaction", headers=auth(sample_user),
                                 json=await combat_reaction_intent(sample_session.id, {'character_id': hero.id, 'target_id': 'enemy', 'reaction_type': 'uncanny_dodge'}))
    assert response.status_code == 200, response.text
    await db_session.refresh(hero)
    assert hero.hp_current == 8


async def test_combat_http_waits_for_control_change_before_loading_actor(client, db_session, sample_session, sample_character, sample_user, second_hero):
    import asyncio
    from services.gameplay_lock import gameplay_session_lock
    hero, combat = second_hero
    # Simulate a controller transaction holding the session lock. Combat must wait
    # before loading the old primary/current initiative, not overwrite it afterward.
    async with gameplay_session_lock(sample_session.id):
        request = asyncio.create_task(client.post(f"/game/combat/{sample_session.id}/action", headers=auth(sample_user),
                                                  json={"action_text": "dodge"}))
        await asyncio.sleep(0.05)
        assert not request.done()
        combat.current_turn_index = 1
        await db_session.commit()
    response = await asyncio.wait_for(request, timeout=5)
    assert response.status_code == 200, response.text
    await db_session.refresh(combat)
    assert combat.turn_states[sample_character.id]["action_used"]
    assert not combat.turn_states.get(hero.id, {}).get("action_used")
