"""Exercise the merged spell catalogue and both area continuations together."""
import pytest

from services import combat_fireball_target_service, combat_ice_storm_rules
from services.spell_service import SPELL_REGISTRY
from tests.integration.test_ice_storm_152_acceptance import (
    burning_battle, cast, dice_spy, prepare_ice_scene, refresh, replay_readonly, shield_battle, spell_battle,
)

pytestmark = pytest.mark.integration
FIREBALL = next(name for name, row in SPELL_REGISTRY.items() if row.get('name_en') == 'Fireball')


@pytest.mark.parametrize('fireball,order,expiry', [
    (None, None, None),
    ('radius_only', None, None),
    (None, 'cold', 'world_clock'),
    ('route_limit', 'bludgeoning', 'combat_end'),
    (None, 'cold', None),
    (None, None, 'combat_end'),
])
async def test_catalogue_has_independent_admission_for_both_area_spells(
        client, burning_battle, monkeypatch, fireball, order, expiry):
    monkeypatch.setattr(combat_fireball_target_service, 'FIREBALL_SPREAD_RULE', fireball)
    monkeypatch.setattr(combat_ice_storm_rules, 'ICE_STORM_CUTTING_WORDS_ORDER', order)
    monkeypatch.setattr(combat_ice_storm_rules, 'ICE_STORM_POST_COMBAT_POLICY', expiry)
    _, _, _, headers, _, _ = burning_battle

    response = await client.get('/game/spells', headers=headers)
    assert response.status_code == 200, response.text
    spells = {row['name_en']: row for row in response.json() if row.get('name_en')}
    assert spells['Fireball'].get('fireball_spread_rule') == fireball
    assert ('fireball_spread_rule' in spells['Fireball']) is (fireball is not None)
    assert ('area_shape' in spells['Ice Storm']) is (order is not None and expiry is not None)
    if order and expiry:
        assert spells['Ice Storm']['area_shape'] == 'cylinder'
    assert 'fireball_spread_rule' not in spells['Ice Storm'] and 'area_shape' not in spells['Fireball']


@pytest.mark.parametrize('spread', ['radius_only', 'route_limit'])
@pytest.mark.parametrize('cutting_order', ['bludgeoning', 'cold'])
@pytest.mark.parametrize('hail_expiry', ['world_clock', 'combat_end'])
async def test_fireball_keeps_saved_hail_and_original_completed_cast_replay(
        client, db_session, burning_battle, combat_turn_intent, combat_server_dice, monkeypatch,
        spread, cutting_order, hail_expiry):
    monkeypatch.setattr(combat_fireball_target_service, 'FIREBALL_SPREAD_RULE', spread)
    monkeypatch.setattr(combat_ice_storm_rules, 'ICE_STORM_CUTTING_WORDS_ORDER', cutting_order)
    monkeypatch.setattr(combat_ice_storm_rules, 'ICE_STORM_POST_COMBAT_POLICY', hail_expiry)
    session, caster, combat, headers, body, ward = await prepare_ice_scene(db_session, burning_battle)
    ward.known_spells = ward.prepared_spells = [FIREBALL]
    ward.spell_slots = {'3rd': 1}
    ward.equipment = {'gear': ['Component Pouch']}
    combat.entity_positions = {**combat.entity_positions, ward.id: {'x': 5, 'y': 5}}
    await db_session.commit()
    combat_server_dice(d20=[1, 1], damage=[2] * 14)
    rolls = dice_spy(monkeypatch)
    ice_response, ice_route, ice_request = await cast(client, session, headers, body)
    ice_result = ice_response.json()
    assert [(target['target_id'], target['damage']) for target in ice_result['target_results']] == [('target', 12)]
    ice = ice_result['dice_detail']['terrain_effect']
    assert '10_5' in ice['cells']

    url = f'/game/combat/{session.id}'
    ended = await client.post(url + '/end-turn', headers=headers, json=await combat_turn_intent(session.id))
    assert ended.status_code == 200, ended.text
    await refresh(db_session, combat)
    assert combat.turn_order[combat.current_turn_index]['character_id'] == ward.id

    fire_body = {**body, 'caster_id': ward.id, 'spell_name': FIREBALL, 'spell_level': 3,
        **await combat_turn_intent(session.id)}
    fire_response, fire_route, fire_request = await cast(client, session, headers, fire_body)
    fire_result = fire_response.json()
    assert [(target['target_id'], target['damage']) for target in fire_result['target_results']] == [('target', 16)]
    assert fire_result['dice_detail']['area_center'] == {'x': 10, 'y': 5}
    assert 'terrain_effect' not in fire_result['dice_detail']
    await refresh(db_session, session, caster, ward, combat)
    assert session.game_state['enemies'][0]['hp_current'] == 72
    assert combat.grid_data['_terrain_overlays'] == [ice]
    assert caster.spell_slots['4th'] == 1 and ward.spell_slots['3rd'] == 0
    assert rolls.call_count == 16

    for response, route, request in ((ice_response, ice_route, ice_request), (fire_response, fire_route, fire_request)):
        await replay_readonly(client, db_session, session, caster, ward, combat,
            headers, response, route, request, rolls)
