"""An active fifth-level Frost hit preserves its intended enemy damage and slow."""
from uuid import uuid4
import os
from unittest.mock import AsyncMock

import pytest

from api.combat.schemas import ReactionRequest, SpellConfirmRequest
from services.combat_death_save_service import turn_token
from services.combat_reaction_command_service import reaction_command_payload
from services.combat_turn_limits_service import calculate_entity_turn_limits
from services.gameplay_domain import read_gameplay_state
from services.ray_of_frost_service import sources
from tests.integration.test_counterspell_check_210 import origin
from tests.integration.test_enemy_absorb_direct_or_ray_218 import authentic_absorber, upload_env  # noqa: F401
from tests.integration.test_enemy_spell_shield_counters_188 import saved
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


pytestmark = pytest.mark.integration
FROST_DICE = [(20, 10), (8, 3), (8, 5)]


@pytest.mark.parametrize('mode', ['decline', 'counterspell', 'exhausted'])
async def test_native_frost_absorb_reuses_one_hit_and_original_caster_clock(
        client, db_session, authentic_absorber, monkeypatch, mode):
    if directory := os.environ.get('C226_EVIDENCE_DIR'):
        monkeypatch.setenv('C189_EVIDENCE_DIR', directory)
    session, combat, caster, counter, enemy_id, host, visitor, queue_dice, rolls = authentic_absorber
    caster.cantrips = ['Ray of Frost']
    original_slots = {'1st': 0 if mode == 'exhausted' else 2}
    enemy, = session.game_state['enemies']
    session.game_state = {**session.game_state, 'enemies': [{**enemy, 'spell_slots': original_slots}]}
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    queue_dice(d20=[10], damage=[3, 5])
    rolls.clear()
    token = turn_token(combat)
    body = {'caster_id': caster.id, 'target_ids': [enemy_id], 'spell_name': 'Ray of Frost',
            'spell_level': 0, 'combat_id': combat.id, 'expected_turn_token': token, 'request_id': str(uuid4())}

    async def native(label, route='', payload=None, *, headers=host, status=200):
        return await request(client, f'frost-{mode}-{label}', url + route, headers, payload, status=status)

    declared = await native('original-proposal', '/spell-roll', body)
    assert not rolls
    confirm = {'pending_spell_id': declared['pending_spell_id']}
    beginning = await native('original-confirm', '/spell-confirm', confirm)
    waiting = await saved(db_session, session, combat, caster, counter)
    observed = waiting['enemies'][enemy_id]
    parent_key = f"spell-confirm:{confirm['pending_spell_id']}"
    fingerprint = origin(session, combat, parent_key, caster.id,
                         SpellConfirmRequest(**confirm).model_dump(exclude={'damage_values', 'bardic_inspiration_roll'}))
    capture(f'frost-{mode}-observed-original', {
        'hp': observed['hp_current'], 'slots': observed['spell_slots'], 'dice': list(rolls),
        'pending_counterspell': bool(beginning.get('pending_counterspell')), 'frost_sources': sources(observed),
        'confirm_fingerprint': fingerprint,
    })
    assert rolls == FROST_DICE
    assert await native('exact-opening-parent', '/spell-confirm', confirm) == beginning
    assert await saved(db_session, session, combat, caster, counter) == waiting
    countered = mode == 'counterspell'
    command, child = None, None
    if mode != 'exhausted':
        assert beginning.get('pending_counterspell') and beginning['pending_defense'] and beginning['pending_save']
        assert not beginning.get('reaction_prompt') and (beginning.get('damage') or 0) == 0
        assert observed['hp_current'] == 100 and observed['spell_slots'] == {'1st': 1}
        assert waiting['turn_states'][enemy_id]['reaction_used'] and not sources(observed)
        (window,) = read_gameplay_state(session).adjudication.instant_counter_windows.values()
        assert window.caster_id == enemy_id and window.cast_state['origin']['receipt_key'] == parent_key
        assert window.pending_snapshot['attack_roll']['d20'] == 10
        assert window.pending_snapshot['single_damage']['raw_damage'] == 8
        assert not window.pending_snapshot['single_damage'].get('application')
        guest = await native('guest-owned-board', headers=visitor)
        prompt = guest['turn_states'][counter.id]['pending_spell_reaction']
        assert prompt['caster_id'] == enemy_id and prompt['reactor_character_id'] == counter.id
        assert prompt['spell_name'] in {'Absorb Elements', '吸收元素'} and prompt['spell_level'] == 1
        assert [option['spell_slot_level'] for option in prompt['options']] == [3]
        command = choice(counter, combat, prompt, mode, **({'spell_slot_level': 3} if countered else {}))
        await native('host-cannot-use-guest-choice', '/reaction', command, status=403)
        await native('wrong-source', '/reaction', {**command, 'target_id': caster.id}, headers=visitor, status=409)
        assert await saved(db_session, session, combat, caster, counter) == waiting and rolls == FROST_DICE
        child = await native('actual-guest-choice', '/reaction', command, headers=visitor)
        assert not child.get('pending_counterspell') and not child.get('pending_save')
    else:
        assert not beginning.get('pending_counterspell') and not beginning.get('pending_save')

    terminal = await native('terminal-parent', '/spell-confirm', confirm)
    damage = 4 if mode == 'decline' else 8
    assert terminal['damage'] == damage and not terminal.get('pending_counterspell')
    assert terminal['dice_result']['attack']['d20'] == 10 and terminal['dice_result']['attack']['hit']
    assert terminal['dice_result']['dice']['base_roll']['rolls'] == [3, 5]
    effect = terminal['dice_result'].get('enemy_absorptions', [])
    if command:
        (used,) = effect
        assert used == child['reaction_effect']
        assert (used['damage_type'], used['original_damage'], used['reduced_damage'], used['counterspelled']) == (
            'cold', 8, damage, countered)
    else:
        assert not effect
    final = await saved(db_session, session, combat, caster, counter)
    current = final['enemies'][enemy_id]
    assert current['hp_current'] == 100 - damage
    assert current['spell_slots'] == {'1st': int(mode != 'exhausted')}
    assert ('cold_resistance' in current['conditions']) is (mode == 'decline')
    assert final['operator_slots'] == {'3rd': int(not countered)} and final['caster_slots'] == {'2nd': 2}
    (slow,) = sources(current)
    assert slow['caster_id'] == caster.id and slow['speed_reduction_ft'] == 10
    assert slow['ray_frost_clock']['applied_turn_token'] == token
    assert (await calculate_entity_turn_limits(db_session, session, enemy_id))[1] == 4
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    if command:
        origin(session, combat, f"reaction:{command['pending_reaction_id']}", counter.id,
               reaction_command_payload(ReactionRequest(**command)))
    for retry in (1, 2):
        assert await native(f'exact-terminal-parent-{retry}', '/spell-confirm', confirm) == terminal
        if command:
            assert await native(f'exact-terminal-child-{retry}', '/reaction', command, headers=visitor) == child
    assert await native('exact-historical-proposal', '/spell-roll', body) == declared
    assert await saved(db_session, session, combat, caster, counter) == final and rolls == FROST_DICE

    async def end(headers):
        result = await native('turn-' + turn_token(combat).replace(':', '-'), '/end-turn',
            {'combat_id': combat.id, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())},
            headers=headers)
        await db_session.refresh(session)
        await db_session.refresh(combat)
        return result

    await end(host)
    assert combat.turn_order[combat.current_turn_index]['character_id'] == enemy_id
    assert (await calculate_entity_turn_limits(db_session, session, enemy_id))[1] == 4
    assert sources(session.game_state['enemies'][0]) == [slow]
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', AsyncMock(return_value={
        'action_type': 'dodge', 'action_name': 'Dodge', 'reason': 'Keep the active Frost clock', '_planned': True,
    }))
    monkeypatch.setattr('services.ai_combat_agent.calc_difficulty', lambda _: 'normal')
    await native('original-enemy-turn', '/ai-turn', {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)})
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert combat.turn_order[combat.current_turn_index]['character_id'] == counter.id
    assert sources(session.game_state['enemies'][0]) == [slow]
    await end(visitor)
    assert combat.turn_order[combat.current_turn_index]['character_id'] == caster.id
    assert not sources(session.game_state['enemies'][0])
    assert (await calculate_entity_turn_limits(db_session, session, enemy_id))[1] == 6
    assert rolls == FROST_DICE
    capture(f'frost-{mode}-observed-final', {
        'hp': 100 - damage, 'slots': current['spell_slots'], 'dice': list(rolls),
        'original_slow': slow, 'movement_squares_at_hit': 4, 'movement_squares_after_caster_start': 6,
        'effect': effect,
    })
