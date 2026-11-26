import pytest

from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_active_hit_confirmation import hit_battle  # noqa: F401
from tests.integration.test_active_protection import active_battle, incoming_battle, protection_battle  # noqa: F401
from tests.integration.test_enemy_shield_187 import (
    add_countercasters, configure_enemy, enemy, recorded_dice, request, snapshot,  # noqa: F401
)
from tests.integration.test_long_casting_counterspell import choice as counter_choice


@pytest.mark.integration
@pytest.mark.parametrize('mode', ['immediate-block', 'decline', 'counter'])
async def test_enemy_shield_preserves_active_precision_parent(
    client, db_session, hit_battle, recorded_dice, mode,
):
    session, _, combat, headers, peer, actor, origin = hit_battle
    target_id = await configure_enemy(db_session, hit_battle, 'block')
    actor.subclass = 'Battle Master'
    actor.derived = calc_derived('Fighter', 10, actor.ability_scores, actor.subclass)
    actor.class_resources = {'superiority_dice_remaining': 4, 'maneuvers_known': ['precision', 'trip']}
    await db_session.commit()
    if mode != 'immediate-block':
        await add_countercasters(db_session, hit_battle, nest=False)
    set_dice, rolls = recorded_dice
    set_dice(d20=[5], damage=[6, 3])
    url = f'/game/combat/{session.id}'
    missed = await request(client, f'{mode}-initial-miss', url + '/attack-roll', headers, origin)
    assert not missed['hit'] and missed['pending_maneuver']
    precision = {'character_id': actor.id, 'combat_id': combat.id, 'reaction_type': 'precision_attack',
        'target_id': target_id, 'pending_reaction_id': missed['reaction_prompt']['pending_reaction_id']}
    selected = await request(client, f'{mode}-precision', url + '/reaction', headers, precision)
    assert rolls == [(20, 5), (10, 6)]
    selected_id = selected['pending_attack_id']
    paid = await snapshot(db_session, session, combat, actor, peer)
    assert paid['turn_states'][actor.id]['attacks_made'] == 1
    assert actor.class_resources['superiority_dice_remaining'] == 3
    assert enemy(paid, target_id)['spell_slots'] == {'1st': 0}
    assert enemy(paid, target_id)['hp_current'] == 100
    assert selected.get('pending_counterspell', False) is (mode != 'immediate-block')
    last = selected
    if mode != 'immediate-block':
        assert selected['pending_defense'] and selected['pending_save'] and selected['hit']
        assert selected['reaction_prompt']['reactor_character_id'] == peer.id
        parents = [(url + '/attack-roll', origin), (url + '/reaction', precision)]
        for path, payload in parents:
            result = await request(client, f'{mode}-waiting-parent', path, headers, payload)
            assert result['pending_counterspell'] and result['d20'] == 5 and result['maneuver']['roll'] == 6
        await request(client, f'{mode}-premature-damage', url + '/damage-roll', headers,
                      {'pending_attack_id': selected_id}, status=409)
        decision = counter_choice(peer, combat, selected['reaction_prompt'], 'counterspell', spell_slot_level=3)
        game = read_gameplay_state(session)
        key = f"reaction:{precision['pending_reaction_id']}"
        original_fingerprint = game.adjudication.combat_commands[key].fingerprint
        game.adjudication.combat_commands[key].fingerprint = 'b' * 64
        write_gameplay_state(session, game)
        await db_session.commit()
        fingerprint_changed = await snapshot(db_session, session, combat, actor, peer)
        await request(client, f'{mode}-bad-precision-origin', url + '/reaction', headers, decision, status=409)
        assert await snapshot(db_session, session, combat, actor, peer) == fingerprint_changed
        game = read_gameplay_state(session)
        game.adjudication.combat_commands[key].fingerprint = original_fingerprint
        write_gameplay_state(session, game)
        await db_session.commit()
        if mode == 'decline':
            decision = counter_choice(peer, combat, selected['reaction_prompt'], 'decline')
        last = await request(client, f'{mode}-counter-decision', url + '/reaction', headers, decision)
        assert await request(client, f'{mode}-exact-decision', url + '/reaction', headers, decision) == last
    assert not last.get('pending_counterspell') and not last['pending_defense'] and not last['pending_save']
    assert last['reaction_effect']['hit_blocked'] is (mode != 'counter')
    assert last['reaction_effect']['counterspelled'] is (mode == 'counter')
    for path, payload in ((url + '/attack-roll', origin), (url + '/reaction', precision)):
        result = await request(client, f'{mode}-terminal-parent', path, headers, payload)
        assert not result.get('pending_counterspell') and not result['pending_defense']
        assert result['hit'] is (mode == 'counter')
        assert result['d20'] == 5 and result['maneuver']['roll'] == 6
        assert result['target_ac'] == (15 if mode == 'counter' else 20)
        assert '_enemy_shield_effect' not in str(result) and '_enemy_shield_narration' not in str(result)
        assert await request(client, f'{mode}-same-parent', path, headers, payload) == result
    assert rolls == [(20, 5), (10, 6)]
    terminal = await snapshot(db_session, session, combat, actor, peer)
    assert actor.class_resources['superiority_dice_remaining'] == 3
    assert peer.spell_slots == ({'1st': 3} if mode == 'immediate-block' else {'3rd': int(mode != 'counter')})
    assert enemy(terminal, target_id)['hp_current'] == 100
    assert ('shield_spell' in enemy(terminal, target_id)['conditions']) is (mode != 'counter')
    if mode == 'counter':
        dealt = await request(client, f'{mode}-original-damage', url + '/damage-roll', headers,
                              {'pending_attack_id': selected_id})
        assert dealt['total_damage'] == 6 and rolls == [(20, 5), (10, 6), (8, 3)]
    else:
        assert not terminal['turn_states'][actor.id].get('pending_attack')
        await request(client, f'{mode}-closed-damage', url + '/damage-roll', headers,
                      {'pending_attack_id': selected_id}, status=404)
