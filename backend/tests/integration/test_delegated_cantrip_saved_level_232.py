"""A paid delegated cantrip keeps its declaration level and requires its own saved facts."""

from copy import deepcopy
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.dnd_rules import calc_derived
from services.instant_counterspell_service import save, windows
from tests.integration.test_enemy_absorb_direct_or_ray_218 import authentic_absorber, upload_env  # noqa: F401
from tests.integration.test_enemy_spell_shield_counters_188 import saved
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('spell', ['Chill Touch', 'Shocking Grasp'])
async def test_ai_cantrip_shield_recovery_uses_original_level_and_rejects_missing_facts(
        client, db_session, monkeypatch, authentic_absorber, spell):
    session, combat, caster, observer, target_id, host, guest, queue_dice, rolls = authentic_absorber
    caster.level = 11
    caster.derived = calc_derived('Wizard', 11, caster.ability_scores)
    caster.cantrips = [spell]
    caster.known_spells = caster.prepared_spells = []
    caster.spell_slots = {}
    defender, = deepcopy(session.game_state['enemies'])
    defender.update(ac=15, derived={**defender['derived'], 'ac': 15},
                    known_spells=['Shield', 'Absorb Elements'], prepared_spells=['Shield', 'Absorb Elements'])
    session.game_state = {**session.game_state, 'enemies': [defender]}
    if spell == 'Shocking Grasp':
        combat.entity_positions = {**combat.entity_positions, target_id: {'x': 3, 'y': 5}}
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    await request(client, 'hit-cantrip-controller', f'/game/sessions/{session.id}/characters/{caster.id}/controller',
        host, {'kind': 'ai', 'policy': 'assist'})

    async def choose(messages):
        candidates = next(line for line in messages[-1].content.splitlines() if line.startswith('本轮候选行动'))
        (selected,) = [r for r in json.loads(candidates.partition('：')[2])
                       if r['action_type'] == 'spell' and r['target_id'] == target_id and r['spell_level'] == 0]
        return SimpleNamespace(content=json.dumps({'option_id': selected['option_id']}))

    planner = AsyncMock(side_effect=choose)
    monkeypatch.setattr('services.ai_combat_agent.get_llm', lambda **_: SimpleNamespace(ainvoke=planner))
    monkeypatch.setattr('api.combat.ai_turn_spell.narrate_action', AsyncMock(return_value=None))
    queue_dice(d20=[9], damage=[2, 4, 5])
    rolls.clear()
    original = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    opening = await request(client, 'hit-cantrip-original', url + '/ai-turn', host, original)
    assert opening.get('pending_counterspell') and rolls == [(20, 9)]
    board = await request(client, 'hit-cantrip-guest-board', url, guest)
    assert 'ai_hit_cantrip_damage_snapshot' not in json.dumps([opening, board])
    prompt = board['turn_states'][observer.id]['pending_spell_reaction']
    command = choice(observer, combat, prompt, 'counterspell', spell_slot_level=3)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    await db_session.refresh(caster)
    caster.level = 1
    caster.derived = calc_derived('Wizard', 1, caster.ability_scores)

    (window,) = windows(session).values()
    old_window = window.model_copy(deep=True)
    state = get_turn_state(combat, caster.id)
    old_state = deepcopy(state)
    for context in (window.pending_snapshot, window.cast_state['continuation']['hit_resolution'],
                    state['ai_spell_continuation']['hit_resolution']):
        context['spell_data'].pop('ai_hit_cantrip_damage_snapshot')
    save(session, window)
    save_turn_state(combat, caster.id, state)
    await db_session.commit()
    inconsistent = await saved(db_session, session, combat, caster, observer)
    rejected = await request(client, 'hit-cantrip-reject-missing-snapshot', url + '/reaction', guest, command, status=409)
    assert '伤害记录' in rejected['detail']
    assert await saved(db_session, session, combat, caster, observer) == inconsistent and rolls == [(20, 9)]
    save(session, old_window)
    save_turn_state(combat, caster.id, old_state)
    await db_session.commit()

    child = await request(client, 'hit-cantrip-answer', url + '/reaction', guest, command)
    parent = await request(client, 'hit-cantrip-parent', url + '/ai-turn', host, original)
    dice = parent['dice_result']['dice']
    assert dice['base_roll']['notation'] == '3d8' and dice['base_roll']['rolls'] == [2, 4, 5]
    assert parent['attack_result']['d20'] == 9 and parent['damage'] == 11 and parent['target_new_hp'] == 89
    expected_type = 'lightning' if spell == 'Shocking Grasp' else 'necrotic'
    assert [part['damage_type'] for part in dice['damage_components']] == [expected_type]
    after = await saved(db_session, session, combat, caster, observer)
    assert after['operator_slots'] == {'3rd': 0}
    assert after['enemies'][target_id]['spell_slots'] == {'1st': 1}
    assert await request(client, 'hit-cantrip-child-replay', url + '/reaction', guest, command) == child
    assert await request(client, 'hit-cantrip-parent-replay', url + '/ai-turn', host, original) == parent
    assert await saved(db_session, session, combat, caster, observer) == after
    assert planner.await_count == 1 and rolls == [(20, 9), (8, 2), (8, 4), (8, 5)]
