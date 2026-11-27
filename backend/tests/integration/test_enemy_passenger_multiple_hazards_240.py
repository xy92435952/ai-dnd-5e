"""A dragged ward's second material hazard cannot reuse its spent reaction."""
from copy import deepcopy

import pytest

from services.combat_turn_state_service import get_turn_state
from tests.integration.test_authoritative_combat_attacks import battle  # noqa: F401
from tests.integration.test_battle_master_maneuvering import maneuver_battle  # noqa: F401
from tests.integration.test_battle_master_trip import trip_battle  # noqa: F401
from tests.integration.test_enemy_linked_hazard_absorb_240 import add_observer, ward
from tests.integration.test_incoming_rebuke_enemy_absorb_233 import guest_prompt, refresh
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_pushing_indomitable_hazards import HAZARD
from tests.integration.test_reaction_move_indomitable_hazards import prepare_root
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
async def test_dragged_enemy_resumes_to_a_second_element_without_reusing_reaction(
        client, db_session, maneuver_battle, recorded_dice):
    session, combat, hero, carrier, host, _, _ = maneuver_battle
    url, endpoint, move, attack = await prepare_root(client, db_session, maneuver_battle)
    enemy = ward('decline', 'dragged-ward')
    enemy.update(conditions=['grappled'], condition_durations={'grappled': {'source_id': carrier.id}},
        derived={'hp_max': 100, 'ac': 12, 'base_speed': 30}, speed=30, spell_slots={'1st': 1, '2nd': 1})
    session.game_state = {**session.game_state, 'enemies': [*session.game_state['enemies'], enemy]}
    carrier.derived = {**carrier.derived, 'base_speed': 60}
    combat.entity_positions = {**combat.entity_positions, enemy['id']: {'x': 5, 'y': 7}}
    combat.turn_order = [*combat.turn_order, {'character_id': enemy['id'], 'name': enemy['name'], 'is_enemy': True}]
    combat.grid_data = {'4_7': deepcopy(HAZARD),
        '3_7': {**HAZARD, 'label': 'Freezing tiles', 'damage_type': 'cold'}}
    observer, guest = await add_observer(db_session, session, combat, hero, 'decline')
    await db_session.commit()
    die, rolls = recorded_dice
    rolls.clear()
    die(d20=[1, 1], damage=[5, 4])
    opening = await request(client, 'dragged first contact', url + endpoint, host, move)
    assert opening['pending_movement'] and opening['pending_counterspell']
    prompt = await guest_prompt(client, 'dragged first ward', url, guest, observer, enemy['id'])
    before = [(6, 5), (20, 1)]
    assert rolls == before
    decision = choice(observer, combat, prompt, 'decline')
    child = await request(client, 'resolve both contacts', url + '/reaction', guest, decision)
    assert not child['pending_movement'] and not child['pending_counterspell']
    last = await request(client, 'dragged second contact replay', url + endpoint, host, move)
    damage = await request(client, 'paid attack replay', url + '/damage-roll', host, attack)
    assert await request(client, 'observer replay', url + '/reaction', guest, decision) == child
    assert not damage['pending_movement']
    first, second = last['reaction_effect']['hazards']
    assert (first['cell'], first['damage_type'], first['damage']) == ('4_7', 'fire', 2)
    assert (second['cell'], second['damage_type'], second['damage']) == ('3_7', 'cold', 4)
    assert first.get('absorb_elements') and not second.get('absorb_elements')
    assert damage['reaction_movement_result']['hazards'] == last['reaction_effect']['hazards']
    await refresh(db_session, session, combat, observer, carrier)
    moved = next(row for row in session.game_state['enemies'] if row['id'] == enemy['id'])
    assert moved['hp_current'] == 94 and moved['spell_slots'] == {'1st': 0, '2nd': 1}
    assert observer.spell_slots == {'3rd': 1}
    assert get_turn_state(combat, carrier.id)['reaction_used'] and get_turn_state(combat, enemy['id'])['reaction_used']
    assert combat.entity_positions[enemy['id']] == {'x': 3, 'y': 7}
    assert rolls == [*before, (6, 4), (20, 1)]
