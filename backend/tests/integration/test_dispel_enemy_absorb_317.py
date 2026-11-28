"""Dispel Magic uses the slot actually spent on an enemy's Absorb Elements."""
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state
from services.dnd_rules import calc_derived
from tests.integration.test_enemy_absorb_direct_or_ray_218 import authentic_absorber, upload_env  # noqa: F401
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


pytestmark = pytest.mark.integration


@pytest.mark.parametrize('level,check_die,ended', [
    (3, 9, False), (3, 10, True), (4, None, True),
], ids=['below-dc', 'meets-dc', 'same-ring'])
async def test_dispel_actual_upcast_enemy_absorption(client, db_session, authentic_absorber,
        monkeypatch, level, check_die, ended):
    session, combat, attacker, dispeller, enemy_id, host, guest, queue, dice = authentic_absorber
    dispeller.known_spells = dispeller.prepared_spells = ['Dispel Magic']
    dispeller.level, dispeller.spell_slots = 7, {'3rd': 1, '4th': 1}
    dispeller.ability_scores = {**dispeller.ability_scores, 'int': 18}
    dispeller.derived = calc_derived('Wizard', 7, dispeller.ability_scores)
    hero_turn, enemy_turn, guest_turn = combat.turn_order
    combat.turn_order = [hero_turn, guest_turn, enemy_turn]
    combat.entity_positions = {**combat.entity_positions, enemy_id: {'x': 3, 'y': 5}}
    enemy, = session.game_state['enemies']
    strike = 'Guardian Claw'
    session.game_state = {**session.game_state, 'enemies': [{**enemy, 'spell_slots': {'4th': 1},
        'actions': [{'name': strike, 'type': 'melee weapon attack', 'attack_bonus': 8, 'damage_dice': '1d8',
                     'damage_type': 'slashing', 'natural': True, 'range': 5}]}]}
    await db_session.commit()

    url = f'/game/combat/{session.id}'
    queue(d20=[10, 10, *([] if check_die is None else [check_die]), 12],
          damage=[3, 5, 4, *([] if ended else [2, 2, 2, 2])])
    dice.clear()

    async def cast(caster, headers, spell, ring):
        proposal = await request(client, spell + ' draft', url+'/spell-roll', headers, {
            'caster_id': caster.id, 'target_ids': [enemy_id], 'spell_name': spell, 'spell_level': ring,
            'combat_id': combat.id, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())})
        intent = {'pending_spell_id': proposal['pending_spell_id']}
        return intent, await request(client, spell + ' cast', url+'/spell-confirm', headers, intent)

    async def end_turn(headers):
        await request(client, 'next initiative', url+'/end-turn', headers, {
            'combat_id': combat.id, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())})
        await db_session.refresh(combat)
        await db_session.refresh(session)

    fire_intent, first = await cast(attacker, host, 'Fire Bolt', 0)
    assert first['damage'] == 4 and dice == [(20, 10), (20, 10), (10, 3), (10, 5)]
    await end_turn(host)
    before, = session.game_state['enemies']
    absorption = before['class_resources']['absorb_elements']
    assert before['spell_slots'] == {'4th': 0} and absorption['slot_level'] == 4
    assert 'fire_resistance' in before['conditions'] and get_turn_state(combat, enemy_id)['reaction_used']

    dispel_intent, result = await cast(dispeller, guest, 'Dispel Magic', level)
    sources = result['dice_detail']['dispel_results']
    assert len(sources) == 1, result
    source, = sources
    assert (source['spell_name'], source['spell_level'], source['status']) == (
        'Absorb Elements', 4, 'ended' if ended else 'failed')
    if check_die is None:
        assert source['check'] is None
    else:
        check = source['check']
        assert (check['dc'], check['modifier'], check['total']) == (14, 4, check_die + 4)
    await db_session.refresh(session)
    await db_session.refresh(dispeller)
    after, = session.game_state['enemies']
    assert ('fire_resistance' in after['conditions']) is not ended
    assert after['class_resources'].get('absorb_elements') == (None if ended else absorption)
    assert after['spell_slots'] == {'4th': 0} and get_turn_state(combat, enemy_id)['reaction_used']
    assert dispeller.spell_slots == ({'3rd': 0, '4th': 1} if level == 3 else {'3rd': 1, '4th': 0})
    assert await request(client, 'original Dispel receipt', url+'/spell-confirm', guest, dispel_intent) == result

    await end_turn(guest)
    decision = AsyncMock(return_value={'action_type': 'attack', 'action_name': strike,
        'target_id': attacker.id, 'reason': 'Use the guardian claw.', '_planned': True})
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', decision)
    monkeypatch.setattr('services.ai_combat_agent.calc_difficulty', lambda _: 'normal')
    ai_intent = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    attack = await request(client, 'guardian attacks on its own turn', url+'/ai-turn', host, ai_intent)
    assert attack['damage'] == (4 if ended else 12), attack
    await db_session.refresh(attacker)
    assert attacker.hp_current == (26 if ended else 18)
    expected = [(20, 10), (20, 10), (10, 3), (10, 5), *([] if check_die is None else [(20, check_die)]), (20, 12), (8, 4)]
    assert dice == [*expected, *([] if ended else [(6, 2)] * 4)]
    assert await request(client, 'original bolt receipt', url+'/spell-confirm', host, fire_intent) == first
    assert await request(client, 'same Dispel receipt after enemy acted', url+'/spell-confirm', guest, dispel_intent) == result
    assert dice == [*expected, *([] if ended else [(6, 2)] * 4)]
