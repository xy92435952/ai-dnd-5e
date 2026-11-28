"""A resumed NPC multiattack retains the finalized Shield hit check."""

import pytest

from tests.integration.test_incoming_attack_timing import incoming_battle, react  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('reaction', ['shield', 'decline', 'countered'])
async def test_npc_multiattack_replays_actual_shield_and_natural_twenty(
        client, db_session, incoming_battle, recorded_dice, reaction):
    session, hero, combat, headers, decision = incoming_battle
    hero.concentration = None
    used_shield = reaction == 'shield'
    enemy, = session.game_state['enemies']
    enemy = {**enemy, 'multiattack': 3 if used_shield else 1, 'attack_bonus': -3,
        'derived': {**enemy['derived'], 'attack_bonus': -3, 'damage_bonus': 0}}
    if reaction == 'countered':
        enemy.update(char_class='Wizard', known_spells=['Counterspell'],
            prepared_spells=['Counterspell'], spell_slots={'3rd': 1})
    chosen = 'decline' if reaction == 'decline' else 'shield'
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    await db_session.commit()

    queue, rolls = recorded_dice
    queue(d20=[17, 18, 20] if used_shield else [17], damage=[4, 2, 3] if used_shield else [4])
    url = f'/game/combat/{session.id}/ai-turn'
    root = {'combat_id': combat.id, 'expected_turn_token': '1:0:enemy'}
    incoming = await client.post(url, headers=headers, json=root)
    assert incoming.status_code == 200, incoming.text
    original = incoming.json()['attack_result']
    assert (original['d20'], original['attack_total'], original['target_ac'], original['hit']) == (17, 14, 14, True)
    prompt = incoming.json()['reaction_prompt']
    assert any(option['type'] == 'shield' for option in prompt['options'])
    assert rolls == [(20, 17), (6, 4)]

    answered = await react(client, incoming_battle, prompt, chosen)
    assert answered.status_code == 200, answered.text
    child = answered.json()
    injury = child['reaction_effect']['incoming_attack']
    if reaction == 'countered':
        assert child['reaction_effect']['counterspelled'] and 'attack_result' not in injury
        await db_session.refresh(session)
        assert session.game_state['enemies'][0]['spell_slots'] == {'3rd': 0}
    assert injury['hit_blocked'] is used_shield and injury['damage'] == (0 if used_shield else 4)
    await db_session.refresh(hero)
    assert hero.hp_current == (30 if used_shield else 26)

    resolved = await client.post(url, headers=headers, json=root)
    assert resolved.status_code == 200, resolved.text
    result = resolved.json()
    assert result['damage'] == (5 if used_shield else 4)
    assert result['target_new_hp'] == (25 if used_shield else 26)
    assert result['next_turn_index'] == 1 and not result['reaction_prompt']
    expected_roll = (17, 14, 19, False, False) if used_shield else (17, 14, 14, True, False)
    attack = result['attack_result']
    fields = ('d20', 'attack_total', 'target_ac', 'hit', 'is_crit')
    assert tuple(attack[key] for key in fields) == expected_roll
    if used_shield:
        assert injury['attack_result'] == attack
    assert (await client.post(url, headers=headers, json=root)).json() == result
    assert (await react(client, incoming_battle, prompt, chosen)).json() == child
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.hp_current == (25 if used_shield else 26)
    assert hero.spell_slots == {'1st': 3 if reaction == 'decline' else 2}
    assert combat.turn_states['enemy']['attacks_made'] == (3 if used_shield else 1) and decision.await_count == 1
    assert rolls == ([(20, 17), (6, 4), (20, 18), (20, 20), (6, 2), (6, 3)]
                     if used_shield else [(20, 17), (6, 4)])
