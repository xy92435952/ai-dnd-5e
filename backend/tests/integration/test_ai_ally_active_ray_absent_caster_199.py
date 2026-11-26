"""An absent delegated caster ends the paid ray and original turn once."""
from unittest.mock import AsyncMock

import pytest

from services.combat_banishment_service import begin_banishment, is_banished
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from services.character_control_service import is_ai_controlled, set_character_control
from services.combat_death_save_service import turn_token
from services.dnd_rules import calc_derived
from services.enemy_shield_service import enemy_shield_payment_choice
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_enemy_spell_shield_counters_188 import enemy_row, saved
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
async def test_banished_delegated_caster_finishes_original_waiting_turn_once(
        client, db_session, shield_battle, recorded_dice, monkeypatch):
    session, caster, combat, headers, _, observer = shield_battle
    label = 'absent-ai-ray-caster'
    slot = 1
    caster.char_class, caster.subclass, caster.level = 'Wizard', None, 5
    caster.ability_scores = {**caster.ability_scores, 'int': 16}
    caster.derived = calc_derived('Wizard', 5, caster.ability_scores)
    caster.known_spells = caster.prepared_spells = ['Scorching Ray']
    caster.spell_slots = {'2nd': 2}
    caster.equipment = {}
    observer.char_class, observer.level = 'Wizard', 7
    observer.derived = calc_derived('Wizard', 5, observer.ability_scores)
    observer.known_spells = observer.prepared_spells = ['Counterspell', 'Banishment']
    observer.spell_slots = {'3rd': 1, '4th': 0}
    observer.equipment = {}
    set_character_control(session, observer, user_id=session.user_id)

    first = enemy_row('target', 'First Ray Target', shield=True)
    second = enemy_row('second-shield', 'Second Ray Shield Wizard', shield=True)
    second['spell_slots'] = {'1st': slot}
    session.game_state = {**session.game_state, 'enemies': [first, second]}
    combat.entity_positions = {caster.id: {'x': 5, 'y': 5}, observer.id: {'x': 18, 'y': 5},
        'target': {'x': 7, 'y': 5}, 'second-shield': {'x': 9, 'y': 8}}
    combat.turn_order = [*combat.turn_order,
        {'character_id': 'second-shield', 'name': second['name'], 'is_enemy': True}]
    await db_session.commit()
    assert not is_ai_controlled(session, caster)
    url = f'/game/combat/{session.id}'
    control_route = f'/game/sessions/{session.id}/characters/{caster.id}/controller'
    control = await request(client, f'{label}-real-handoff', control_route,
                            headers, {'kind': 'ai', 'policy': 'assist'})
    assert control['controller']['kind'] == 'ai'
    await db_session.refresh(session)
    assert is_ai_controlled(session, caster) and not is_ai_controlled(session, observer)

    split = ['target', 'second-shield', 'target']
    plan = AsyncMock(return_value={'action_type': 'spell', 'action_name': '灼热射线', 'spell_level': 2,
        'target_id': 'target', '_ray_targets': split, '_planned': True})
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', plan)
    monkeypatch.setattr('api.combat.ai_turn_attack.narrate_batch', AsyncMock(return_value=['']))
    set_dice, rolls = recorded_dice
    set_dice(d20=[14, 10, 14], damage=[2, 3, 4, 5, 1, 6])
    before = await saved(db_session, session, combat, caster, observer)
    assert before['caster_slots'] == {'2nd': 2} and before['operator_slots'] == {'3rd': 1, '4th': 0} and not rolls
    assert [enemy['hp_current'] for enemy in before['enemies'].values()] == [100, 100]
    eligible = ('1st', 1) if slot else None
    assert enemy_shield_payment_choice(session, combat, before['enemies']['second-shield'],
        {'d20': 10, 'hit': True, 'target_ac': 15, 'attack_total': 16}) == eligible

    ai = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    assert ai['expected_turn_token'] == f'1:0:{caster.id}'
    response = await request(client, f'{label}-original-ai-turn', url + '/ai-turn', headers, ai)
    after = await saved(db_session, session, combat, caster, observer)
    caster_turn = after['turn_states'][caster.id]
    result = (response.get('dice_result') or {}).get('dice') or {}
    facts = {'hp': {key: enemy['hp_current'] for key, enemy in after['enemies'].items()},
        'enemy_slots': {key: enemy['spell_slots'] for key, enemy in after['enemies'].items()},
        'caster_slots': after['caster_slots'], 'observer_slots': after['operator_slots'],
        'action_used': caster_turn['action_used'], 'dice': rolls, 'rays': result.get('rays', []),
        'pending_counterspell': response.get('pending_counterspell'),
        'pending_defense': response.get('pending_defense'), 'next_turn_index': response['next_turn_index'],
        'actual_turn_index': combat.current_turn_index, 'eligible_payment': eligible, 'ai_request': ai,
        'actor_is_enemy': response.get('actor_is_enemy'), 'plan_calls': plan.await_count, 'target_order': split}
    capture(f'{label}-observed', facts)
    assert caster_turn['action_used'] and after['caster_slots'] == {'2nd': 1}
    assert after['operator_slots'] == {'3rd': 1, '4th': 0} and plan.await_count == 1
    assert response['actor_id'] == caster.id and 'ray_sequence' not in str(response)

    assert response['pending_counterspell'] and response['pending_defense']
    assert facts['hp'] == {'target': 95, 'second-shield': 100}
    assert facts['enemy_slots'] == {'target': {'1st': 1}, 'second-shield': {'1st': 0}}
    assert rolls == [(20, 14), (6, 2), (6, 3), (20, 10)]
    assert facts['actual_turn_index'] == 0
    assert not after['turn_states'][observer.id]['reaction_used']
    opened = await request(client, f'{label}-owned-window', url, headers)
    raw_prompt = opened['turn_states'][observer.id]['pending_spell_reaction']
    assert raw_prompt['caster_id'] == 'second-shield'
    command = counter_choice(observer, combat, raw_prompt, 'counterspell', spell_slot_level=3)

    # Restore previously paid Banishment through the existing lifecycle. This
    # represents authoritative departure while the paid window is open.
    observer.concentration = 'Banishment'
    await begin_banishment(db_session, session=session, combat=combat, caster_id=observer.id,
                         target_ids=[caster.id], spell_level=4, cast_id='saved-199-original-source-away')
    await db_session.commit()
    absent = await saved(db_session, session, combat, caster, observer)
    assert is_banished(caster) and caster.id not in combat.entity_positions
    assert absent['caster_slots'] == {'2nd': 1} and absent['operator_slots'] == {'3rd': 1, '4th': 0}
    assert combat.current_turn_index == 0
    capture(f'{label}-authoritative-departure', {'positions': combat.entity_positions,
        'in_banishment': is_banished(caster), 'turn': combat.current_turn_index, 'rolls': list(rolls)})

    await request(client, f'{label}-late-counter-refused', url + '/reaction', headers, command, status=409)
    assert await saved(db_session, session, combat, caster, observer) == absent
    assert rolls == [(20, 14), (6, 2), (6, 3), (20, 10)]
    command = counter_choice(observer, combat, raw_prompt, 'decline')
    child = await request(client, f'{label}-cancel-original-child', url + '/reaction', headers, command)
    assert not child.get('pending_counterspell') and not child.get('pending_defense')
    assert child['reaction_effect']['cancelled'] and not child['reaction_effect']['counterspelled']
    terminal = await request(client, f'{label}-terminal-original-ai', url + '/ai-turn', headers, ai)
    assert not terminal.get('pending_save') and not terminal.get('pending_counterspell')
    assert terminal['next_turn_index'] == 1 and terminal['round_number'] == 1
    assert terminal['damage'] == 5 and child['damage'] == 5
    assert terminal['dice_result']['dice']['rays'] == result['rays']
    assert [row['target_id'] for row in result['rays']] == ['target']
    assert result['rays'][0]['attack_roll']['d20'] == 14

    settled = await saved(db_session, session, combat, caster, observer)
    assert combat.current_turn_index == 1 and caster.id not in combat.entity_positions and is_banished(caster)
    assert settled['caster_slots'] == {'2nd': 1} and settled['operator_slots'] == {'3rd': 1, '4th': 0}
    assert [row['hp_current'] for row in settled['enemies'].values()] == [95, 100]
    assert [row['spell_slots'] for row in settled['enemies'].values()] == [{'1st': 1}, {'1st': 0}]
    assert 'shield_spell' not in settled['enemies']['second-shield']['conditions']
    assert not settled['turn_states'][caster.id].get('ai_spell_continuation')
    assert not settled['turn_states']['second-shield'].get('pending_defense_cast')
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    assert rolls == [(20, 14), (6, 2), (6, 3), (20, 10)] and plan.await_count == 1
    capture(f'{label}-settled', {'turn': combat.current_turn_index, 'round': combat.round_number,
        'hp': {key: row['hp_current'] for key, row in settled['enemies'].items()},
        'slots': {key: row['spell_slots'] for key, row in settled['enemies'].items()},
        'caster_slots': settled['caster_slots'], 'observer_slots': settled['operator_slots'],
        'rolls': list(rolls), 'plan_count': plan.await_count})
    for index in range(2):
        assert await request(client, f'{label}-same-ai-{index}', url + '/ai-turn', headers, ai) == terminal
        assert await request(client, f'{label}-same-child-{index}', url + '/reaction', headers, command) == child
    assert await saved(db_session, session, combat, caster, observer) == settled and combat.current_turn_index == 1
