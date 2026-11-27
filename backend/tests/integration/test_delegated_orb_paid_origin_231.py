"""Reject an altered paid Orb and preserve its original roll if the target leaves."""

from copy import deepcopy
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from services.combat_banishment_service import begin_banishment, is_banished
from services.combat_death_save_service import turn_token
from services.instant_counterspell_service import save, windows
from tests.integration.test_enemy_absorb_direct_or_ray_218 import authentic_absorber, upload_env  # noqa: F401
from tests.integration.test_enemy_spell_shield_counters_188 import saved
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('mode', ['altered-snapshot', 'target-departs'])
async def test_delegated_orb_paid_defense_recovers_the_original_typed_roll(
        client, db_session, monkeypatch, authentic_absorber, mode):
    session, combat, caster, observer, target_id, host, guest, queue_dice, rolls = authentic_absorber
    caster.cantrips = []
    caster.known_spells = caster.prepared_spells = ['Chromatic Orb']
    caster.spell_slots = {'1st': 2}
    caster.equipment = {'gear': [{'name': 'Identified diamond', 'material_kind': 'diamond',
        'material_value_cp': 5000, 'quantity': 1}]}
    equipment = deepcopy(caster.equipment)
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    await request(client, 'orb-identity-controller', f'/game/sessions/{session.id}/characters/{caster.id}/controller',
        host, {'kind': 'ai', 'policy': 'assist'})

    async def choose(messages):
        candidates = next(line for line in messages[-1].content.splitlines() if line.startswith('本轮候选行动'))
        (selected,) = [row for row in json.loads(candidates.partition('：')[2]) if row['action_type'] == 'spell'
                       and row['target_id'] == target_id and 'fire' in row.get('reason', '')]
        return SimpleNamespace(content=json.dumps({'option_id': selected['option_id']}))

    planner = AsyncMock(side_effect=choose)
    monkeypatch.setattr('services.ai_combat_agent.get_llm', lambda **_: SimpleNamespace(ainvoke=planner))
    monkeypatch.setattr('api.combat.ai_turn_spell.narrate_action', AsyncMock(return_value=None))
    queue_dice(d20=[14], damage=[2, 3, 4])
    rolls.clear()
    original = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    waiting = await request(client, 'orb-identity-original', url + '/ai-turn', host, original)
    assert waiting.get('pending_counterspell')
    before = await saved(db_session, session, combat, caster, observer)
    assert before['enemies'][target_id]['hp_current'] == 100 and before['enemies'][target_id]['spell_slots'] == {'1st': 1}
    assert before['caster_slots'] == {'1st': 1}
    board = await request(client, 'orb-identity-guest-board', url, guest)
    prompt = board['turn_states'][observer.id]['pending_spell_reaction']
    command = choice(observer, combat, prompt, 'decline')
    expected_rolls = [(20, 14), (8, 2), (8, 3), (8, 4)]
    if mode == 'altered-snapshot':
        (window,) = windows(session).values()
        original_snapshot = deepcopy(window.pending_snapshot)
        window.pending_snapshot['chromatic_orb_plan']['damage_type'] = 'cold'
        window.pending_snapshot['spell_data']['damage_type'] = 'cold'
        save(session, window)
        await db_session.commit()
        mismatch = await saved(db_session, session, combat, caster, observer)
        await request(client, 'orb-rejects-altered-snapshot', url + '/reaction', guest, command, status=409)
        assert await saved(db_session, session, combat, caster, observer) == mismatch and rolls == expected_rolls
        (window,) = windows(session).values()
        window.pending_snapshot = original_snapshot
        save(session, window)
    else:
        observer.concentration = 'Banishment'
        await begin_banishment(db_session, session=session, combat=combat, caster_id=observer.id,
            target_ids=[target_id], spell_level=4, cast_id='orb-paid-target-departure')
    await db_session.commit()

    terminal = await request(client, 'orb-identity-answer', url + '/reaction', guest, command)
    parent = await request(client, 'orb-identity-parent', url + '/ai-turn', host, original)
    result = parent['dice_result']['dice']
    assert result['base_roll']['rolls'] == [2, 3, 4]
    assert result['damage_type'] == 'fire'
    after = await saved(db_session, session, combat, caster, observer)
    defender = after['enemies'][target_id]
    if mode == 'target-departs':
        assert terminal['reaction_effect']['cancelled_action'] == 'spell_hit'
        assert is_banished(defender) and defender['hp_current'] == 100 and result['cancelled']
    else:
        assert terminal['reaction_effect']['reduced_damage'] == 4 and defender['hp_current'] == 96
    assert defender['spell_slots'] == {'1st': 1} and after['caster_slots'] == {'1st': 1}
    await db_session.refresh(caster)
    assert caster.equipment == equipment and after['operator_slots'] == {'3rd': 1}
    assert await request(client, 'orb-identity-child-replay', url + '/reaction', guest, command) == terminal
    assert await request(client, 'orb-identity-parent-replay', url + '/ai-turn', host, original) == parent
    assert await saved(db_session, session, combat, caster, observer) == after
    assert rolls == expected_rolls and planner.await_count == 1
