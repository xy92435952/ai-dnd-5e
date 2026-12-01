import json
from unittest.mock import AsyncMock

import pytest

from api.auth import create_token
from models import Character, SessionMember, User
from schemas.gameplay import CreatureStatistics, FactVisibility, RestConditions, WorldEntity, WorldEvent, WorldFact, WorldPatch
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.world_state_service import advance_world_time, apply_world_patch, initialize_module_world

pytestmark = pytest.mark.integration


def auth(user):
    return {"Authorization": f"Bearer {create_token(user.id, user.username)}"}


def npc_rest_world(session):
    state = read_gameplay_state(session)
    for place in ('inn', 'street'):
        state.world.entities[place] = WorldEntity(id=place, kind='location', name=place)
    for identity in ('guard', 'visitor'):
        state.world.entities[identity] = WorldEntity(id=identity, kind='npc', name='守卫', location_id='inn',
            statistics=CreatureStatistics(hp_current=7))
        state.adjudication.npc_spell_grant_spent[identity] = {'Disguise Self:innate':1}
    return state


def plan_npc_rest(state, start_at, finish_at, *, start_id='start', finish_id='finish'):
    state.world.events[start_id] = WorldEvent(id=start_id, due_minute=start_at, description='守卫开始休息',
        npc_long_rest={'phase':'start','npc_id':'guard'})
    state.world.events[finish_id] = WorldEvent(id=finish_id, due_minute=finish_at, description='守卫结束休息',
        npc_long_rest={'phase':'finish','npc_id':'guard','start_event_id':start_id})


@pytest.mark.parametrize('interruption', [None, 'elsewhere', 'at_start', 'at_finish', 'moved', 'zero_hp', 'no_sleep'])
def test_npc_rest_requires_own_eight_hours_without_local_interruption(sample_session, interruption):
    state = npc_rest_world(sample_session)
    plan_npc_rest(state, 0, 480)
    if interruption in {'elsewhere','at_start','at_finish'}:
        state.world.events['z-alarm'] = WorldEvent(id='z-alarm',
            due_minute=0 if interruption == 'at_start' else 480, description='警报响起',
            interrupts_rest=True, rest_location_ids=['street' if interruption == 'elsewhere' else 'inn'])
    elif interruption == 'zero_hp':
        state.world.entities['guard'].state['hp_current'] = 0
    elif interruption == 'no_sleep':
        state.world.location_rest_conditions['inn'] = RestConditions(can_sleep=False)
    write_gameplay_state(sample_session, state)

    advance_world_time(sample_session, 479, source_action_id='wait-479')
    assert read_gameplay_state(sample_session).adjudication.npc_spell_grant_spent['guard'] == {'Disguise Self:innate':1}
    if interruption == 'moved':
        for place in ('street', 'inn'):
            apply_world_patch(sample_session, WorldPatch(entities=[
                WorldEntity(id='guard', kind='npc', name='守卫', location_id=place)
            ]), source_action_id='moved')
    advance_world_time(sample_session, 1, source_action_id='wait-480')
    state = read_gameplay_state(sample_session)
    success = interruption in (None, 'elsewhere')
    assert state.adjudication.npc_last_long_rest_finished == ({'guard':480} if success else {})
    assert not state.adjudication.npc_long_rests
    assert ('guard' not in state.adjudication.npc_spell_grant_spent) is success
    assert state.adjudication.npc_spell_grant_spent['visitor'] == {'Disguise Self:innate':1}


def test_npc_rest_requires_a_new_completed_plan_and_respects_the_day_limit(sample_session):
    state = npc_rest_world(sample_session)
    plan_npc_rest(state, 0, 480, start_id='start-first', finish_id='finish-first')
    plan_npc_rest(state, 480, 960, start_id='a-start-early', finish_id='finish-early')
    plan_npc_rest(state, 1440, 1920, start_id='start-next', finish_id='finish-next')
    write_gameplay_state(sample_session, state)
    advance_world_time(sample_session, 480, source_action_id='first-rest')
    state = read_gameplay_state(sample_session)
    assert state.adjudication.npc_last_long_rest_finished == {'guard':480}
    assert state.adjudication.npc_long_rests['guard'].event_id == 'a-start-early'
    state.adjudication.npc_spell_grant_spent['guard'] = {'Disguise Self:innate':1}
    write_gameplay_state(sample_session, state)
    advance_world_time(sample_session, 0, source_action_id='same-minute-retry')
    advance_world_time(sample_session, 1439, source_action_id='midnight-and-more')
    state = read_gameplay_state(sample_session)
    assert state.adjudication.npc_last_long_rest_finished == {'guard':480}
    assert state.adjudication.npc_spell_grant_spent['guard'] == {'Disguise Self:innate':1}
    advance_world_time(sample_session, 1, source_action_id='second-eligible-rest')
    state = read_gameplay_state(sample_session)
    assert state.adjudication.npc_last_long_rest_finished == {'guard':1920}
    assert state.adjudication.npc_spell_grant_spent == {'visitor':{'Disguise Self:innate':1}}


def test_unsigned_module_and_narrative_patch_cannot_invent_npc_rest(sample_session):
    from pydantic import ValidationError

    state = npc_rest_world(sample_session)
    plan_npc_rest(state, 0, 480)
    write_gameplay_state(sample_session, state)
    initialize_module_world(sample_session, {'gameplay_world':state.world.model_dump(mode='json')})
    advance_world_time(sample_session, 480, source_action_id='untrusted-rest-and-clock')
    state = read_gameplay_state(sample_session)
    assert state.adjudication.npc_spell_grant_spent['guard'] == {'Disguise Self:innate':1}
    assert not state.adjudication.npc_last_long_rest_finished
    assert all(event.npc_long_rest is None for event in state.world.events.values())
    with pytest.raises(ValidationError):
        WorldPatch.model_validate({'npc_long_rest':{'npc_id':'guard','phase':'start'}})


async def test_actual_encounter_cancels_a_rest_even_if_combat_ends_before_the_finish(
        client, db_session, sample_session, sample_user, sample_character, sample_module):
    from models import CombatState
    from sqlalchemy import select
    from services.game_combat_setup_service import init_combat

    state = npc_rest_world(sample_session)
    plan_npc_rest(state, 0, 480)
    write_gameplay_state(sample_session, state)
    advance_world_time(sample_session, 1, source_action_id='rest-begins')
    assert 'guard' in read_gameplay_state(sample_session).adjudication.npc_long_rests
    sample_module.parsed_content = {'monsters':[{'id':'guard','name':'守卫','hp':7,'ac':12}]}
    await init_combat(session=sample_session, initial_enemies=[{'monster_id':'guard','name':'守卫'}],
        characters=[sample_character], module=sample_module, db=db_session)
    combat = (await db_session.scalars(select(CombatState).where(CombatState.session_id == sample_session.id))).one()
    assert sample_session.game_state['enemies'][0]['source_monster_id'] == 'guard'
    assert not read_gameplay_state(sample_session).adjudication.npc_long_rests
    await db_session.commit()
    response = await client.post(f'/game/combat/{sample_session.id}/end', headers=auth(sample_user),
        json={'request_id':'resolve-battle','combat_id':str(combat.id)})
    assert response.status_code == 200, response.text
    await db_session.refresh(sample_session)
    advance_world_time(sample_session, 479, source_action_id='missed-npc-finish')
    assert read_gameplay_state(sample_session).adjudication.npc_spell_grant_spent['guard'] == {'Disguise Self:innate':1}


async def test_long_rest_advances_time_once_and_enforces_daily_limit(client, db_session, sample_session, sample_user, sample_character):
    sample_character.hp_current = 1
    sample_character.class_resources = {'maneuvers_known': ['trip', 'precision', 'riposte'],
        'feature_choices': {'saved_choice': 'preserve'}, 'second_wind_used': True}
    await db_session.commit()
    url = f"/game/sessions/{sample_session.id}/rest"
    first = await client.post(url, headers=auth(sample_user), json={"request_id": "rest-1"})
    retry = await client.post(url, headers=auth(sample_user), json={"request_id": "rest-1"})
    assert first.status_code == retry.status_code == 200, first.text
    assert first.json() == retry.json()
    assert first.json()["elapsed_minutes"] == 480
    assert first.json()["characters"][0]["hp_current"] == 12
    await db_session.refresh(sample_character)
    assert sample_character.class_resources['maneuvers_known'] == ['trip', 'precision', 'riposte']
    assert sample_character.class_resources['feature_choices'] == {'saved_choice': 'preserve'}
    assert sample_character.class_resources['second_wind_used'] is False
    denied = await client.post(url, headers=auth(sample_user), json={"request_id": "rest-2"})
    assert denied.status_code == 409
    await db_session.refresh(sample_session)
    assert read_gameplay_state(sample_session).world.clock.elapsed_minutes == 480
    advance_world_time(sample_session, 960, source_action_id="travel")
    await db_session.commit()
    next_day = await client.post(url, headers=auth(sample_user), json={"request_id": "rest-3"})
    assert next_day.status_code == 200, next_day.text
    assert next_day.json()["world_time_minutes"] == 1920


@pytest.mark.parametrize("blocked", ["combat", "check", "reaction", "zero_hp"])
async def test_rest_cannot_bypass_pending_gameplay(client, db_session, sample_session, sample_character, sample_user, declare_check, blocked):
    if blocked == "combat":
        sample_session.combat_active = True
    elif blocked == "check":
        await declare_check(sample_session)
    elif blocked == "reaction":
        sample_session.game_state = {**sample_session.game_state, "pending_exploration_reaction": {"id": "fall"}}
    else:
        sample_character.hp_current = 0
    await db_session.commit()
    result = await client.post(f"/game/sessions/{sample_session.id}/rest", headers=auth(sample_user))
    assert result.status_code == 409, result.text
    await db_session.refresh(sample_session)
    assert read_gameplay_state(sample_session).world.clock.elapsed_minutes == 0


async def test_short_rest_uses_explicit_hit_dice_and_never_rolls_from_client(client, db_session, sample_session, sample_character, sample_user, monkeypatch):
    from api.game_routes import campaign
    sample_character.hp_current = 1
    sample_character.level = 3
    sample_character.hit_dice_remaining = 3
    await db_session.commit()
    monkeypatch.setattr(campaign, "roll_dice", lambda notation: {"total": 2, "rolls": [2]})
    url = f"/game/sessions/{sample_session.id}/rest?rest_type=short"
    no_dice = await client.post(url, headers=auth(sample_user), json={"request_id": "short-0"})
    assert no_dice.status_code == 200, no_dice.text
    assert no_dice.json()["characters"][0]["hp_current"] == 1
    selected = await client.post(url, headers=auth(sample_user), json={"request_id": "short-2", "hit_dice": {sample_character.id: 2}})
    assert selected.status_code == 200, selected.text
    result = selected.json()["characters"][0]
    assert result["hit_dice_spent"] == 2
    assert result["hit_dice_remaining"] == 1
    assert result["hp_current"] == 9
    assert result["hit_die_rolls"] == [2, 2]
    retry = await client.post(url, headers=auth(sample_user), json={"request_id": "short-2", "hit_dice": {sample_character.id: 2}})
    assert retry.json() == selected.json()


async def test_world_event_interrupts_rest_without_resource_benefit_or_secret_leak(client, db_session, sample_session, sample_character, sample_user):
    sample_character.hp_current = 3
    core = read_gameplay_state(sample_session)
    core.world.events["ambush"] = WorldEvent(id="ambush", due_minute=30, description="The patrol reaches the refuge.", interrupts_rest=True,
        effects=WorldPatch(facts=[WorldFact(id="hidden-villain", subject_id="villain", text="SECRET_VILLAIN_ROUTE", visibility=FactVisibility(scope="dm"))]))
    write_gameplay_state(sample_session, core)
    await db_session.commit()
    result = await client.post(f"/game/sessions/{sample_session.id}/rest", headers=auth(sample_user), json={"request_id": "interrupted"})
    assert result.status_code == 200, result.text
    assert result.json()["interrupted"] is True
    assert result.json()["elapsed_minutes"] == 30
    assert result.json()["characters"][0]["hp_current"] == 3
    await db_session.refresh(sample_session)
    core = read_gameplay_state(sample_session)
    assert core.world.events["ambush"].fired
    assert not core.world.clock.last_long_rest_started
    restored = await client.get(f"/game/sessions/{sample_session.id}", headers=auth(sample_user))
    assert "SECRET_VILLAIN_ROUTE" not in restored.text
    assert restored.json()["game_state"]["gameplay"]["world"]["facts"]["event:ambush"]["updated_at_minute"] == 30


async def test_multiplayer_requires_each_controller_agreement_and_own_resource_choice(client, db_session, sample_session, sample_character, sample_user):
    guest = User(id="rest-guest", username="rest-guest", password_hash="unused")
    guest_char = Character(id="rest-guest-char", user_id=guest.id, session_id=sample_session.id, is_player=True, name="Guest", race="Human", char_class="Fighter", level=1, hp_current=2, derived=sample_character.derived, ability_scores=sample_character.ability_scores)
    sample_session.is_multiplayer = True
    sample_session.host_user_id = sample_user.id
    sample_session.room_code = "345678"
    db_session.add_all([guest, guest_char,
        SessionMember(session_id=sample_session.id, user_id=sample_user.id, character_id=sample_character.id, role="host"),
        SessionMember(session_id=sample_session.id, user_id=guest.id, character_id=guest_char.id, role="player")])
    await db_session.commit()
    url = f"/game/sessions/{sample_session.id}/rest?rest_type=short"
    forbidden = await client.post(url, headers=auth(sample_user), json={"hit_dice": {guest_char.id: 1}})
    assert forbidden.status_code == 403
    proposal = await client.post(url, headers=auth(sample_user), json={"request_id": "party-rest"})
    assert proposal.status_code == 200, proposal.text
    assert proposal.json()["status"] == "awaiting_consent"
    await db_session.refresh(sample_session)
    assert read_gameplay_state(sample_session).world.clock.elapsed_minutes == 0
    action = await client.post("/game/action", headers=auth(sample_user), json={"session_id": sample_session.id, "action_text": "walk away"})
    assert action.status_code == 409
    accepted = await client.post(url, headers=auth(guest), json={"proposal_id": "party-rest", "hit_dice": {guest_char.id: 1}})
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["status"] == "completed"
    assert accepted.json()["world_time_minutes"] == 60
    assert next(c for c in accepted.json()["characters"] if c["character_id"] == guest_char.id)["hit_dice_spent"] == 1


async def test_action_persists_world_facts_and_time_after_resolution_only(client, db_session, sample_session, sample_user, monkeypatch):
    from services.langgraph_client import langgraph_client
    patch = {"facts": [{"id": "promise", "subject_id": "guard", "text": "The guard promised safe passage."}]}
    dm = AsyncMock(return_value={"success": True, "result": json.dumps({"narrative": "The guard agrees.", "needs_check": {"required": False}, "state_delta": {"world_changes": patch, "time_cost_minutes": 10}})})
    monkeypatch.setattr(langgraph_client, "call_dm_agent", dm)
    result = await client.post("/game/action", headers=auth(sample_user), json={"session_id": sample_session.id, "action_text": "Negotiate", "idempotency_key": "guard-promise"})
    assert result.status_code == 200, result.text
    await db_session.refresh(sample_session)
    core = read_gameplay_state(sample_session)
    assert core.world.clock.elapsed_minutes == 10
    assert core.world.facts["promise"].source_action_id
    await client.post("/game/action", headers=auth(sample_user), json={"session_id": sample_session.id, "action_text": "Negotiate", "idempotency_key": "guard-promise"})
    await db_session.refresh(sample_session)
    assert read_gameplay_state(sample_session).world.clock.elapsed_minutes == 10


async def test_short_rest_can_spend_dice_sequentially_without_extra_time_or_resources(client, db_session, sample_session, sample_character, sample_user, monkeypatch):
    from services import character_rest_service
    monkeypatch.setattr(character_rest_service, "roll_dice", lambda notation: {"total": 1, "rolls": [1]})
    sample_character.level = 3
    sample_character.hp_current = 1
    sample_character.hit_dice_remaining = 3
    await db_session.commit()
    rest = await client.post(f"/game/sessions/{sample_session.id}/rest?rest_type=short", headers=auth(sample_user), json={"request_id": "sequential"})
    assert rest.status_code == 200, rest.text
    await db_session.refresh(sample_character)
    sample_character.class_resources = {**sample_character.class_resources, "second_wind_used": True}
    await db_session.commit()
    url = f"/game/sessions/{sample_session.id}/rest/sequential/hit-die"
    payload = {"character_id": sample_character.id, "request_id": "die-1"}
    first = await client.post(url, headers=auth(sample_user), json=payload)
    replay = await client.post(url, headers=auth(sample_user), json=payload)
    assert first.status_code == replay.status_code == 200, first.text
    assert first.json() == replay.json()
    assert first.json()["hp_current"] == 4
    second = await client.post(url, headers=auth(sample_user), json={**payload, "request_id": "die-2"})
    assert second.json()["hp_current"] == 7
    await db_session.refresh(sample_character)
    await db_session.refresh(sample_session)
    assert sample_character.hit_dice_remaining == 1
    assert sample_character.class_resources["second_wind_used"] is True
    assert read_gameplay_state(sample_session).world.clock.elapsed_minutes == 60
    action = await client.post("/game/action", headers=auth(sample_user), json={"session_id": sample_session.id, "action_text": "继续出发"})
    assert action.status_code == 200, action.text
    rejected = await client.post(url, headers=auth(sample_user), json={**payload, "request_id": "die-3"})
    assert rejected.status_code == 409
    old_retry = await client.post(url, headers=auth(sample_user), json=payload)
    assert old_retry.json() == first.json()


async def test_long_rest_preserves_unexpired_conditions_and_needs_food_water_for_exhaustion(client, db_session, sample_session, sample_character, sample_user):
    sample_character.conditions = ["poisoned", "charmed", "stunned", "exhaustion"]
    sample_character.condition_durations = {"charmed": {"duration_rounds": 10}, "stunned": 5000, "exhaustion_level": 2}
    core = read_gameplay_state(sample_session)
    core.world.rest_conditions.food_available = False
    write_gameplay_state(sample_session, core)
    await db_session.commit()
    response = await client.post(f"/game/sessions/{sample_session.id}/rest", headers=auth(sample_user))
    assert response.status_code == 200, response.text
    await db_session.refresh(sample_character)
    assert sample_character.conditions == ["poisoned", "stunned", "exhaustion"]
    assert sample_character.condition_durations == {"stunned": 200, "exhaustion_level": 2}
    assert response.json()["characters"][0]["conditions_removed"] == ["charmed"]


async def test_rest_site_cannot_grant_long_rest_without_sleep(client, db_session, sample_session, sample_user):
    core = read_gameplay_state(sample_session)
    core.world.rest_conditions.can_sleep = False
    write_gameplay_state(sample_session, core)
    await db_session.commit()
    url = f"/game/sessions/{sample_session.id}/rest"
    denied = await client.post(url, headers=auth(sample_user))
    assert denied.status_code == 409
    short = await client.post(url + "?rest_type=short", headers=auth(sample_user))
    assert short.status_code == 200, short.text
    assert short.json()["elapsed_minutes"] == 60
