"""Frost acceptance deltas: named critical damage and unseen creature targets."""
from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from services.dnd_rules import calc_derived
from services.combat_death_save_service import turn_token
from services.ray_of_frost_service import sources
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def frost_battle(db, battle, *, level=5):
    session, caster, combat, headers, body = battle
    caster.cantrips = caster.known_spells = ['霜能射线']
    caster.level = level
    caster.derived = calc_derived('Wizard', level, caster.ability_scores)
    combat.entity_positions = {caster.id: {'x': 5, 'y': 5}, 'target': {'x': 7, 'y': 5}}
    body.update(spell_name='霜能射线', spell_level=0)
    await db.commit()
    return f'/game/combat/{session.id}', body


async def refresh(db, *rows):
    for row in rows:
        await db.refresh(row)


def mechanics(session, caster, combat):
    return deepcopy((session.game_state, session.combat_revision, caster.spell_slots,
        caster.class_resources, caster.conditions, caster.concentration, combat.turn_states))


@pytest.mark.parametrize('level,count,critical', [(1, 1, False), (17, 4, True)])
async def test_frost_actual_hp_and_single_rider_use_original_named_damage(
        client, db_session, spell_battle, combat_server_dice, level, count, critical):
    session, caster, combat, headers, _ = spell_battle
    url, body = await frost_battle(db_session, spell_battle, level=level)
    original_slots = deepcopy(caster.spell_slots)
    combat_server_dice(d20=[20 if critical else 15], damage=[3])
    proposed = await client.post(url+'/spell-roll', headers=headers, json=body)
    assert proposed.status_code == 200, proposed.text
    assert proposed.json()['damage_dice'] == f'{count}d8'
    # Pending casts own their growth fact, even if a trusted fixture changes the sheet.
    caster.level = 5 if level == 17 else 17
    await db_session.commit()
    request = {'pending_spell_id': proposed.json()['pending_spell_id']}
    result = await client.post(url+'/spell-confirm', headers=headers, json=request)
    assert result.status_code == 200, result.text
    data = result.json()
    expected = 3 * count * (2 if critical else 1)
    assert data['damage'] == expected
    assert data['dice_detail']['character_level'] == level
    assert data['dice_detail']['base_roll']['rolls'] == [3] * count
    if critical:
        assert data['dice_detail']['crit_rolls'][0]['rolls'] == [3] * count
    await refresh(db_session, session, caster, combat)
    target = session.game_state['enemies'][0]
    assert target['hp_current'] == 100 - expected
    assert len(sources(target)) == 1  # A critical hit doubles dice, never the speed rider.
    assert target['condition_durations']['ray_of_frost']['speed_reduction_ft'] == 10
    assert caster.spell_slots == original_slots
    assert combat.turn_states[caster.id]['action_used']
    before = mechanics(session, caster, combat)
    assert (await client.post(url+'/spell-confirm', headers=headers, json=request)).json() == data
    await refresh(db_session, session, caster, combat)
    assert mechanics(session, caster, combat) == before


async def test_frost_invisible_target_is_legal_but_attack_has_disadvantage(
        client, db_session, spell_battle, combat_server_dice):
    session, caster, combat, headers, _ = spell_battle
    url, body = await frost_battle(db_session, spell_battle)
    enemy = {**session.game_state['enemies'][0], 'conditions': ['invisible']}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    await db_session.commit()
    # This discriminates a legal attack at disadvantage from can-see rejection
    # and from accidentally taking the natural20 as a critical hit.
    combat_server_dice(d20=[20, 1], damage=[3])
    proposed = await client.post(url+'/spell-roll', headers=headers, json=body)
    assert proposed.status_code == 200, proposed.text
    result = await client.post(url+'/spell-confirm', headers=headers,
        json={'pending_spell_id': proposed.json()['pending_spell_id']})
    assert result.status_code == 200, result.text
    assert result.json()['damage'] == 0
    await refresh(db_session, session, caster, combat)
    target = session.game_state['enemies'][0]
    assert target['hp_current'] == 100 and not sources(target)
    assert combat.turn_states[caster.id]['action_used']
    assert caster.spell_slots == {'1st': 3}


async def test_frost_target_in_darkness_uses_unseen_attack_disadvantage(
        client, db_session, spell_battle, combat_server_dice):
    session, caster, combat, headers, _ = spell_battle
    url, body = await frost_battle(db_session, spell_battle)
    # Human without special senses is in a lit square. The target can see the
    # lit caster, so there is no reciprocal unseen-attacker advantage to cancel.
    assert caster.race == 'Human'
    combat.grid_data = {'7_5': 'darkness'}
    await db_session.commit()
    combat_server_dice(d20=[20, 1], damage=[3])
    proposed = await client.post(url+'/spell-roll', headers=headers, json=body)
    assert proposed.status_code == 200, proposed.text
    result = await client.post(url+'/spell-confirm', headers=headers,
        json={'pending_spell_id': proposed.json()['pending_spell_id']})
    assert result.status_code == 200, result.text
    assert result.json()['damage'] == 0, 'Unseen target must use the lower d20, not natural20'
    await refresh(db_session, session, caster, combat)
    target = session.game_state['enemies'][0]
    assert target['hp_current'] == 100 and not sources(target)
    assert combat.turn_states[caster.id]['action_used']
    assert caster.spell_slots == {'1st': 3}


async def test_enemy_ai_frost_target_darkness_keeps_miss_without_rider(
        client, db_session, spell_battle, combat_server_dice, monkeypatch):
    from services import ai_combat_agent
    session, hero, combat, headers, _ = spell_battle
    hero.hp_current = 100
    hero.derived = {**hero.derived, 'hp_max': 100}
    enemy = {**session.game_state['enemies'][0], 'level': 5,
        'known_spells': ['霜能射线'], 'spell_slots': {}, 'conditions': [],
        'derived': {'hp_max': 100, 'ac': 10, 'spell_attack_bonus': 6, 'spell_save_dc': 14}}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    combat.current_turn_index = 1
    combat.entity_positions = {hero.id: {'x': 5, 'y': 5}, 'target': {'x': 8, 'y': 5}}
    combat.grid_data = {'5_5': 'darkness'}
    await db_session.commit()
    decision = AsyncMock(return_value={'action_type': 'spell', 'action_name': '霜能射线',
        'target_id': hero.id, 'reason': 'Known location in existing dark terrain', '_planned': True})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    combat_server_dice(d20=[20, 1], damage=[3])
    result = await client.post(f'/game/combat/{session.id}/ai-turn', headers=headers,
        json={'expected_turn_token': turn_token(combat)})
    assert result.status_code == 200, result.text
    dice = result.json()['dice_result']
    assert dice['type'] == 'ai_spell' and dice['spell']['name'] == '霜能射线', result.text
    assert dice['attack']['disadvantage'] and not dice['attack']['hit'], result.text
    await refresh(db_session, session, hero, combat)
    assert hero.hp_current == 100 and not sources(hero)
    assert decision.await_count == 1
    assert combat.turn_order[combat.current_turn_index]['character_id'] == hero.id


async def test_ready_frost_unseen_caster_advantage_applies_at_actual_release(
        client, db_session, shield_battle, combat_server_dice):
    from tests.ready_trigger_helpers import post_with_ready_release
    session, caster, combat, headers, _, ward = shield_battle
    caster.cantrips = ['霜能射线']
    ward.known_spells = []
    combat.entity_positions = {**combat.entity_positions, ward.id: {'x': 8, 'y': 5}}
    combat.grid_data = {'5_5': 'darkness'}  # Dark caster can see the lit moving target.
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    declared = await client.post(url+'/ready-action', headers=headers, json={
        'entity_id': caster.id, 'action_type': 'spell', 'target_id': ward.id,
        'trigger': 'target_moves', 'spell_name': '霜能射线', 'spell_level': 0,
        'expected_turn_token': turn_token(combat)})
    assert declared.status_code == 200, declared.text
    ended = await client.post(url+'/end-turn', headers=headers, json={
        'combat_id': combat.id, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())})
    assert ended.status_code == 200, ended.text
    await db_session.refresh(combat)
    combat_server_dice(d20=[1, 20], damage=[3])
    move = {'entity_id': ward.id, 'to_x': 7, 'to_y': 5, 'combat_id': combat.id,
        'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())}
    result = await post_with_ready_release(client, url, '/move', headers=headers, json=move)
    assert result.status_code == 200 and not result.json().get('pending_movement'), result.text
    await refresh(db_session, session, caster, ward, combat)
    assert ward.hp_current == 88  # Level10: 2d8, critical4d8, four saved rolls of3.
    assert len(sources(ward)) == 1
    assert combat.turn_states[caster.id]['reaction_used']
    assert not combat.turn_states[caster.id].get('ready_action')


@pytest.mark.parametrize('barrier', ['wall', 'offboard'])
async def test_frost_unseen_permission_does_not_bypass_obstacle_or_presence(
        client, db_session, spell_battle, monkeypatch, barrier):
    session, caster, combat, headers, _ = spell_battle
    url, body = await frost_battle(db_session, spell_battle)
    if barrier == 'wall':
        combat.grid_data = {'6_5': 'wall'}
    else:
        combat.entity_positions = {caster.id: {'x': 5, 'y': 5}}
    await db_session.commit()
    before = mechanics(session, caster, combat)
    from services import dnd_dice
    def no_dice(*_):
        raise AssertionError('Illegal Frost target must be rejected before dice/payment')
    monkeypatch.setattr(dnd_dice.random, 'randint', no_dice)
    result = await client.post(url+'/spell-roll', headers=headers, json=body)
    assert result.status_code == 400, result.text
    await refresh(db_session, session, caster, combat)
    assert mechanics(session, caster, combat) == before
