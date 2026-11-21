"""Independent native Toll the Dead contracts; no spell resolver doubles."""
from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from services.dnd_rules import calc_derived
from services.combat_death_save_service import turn_token
from services.spell_service import SPELL_REGISTRY
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_burning_hands_147_acceptance import (
    burning_battle, dice_spy, enemy, refresh,  # noqa: F401
)

pytestmark = pytest.mark.integration
NAME = next(key for key, value in SPELL_REGISTRY.items()
    if value.get('name_en') == 'Toll the Dead')
PRIVATE = {'toll_spell_policy', 'toll_cast_snapshot', 'toll_target_facts',
    'single_cast_snapshot', 'single_spell_policy', 'single_attack', 'single_damage',
    'ai_spell_continuation', 'pending_ready_spell_hit', 'save_cover'}


def assert_public(value):
    if isinstance(value, dict):
        assert not PRIVATE.intersection(value), PRIVATE.intersection(value)
        for child in value.values():
            assert_public(child)
    elif isinstance(value, list):
        for child in value:
            assert_public(child)


@pytest.fixture
async def toll_battle(db_session, burning_battle):
    session, caster, combat, headers, body, ward = burning_battle
    caster.cantrips = [NAME]
    caster.known_spells = caster.prepared_spells = []
    caster.equipment = {}
    ward.ability_scores = {**ward.ability_scores, 'wis': 10}
    ward.proficient_saves = []
    session.game_state = {**session.game_state, 'enemies': [
        enemy('target', type='humanoid'), enemy('keepalive', type='humanoid')]}
    combat.turn_order = [
        {'character_id': caster.id, 'initiative': 20, 'is_enemy': False},
        {'character_id': ward.id, 'initiative': 19, 'is_enemy': False},
        {'character_id': 'target', 'initiative': 10, 'is_enemy': True},
        {'character_id': 'keepalive', 'initiative': 9, 'is_enemy': True}]
    combat.entity_positions = {caster.id: {'x': 3, 'y': 5}, ward.id: {'x': 3, 'y': 8},
        'target': {'x': 15, 'y': 5}, 'keepalive': {'x': 19, 'y': 8}}
    body.pop('aoe_center', None)
    body.pop('area_include_origin', None)
    body.update(spell_name=NAME, spell_level=0, target_ids=['target'])
    await db_session.commit()
    return session, caster, combat, headers, body, ward


async def cast_entry(client, battle, route):
    session, _, _, headers, body, _ = battle
    url = f'/game/combat/{session.id}'
    result = await client.post(url+'/'+route, headers=headers, json=body)
    assert result.status_code == 200, result.text
    assert_public(result.json())
    if route == 'spell-roll':
        route, body = 'spell-confirm', {'pending_spell_id': result.json()['pending_spell_id']}
        result = await client.post(url+'/'+route, headers=headers, json=body)
        assert result.status_code == 200, result.text
    assert_public(result.json())
    return result, url+'/'+route, body


async def check_receipt(client, db, battle, result, route, command, rolls):
    session, caster, combat, headers, _, ward = battle
    await refresh(db, session, caster, combat, ward)
    before = deepcopy((session.game_state, session.combat_revision, combat.turn_states,
        caster.hp_current, caster.spell_slots, caster.class_resources, ward.hp_current))
    calls = list(rolls.call_args_list)
    replay = await client.post(route, headers=headers, json=command)
    assert replay.status_code == 200 and replay.json() == result.json(), replay.text
    for url in (f'/game/combat/{session.id}', f'/game/sessions/{session.id}'):
        current = await client.get(url, headers=headers)
        assert current.status_code == 200, current.text
        assert_public(current.json())
    await refresh(db, session, caster, combat, ward)
    assert before == (session.game_state, session.combat_revision, combat.turn_states,
        caster.hp_current, caster.spell_slots, caster.class_resources, ward.hp_current)
    assert calls == rolls.call_args_list


@pytest.mark.parametrize('route', ['spell', 'spell-roll'])
@pytest.mark.parametrize('hp,die', [(100, 8), (99, 12)])
@pytest.mark.parametrize('submitted_level', [0, 1])
async def test_native_hp_branch_at_sixty_feet_uses_necrotic_and_original_receipt(
        client, db_session, toll_battle, combat_server_dice, monkeypatch, route, hp, die, submitted_level):
    session, caster, combat, headers, body, _ = toll_battle
    body['spell_level'] = submitted_level
    actors = deepcopy(session.game_state['enemies'])
    actors[0]['hp_current'] = hp
    session.game_state = {**session.game_state, 'enemies': actors}
    await db_session.commit()
    slots = deepcopy(caster.spell_slots)
    combat_server_dice(d20=[1], damage=[3])
    rolls = dice_spy(monkeypatch)
    result, url, command = await cast_entry(client, toll_battle, route)
    assert result.json()['damage'] == 6, result.text
    detail = result.json()['dice_result']['dice']
    assert detail['spell_name'] == 'Toll the Dead'
    assert result.json()['target_state']['damage_type'] == 'necrotic'
    await refresh(db_session, session, caster, combat)
    assert session.game_state['enemies'][0]['hp_current'] == hp-6
    assert caster.spell_slots == slots and combat.turn_states[caster.id]['action_used']
    assert [call.args for call in rolls.call_args_list] == [(1, 20), (1, die), (1, die)]
    await check_receipt(client, db_session, toll_battle, result, url, command, rolls)


async def test_wis_success_spends_action_without_damage_dice(
        client, db_session, toll_battle, combat_server_dice, monkeypatch):
    session, caster, combat, _, _, _ = toll_battle
    combat_server_dice(d20=[20], damage=[3])
    rolls = dice_spy(monkeypatch)
    result, url, command = await cast_entry(client, toll_battle, 'spell-roll')
    assert result.json()['damage'] == 0, result.text
    await refresh(db_session, session, caster, combat)
    assert session.game_state['enemies'][0]['hp_current'] == 100
    assert caster.spell_slots == {'1st': 3, '2nd': 2}
    assert combat.turn_states[caster.id]['action_used']
    assert [call.args for call in rolls.call_args_list] == [(1, 20)]
    await check_receipt(client, db_session, toll_battle, result, url, command, rolls)


@pytest.mark.parametrize('original_hp,later_hp,die', [(100, 99, 8), (99, 100, 12)])
async def test_saved_wis_retains_original_hp_branch_level_and_dc(
        client, db_session, toll_battle, combat_server_dice, monkeypatch,
        original_hp, later_hp, die):
    session, caster, combat, headers, body, ward = toll_battle
    ward.char_class, ward.subclass, ward.level = 'Fighter', None, 13
    ward.derived = {**calc_derived('Fighter', 13, ward.ability_scores), 'hp_max': 100}
    ward.proficient_saves = ['str', 'con']
    ward.class_resources = {'indomitable_remaining': 2}
    ward.hp_current = original_hp
    body['target_ids'] = [ward.id]
    await db_session.commit()
    original_dc = caster.derived['spell_save_dc']
    combat_server_dice(d20=[1], damage=[3])
    rolls = dice_spy(monkeypatch)
    waiting, url, command = await cast_entry(client, toll_battle, 'spell-roll')
    assert waiting.json()['pending_save'] and not waiting.json()['pending_concentration'], waiting.text
    assert [call.args for call in rolls.call_args_list] == [(1, 20)]
    public = (await client.get(f'/game/combat/{session.id}', headers=headers)).json()
    assert_public(public)
    prompt = public['turn_states'][ward.id]['pending_indomitable']
    # Trusted changes model intervening state; they are not public level-reset commands.
    await refresh(db_session, ward, caster)
    ward.hp_current = later_hp
    caster.level = 17
    caster.derived = {**caster.derived, 'spell_save_dc': 99}
    await db_session.commit()
    monkeypatch.setitem(SPELL_REGISTRY, NAME, {**SPELL_REGISTRY[NAME],
        'damage_dice': '99d8', 'cantrip_scale': {'1': '99d8'}, 'damage_type': 'fire'})
    choice = {'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': 'decline',
        'pending_reaction_id': prompt['pending_reaction_id']}
    answer = await client.post(f'/game/combat/{session.id}/reaction', headers=headers, json=choice)
    assert answer.status_code == 200 and not answer.json().get('pending_save'), answer.text
    assert_public(answer.json())
    original_save = answer.json()['reaction_effect']['save']
    assert original_save['d20'] == 1 and original_save['dc'] == original_dc
    await refresh(db_session, ward, caster, combat)
    assert ward.hp_current == later_hp-6
    assert ward.class_resources['indomitable_remaining'] == 2
    assert caster.spell_slots == {'1st': 3, '2nd': 2}
    assert [call.args for call in rolls.call_args_list] == [(1, 20), (1, die), (1, die)]
    final = await client.post(url, headers=headers, json=command)
    assert final.status_code == 200 and final.json()['damage'] == 6, final.text
    await check_receipt(client, db_session, toll_battle, final, url, command, rolls)
    assert (await client.post(f'/game/combat/{session.id}/reaction', headers=headers,
        json=choice)).json() == answer.json()


@pytest.mark.parametrize('problem,route', [('invisible', 'spell'), ('too_far', 'spell-roll')])
async def test_invisible_or_beyond_sixty_feet_has_no_cost(
        client, db_session, toll_battle, monkeypatch, problem, route):
    session, caster, combat, headers, body, _ = toll_battle
    if problem == 'invisible':
        actors = deepcopy(session.game_state['enemies'])
        actors[0]['conditions'] = ['invisible']
        actors[0]['condition_durations'] = {'invisible': 10}
        session.game_state = {**session.game_state, 'enemies': actors}
    else:
        combat.entity_positions = {**combat.entity_positions, 'target': {'x': 16, 'y': 5}}
    await db_session.commit()
    rolls = dice_spy(monkeypatch)
    result = await client.post(f'/game/combat/{session.id}/'+route, headers=headers, json=body)
    assert result.status_code == 400, result.text
    await refresh(db_session, session, caster, combat)
    assert caster.spell_slots == {'1st': 3, '2nd': 2}
    assert session.game_state['enemies'][0]['hp_current'] == 100
    assert not combat.turn_states.get(caster.id, {}).get('action_used')
    assert not combat.turn_states.get(caster.id, {}).get('pending_spell')
    assert rolls.call_count == 0


@pytest.mark.parametrize('submitted_level', [0, 1])
async def test_player_ready_selects_hp_at_release_but_keeps_declaration_level_and_dc(
        client, db_session, toll_battle, combat_turn_intent, combat_server_dice, monkeypatch, submitted_level):
    session, caster, combat, headers, _, mover = toll_battle
    combat_server_dice(d20=[1], damage=[3])
    rolls = dice_spy(monkeypatch)
    url = f'/game/combat/{session.id}'
    declaration = {'entity_id': caster.id, 'combat_id': combat.id,
        'action_type': 'spell', 'target_id': mover.id, 'trigger': 'target_moves',
        'trigger_match': 'any_movement', 'spell_name': NAME, 'spell_level': submitted_level,
        'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())}
    declared = await client.post(url+'/ready-action', headers=headers, json=declaration)
    assert declared.status_code == 200, declared.text
    assert_public(declared.json())
    await refresh(db_session, caster, combat, mover)
    saved = combat.turn_states[caster.id]['ready_action']
    assert saved['toll_spell_policy'] == 1
    assert saved['toll_cast_snapshot']['character_level'] == 5
    assert 'toll_target_facts' not in saved and rolls.call_count == 0
    mover.hp_current = 99
    caster.level = 17
    caster.derived = {**caster.derived, 'spell_save_dc': 99}
    caster.cantrips = []
    await db_session.commit()
    ended = await client.post(url+'/end-turn', headers=headers,
        json=await combat_turn_intent(session.id))
    assert ended.status_code == 200, ended.text
    movement = {'entity_id': mover.id, 'to_x': 4, 'to_y': 8,
        **await combat_turn_intent(session.id)}
    waiting = await client.post(url+'/move', headers=headers, json=movement)
    assert waiting.status_code == 200 and waiting.json()['pending_movement'], waiting.text
    public = (await client.get(url, headers=headers)).json()
    assert_public(public)
    prompt = public['turn_states'][caster.id]['pending_ready_trigger']
    choice = {'character_id': caster.id, 'combat_id': combat.id, 'reaction_type': 'ready_spell',
        'target_id': mover.id, 'pending_reaction_id': prompt['pending_reaction_id']}
    released = await client.post(url+'/reaction', headers=headers, json=choice)
    assert released.status_code == 200 and not released.json().get('pending_movement'), released.text
    parent = await client.post(url+'/move', headers=headers, json=movement)
    assert parent.status_code == 200 and not parent.json().get('pending_movement'), parent.text
    outcome, = parent.json()['ready_action_results']
    assert outcome['damage'] == 6, parent.text
    await refresh(db_session, session, caster, mover, combat)
    assert mover.hp_current == 93 and caster.hp_current == 100
    assert combat.entity_positions[mover.id] == {'x': 4, 'y': 8}
    assert caster.spell_slots == {'1st': 3, '2nd': 2} and caster.concentration is None
    assert combat.turn_states[caster.id]['reaction_used']
    assert not combat.turn_states[caster.id].get('ready_action')
    assert [call.args for call in rolls.call_args_list] == [(1, 20), (1, 12), (1, 12)]
    await check_receipt(client, db_session, toll_battle, released, url+'/reaction', choice, rolls)
    assert (await client.post(url+'/move', headers=headers, json=movement)).json() == parent.json()
    assert_public(parent.json())


async def test_enemy_existing_paid_ready_uses_saved_level_then_replays_original_move(
        client, db_session, toll_battle, combat_turn_intent, combat_server_dice, monkeypatch):
    from services.combat_toll_the_dead_service import capture_toll_cast
    from services.combat_ready_action_service import build_ready_spell_payload
    from services.combat_ready_spell_concentration_service import build_ready_spell_concentration_name
    from services.spell_service import spell_service

    session, hero, combat, headers, _, mover = toll_battle
    mover.hp_current = 99
    derived = {'hp_max': 100, 'ac': 10, 'spell_save_dc': 16}
    actor = enemy('target', type='humanoid', level=11, known_spells=[NAME],
        spell_slots={'1st': 1}, derived=derived,
        concentration=build_ready_spell_concentration_name(NAME))
    # Trusted already-paid enemy frame; this does not claim an enemy declaration UI.
    held = build_ready_spell_payload(actor_id='target', actor_name='target',
        target_id=mover.id, target_name=mover.name, spell_name=NAME, spell_level=0,
        trigger_match='any_movement', slot_already_consumed=True, slot_key=None, slots_remaining=None)
    held.update(toll_spell_policy=1,
        toll_cast_snapshot=capture_toll_cast(actor, spell_service.get(NAME), 0, derived))
    actor.update(level=1, known_spells=[], derived={**derived, 'spell_save_dc': 99})
    session.game_state = {**session.game_state, 'enemies': [actor, enemy('keepalive')]}
    combat.current_turn_index = 1
    combat.turn_states = {'target': {'action_used': True, 'ready_action': held}}
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[3])
    rolls = dice_spy(monkeypatch)
    url = f'/game/combat/{session.id}'
    movement = {'entity_id': mover.id, 'to_x': 4, 'to_y': 8,
        **await combat_turn_intent(session.id)}
    result = await client.post(url+'/move', headers=headers, json=movement)
    assert result.status_code == 200 and not result.json().get('pending_movement'), result.text
    outcome, = result.json()['ready_action_results']
    assert outcome['damage'] == 9 and outcome['spell_name'] == NAME
    await refresh(db_session, session, hero, mover, combat)
    assert hero.hp_current == 100 and mover.hp_current == 90
    assert combat.entity_positions[mover.id] == {'x': 4, 'y': 8}
    assert session.game_state['enemies'][0]['spell_slots'] == {'1st': 1}
    assert session.game_state['enemies'][0]['concentration'] is None
    assert combat.turn_states['target']['reaction_used']
    assert not combat.turn_states['target'].get('ready_action')
    assert [call.args for call in rolls.call_args_list] == [(1, 20), (1, 12), (1, 12), (1, 12)]
    await check_receipt(client, db_session, toll_battle, result, url+'/move', movement, rolls)


@pytest.mark.parametrize('submitted_level', [0, 1])
async def test_actual_ai_cast_keeps_original_wis_and_hp_branch_while_waiting(
        client, db_session, toll_battle, combat_server_dice, monkeypatch, submitted_level):
    from services import ai_combat_agent

    session, hero, combat, headers, _, ward = toll_battle
    ward.char_class, ward.subclass, ward.level = 'Fighter', None, 13
    ward.derived = {**calc_derived('Fighter', 13, ward.ability_scores), 'hp_max': 100}
    ward.proficient_saves = ['str', 'con']
    ward.class_resources = {'indomitable_remaining': 2}
    ward.hp_current = 99
    actor = enemy('target', type='humanoid', level=5, known_spells=[NAME],
        spell_slots={'1st': 2}, equipment={},
        derived={'hp_max': 100, 'ac': 10, 'spell_save_dc': 15})
    session.game_state = {**session.game_state, 'enemies': [actor, enemy('keepalive')]}
    combat.turn_order = [
        {'character_id': 'target', 'initiative': 20, 'is_enemy': True},
        {'character_id': hero.id, 'initiative': 15, 'is_enemy': False},
        {'character_id': ward.id, 'initiative': 10, 'is_enemy': False},
        {'character_id': 'keepalive', 'initiative': 5, 'is_enemy': True}]
    combat.entity_positions = {'target': {'x': 6, 'y': 5}, hero.id: {'x': 2, 'y': 3},
        ward.id: {'x': 4, 'y': 5}, 'keepalive': {'x': 19, 'y': 8}}
    await db_session.commit()
    decision = AsyncMock(return_value={'action_type': 'spell', 'action_name': NAME,
        'target_id': ward.id, 'spell_level': submitted_level, '_planned': True})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    combat_server_dice(d20=[1], damage=[3])
    rolls = dice_spy(monkeypatch)
    url = f'/game/combat/{session.id}'
    command = {'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())}
    waiting = await client.post(url+'/ai-turn', headers=headers, json=command)
    assert waiting.status_code == 200 and waiting.json().get('pending_save'), waiting.text
    assert_public(waiting.json())
    assert [call.args for call in rolls.call_args_list] == [(1, 20)]
    await refresh(db_session, session, ward, combat)
    assert ward.hp_current == 99 and combat.current_turn_index == 0
    actors = deepcopy(session.game_state['enemies'])
    actors[0].update(level=17, known_spells=[])
    actors[0]['derived']['spell_save_dc'] = 99
    session.game_state = {**session.game_state, 'enemies': actors}
    ward.hp_current = 100
    await db_session.commit()
    public = (await client.get(url, headers=headers)).json()
    assert_public(public)
    prompt = public['turn_states'][ward.id]['pending_indomitable']
    choice = {'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': 'decline',
        'pending_reaction_id': prompt['pending_reaction_id']}
    result = await client.post(url+'/reaction', headers=headers, json=choice)
    assert result.status_code == 200 and not result.json().get('pending_save'), result.text
    assert result.json()['reaction_effect']['save']['dc'] == 15
    await refresh(db_session, session, ward, combat)
    assert ward.hp_current == 94
    assert session.game_state['enemies'][0]['spell_slots'] == {'1st': 2}
    assert ward.class_resources['indomitable_remaining'] == 2 and combat.current_turn_index == 1
    assert [call.args for call in rolls.call_args_list] == [(1, 20), (1, 12), (1, 12)]
    assert decision.await_count == 1
    await check_receipt(client, db_session, toll_battle, result, url+'/reaction', choice, rolls)
    assert (await client.post(url+'/ai-turn', headers=headers, json=command)).status_code == 409


async def test_legacy_paid_unmarked_save_does_not_gain_new_hp_branch(
        client, db_session, toll_battle, combat_server_dice, monkeypatch):
    session, caster, combat, headers, body, ward = toll_battle
    ward.char_class, ward.subclass, ward.level = 'Fighter', None, 13
    ward.derived = {**calc_derived('Fighter', 13, ward.ability_scores), 'hp_max': 100}
    ward.proficient_saves = ['str', 'con']
    ward.class_resources = {'indomitable_remaining': 2}
    ward.hp_current = 99
    body['target_ids'] = [ward.id]
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[3])
    rolls = dice_spy(monkeypatch)
    waiting, url, command = await cast_entry(client, toll_battle, 'spell-roll')
    assert waiting.json()['pending_save'], waiting.text
    await refresh(db_session, caster, combat)
    states = deepcopy(combat.turn_states)
    pending = states[caster.id]['pending_spell']
    # Deliberate old-format trusted frame: not a client-accessible downgrade.
    for key in ('toll_spell_policy', 'toll_cast_snapshot', 'toll_target_facts',
            'single_attack', 'single_cast_state', 'single_damage'):
        pending.pop(key, None)
    assert pending['slot_already_consumed']
    combat.turn_states = states
    caster.derived = {**caster.derived, 'spell_save_dc': 99}
    await db_session.commit()
    public = (await client.get(f'/game/combat/{session.id}', headers=headers)).json()
    assert_public(public)
    prompt = public['turn_states'][ward.id]['pending_indomitable']
    choice = {'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': 'decline',
        'pending_reaction_id': prompt['pending_reaction_id']}
    result = await client.post(f'/game/combat/{session.id}/reaction', headers=headers, json=choice)
    assert result.status_code == 200 and not result.json().get('pending_save'), result.text
    assert result.json()['reaction_effect']['save']['dc'] == 15
    await refresh(db_session, ward, caster, combat)
    assert ward.hp_current == 93 and caster.spell_slots == {'1st': 3, '2nd': 2}
    assert [call.args for call in rolls.call_args_list] == [(1, 20), (1, 8), (1, 8)]
    assert not any('toll_spell_policy' in value for value in combat.turn_states.values())
    await check_receipt(client, db_session, toll_battle, result,
        f'/game/combat/{session.id}/reaction', choice, rolls)
