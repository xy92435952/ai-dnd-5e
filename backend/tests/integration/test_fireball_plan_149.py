"""Build Fireball plans against session rows for both pending spread choices."""

from copy import deepcopy

import pytest

from services import combat_fireball_target_service
from services.combat_fireball_target_service import fireball_spread_paths, prepare_fireball_area
from services.combat_public_projection_service import public_combat_payload
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_burning_hands_147_acceptance import (  # noqa: F401
    burning_battle, dice_spy, enemy, refresh,
)
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401


pytestmark = pytest.mark.integration


@pytest.mark.parametrize('limit,include_detour', [(None, True), (4, False)])
async def test_plan_keeps_allies_blast_side_cover_and_rule_specific_detour(
        db_session, burning_battle, limit, include_detour):
    session, caster, combat, _, _, ally = burning_battle
    positions = {caster.id: {'x': 2, 'y': 6}, ally.id: {'x': 7, 'y': 6},
        'covered': {'x': 8, 'y': 3}, 'target': {'x': 11, 'y': 6},
        'outside': {'x': 12, 'y': 7}, 'elsewhere': {'x': 8, 'y': 7}}
    combat.entity_positions = positions
    combat.turn_order = combat.turn_order + [{'character_id': identity, 'is_enemy': True}
        for identity in ('covered', 'outside', 'elsewhere')]
    combat.grid_data = {**combat.grid_data, **{f'9_{y}': 'wall' for y in range(4, 9)},
        '8_4': 'three_quarters_cover', '6_6': 'half_cover'}
    enemies = [enemy('target'), enemy('covered'), enemy('outside'),
        enemy('elsewhere', class_resources={'current_plane': 'ethereal'})]
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()

    before = deepcopy((session.game_state, combat.entity_positions, combat.turn_states))
    plan = await prepare_fireball_area(db_session, session=session, combat=combat,
        caster=caster, caster_id=str(caster.id), center='8_6', enemies=enemies,
        max_spread_steps=limit)
    assert plan['center'] == {'x': 8, 'y': 6}
    assert set(plan['creature_ids']) == {ally.id, 'covered'} | ({'target'} if include_detour else set())
    assert plan['save_cover'][ally.id] is None
    assert plan['save_cover']['covered']['bonus'] == 5
    assert plan['save_cover']['covered']['origin'] == plan['center']
    if include_detour:
        assert plan['save_cover']['target'] is None
    assert before == (session.game_state, combat.entity_positions, combat.turn_states)


async def test_plan_preserves_partial_cover_on_the_approach_around_a_wall(db_session, burning_battle):
    session, caster, combat, _, _, ally = burning_battle
    combat.entity_positions = {caster.id: {'x': 2, 'y': 6}, ally.id: {'x': 2, 'y': 9},
        'target': {'x': 11, 'y': 6}}
    combat.grid_data = {**combat.grid_data, '9_6': 'wall',
        '10_5': 'half_cover', '10_6': 'half_cover', '10_7': 'half_cover'}
    plan = await prepare_fireball_area(db_session, session=session, combat=combat,
        caster=caster, caster_id=str(caster.id), center='8_6', enemies=[enemy('target')],
        max_spread_steps=4)
    assert plan['creature_ids'] == ['target']
    cover = plan['save_cover']['target']
    assert cover['bonus'] == 2 and not cover['blocks_target']
    assert all(cell['terrain'] == 'half_cover' for cell in cover['cells'])


def test_public_projection_keeps_eruption_and_hides_saved_cast_frames():
    point = {'x': 8, 'y': 6}
    persisted = {'dice_result': {'dice': {'area_center': point,
        'wild_magic_parent': {'creature_ids': ['hidden']}}},
        'turn_state': [{'wild_magic_cast_state': {'save_cover': {'hidden': 2}}}]}
    assert public_combat_payload(persisted) == {
        'dice_result': {'dice': {'area_center': point}}, 'turn_state': [{}]}


@pytest.mark.parametrize('rule', [None, 'radius_only', 'route_limit'])
async def test_catalog_exposes_only_the_server_side_spread_rule(
        client, burning_battle, monkeypatch, rule):
    monkeypatch.setattr(combat_fireball_target_service, 'FIREBALL_SPREAD_RULE', rule)
    _, _, _, headers, _, _ = burning_battle
    response = await client.get('/game/spells', headers=headers)
    assert response.status_code == 200, response.text
    fireball, = (row for row in response.json() if row.get('name_en') == 'Fireball')
    assert fireball.get('fireball_spread_rule') == rule
    assert ('fireball_spread_rule' in fireball) is (rule is not None)


@pytest.mark.parametrize('rule,expected_damage', [('radius_only', 24), ('route_limit', 0)])
async def test_native_http_discriminates_a_twenty_five_foot_detour(
        client, db_session, burning_battle, combat_attack_intent, combat_server_dice,
        monkeypatch, rule, expected_damage):
    monkeypatch.setattr(combat_fireball_target_service, 'FIREBALL_SPREAD_RULE', rule)
    session, caster, combat, headers, _, ally = burning_battle
    caster.known_spells = caster.prepared_spells = ['火球术']
    caster.spell_slots = {'3rd': 2}
    caster.equipment = {'gear': ['Component Pouch']}
    combat.entity_positions = {caster.id: {'x': 2, 'y': 6}, ally.id: {'x': 2, 'y': 9},
        'target': {'x': 11, 'y': 6}}
    combat.grid_data = {**combat.grid_data, **{f'9_{y}': 'wall' for y in range(4, 8)},
        '10_7': 'wall'}
    await db_session.commit()

    path = fireball_spread_paths({'x': 8, 'y': 6}, combat.grid_data)[(11, 6)]
    assert (len(path) - 1) * 5 == 25
    combat_server_dice(d20=[10], damage=[3])
    rolls = dice_spy(monkeypatch)
    command = await combat_attack_intent(session.id, {'caster_id': caster.id,
        'spell_name': '火球术', 'spell_level': 3, 'aoe_center': '8_6'})
    url = f'/game/combat/{session.id}/spell'
    result = await client.post(url, headers=headers, json=command)
    assert result.status_code == 200, result.text
    assert result.json()['damage'] == expected_damage
    assert result.json()['dice_detail']['area_center'] == {'x': 8, 'y': 6}
    await refresh(db_session, session, caster)
    assert caster.spell_slots == {'3rd': 1}
    assert session.game_state['enemies'][0]['hp_current'] == 100 - expected_damage
    assert rolls.call_count == (9 if expected_damage else 0)
    replay = await client.post(url, headers=headers, json=command)
    assert replay.status_code == 200 and replay.json() == result.json()
    assert rolls.call_count == (9 if expected_damage else 0)


@pytest.mark.parametrize('rule', ['radius_only', 'route_limit'])
async def test_ready_fixed_point_erupts_near_new_wall_and_uses_original_receipts(
        client, db_session, burning_battle, combat_turn_intent, combat_server_dice, monkeypatch, rule):
    monkeypatch.setattr(combat_fireball_target_service, 'FIREBALL_SPREAD_RULE', rule)
    session, caster, combat, headers, _, mover = burning_battle
    caster.known_spells = caster.prepared_spells = ['火球术']
    caster.spell_slots = {'3rd': 2}
    caster.equipment = {'gear': ['Component Pouch']}
    combat.entity_positions = {caster.id: {'x': 2, 'y': 6},
        mover.id: {'x': 2, 'y': 9}, 'target': {'x': 9, 'y': 6}}
    await db_session.commit()

    combat_server_dice(d20=[14], damage=[3])
    rolls = dice_spy(monkeypatch)
    url = f'/game/combat/{session.id}'
    declaration = await combat_turn_intent(session.id, {'entity_id': caster.id, 'action_type': 'spell',
        'target_id': mover.id, 'trigger': 'target_moves', 'trigger_match': 'any_movement',
        'spell_name': '火球术', 'spell_level': 3, 'aoe_center': '9_6'})
    declared = await client.post(url + '/ready-action', headers=headers, json=declaration)
    assert declared.status_code == 200, declared.text
    await refresh(db_session, caster, combat)
    assert caster.spell_slots == {'3rd': 1}
    held = combat.turn_states[caster.id]['ready_action']
    assert held['aoe_center'] == '9_6' and 'area_plan' not in held
    assert rolls.call_count == 0

    # A changed battlefield is read only when the caster releases the held spell.
    combat.grid_data = {**combat.grid_data, '7_6': 'wall'}
    caster.derived = {**caster.derived, 'spell_save_dc': 24}
    await db_session.commit()
    ended = await client.post(url + '/end-turn', headers=headers,
        json=await combat_turn_intent(session.id))
    assert ended.status_code == 200, ended.text
    movement = await combat_turn_intent(session.id, {'entity_id': mover.id, 'to_x': 3, 'to_y': 9})
    waiting = await client.post(url + '/move', headers=headers, json=movement)
    assert waiting.status_code == 200 and waiting.json().get('pending_movement'), waiting.text
    board = await client.get(url, headers=headers)
    prompt = board.json()['turn_states'][caster.id]['pending_ready_trigger']
    answer = {'character_id': caster.id, 'combat_id': combat.id, 'reaction_type': 'ready_spell',
        'target_id': mover.id, 'pending_reaction_id': prompt['pending_reaction_id']}
    released = await client.post(url + '/reaction', headers=headers, json=answer)
    assert released.status_code == 200 and not released.json().get('pending_movement'), released.text
    parent = await client.post(url + '/move', headers=headers, json=movement)
    assert parent.status_code == 200 and not parent.json().get('pending_movement'), parent.text
    outcome, = parent.json()['ready_action_results']
    assert outcome['dice_detail']['area_center'] == {'x': 6, 'y': 6}
    rows = {row['target_id']: row for row in outcome['target_results']}
    assert {key: row['damage'] for key, row in rows.items()} == {caster.id: 24, 'target': 24}
    assert rows['target']['save']['dc'] == 15

    await refresh(db_session, session, caster, mover, combat)
    assert caster.spell_slots == {'3rd': 1}
    assert caster.hp_current == 76 and mover.hp_current == 100 and caster.concentration is None
    assert session.game_state['enemies'][0]['hp_current'] == 76
    assert combat.turn_states[caster.id]['reaction_used']
    assert not combat.turn_states[caster.id].get('ready_action')
    assert combat.entity_positions[mover.id] == {'x': 3, 'y': 9}
    count = rolls.call_count
    assert [call.args for call in rolls.call_args_list].count((1, 6)) == 8
    for route, command, first in (('/reaction', answer, released), ('/ready-action', declaration, declared)):
        replay = await client.post(url + route, headers=headers, json=command)
        assert replay.status_code == 200 and replay.json() == first.json(), replay.text
    assert rolls.call_count == count
