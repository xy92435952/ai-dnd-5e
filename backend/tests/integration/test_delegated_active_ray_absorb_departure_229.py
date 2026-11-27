"""A paid enemy defense on the second ray can leave without consuming the third."""

from unittest.mock import AsyncMock

import pytest

from services.combat_banishment_service import begin_banishment, is_banished
from services.combat_death_save_service import turn_token
from tests.integration.test_enemy_absorb_direct_or_ray_218 import authentic_absorber, upload_env  # noqa: F401
from tests.integration.test_enemy_spell_shield_counters_188 import enemy_row, saved
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
async def test_delegated_ray_keeps_prior_and_remaining_beams_after_paid_absorber_leaves(
        client, db_session, monkeypatch, authentic_absorber):
    session, combat, caster, observer, absorber_id, host, guest, queue_dice, rolls = authentic_absorber
    other = enemy_row('ray-departure-guard', 'Ray departure guard', shield=False)
    other_id = other['id']
    session.game_state = {**session.game_state, 'enemies': [*session.game_state['enemies'], other]}
    combat.turn_order = [*combat.turn_order, {'character_id': other_id, 'name': other['name'], 'is_enemy': True}]
    combat.entity_positions = {**combat.entity_positions, other_id: {'x': 7, 'y': 7}}
    await db_session.commit()
    monkeypatch.setattr('api.combat.ai_turn_spell.narrate_action', AsyncMock(return_value=None))
    planner = AsyncMock(return_value={'action_type': 'spell', 'action_name': '灼热射线',
        'spell_level': 2, 'target_id': other_id, '_ray_targets': [other_id, absorber_id, other_id], '_planned': True})
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', planner)
    url = f'/game/combat/{session.id}'

    async def native(label, route='', payload=None, *, headers=host):
        return await request(client, f'ray-departure-{label}', url + route, headers, payload)

    await request(client, 'ray-departure-controller',
        f'/game/sessions/{session.id}/characters/{caster.id}/controller', host, {'kind': 'ai', 'policy': 'assist'})
    queue_dice(d20=[14, 11, 12], damage=[2, 3, 4, 5, 3, 4])
    rolls.clear()
    original = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    waiting = await native('original', '/ai-turn', original)
    assert waiting.get('pending_counterspell') and waiting['ray_progress'] == {'current': 2, 'total': 3}
    before = await saved(db_session, session, combat, caster, observer)
    assert before['enemies'][other_id]['hp_current'] == 95 and before['enemies'][absorber_id]['hp_current'] == 100
    assert before['enemies'][absorber_id]['spell_slots'] == {'1st': 1}
    assert rolls == [(20, 14), (6, 2), (6, 3), (20, 11), (6, 4), (6, 5)]
    board = await native('guest-board', headers=guest)
    prompt = board['turn_states'][observer.id]['pending_spell_reaction']
    command = choice(observer, combat, prompt, 'decline')

    observer.concentration = 'Banishment'
    await begin_banishment(db_session, session=session, combat=combat, caster_id=observer.id,
        target_ids=[absorber_id], spell_level=4, cast_id='actual-paid-ray-absorber-departure')
    await db_session.commit()
    assert absorber_id not in combat.entity_positions
    result = await native('answer', '/reaction', command, headers=guest)
    assert result['reaction_effect']['cancelled_action'] == 'ray_spell'
    assert result['reaction_effect']['ray_index'] == 2 and result['reaction_effect']['cancelled']
    terminal = await native('parent', '/ai-turn', original)
    assert not terminal.get('pending_counterspell') and terminal['next_turn_index'] == 1
    rays = terminal['dice_result']['dice']['rays']
    assert [(ray['target_id'], ray['attack_roll']['d20'], ray['damage'], ray['dice_detail']['base_roll']['rolls'])
            for ray in rays] == [(other_id, 14, 5, [2, 3]), (absorber_id, 11, 0, [4, 5]), (other_id, 12, 7, [3, 4])]
    assert rays[1]['dice_detail']['cancelled'] and not rays[1]['dice_detail']['damage_applied']
    after = await saved(db_session, session, combat, caster, observer)
    absorber = after['enemies'][absorber_id]
    assert is_banished(absorber) and absorber['hp_current'] == 100 and absorber['spell_slots'] == {'1st': 1}
    assert 'fire_resistance' not in absorber['conditions'] and after['enemies'][other_id]['hp_current'] == 88
    assert after['caster_slots'] == {'2nd': 1} and after['operator_slots'] == {'3rd': 1}
    assert await native('parent-replay', '/ai-turn', original) == terminal
    assert await native('child-replay', '/reaction', command, headers=guest) == result
    assert await saved(db_session, session, combat, caster, observer) == after
    assert planner.await_count == 1
    assert rolls == [(20, 14), (6, 2), (6, 3), (20, 11), (6, 4), (6, 5), (20, 12), (6, 3), (6, 4)]
