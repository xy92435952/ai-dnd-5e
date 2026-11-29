"""Native 2014 Color Spray pool and caster-owned duration."""
from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_slow_ai_spell_delay import post, turn
from tests.integration.test_burning_hands_147_acceptance import dice_spy
from tests.integration.test_ice_storm_152_acceptance import burning_battle, ice_battle, shield_battle  # noqa: F401
from tests.integration.test_instant_counterspell import counter_battle, start  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice, prompt, react

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('direct', [False, True])
async def test_color_spray_selects_actual_seeing_creatures_and_upcasts_one_pool(
        client, db_session, spell_battle, combat_server_dice, monkeypatch, direct):
    session, caster, combat, headers, body = spell_battle
    caster.known_spells = caster.prepared_spells = ['Color Spray']
    caster.equipment = {'gear': ['Component Pouch']}
    caster.spell_slots = {'1st': 2, '2nd': 1}
    caster.hp_current = 40
    facts = {
        'target': (5, {'x': 6, 'y': 5}, []),
        'edge': (9, {'x': 7, 'y': 5, 'z': 5}, []),
        'high': (1, {'x': 7, 'y': 5, 'z': 6}, []),
        'outside': (1, {'x': 7, 'y': 7}, []),
        'behind-wall': (1, {'x': 8, 'y': 6}, []),
        'blind': (1, {'x': 6, 'y': 5, 'z': 1}, ['失明']),
        'asleep': (1, {'x': 7, 'y': 6}, ['昏迷']),
        'unsighted': (1, {'x': 8, 'y': 5}, []),
        'other-plane': (1, {'x': 7, 'y': 5, 'z': 4}, []),
        'immune': (1, {'x': 7, 'y': 5, 'z': 3}, []),
        'large': (7, {'x': 7, 'y': 4}, []),
    }
    from models import Character
    ally = Character(id=str(uuid4()), session_id=session.id, name='同伴', race='Human',
        char_class='Fighter', level=3, is_player=False, hp_current=7,
        ability_scores=caster.ability_scores, derived={'hp_max': 20, 'ac': 12})
    db_session.add(ally)
    facts[ally.id] = facts.pop('large')
    enemies = [{'id': ident, 'name': ident, 'hp_current': hp, 'conditions': conditions}
        for ident, (hp, _, conditions) in facts.items() if ident != ally.id]
    by_id = {actor['id']: actor for actor in enemies}
    by_id['unsighted']['derived'] = {'blindsight': 30, 'blind_beyond_blindsight': True}
    by_id['other-plane']['class_resources'] = {'current_plane': 'ethereal'}
    by_id['immune']['condition_immunities'] = ['blinded']
    combat.entity_positions = {caster.id: {'x': 5, 'y': 5}, **{key: row[1] for key, row in facts.items()}}
    combat.grid_data = {'8_6': 'wall'}
    session.game_state = {**session.game_state, 'enemies': enemies, 'companion_ids': [ally.id]}
    await db_session.commit()
    monkeypatch.setattr('api.combat.spell_rolls.narrate_action', AsyncMock(return_value=None))
    combat_server_dice(damage=[2])
    url = f'/game/combat/{session.id}'
    command = {**body, 'spell_name': 'Color Spray', 'spell_level': 2, 'aoe_center': '9_5',
        'target_ids': ['high', 'outside', 'blind'], 'area_include_origin': False}
    if direct:
        endpoint, payload = 'spell', command
    else:
        staged = await post(client, url, headers, 'spell-roll', command)
        assert {row['id'] for row in staged['targets']} == {'target', ally.id, 'edge'}
        endpoint, payload = 'spell-confirm', {'pending_spell_id': staged['pending_spell_id']}
    result = await post(client, url, headers, endpoint, payload)
    assert result['dice_detail']['base_roll']['rolls'] == [2] * 8
    assert result['dice_detail']['hp_pool'] == 16 and result['dice_detail']['pool_remaining'] == 4
    assert [row['target_id'] for row in result['aoe_results'] if row['applied']] == ['target', ally.id]
    assert await post(client, url, headers, endpoint, payload) == result
    await db_session.refresh(caster)
    await db_session.refresh(session)
    assert caster.spell_slots == {'1st': 2, '2nd': 0}
    current = {actor['id']: actor for actor in session.game_state['enemies']}
    await db_session.refresh(ally)
    assert ally.hp_current == 7 and ally.conditions == ['blinded']
    assert {key for key, actor in current.items() if 'blinded' in actor['conditions']} == {'target'}
    assert all(actor['hp_current'] == facts[key][0] for key, actor in current.items())
    assert current['blind']['conditions'] == ['失明']
    assert current['asleep']['conditions'] == ['昏迷']

async def test_color_spray_ends_on_original_casters_next_turn_end(
        client, db_session, spell_battle, combat_server_dice, monkeypatch):
    session, caster, combat, headers, body = spell_battle
    caster.known_spells = caster.prepared_spells = ['Color Spray']
    caster.equipment = {'gear': ['Component Pouch']}
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0].update(hp_current=9, conditions=['poisoned'])
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    combat_server_dice(damage=[3])
    monkeypatch.setattr('api.combat.spell_rolls.narrate_action', AsyncMock(return_value=None))
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', AsyncMock(return_value={
        'action_type': 'end_turn', '_planned': True}))
    url = f'/game/combat/{session.id}'

    async def conditions():
        await db_session.refresh(session)
        return session.game_state['enemies'][0]['conditions']

    await post(client, url, headers, 'spell', {**body, 'spell_name': 'Color Spray', 'aoe_center': '8_5'})
    assert await conditions() == ['poisoned', 'blinded']
    view = (await client.get(url, headers=headers)).json()
    assert view['entities']['target']['condition_durations']['blinded'] == {
        'spell_name': 'Color Spray', 'clock': 'caster_turn', 'expires_on': 'caster_turn_end'}
    assert 'color_spray_clock' not in str(view)
    at_end = {**turn(combat), 'request_id': str(uuid4())}
    await post(client, url, headers, 'end-turn', at_end)
    await db_session.refresh(combat)
    assert await conditions() == ['poisoned', 'blinded']
    if combat.current_turn_index:
        await post(client, url, headers, 'ai-turn', turn(combat))
        await db_session.refresh(combat)
    assert combat.current_turn_index == 0 and combat.round_number == 2
    assert await conditions() == ['poisoned', 'blinded']
    after = {**turn(combat), 'request_id': str(uuid4())}
    final = await post(client, url, headers, 'end-turn', after)
    assert await post(client, url, headers, 'end-turn', after) == final
    assert await conditions() == ['poisoned']


@pytest.mark.parametrize('ending', ['dispel', 'world'])
async def test_color_spray_source_is_independent_on_dispel_and_exit(
        client, db_session, spell_battle, combat_server_dice, monkeypatch, ending):
    from services.combat_caster_end_condition_service import handoff_caster_end_conditions, sources
    from services.dispel_magic_service import spell_sources, end_spell_source
    from services.exploration_interval_service import advance_exploration_interval

    session, caster, combat, headers, body = spell_battle
    caster.known_spells = caster.prepared_spells = ['Color Spray']
    caster.equipment = {'gear': ['Component Pouch']}
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0].update(hp_current=9, conditions=['poisoned'])
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    combat_server_dice(damage=[3])
    monkeypatch.setattr('api.combat.spell_rolls.narrate_action', AsyncMock(return_value=None))
    await post(client, f'/game/combat/{session.id}', headers, 'spell',
        {**body, 'spell_name': 'Color Spray', 'aoe_center': '8_5'})
    await db_session.refresh(session)
    target = session.game_state['enemies'][0]
    blind, = spell_sources(target)
    assert blind['spell_name'] == 'Color Spray' and blind['spell_level'] == 1
    if ending == 'dispel':
        end_spell_source(target, blind)
        assert target['conditions'] == ['poisoned'] and not list(sources(target))
        return
    await handoff_caster_end_conditions(db_session, session, combat, final_elapsed_rounds=0)
    retained = session.game_state['enemies'][0]
    assert retained['condition_durations']['blinded']['expires_on'] == 'world_time'
    assert retained['conditions'] == ['poisoned', 'blinded']
    await advance_exploration_interval(db_session, session, 'color-spray-six-seconds')
    assert session.game_state['enemies'][0]['conditions'] == ['poisoned']


async def test_ready_color_spray_releases_from_live_origin_and_keeps_trigger_independent(
        client, db_session, ice_battle, combat_server_dice, monkeypatch):
    session, caster, combat, headers, _, mover = ice_battle
    caster.known_spells = caster.prepared_spells = ['Color Spray']
    caster.equipment = {'gear': ['Component Pouch']}
    caster.spell_slots = {'1st': 2}
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0]['hp_current'] = 3
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.entity_positions = {caster.id: {'x': 2, 'y': 5}, mover.id: {'x': 2, 'y': 9},
        'target': {'x': 8, 'y': 5}, 'keepalive': {'x': 19, 'y': 11}}
    combat.grid_data = {}
    await db_session.commit()
    monkeypatch.setattr('api.combat.spell_rolls.narrate_action', AsyncMock(return_value=None))
    combat_server_dice(damage=[3])
    spy = dice_spy(monkeypatch)
    url = f'/game/combat/{session.id}'
    command = {**turn(combat), 'request_id': str(uuid4()), 'entity_id': caster.id,
        'action_type': 'spell', 'target_id': mover.id, 'trigger': 'target_moves',
        'trigger_match': 'any_movement', 'spell_name': 'Color Spray', 'spell_level': 1, 'aoe_direction': '1_0'}
    declared = await post(client, url, headers, 'ready-action', command)
    assert not [call for call in spy.call_args_list if call.args == (1, 10)]
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    assert caster.spell_slots == {'1st': 1} and caster.concentration
    combat.entity_positions = {**combat.entity_positions, caster.id: {'x': 5, 'y': 5}}
    await db_session.commit()
    await post(client, url, headers, 'end-turn', {**turn(combat), 'request_id': str(uuid4())})
    await db_session.refresh(combat)
    move = {**turn(combat), 'request_id': str(uuid4()), 'entity_id': mover.id, 'to_x': 3, 'to_y': 9}
    pending = await post(client, url, headers, 'move', move)
    assert pending.get('pending_movement')
    view = (await client.get(url, headers=headers)).json()
    waiting = view['turn_states'][caster.id]['pending_ready_trigger']
    release = {'character_id': caster.id, 'combat_id': combat.id, 'reaction_type': 'ready_spell',
        'target_id': mover.id, 'pending_reaction_id': waiting['pending_reaction_id']}
    settled = await post(client, url, headers, 'reaction', release)
    finished = await post(client, url, headers, 'move', move)
    outcome, = finished['ready_action_results']
    assert outcome['applied'] and outcome['dice_detail']['pool_remaining'] == 15
    assert await post(client, url, headers, 'reaction', release) == settled
    assert await post(client, url, headers, 'ready-action', command) == declared
    assert len([call for call in spy.call_args_list if call.args == (1, 10)]) == 6
    for obj in (caster, session, mover, combat):
        await db_session.refresh(obj)
    assert caster.spell_slots == {'1st': 1} and caster.concentration is None
    assert combat.turn_states[caster.id]['reaction_used']
    assert 'blinded' not in (mover.conditions or ())
    assert 'blinded' in session.game_state['enemies'][0]['conditions']


@pytest.mark.parametrize('nested', [False, True])
async def test_color_spray_uses_original_direction_after_counterspell_window(
        client, db_session, counter_battle, combat_server_dice, monkeypatch, nested):
    session, caster, combat, headers, body = counter_battle
    caster.known_spells = caster.prepared_spells = ['Color Spray', 'Counterspell']
    caster.equipment = {'gear': ['Component Pouch']}
    caster.spell_slots = {'1st': 2, '3rd': 2}
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0].update(hp_current=9, spell_slots={'3rd': 2})
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.entity_positions = {caster.id: {'x': 5, 'y': 5}, 'target': {'x': 7, 'y': 5}}
    body.update(spell_name='Color Spray', spell_level=1, aoe_center='9_5')
    await db_session.commit()
    combat_server_dice(damage=[3])
    spy = dice_spy(monkeypatch)
    wait, endpoint, original = await start(client, counter_battle, direct=True)
    assert wait['pending_save'] and not [call for call in spy.call_args_list if call.args == (1, 10)]
    pending = await prompt(client, session, caster, headers)
    request = choice(caster, combat, pending, 'counterspell' if nested else 'decline',
        **({'spell_slot_level': 3} if nested else {}))
    final = await react(client, session, headers, request)
    assert await react(client, session, headers, request) == final
    result = await post(client, f'/game/combat/{session.id}', headers, endpoint.strip('/'), original)
    await db_session.refresh(session)
    await db_session.refresh(caster)
    assert caster.spell_slots == {'1st': 1, '3rd': 2-int(nested)}
    assert session.game_state['enemies'][0]['spell_slots'] == {'3rd': 1}
    assert len([call for call in spy.call_args_list if call.args == (1, 10)]) == 6*int(nested)
    assert ('blinded' in session.game_state['enemies'][0].get('conditions', [])) is nested
    if nested:
        assert result['dice_detail']['hp_pool'] == 18
    assert 'color_spray_clock' not in str(result)



async def test_automatic_color_spray_selects_a_direction_and_applies_the_shared_pool(
        client, db_session, spell_battle, combat_server_dice, monkeypatch):
    from services.combat_color_spray_service import ai_color_spray_options

    session, caster, combat, headers, _ = spell_battle
    caster.known_spells = caster.prepared_spells = ['Color Spray']
    caster.equipment = {'gear': ['Component Pouch']}
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0].update(hp_current=8)
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    selected, aim, count = next(ai_color_spray_options(caster, enemies, [], combat.entity_positions, {}, 1))
    assert count == 1 and aim == {'x': 1, 'y': 0}
    decide = AsyncMock(return_value={'action_type': 'spell', 'action_name': 'Color Spray',
        'target_id': selected['id'], 'aoe_direction': aim, 'spell_level': 1, '_planned': True})
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', decide)
    monkeypatch.setattr('api.combat.ai_turn_spell.narrate_action', AsyncMock(return_value=None))
    controller = f'/game/sessions/{session.id}/characters/{caster.id}'
    await post(client, controller, headers, 'controller', {'kind': 'ai', 'policy': 'automatic'})
    combat_server_dice(damage=[3])
    url = f'/game/combat/{session.id}'
    request = turn(combat)
    cast = await post(client, url, headers, 'ai-turn', request)
    assert await post(client, url, headers, 'ai-turn', request) == cast
    assert decide.await_count == 1
    await db_session.refresh(session)
    await db_session.refresh(caster)
    assert caster.spell_slots == {'1st': 2}
    assert session.game_state['enemies'][0]['conditions'] == ['blinded']
    assert 'color_spray_clock' not in str(cast)


async def test_paid_enemy_ready_color_spray_releases_original_direction_once(
        client, db_session, ice_battle, combat_turn_intent, combat_server_dice, monkeypatch):
    from services.combat_area_cast_service import capture_area_cast
    from services.combat_ready_action_service import build_ready_spell_payload
    from services.combat_ready_spell_concentration_service import build_ready_spell_concentration_name
    from services.spell_service import spell_service

    session, defender, combat, headers, _, mover = ice_battle
    defender.hp_current = 6
    enemies = deepcopy(session.game_state['enemies'])
    enemy = enemies[0]
    original = {'hp_max': 100, 'ac': 10, 'spell_save_dc': 16, 'spell_ability': 'int'}
    enemy.update(level=9, spell_slots={'1st': 1}, known_spells=[],
        derived=original, concentration=build_ready_spell_concentration_name('Color Spray'))
    ready = build_ready_spell_payload(actor_id='target', actor_name=enemy['name'],
        target_id=mover.id, target_name=mover.name, spell_name='Color Spray', spell_level=1,
        trigger_match='any_movement', slot_already_consumed=True, slot_key='1st', slots_remaining=1)
    ready.update(area_spell_policy=1, aoe_direction='1_0', area_include_origin=False,
        area_cast_snapshot=capture_area_cast(enemy, spell_service.get('七彩喷射'), 1, original))
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.entity_positions = {'target': {'x': 2, 'y': 5}, defender.id: {'x': 5, 'y': 5},
        mover.id: {'x': 15, 'y': 5}, 'keepalive': {'x': 19, 'y': 10}}
    combat.turn_states = {'target': {'action_used': True, 'ready_action': ready}}
    combat.current_turn_index = 1
    await db_session.commit()
    combat_server_dice(damage=[3])
    spy = dice_spy(monkeypatch)
    url = f'/game/combat/{session.id}'
    move = {'entity_id': mover.id, 'to_x': 16, 'to_y': 5, **await combat_turn_intent(session.id)}
    result = await post(client, url, headers, 'move', move)
    assert not result.get('pending_movement')
    outcome, = result['ready_action_results']
    assert outcome['applied'] and outcome['dice_detail']['pool_remaining'] == 12
    assert await post(client, url, headers, 'move', move) == result
    assert len([call for call in spy.call_args_list if call.args == (1, 10)]) == 6
    for entity in (session, defender, mover, combat):
        await db_session.refresh(entity)
    assert 'blinded' in (defender.conditions or []) and 'blinded' not in (mover.conditions or [])
    assert session.game_state['enemies'][0]['spell_slots'] == {'1st': 1}
    assert combat.turn_states['target']['reaction_used']
    assert not combat.turn_states['target'].get('ready_action')


async def test_combat_color_spray_requires_material_before_action_or_slot(
        client, db_session, spell_battle):
    session, caster, combat, headers, body = spell_battle
    caster.known_spells = caster.prepared_spells = ['Color Spray']
    caster.equipment = {}
    await db_session.commit()
    initial_slots = deepcopy(caster.spell_slots)
    result = await client.post(f'/game/combat/{session.id}/spell', headers=headers,
        json={**body, 'spell_name': 'Color Spray', 'aoe_center': '8_5'})
    assert result.status_code == 400, result.text
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    assert caster.spell_slots == initial_slots
    assert not combat.turn_states.get(caster.id, {}).get('action_used')
