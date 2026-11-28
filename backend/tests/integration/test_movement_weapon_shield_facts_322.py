"""An original movement and its paid Shield keep one final opportunity hit check."""
import pytest

from tests.integration.test_incoming_attack_timing import incoming_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice as counter_choice, prompt, react
from tests.integration.test_movement_defense_counterspell import arm_counters
from tests.integration.test_movement_incoming_reactions import choice, prepare
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


pytestmark = pytest.mark.integration


@pytest.mark.parametrize('mode', ['automatic', 'allowed', 'countered'])
async def test_opportunity_shield_preserves_final_ac_and_sentinel_hit(
        client, db_session, incoming_battle, recorded_dice, mode):
    session, hero, combat, headers, decision = incoming_battle
    original = await prepare(db_session, incoming_battle, sentinel=True)
    hero.known_spells = ['Shield']
    hero.spell_slots = {'1st': 1}
    hero.class_resources = {}
    await db_session.commit()
    peer = None
    if mode != 'automatic':
        peer = await arm_counters(db_session, session, combat, hero)
        enemies = [{**row, 'spell_slots': {}} if row['id'] == 'move-counter' else row
                   for row in session.game_state['enemies']]
        session.game_state = {**session.game_state, 'enemies': enemies}
        await db_session.commit()

    url = f'/game/combat/{session.id}'
    set_dice, rolls = recorded_dice
    set_dice(d20=[12], damage=[6])
    first_response = await client.post(url + '/move', headers=headers, json=original)
    assert first_response.status_code == 200, first_response.text
    waiting = first_response.json()
    assert waiting['pending_movement']
    initial, = waiting['opportunity_attacks']
    initial_roll = initial['attack_result']
    assert (initial_roll['d20'], initial_roll['hit'], initial_roll['target_ac']) == (12, True, 14)
    defense = choice(hero, combat, waiting['reaction_prompt'], 'shield')

    terminal = await react(client, session, headers, defense)
    requests = [defense]
    if peer:
        assert terminal['pending_counterspell']
        assert terminal['reaction_prompt']['caster_id'] == hero.id
        counter = counter_choice(peer, combat, await prompt(client, session, peer, headers),
            'counterspell' if mode == 'countered' else 'decline',
            spell_slot_level=4 if mode == 'countered' else None)
        terminal = await react(client, session, headers, counter)
        requests.append(counter)

    assert not terminal['pending_movement']
    move = terminal['movement_result']
    attack, = move['opportunity_attacks']
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    effective = mode != 'countered'
    assert (attack['attack_result']['d20'], attack['attack_result']['target_ac'],
            attack['attack_result']['hit']) == (12, 19 if effective else 14, not effective)
    assert attack['damage'] == (0 if effective else initial['raw_damage'])
    assert combat.entity_positions[hero.id] == {'x': 8 if effective else 6, 'y': 5}
    assert hero.hp_current == 30 - attack['damage']
    assert hero.spell_slots == {'1st': 0}
    assert bool('shield_spell' in hero.conditions) == effective
    for request in requests:
        assert (await react(client, session, headers, request))['movement_result'] == move
    assert (await client.post(url + '/move', headers=headers, json=original)).json() == move
    assert rolls == [(20, 12), (6, 6)]
    assert decision.await_count == 0
