"""A Shield against a paid boss attack updates its authoritative attack receipt."""
from copy import deepcopy
from uuid import uuid4

import pytest

from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state
from tests.integration.test_boss_feather_fall_179 import enemy, get, native_boss, post, state, upload_env  # noqa: F401

pytestmark = [pytest.mark.integration, pytest.mark.parametrize(
    'native_boss', ['two-falls', 'lair-cast'], indirect=True, ids=['legendary', 'lair'])]


@pytest.mark.parametrize('mode', ['blocked', 'critical', 'decline'])
async def test_b331_original_boss_attack_keeps_the_shield_adjusted_ac(client, db_session, native_boss, mode):
    b = native_boss
    b.rescuer.known_spells = b.rescuer.prepared_spells = ['Shield']
    b.rescuer.spell_slots = {'1st': 0, '2nd': 1}
    b.rescuer.derived = {**b.rescuer.derived, 'ac': 15}
    enemies = deepcopy(b.session.game_state['enemies'])
    source, = enemies
    source[f'{b.kind}_actions'] = [{
        'id': 'b331-tail', 'name': 'Tail strike', 'cost': 2 if b.kind == 'legendary' else 1,
        'attack_bonus': 5, 'damage_dice': '1d6', 'damage_type': 'bludgeoning',
        'target_ids': [b.rescuer.id], 'target_names': [b.rescuer.name],
    }]
    b.session.game_state = {**b.session.game_state, 'enemies': enemies}
    b.combat.entity_positions = {**b.combat.entity_positions, b.rescuer.id: {'x': 13, 'y': 5, 'z': 20}}
    await db_session.commit()

    d20 = 20 if mode == 'critical' else 12
    b.queues[20].clear()
    b.queues[20].append(d20)
    b.queues[6].clear()
    b.queues[6].extend([4, 3])
    at = len(b.rolls)
    end = await post(client, b, 'b331-real-end-turn', '/end-turn', b.host,
        {'combat_id': b.combat.id, 'expected_turn_token': turn_token(b.combat), 'request_id': str(uuid4())})
    window = end[f'{b.kind}_action_prompt']
    assert window['actor_id'] == b.source_id and window['actions'][0]['target_ids'] == [b.rescuer.id]
    route = f'/{b.kind}-action'
    root = {'combat_id': b.combat.id, 'window_id': window['window_id'], 'action_id': 'b331-tail',
        'actor_id' if b.kind == 'legendary' else 'source_id': b.source_id, 'target_id': b.rescuer.id}
    first = await post(client, b, 'b331-attack-held', route, b.host, root)
    assert first['pending_save'] and not first['reaction_prompt'] and first['damage'] == 0
    assert (first['attack']['d20'], first['attack']['target_ac'], first['attack']['hit']) == (d20, 15, True)
    first_state = await state(db_session, b)
    assert b.rescuer.hp_current == 100 and b.rescuer.spell_slots == {'1st': 0, '2nd': 1}
    assert await post(client, b, 'b331-attack-held-replay', route, b.host, root) == first

    board = await get(client, b, 'b331-authorized-shield-board', b.guest)
    prompt = board['turn_states'][b.rescuer.id]['pending_attack_reaction']
    assert [option['type'] for option in prompt['options']] == ['shield']
    reaction_id = prompt['pending_reaction_id']
    host_board = await get(client, b, 'b331-other-controller-board', b.host)
    assert reaction_id not in str(host_board)
    paid = mode != 'decline'
    response = {'combat_id': b.combat.id, 'character_id': b.rescuer.id, 'target_id': b.source_id,
        'pending_reaction_id': reaction_id, 'reaction_type': 'shield' if paid else 'decline'}
    if paid:
        response['spell_slot_level'] = 2
    await post(client, b, 'b331-wrong-controller', '/reaction', b.host, response, status=403)
    assert await state(db_session, b) == first_state
    result = await post(client, b, 'b331-settle-shield', '/reaction', b.guest, response)
    settled = await post(client, b, 'b331-attack-terminal', route, b.host, root)
    final_state = await state(db_session, b)

    hp = 100 if mode == 'blocked' else 93 if mode == 'critical' else 96
    assert b.rescuer.hp_current == hp
    assert b.rescuer.spell_slots == {'1st': 0, '2nd': int(not paid)}
    assert ('shield_spell' in b.rescuer.conditions) is paid
    assert bool(get_turn_state(b.combat, b.rescuer.id).get('reaction_used')) is paid
    assert settled['hit'] is (mode != 'blocked') and settled['total_damage'] == 100 - hp
    assert not settled['pending_save'] and not settled['reaction_prompt']
    if b.kind == 'legendary':
        assert enemy(b, b.source_id)['legendary_action_uses_remaining'] == 1
    else:
        assert b.session.game_state['lair_action_used_round'] == b.combat.round_number
    dice = [(20, d20), (6, 4)] + ([(6, 3)] if mode == 'critical' else [])
    assert b.rolls[at:] == dice

    expected_attack = (d20, d20 + 5, 20 if paid else 15, mode != 'blocked', mode == 'critical')
    copies = [settled['attack'], settled['dice_result']['attack'], settled['special_action']['attack'],
        result[f'{b.kind}_action']['attack']]
    for attack in copies:
        assert tuple(attack[field] for field in ('d20', 'attack_total', 'target_ac', 'hit', 'is_crit')) == expected_attack
    assert await post(client, b, 'b331-terminal-root-replay', route, b.host, root) == settled
    assert await post(client, b, 'b331-terminal-choice-replay', '/reaction', b.guest, response) == result
    assert await state(db_session, b) == final_state
