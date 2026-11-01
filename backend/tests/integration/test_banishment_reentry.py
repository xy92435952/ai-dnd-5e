"""Actual encounter replacement and world-effect reentry, without recasting."""
from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from models import CombatState
from services.banishment_continuation_service import LEDGER, records, advance_world_banishments
from services.banishment_reentry_service import resume_world_banishments
from services.combat_banishment_service import LEDGER_KEY, end_banishments_for_caster
from services.long_casting_clock_service import enter_combat_clock, world_tick
from services.game_combat_setup_service import init_combat
from services.character_roster import CharacterRoster
from tests.integration.test_banishment_world_presence import setup as begin
from tests.integration.test_banishment_continuation import stage, tick
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def replace(db, session, *, commit=True):
    await init_combat(session=session, initial_enemies=[{'name': 'New guard', 'hp': 100}],
        characters=await CharacterRoster(db, session).party(), module=None, db=db)
    if commit:
        await db.commit()
        await db.refresh(session)
    return await db.scalar(select(CombatState).where(CombatState.session_id == session.id))


@pytest.mark.parametrize('character', [False, True])
@pytest.mark.parametrize('native', ['material', 'astral'])
@pytest.mark.parametrize('final', [0, 1])
async def test_replacement_owns_original_instance_once_and_keeps_absent_initiative(
        client, db_session, fighter_battle, character, native, final):
    session, hero, old, headers = fighter_battle
    source, target = await begin(db_session, fighter_battle, native=native, character=character)
    enter_combat_clock(session, old)
    old.turn_states = {hero.id: {'action_used': True}} if final else {}
    before = deepcopy((hero.hp_current, hero.spell_slots, hero.class_resources,
        session.game_state['enemies'][0]['class_resources']))
    old_id = old.id
    new = await replace(db_session, session)
    assert new.id != old_id and await db_session.get(CombatState, old_id) is None
    row = next(iter(records(session)['casts'].values()))
    assert row['phase'] == 'combat_owned' and row['combat_owner'] == new.id
    assert row['combat_id'] == old_id and row['cast_id'] == 'world-presence'
    cast = new.grid_data[LEDGER_KEY]['casts'][row['combat_cast_id']]
    assert cast['concentration_instance_id'] == row['cast']['concentration_instance_id']
    assert cast['start']['round'] + 10 - new.round_number == 10 - final
    assert [turn['character_id'] for turn in new.turn_order].count(target) == 1
    assert target not in new.entity_positions and world_tick(session) == final
    await db_session.refresh(hero)
    assert (hero.hp_current, hero.spell_slots, hero.class_resources) == before[:3]
    from services.stoneskin_presence_service import resolve_stoneskin_entity
    actor = await resolve_stoneskin_entity(db_session, session, session.game_state['enemies'], target if not character else source)
    assert actor['class_resources'] == before[3]
    saved = deepcopy(session.game_state)
    assert await resume_world_banishments(db_session, session, new) == []
    assert await advance_world_banishments(db_session, session) == []
    for url in (f'/game/sessions/{session.id}', f'/game/combat/{session.id}'):
        response = await client.get(url, headers=headers)
        assert response.status_code == 200, response.text
        for private in (LEDGER, 'world_origin_record_id', 'source_combat_id', 'source_cast_id'):
            assert private not in response.text
    await db_session.refresh(session)
    assert session.game_state == saved


async def test_world_elapsed_then_http_source_end_restores_original_identity(client, db_session, fighter_battle):
    session, hero, _, headers = fighter_battle
    key, _, target = await stage(db_session, fighter_battle, remove_enemies=True)
    await tick(db_session, session, 3)
    new = await replace(db_session, session)
    row = records(session)['casts'][key]
    cast = new.grid_data[LEDGER_KEY]['casts'][row['combat_cast_id']]
    assert cast['start']['round'] + 10 - new.round_number == 7
    url = f'/game/combat/{session.id}/concentration/end'
    body = {'combat_id': new.id, 'character_id': hero.id, 'request_id': str(uuid4())}
    first = await client.post(url, headers=headers, json=body)
    assert first.status_code == 200, first.text
    assert (await client.post(url, headers=headers, json=body)).json() == first.json()
    await db_session.refresh(session)
    await db_session.refresh(new)
    row = records(session)['casts'][key]
    assert row['phase'] == 'finished'
    assert row['cast']['targets'][target]['status'] == 'returned'
    assert new.entity_positions[target] == {'x': 6, 'y': 5}
    actor = next(e for e in session.game_state['enemies'] if e['id'] == target)
    assert 'banishment' not in actor['class_resources'] and 'incapacitated' not in actor['conditions']
    assert world_tick(session) == 3


async def test_second_replacement_keeps_single_canonical_record_and_remaining_time(db_session, fighter_battle):
    session, hero, old, _ = fighter_battle
    await begin(db_session, fighter_battle, native='astral')
    enter_combat_clock(session, old)
    old.turn_states = {hero.id: {'action_used': True}}
    new = await replace(db_session, session)
    current = new.turn_order[new.current_turn_index]['character_id']
    new.turn_states = {current: {'action_used': True}}
    next_combat = await replace(db_session, session)
    assert len(records(session)['casts']) == 1
    row = next(iter(records(session)['casts'].values()))
    assert row['combat_id'] == old.id and row['combat_owner'] == next_combat.id
    cast = next(iter(next_combat.grid_data[LEDGER_KEY]['casts'].values()))
    assert cast['start']['round'] + 10 - next_combat.round_number == 8
    assert world_tick(session) == 2
    assert [e['id'] for e in session.game_state['enemies']].count('target') == 1


async def test_other_location_keeps_world_owner_until_original_location_revisited(db_session, fighter_battle):
    session, _, _, _ = fighter_battle
    key, _, target = await stage(db_session, fighter_battle, remove_enemies=True)
    session.current_scene = 'Tower'
    session.game_state = {**session.game_state, 'location_graph': {'current_location_id': 'tower'}}
    elsewhere = await replace(db_session, session)
    assert records(session)['casts'][key]['phase'] == 'active'
    assert target not in {turn['character_id'] for turn in elsewhere.turn_order}
    session.current_scene = 'Mine entrance'
    session.game_state = {**session.game_state, 'location_graph': {'current_location_id': 'mine'}}
    returned = await replace(db_session, session)
    assert records(session)['casts'][key]['combat_owner'] == returned.id
    assert target in {turn['character_id'] for turn in returned.turn_order}
    assert target not in returned.entity_positions


async def test_replacement_rollback_preserves_original_clock_markers_and_owner(db_session, fighter_battle):
    session, hero, old, _ = fighter_battle
    await begin(db_session, fighter_battle, native='astral')
    enter_combat_clock(session, old)
    old.turn_states = {hero.id: {'action_used': True}}
    await db_session.commit()
    session_id, old_id, hero_id = session.id, old.id, hero.id
    before = deepcopy((session.game_state, old.grid_data, old.entity_positions, hero.class_resources))
    await replace(db_session, session, commit=False)
    await db_session.rollback()
    from models import Session, Character
    restored = await db_session.get(Session, session_id)
    original = await db_session.get(CombatState, old_id)
    actor = await db_session.get(Character, hero_id)
    assert deepcopy((restored.game_state, original.grid_data, original.entity_positions, actor.class_resources)) == before
    assert world_tick(restored) == 0 and LEDGER not in restored.game_state


async def test_queued_original_return_consequence_blocks_replacement(db_session, fighter_battle):
    session, hero, old, _ = fighter_battle
    source, _ = await begin(db_session, fighter_battle, native='material')
    old.grid_data = {**old.grid_data, '6_5': {'terrain': 'hazard', 'damage': '1d6', 'damage_type': 'fire'}}
    await end_banishments_for_caster(db_session, session=session, combat=old, caster_id=source)
    from services.combat_banishment_return_hazard_service import has_unfinished_returns
    assert has_unfinished_returns(old)
    await db_session.commit()
    before = deepcopy((session.game_state, old.grid_data, old.entity_positions))
    with pytest.raises(HTTPException) as error:
        await replace(db_session, session)
    assert error.value.status_code == 409
    await db_session.rollback()
    await db_session.refresh(session)
    await db_session.refresh(old)
    assert (session.game_state, old.grid_data, old.entity_positions) == before


@pytest.mark.parametrize('native', ['material', 'astral'])
async def test_reentered_effect_expires_through_actual_http_turns_without_double_clock(
        client, db_session, fighter_battle, monkeypatch, combat_turn_intent, native):
    session, hero, old, headers = fighter_battle
    await begin(db_session, fighter_battle, native=native)
    enter_combat_clock(session, old)
    old.turn_states = {hero.id: {'action_used': True}}
    new = await replace(db_session, session)
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', AsyncMock(return_value={'action_type': 'dodge', '_planned': True}))
    for _ in range(45):
        await db_session.refresh(session)
        if next(iter(records(session)['casts'].values()))['phase'] == 'finished':
            break
        await db_session.refresh(new)
        current = new.turn_order[new.current_turn_index]['character_id']
        route = 'end-turn' if current == hero.id else 'ai-turn'
        body = await combat_turn_intent(session.id)
        response = await client.post(f'/game/combat/{session.id}/{route}', headers=headers, json=body)
        assert response.status_code == 200, response.text
    else:
        pytest.fail('Reentered effect did not expire within its real turn budget')
    row = next(iter(records(session)['casts'].values()))
    assert row['cast']['targets']['target']['status'] == ('returned' if native == 'material' else 'departed')
    assert row['cast']['targets']['target']['full_duration'] is True
    assert world_tick(session) == 10
    await db_session.refresh(hero)
    assert hero.concentration is None


@pytest.mark.parametrize('after_commit', [False, True])
async def test_reentered_return_hazard_and_original_request_recover_once(
        client, db_session, fighter_battle, monkeypatch, after_commit, combat_server_dice):
    from api.combat import concentration
    session, hero, old, headers = fighter_battle
    await begin(db_session, fighter_battle, native='astral')
    enter_combat_clock(session, old)
    new = await replace(db_session, session)
    new.grid_data = {**new.grid_data, '6_5': {'terrain': 'hazard', 'damage': '1d6', 'damage_type': 'fire'}}
    await db_session.commit()
    body = {'combat_id': new.id, 'character_id': hero.id, 'request_id': str(uuid4())}
    url = f'/game/combat/{session.id}/concentration/end'
    original = concentration.commit_revisioned
    async def fault(db, session, **kwargs):
        if after_commit:
            await original(db, session, **kwargs)
        raise RuntimeError('reentered return interrupted')
    monkeypatch.setattr(concentration, 'commit_revisioned', fault)
    combat_server_dice(damage=[5])
    with pytest.raises(RuntimeError, match='reentered return interrupted'):
        await client.post(url, headers=headers, json=body)
    monkeypatch.setattr(concentration, 'commit_revisioned', original)
    await db_session.refresh(session)
    row = next(iter(records(session)['casts'].values()))
    assert row['phase'] == ('finished' if after_commit else 'combat_owned')
    target = next(e for e in session.game_state['enemies'] if e['id'] == 'target')
    assert target['hp_current'] == (995 if after_commit else 1000)
    combat_server_dice(damage=[5])
    result = await client.post(url, headers=headers, json=body)
    assert result.status_code == 200, result.text
    assert (await client.post(url, headers=headers, json=body)).json() == result.json()
    await db_session.refresh(session)
    await db_session.refresh(new)
    assert next(e for e in session.game_state['enemies'] if e['id'] == 'target')['hp_current'] == 995
    cast = next(iter(new.grid_data[LEDGER_KEY]['casts'].values()))
    assert cast['targets']['target']['return_event']['status'] == 'complete'
    assert len(result.json()['banishment_return']['hazards']) == 1
    assert world_tick(session) == 0


async def test_offboard_original_caster_ends_reentered_effect_on_world_death(db_session, fighter_battle):
    import json
    from services.state_applicator import StateApplicator
    session, hero, old, _ = fighter_battle
    await begin(db_session, fighter_battle, character=True, native='astral')
    enter_combat_clock(session, old)
    new = await replace(db_session, session)
    assert 'target' not in {e['id'] for e in session.game_state['enemies']}
    await StateApplicator(db_session).apply(session, json.dumps({'narrative': 'The source falls.',
        'state_delta': {'world_changes': {'entities': [{'id': 'sentinel', 'name': 'Sentinel', 'kind': 'npc',
            'state': {'hp_current': 0, 'dead': True, 'life_state': 'dead'}}]}}}), characters=[hero])
    await db_session.commit()
    await db_session.refresh(session)
    await db_session.refresh(new)
    await db_session.refresh(hero)
    row = next(iter(records(session)['casts'].values()))
    assert row['phase'] == 'finished' and row['cast']['targets'][hero.id]['status'] == 'returned'
    assert hero.id in new.entity_positions and 'banishment' not in hero.class_resources


async def test_new_same_name_concentration_cannot_finish_reentered_old_instance(db_session, fighter_battle):
    from services.combat_banishment_service import advance_banishments
    from services.concentration_identity_service import record_concentration_transition, INSTANCE_KEY
    session, hero, old, _ = fighter_battle
    await begin(db_session, fighter_battle, native='astral')
    enter_combat_clock(session, old)
    new = await replace(db_session, session)
    record_concentration_transition(hero, 'Banishment')
    replacement = deepcopy(hero.class_resources[INSTANCE_KEY])
    await advance_banishments(db_session, session=session, combat=new)
    await db_session.commit()
    await db_session.refresh(session)
    await db_session.refresh(hero)
    row = next(iter(records(session)['casts'].values()))
    assert row['phase'] == 'finished' and not row['cast']['targets']['target']['full_duration']
    assert hero.class_resources[INSTANCE_KEY] == replacement and hero.concentration == 'Banishment'


@pytest.mark.parametrize('accept', [False, True])
async def test_reentered_return_keeps_ready_reaction_and_parent_replay(
        client, db_session, fighter_battle, combat_server_dice, accept):
    from services.combat_ready_action_service import build_ready_attack_payload
    from tests.integration.test_turn_start_indomitable_hazards import choice
    session, hero, old, headers = fighter_battle
    await begin(db_session, fighter_battle, native='astral')
    enter_combat_clock(session, old)
    new = await replace(db_session, session)
    new.entity_positions = {**new.entity_positions, hero.id: {'x': 5, 'y': 5}}
    new.turn_states = {hero.id: {'ready_action': build_ready_attack_payload(actor_id=hero.id,
        actor_name=hero.name, target_id='target', target_name='Returning target',
        trigger_match='any_movement', is_ranged=False)}}
    await db_session.commit()
    body = {'combat_id': new.id, 'character_id': hero.id, 'request_id': str(uuid4())}
    url = f'/game/combat/{session.id}'
    first = await client.post(url + '/concentration/end', headers=headers, json=body)
    assert first.status_code == 200, first.text
    prompt = first.json()['reaction_prompt']
    assert prompt and prompt['trigger'] == 'readied_attack', first.text
    await db_session.refresh(new)
    command = choice(hero, new, prompt, 'ready_attack' if accept else 'decline')
    combat_server_dice(d20=[18], damage=[3])
    result = await client.post(url + '/reaction', headers=headers, json=command)
    assert result.status_code == 200 and not result.json()['reaction_prompt'], result.text
    assert (await client.post(url + '/reaction', headers=headers, json=command)).json() == result.json()
    replay = await client.post(url + '/concentration/end', headers=headers, json=body)
    assert replay.status_code == 200 and not replay.json()['reaction_prompt'], replay.text
    assert len(replay.json()['banishment_return']['ready_action_results']) == 1
    await db_session.refresh(session)
    await db_session.refresh(new)
    assert bool(new.turn_states[hero.id].get('reaction_used')) is accept
    assert (next(e for e in session.game_state['enemies'] if e['id'] == 'target')['hp_current'] < 1000) is accept


async def test_world_waiting_return_uses_new_battlefield_without_becoming_permanent(
        client, db_session, fighter_battle, monkeypatch, combat_turn_intent):
    from services.combat_concentration_effect_service import set_concentration_with_cleanup
    session, hero, _, headers = fighter_battle
    key, _, target = await stage(db_session, fighter_battle, native='astral', remove_enemies=True)
    ledger = deepcopy(session.game_state[LEDGER])
    ledger['casts'][key]['arena']['grid_data'] = {f'{x}_{y}': 'wall' for y in range(12) for x in range(20)}
    session.game_state = {**session.game_state, LEDGER: ledger}
    await set_concentration_with_cleanup(db_session, session, hero, None)
    assert records(session)['casts'][key]['phase'] == 'return_pending'
    new = await replace(db_session, session)
    assert records(session)['casts'][key]['phase'] == 'combat_owned' and target not in new.entity_positions
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', AsyncMock(return_value={'action_type': 'dodge', '_planned': True}))
    body = await combat_turn_intent(session.id)
    route = 'end-turn' if new.turn_order[0]['character_id'] == hero.id else 'ai-turn'
    response = await client.post(f'/game/combat/{session.id}/{route}', headers=headers, json=body)
    assert response.status_code == 200, response.text
    await db_session.refresh(session)
    await db_session.refresh(new)
    row = records(session)['casts'][key]
    assert row['phase'] == 'finished' and row['cast']['targets'][target]['status'] == 'returned'
    assert row['cast']['targets'][target]['full_duration'] is False
    assert target in new.entity_positions


async def test_closing_imported_combat_clock_returns_effect_to_world_once(db_session, fighter_battle):
    from services.long_casting_clock_service import leave_combat_clock
    session, _, old, _ = fighter_battle
    await begin(db_session, fighter_battle, native='astral')
    enter_combat_clock(session, old)
    new = await replace(db_session, session)
    current = new.turn_order[new.current_turn_index]['character_id']
    new.turn_states = {current: {'action_used': True}}
    assert await leave_combat_clock(db_session, session, new) == 1
    assert await leave_combat_clock(db_session, session, new) == 0
    row = next(iter(records(session)['casts'].values()))
    assert row['phase'] == 'active' and row['clock']['remaining_rounds'] == 9
    assert row['combat_id'] == old.id and 'combat_owner' not in row
    await db_session.delete(new)
    session.combat_active = False
    await tick(db_session, session, 9)
    await db_session.commit()
    await db_session.refresh(session)
    row = next(iter(records(session)['casts'].values()))
    assert row['phase'] == 'finished' and row['cast']['targets']['target']['status'] == 'departed'
    assert world_tick(session) == 10


@pytest.mark.parametrize('field,value', [('combat_owner', None), ('combat_cast_id', '')])
async def test_invalid_combat_owner_is_not_silently_frozen(db_session, fighter_battle, field, value):
    session, _, old, _ = fighter_battle
    await begin(db_session, fighter_battle)
    enter_combat_clock(session, old)
    await replace(db_session, session)
    ledger = deepcopy(session.game_state[LEDGER])
    next(iter(ledger['casts'].values()))[field] = value
    session.game_state = {**session.game_state, LEDGER: ledger}
    before = deepcopy(session.game_state)
    with pytest.raises(HTTPException) as error:
        await advance_world_banishments(db_session, session)
    assert error.value.status_code == 409 and session.game_state == before
