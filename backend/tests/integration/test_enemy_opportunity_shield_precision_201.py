"""A manually recovered Precision hit keeps its original opportunity and Shield receipts."""
from copy import deepcopy

import pytest

from services.character_control_service import set_character_control
from services.combat_movement_precision_service import FRAME
from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_opportunity_precision import choice, prepare
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('countered', [True, False], ids=['counterspell', 'shield-resolves'])
async def test_precision_recovered_oa_uses_one_original_roll_and_counterspell_window(
        client, db_session, shield_battle, combat_turn_intent, recorded_dice, monkeypatch, countered):
    session, actor, combat, headers, url, original, decision = await prepare(
        client, db_session, shield_battle, combat_turn_intent, monkeypatch, primary=True, level=5)
    label = f'precision-oa-shield-{countered}'
    observer = shield_battle[-1]
    observer.char_class, observer.level = 'Wizard', 5
    observer.derived = calc_derived('Wizard', 5, observer.ability_scores)
    observer.known_spells = observer.prepared_spells = ['Counterspell']
    observer.spell_slots, observer.equipment = {'3rd': 1}, {}
    set_character_control(session, observer, user_id=session.user_id)
    actor.feats = [{'name': 'Sentinel', 'effects': {'sentinel': True}}]
    actor.class_resources = {**actor.class_resources, 'maneuvers_known': ['precision', 'lunging']}
    enemies = deepcopy(session.game_state['enemies'])
    wizard = enemies[0]
    wizard.update(char_class='Wizard', level=5, equipment={}, class_resources={},
        known_spells=['Shield'], prepared_spells=['Shield'], spell_slots={'1st': 1})
    wizard['derived']['ac'] = 15
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    original = {**original, 'combat_id': combat.id}
    dice, rolls = recorded_dice
    dice(d20=[8], damage=[3, 3])

    opened = await request(client, f'{label}-ai', url + '/ai-turn', headers, original)
    offer = opened['reaction_prompt']
    assert offer['trigger'] == 'opportunity_attack_offer' and not rolls
    assert all(option.get('attack_maneuver') != 'lunging' for option in offer['options'])
    accept = choice(actor, combat, offer, 'opportunity_attack')
    await request(client, f'{label}-off-turn-lunge', url + '/reaction', headers,
        {**accept, 'attack_maneuver': 'lunging'}, status=409)
    assert not rolls
    missed = await request(client, f'{label}-accept', url + '/reaction', headers, accept)
    precision = missed['reaction_prompt']
    assert precision['trigger'] == 'weapon_attack_roll' and precision['attack_source'] == 'opportunity'
    assert precision['attack_result']['attack_total'] == 14 and rolls == [(20, 8)]

    precise = choice(actor, combat, precision)
    waiting = await request(client, f'{label}-precision', url + '/reaction', headers, precise)
    assert waiting['pending_movement'] and waiting['pending_counterspell'] and waiting['pending_defense']
    shield = waiting['reaction_prompt']
    assert shield['trigger'] == 'spell_cast' and shield['caster_id'] == 'target'
    assert shield['reactor_character_id'] == observer.id
    await db_session.refresh(combat)
    await db_session.refresh(session)
    await db_session.refresh(actor)
    frozen = combat.turn_states[actor.id][FRAME]
    assert frozen['source'] == 'opportunity' and frozen['rolled_attack']['damage_roll']['rolls'] == [3]
    assert frozen['attack_roll']['d20'] == 8 and frozen['attack_roll']['attack_total'] == 17
    assert frozen['attack_roll']['precision_attack']['roll'] == 3
    assert frozen['context']['opportunity_origin']['key'] == f"reaction:{offer['pending_reaction_id']}"
    assert rolls == [(20, 8), (8, 3), (8, 3)]
    assert actor.class_resources['superiority_dice_remaining'] == 2
    assert session.game_state['enemies'][0]['hp_current'] == 100
    assert session.game_state['enemies'][0]['spell_slots'] == {'1st': 0}
    assert combat.entity_positions['target'] == {'x': 7, 'y': 5}

    resolve = counter_choice(observer, combat, shield, 'counterspell' if countered else 'decline',
        **({'spell_slot_level': 3} if countered else {}))
    closed = await request(client, f'{label}-shield-child', url + '/reaction', headers, resolve)
    assert not closed['pending_movement'] and not closed.get('pending_counterspell')
    terminal = await request(client, f'{label}-terminal', url + '/ai-turn', headers, original)
    attack, = terminal['opportunity_attacks']
    assert attack['attack_result']['d20'] == 8 and attack['attack_result']['attack_total'] == 17
    assert attack['attack_result']['target_ac'] == (15 if countered else 20)
    assert attack['damage'] == (6 if countered else 0)
    assert attack['reaction_effect']['source'] == 'enemy_opportunity'
    assert attack['reaction_effect']['counterspelled'] is countered
    assert bool(attack.get('movement_stop')) is countered
    replay = await request(client, f'{label}-accept-replay', url + '/reaction', headers, accept)
    assert not replay['pending_movement'] and not replay.get('pending_counterspell')
    replay = await request(client, f'{label}-precision-replay', url + '/reaction', headers, precise)
    assert not replay['pending_movement'] and not replay.get('pending_counterspell')
    assert await request(client, f'{label}-shield-replay', url + '/reaction', headers, resolve) == closed
    assert await request(client, f'{label}-ai-replay', url + '/ai-turn', headers, original) == terminal
    assert rolls == [(20, 8), (8, 3), (8, 3)] and decision.await_count == 1
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert session.game_state['enemies'][0]['hp_current'] == (94 if countered else 100)
    assert combat.entity_positions['target'] == {'x': 7 if countered else 6, 'y': 5}
