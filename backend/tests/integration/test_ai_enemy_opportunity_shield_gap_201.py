"""An NPC's Shield can prevent a Sentinel opportunity hit on its own turn."""
from copy import deepcopy

import pytest

from services.enemy_shield_service import enemy_shield_payment_choice
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_opportunity_precision import choice, prepare
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('slots', [1, 0], ids=['prepared-shield', 'no-slot-control'])
async def test_enemy_shield_blocks_original_sentinel_opportunity_and_preserves_dash(
        client, db_session, shield_battle, combat_turn_intent, recorded_dice, monkeypatch, slots):
    session, actor, combat, headers, url, original, decision = await prepare(
        client, db_session, shield_battle, combat_turn_intent, monkeypatch, primary=True, level=5)
    actor.class_resources = {}
    actor.feats = [{'name': 'Sentinel', 'effects': {'sentinel': True}}]
    enemies = deepcopy(session.game_state['enemies'])
    wizard = enemies[0]
    wizard.update(name='Moving Shield wizard', char_class='Wizard', level=5, equipment={}, class_resources={},
        known_spells=['Shield'], prepared_spells=['Shield'], spell_slots={'1st': slots})
    wizard['derived']['ac'] = 15
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    original = {**original, 'combat_id': combat.id}
    label = 'prepared-shield' if slots else 'no-slot-control'
    set_dice, rolls = recorded_dice
    set_dice(d20=[10], damage=[3])

    waiting = await request(client, f'{label}-original-ai-turn', url + '/ai-turn', headers, original)
    prompt = waiting['reaction_prompt']
    assert waiting['pending_movement'] and prompt['trigger'] == 'opportunity_attack_offer'
    assert prompt['reactor_character_id'] == actor.id and prompt['target_id'] == 'target'
    assert not rolls and decision.await_count == 1
    await db_session.refresh(combat)
    await db_session.refresh(session)
    wizard = session.game_state['enemies'][0]
    assert combat.entity_positions['target'] == {'x': 7, 'y': 5}
    assert combat.turn_states['target']['movement_used'] == 1
    assert combat.turn_states['target']['action_used']
    assert not combat.turn_states[actor.id]['reaction_used']
    assert wizard['hp_current'] == 100 and wizard['spell_slots'] == {'1st': slots}
    # Exercise the existing payment predicate read-only in the same native opening.
    eligible = enemy_shield_payment_choice(session, combat, wizard,
        {'hit': True, 'd20': 10, 'target_ac': 15, 'attack_total': 16})
    assert eligible == (('1st', 1) if slots else None)

    accepted = choice(actor, combat, prompt, 'opportunity_attack')
    released = await request(client, f'{label}-original-opportunity', url + '/reaction', headers, accepted)
    assert not released['pending_movement'] and not released.get('pending_counterspell')
    result = await request(client, f'{label}-resume-ai-turn', url + '/ai-turn', headers, original)
    assert result['next_turn_index'] == 0 and decision.await_count == 1
    attack, = result['opportunity_attacks']
    assert attack['actor_id'] == actor.id and attack['target_id'] == 'target'
    assert attack['attack_result']['d20'] == 10 and attack['attack_result']['attack_total'] == 16
    assert sum(sides == 20 for sides, _ in rolls) == 1

    await db_session.refresh(combat)
    await db_session.refresh(session)
    wizard, turn = session.game_state['enemies'][0], combat.turn_states['target']
    observed = {'enemy_hp': wizard['hp_current'], 'enemy_slots': wizard['spell_slots'],
        'shield_active': 'shield_spell' in wizard['conditions'], 'enemy_reaction_used': turn['reaction_used'],
        'enemy_action_used': turn['action_used'], 'attack_hit': attack['attack_result']['hit'],
        'attack_target_ac': attack['attack_result']['target_ac'], 'attack_damage': attack['damage'],
        'sentinel_stop': bool(attack.get('movement_stop')), 'position': combat.entity_positions['target'],
        'movement_used': turn['movement_used'], 'movement_max': turn['movement_max']}
    capture(f'{label}-observed-terminal', {**observed, 'dice': rolls, 'shield_payment_eligible': eligible})
    expected = {'enemy_hp': 100 if slots else 94, 'enemy_slots': {'1st': 0}, 'shield_active': bool(slots),
        'enemy_reaction_used': bool(slots), 'enemy_action_used': True, 'attack_hit': not slots,
        'attack_target_ac': 20 if slots else 15, 'attack_damage': 0 if slots else 6,
        'sentinel_stop': not slots, 'position': {'x': 6 if slots else 7, 'y': 5},
        'movement_used': 2 if slots else 1, 'movement_max': 12 if slots else 0}
    assert observed == expected
