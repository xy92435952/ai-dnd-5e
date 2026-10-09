"""Ancillary checks use server dice, the active actor and saved grapple state."""
import asyncio
import pytest
from api.auth import create_token
from models import Character, CombatState, SessionMember, User
from services.character_control_service import set_character_control
from services.gameplay_domain import read_gameplay_state

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("kind", ["grapple", "shove", "grapple_escape", "inspect"])
async def test_ancillary_replays_survive_later_pending_work_and_combat_deletion(
    client, db_session, minor_battle, combat_turn_intent, combat_server_dice, kind,
):
    session, hero, combat, headers = minor_battle
    hero.char_class, hero.level = "Fighter", 5
    hero.conditions = ["grappled"] if kind == "grapple_escape" else []
    hero.condition_durations = {"grappled": {"source_id": "enemy"}} if hero.conditions else {}
    await db_session.commit()
    endpoint = {"grapple": "grapple-shove", "shove": "grapple-shove", "grapple_escape": "grapple-escape", "inspect": "inspect"}[kind]
    body = ({"character_id": hero.id, "target_id": "enemy"} if kind == "inspect" else
            {} if kind == "grapple_escape" else {"action_type": kind, "target_id": "enemy"})
    intent = await combat_turn_intent(session.id, body)
    combat_server_dice(d20=[20] if kind == "inspect" else [20, 1])
    url = f"/game/combat/{session.id}/{endpoint}"
    attempts = await asyncio.gather(*(client.post(url, headers=headers, json=intent) for _ in range(3)))
    assert all(r.status_code == 200 for r in attempts), [r.text for r in attempts]
    assert all(r.json() == attempts[0].json() for r in attempts)
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert session.combat_revision == 1
    assert len(read_gameplay_state(session).adjudication.combat_commands) == 1
    if kind in {"grapple", "shove"}:
        assert combat.turn_states[hero.id]["attacks_made"] == 1
        assert combat.turn_states[hero.id]["action_used"] is False
    combat.current_turn_index = 1
    combat.turn_states = {**combat.turn_states, "enemy": {"pending_spell": {"id": "later"}}}
    await db_session.commit()
    replay = await client.post(url, headers=headers, json=intent)
    assert replay.status_code == 200 and replay.json() == attempts[0].json()
    stale = await client.post(url, headers=headers, json={**intent, "request_id": "late-new-check"})
    assert stale.status_code == 409
    changed = await client.post(url, headers=headers, json={**intent, "combat_id": "old-battle"})
    assert changed.status_code == 409
    session.combat_active = False
    await db_session.delete(combat)
    await db_session.commit()
    historical = await client.post(url, headers=headers, json=intent)
    assert historical.status_code == 200 and historical.json() == attempts[0].json()


async def test_extra_attack_is_available_after_replay_but_inspection_requires_whole_action(
    client, db_session, minor_battle, combat_turn_intent, combat_server_dice,
):
    session, hero, combat, headers = minor_battle
    hero.char_class, hero.level = "Fighter", 5
    await db_session.commit()
    combat_server_dice(d20=[20, 1, 20, 1])
    intent = await combat_turn_intent(session.id, {"action_type": "shove", "target_id": "enemy"})
    url = f"/game/combat/{session.id}"
    first = await client.post(url + "/grapple-shove", headers=headers, json=intent)
    assert first.status_code == 200, first.text
    replay = await client.post(url + "/grapple-shove", headers=headers, json=intent)
    assert replay.json() == first.json()
    inspect = await client.post(url + "/inspect", headers=headers,
        json=await combat_turn_intent(session.id, {"character_id": hero.id, "target_id": "enemy"}))
    assert inspect.status_code == 400
    second = await client.post(url + "/grapple-shove", headers=headers,
        json={**intent, "request_id": "second-attack"})
    assert second.status_code == 200, second.text
    await db_session.refresh(combat)
    assert combat.turn_states[hero.id]["attacks_made"] == 2
    assert combat.turn_states[hero.id]["action_used"] is True


async def test_inspection_replay_still_requires_control_of_original_actor(
    client, db_session, minor_battle, combat_turn_intent, combat_server_dice,
):
    session, hero, _, headers = minor_battle
    combat_server_dice(d20=[20])
    intent = await combat_turn_intent(session.id, {"character_id": hero.id, "target_id": "enemy"})
    url = f"/game/combat/{session.id}/inspect"
    first = await client.post(url, headers=headers, json=intent)
    assert first.status_code == 200 and first.json()["revealed_stats"], first.text
    await db_session.refresh(session)
    # AI control in solo still uses the owner as operator. Transfer to another
    # actual room operator to exercise loss of authority, not that intended rule.
    guest = User(id="inspect-guest", username="inspect-guest", password_hash="unused")
    session.is_multiplayer = True
    session.host_user_id = session.user_id
    db_session.add_all([guest,
        SessionMember(session_id=session.id, user_id=session.user_id, character_id=hero.id, role="host"),
        SessionMember(session_id=session.id, user_id=guest.id, role="player")])
    set_character_control(session, hero, user_id=guest.id)
    await db_session.commit()
    forbidden = await client.post(url, headers=headers, json=intent)
    assert forbidden.status_code == 403
    granted = await client.post(url, json=intent,
        headers={"Authorization": f"Bearer {create_token(guest.id, guest.username)}"})
    assert granted.status_code == 200 and granted.json() == first.json()
    await db_session.refresh(session)
    assert session.combat_revision == 1


@pytest.fixture
async def minor_battle(db_session, sample_session, sample_character, sample_user):
    sample_session.combat_active = True
    sample_session.game_state = {**sample_session.game_state, "enemies": [{
        "id": "enemy", "name": "Guard", "hp_current": 100, "cr": 8,
        "derived": {"hp_max": 100, "ac": 12, "ability_modifiers": {"str": 0, "dex": 0}},
    }]}
    combat = CombatState(session_id=sample_session.id, current_turn_index=0, round_number=1,
        turn_order=[{"character_id": sample_character.id, "is_player": True},
                    {"character_id": "enemy", "is_enemy": True}],
        turn_states={}, entity_positions={sample_character.id: {"x": 5, "y": 5}, "enemy": {"x": 6, "y": 5}})
    db_session.add(combat)
    await db_session.commit()
    headers = {"Authorization": f"Bearer {create_token(sample_user.id, sample_user.username)}"}
    return sample_session, sample_character, combat, headers


@pytest.mark.parametrize("field,value", [("dc", 0), ("d20_value", 20), ("second_d20_value", 20)])
async def test_inspect_cannot_override_dc_or_dice(combat_turn_intent, client, db_session, minor_battle, field, value):
    session, hero, combat, headers = minor_battle
    response = await client.post(f"/game/combat/{session.id}/inspect", headers=headers,
        json=await combat_turn_intent(session.id, {"character_id": hero.id, "target_id": "enemy", field: value}))
    assert response.status_code == 422, response.text
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert not (combat.turn_states or {}).get(hero.id, {}).get("action_used")
    assert "knowledge_state" not in session.game_state["enemies"][0]


async def test_inspect_rolls_disadvantage_and_proficiency_on_server(combat_turn_intent, client, db_session, minor_battle, combat_server_dice):
    session, hero, combat, headers = minor_battle
    hero.proficient_skills = ["调查"]
    hero.derived = {**hero.derived, "ability_modifiers": {"int": 3}}
    hero.conditions = ["poisoned"]
    await db_session.commit()
    combat_server_dice(d20=[19, 3])
    body = {"character_id": hero.id, "target_id": "enemy", "skill": "investigation"}
    result = await client.post(f"/game/combat/{session.id}/inspect", headers=headers, json=await combat_turn_intent(session.id, body))
    assert result.status_code == 200, result.text
    data = result.json()
    assert data["dc"] == 18
    assert data["check"]["d20"] == 3 and data["check"]["other_roll"] == 19
    assert data["check"]["proficient"] is True and data["check"]["modifier"] == 5
    assert data["check"]["total"] == 8 and data["success"] is False
    assert data["revealed_stats"] == []
    again = await client.post(f"/game/combat/{session.id}/inspect", headers=headers, json=await combat_turn_intent(session.id, body))
    assert again.status_code == 400


@pytest.mark.parametrize("endpoint,body", [
    ("end-turn", {"use_bardic_inspiration": True, "bardic_inspiration_roll": 8}),
    ("grapple-shove", {"action_type": "grapple", "target_id": "enemy", "use_cutting_words": True, "cutting_words_roll": 8}),
    ("grapple-escape", {"use_cutting_words": True, "cutting_words_roll": 8}),
])
async def test_other_client_dice_fail_before_any_mutation(combat_turn_intent, client, db_session, minor_battle, endpoint, body):
    session, hero, combat, headers = minor_battle
    hero.class_resources = {"bardic_inspiration_remaining": 2,
                            "bardic_inspiration": {"die": "d8", "uses_remaining": 1}}
    await db_session.commit()
    body = await combat_turn_intent(session.id, body)
    response = await client.post(f"/game/combat/{session.id}/{endpoint}", headers=headers, json=body)
    assert response.status_code == 422, response.text
    await db_session.refresh(combat)
    await db_session.refresh(hero)
    assert combat.current_turn_index == 0 and combat.turn_states == {}
    assert hero.class_resources["bardic_inspiration_remaining"] == 2
    assert hero.class_resources["bardic_inspiration"]["uses_remaining"] == 1


@pytest.mark.parametrize("action", ["grapple", "shove"])
async def test_contest_tie_preserves_previous_state(combat_turn_intent, client, db_session, minor_battle, combat_server_dice, action):
    session, hero, _, headers = minor_battle
    hero.derived = {**hero.derived, "ability_modifiers": {"str": 0, "dex": 0}}
    hero.proficient_skills = []
    await db_session.commit()
    combat_server_dice(d20=[12, 12])
    response = await client.post(f"/game/combat/{session.id}/grapple-shove", headers=headers,
        json=await combat_turn_intent(session.id, {"action_type": action, "target_id": "enemy"}))
    assert response.status_code == 200, response.text
    assert response.json()["success"] is False
    await db_session.refresh(session)
    assert session.game_state["enemies"][0].get("conditions", []) == []


async def test_solo_human_companion_grapples_as_current_actor(combat_turn_intent, client, db_session, minor_battle, sample_user, combat_server_dice):
    session, hero, combat, headers = minor_battle
    companion = Character(name="Companion", race="Human", char_class="Fighter", level=1,
        hp_current=12, is_player=False, session_id=session.id, ability_scores=hero.ability_scores,
        derived=hero.derived, proficient_skills=[])
    db_session.add(companion)
    await db_session.flush()
    session.game_state = {**session.game_state, "companion_ids": [companion.id]}
    set_character_control(session, companion, user_id=sample_user.id)
    combat.turn_order = [{"character_id": companion.id, "is_player": True}, {"character_id": "enemy", "is_enemy": True}]
    combat.entity_positions = {**combat.entity_positions, companion.id: {"x": 5, "y": 5}}
    await db_session.commit()
    combat_server_dice(d20=[20, 1])
    result = await client.post(f"/game/combat/{session.id}/grapple-shove", headers=headers,
        json=await combat_turn_intent(session.id, {"action_type": "grapple", "target_id": "enemy"}))
    assert result.status_code == 200, result.text
    assert result.json()["actor_id"] == companion.id and result.json()["success"] is True
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert combat.turn_states[companion.id]["attacks_made"] == 1
    assert not combat.turn_states.get(hero.id, {}).get("attacks_made")
    assert session.game_state["enemies"][0]["condition_durations"]["grappled"]["source_id"] == companion.id


@pytest.mark.parametrize("state,body,status", [
    ({"action_used": True}, {}, 400),
    ({"attacks_made": 1}, {}, 400),
    ({"reaction_used": True}, {"use_cutting_words": True}, 400),
    ({}, {"source_id": "easier-opponent"}, 409),
])
async def test_escape_checks_resources_and_saved_source_before_rolling(combat_turn_intent, client, db_session, minor_battle, monkeypatch, state, body, status):
    session, hero, combat, headers = minor_battle
    hero.conditions = ["grappled"]
    hero.condition_durations = {"grappled": {"source_id": "enemy"}}
    combat.turn_states = {hero.id: state}
    await db_session.commit()
    def no_roll(*args, **kwargs):
        raise AssertionError("Invalid escape must not roll")
    monkeypatch.setattr("api.combat.grapples.roll_skill_check", no_roll)
    result = await client.post(f"/game/combat/{session.id}/grapple-escape", headers=headers, json=await combat_turn_intent(session.id, body))
    assert result.status_code == status, result.text
    await db_session.refresh(hero)
    assert hero.conditions == ["grappled"]


async def test_escape_tie_fails_and_uses_full_action(combat_turn_intent, client, db_session, minor_battle, combat_server_dice):
    session, hero, combat, headers = minor_battle
    hero.conditions = ["grappled"]
    hero.condition_durations = {"grappled": {"source_id": "enemy"}}
    hero.derived = {**hero.derived, "ability_modifiers": {"str": 0, "dex": 0}}
    hero.proficient_skills = []
    await db_session.commit()
    combat_server_dice(d20=[12, 12])
    result = await client.post(f"/game/combat/{session.id}/grapple-escape", headers=headers, json=await combat_turn_intent(session.id, {}))
    assert result.status_code == 200, result.text
    assert result.json()["success"] is False
    await db_session.refresh(combat)
    await db_session.refresh(hero)
    assert hero.conditions == ["grappled"] and combat.turn_states[hero.id]["action_used"] is True
    retry = await client.post(f"/game/combat/{session.id}/grapple-escape", headers=headers, json=await combat_turn_intent(session.id, {}))
    assert retry.status_code == 400


async def test_cannot_grapple_after_spending_action_elsewhere(combat_turn_intent, client, db_session, minor_battle):
    session, hero, combat, headers = minor_battle
    combat.turn_states = {hero.id: {"action_used": True, "attacks_made": 0}}
    await db_session.commit()
    result = await client.post(f"/game/combat/{session.id}/grapple-shove", headers=headers,
        json=await combat_turn_intent(session.id, {"action_type": "grapple", "target_id": "enemy"}))
    assert result.status_code == 400, result.text


@pytest.mark.parametrize("metadata", [None, {"source_id": "missing-enemy"}])
async def test_legacy_missing_grapple_source_cannot_be_replaced_by_client(combat_turn_intent, client, db_session, minor_battle, metadata):
    session, hero, _, headers = minor_battle
    hero.conditions = ["grappled"]
    hero.condition_durations = {"grappled": metadata} if metadata else {}
    await db_session.commit()
    response = await client.post(f"/game/combat/{session.id}/grapple-escape", headers=headers,
        json=await combat_turn_intent(session.id, {"source_id": "enemy"}))
    assert response.status_code == 409, response.text
    await db_session.refresh(hero)
    assert hero.conditions == ["grappled"]


@pytest.mark.parametrize("action", ["grapple", "shove"])
async def test_cutting_words_resulting_in_tie_still_fails(combat_turn_intent, client, db_session, minor_battle, combat_server_dice, action):
    session, hero, _, headers = minor_battle
    hero.char_class, hero.subclass, hero.level = "Bard", "Lore", 5
    hero.class_resources = {"bardic_inspiration_remaining": 2}
    hero.derived = {**hero.derived, "ability_modifiers": {"str": 0, "dex": 0},
                    "subclass_effects": {"cutting_words": True, "inspiration_die": "d8"}}
    hero.proficient_skills = []
    await db_session.commit()
    combat_server_dice(d20=[12, 15], damage=[3])
    response = await client.post(f"/game/combat/{session.id}/grapple-shove", headers=headers,
        json=await combat_turn_intent(session.id, {"action_type": action, "target_id": "enemy", "use_cutting_words": True}))
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["success"] is False and data["target_roll"]["total"] == 12
    assert data["cutting_words"]["roll"] == 3
    await db_session.refresh(hero)
    assert hero.class_resources["bardic_inspiration_remaining"] == 1


@pytest.mark.parametrize("case", ["distance", "position_missing", "size", "shield", "two_weapons", "held_target", "self"])
async def test_grapple_admission_fails_without_dice_resources_or_receipt(
    client, db_session, minor_battle, combat_turn_intent, monkeypatch, case,
):
    session, hero, combat, headers = minor_battle
    target_id = "enemy"
    hero.char_class, hero.level = "Bard", 5
    hero.class_resources = {"bardic_inspiration_remaining": 2}
    if case == "distance":
        combat.entity_positions = {**combat.entity_positions, "enemy": {"x": 7, "y": 5}}
    elif case == "position_missing":
        combat.entity_positions = {hero.id: {"x": 5, "y": 5}}
    elif case == "size":
        session.game_state = {**session.game_state, "enemies": [{**session.game_state["enemies"][0], "size": "Huge"}]}
    elif case in {"shield", "two_weapons", "held_target"}:
        hero.equipment = {"weapons": [{"name": "Longsword", "equipped": True}]}
        if case == "shield":
            hero.equipment = {**hero.equipment, "shield": {"name": "Shield"}}
        elif case == "two_weapons":
            hero.equipment = {"weapons": [{"name": "Dagger", "equipped": True}] * 2}
        else:
            session.game_state = {**session.game_state, "enemies": [*session.game_state["enemies"],
                {"id": "held", "conditions": ["grappled"], "condition_durations": {"grappled": {"source_id": hero.id}}}]}
    elif case == "self":
        target_id = hero.id
    await db_session.commit()
    def no_roll(*args, **kwargs):
        pytest.fail("Invalid grapple must not roll dice")
    monkeypatch.setattr("services.combat_grapple_service.svc.resolve_grapple", no_roll)
    response = await client.post(f"/game/combat/{session.id}/grapple-shove", headers=headers,
        json=await combat_turn_intent(session.id, {"action_type": "grapple", "target_id": target_id, "use_cutting_words": True}))
    assert response.status_code == 400, response.text
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.class_resources["bardic_inspiration_remaining"] == 2
    assert combat.turn_states == {}


async def test_escape_removes_only_selected_grappler_and_replays(
    client, db_session, minor_battle, combat_turn_intent, combat_server_dice,
):
    session, hero, combat, headers = minor_battle
    hero.conditions = ["grappled"]
    hero.condition_durations = {"grappled": {"source_id": "enemy", "source_ids": ["enemy", "other"]}}
    session.game_state = {**session.game_state, "enemies": [*session.game_state["enemies"],
        {"id": "other", "name": "Other grappler", "hp_current": 10, "derived": {"ability_modifiers": {"str": 0}}}]}
    await db_session.commit()
    combat_server_dice(d20=[20, 1])
    intent = await combat_turn_intent(session.id, {"source_id": "other"})
    url = f"/game/combat/{session.id}/grapple-escape"
    result = await client.post(url, headers=headers, json=intent)
    assert result.status_code == 200, result.text
    assert result.json()["success"] is True
    assert result.json()["condition_result"]["removed"] is False
    await db_session.refresh(hero)
    assert hero.conditions == ["grappled"]
    assert hero.condition_durations["grappled"]["source_ids"] == ["enemy"]
    assert (await client.post(url, headers=headers, json=intent)).json() == result.json()
