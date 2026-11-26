"""A paid Shield cannot apply Fire Bolt after its saved defender departs."""
from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from services.combat_banishment_service import begin_banishment
from services.character_control_service import set_character_control
from services.combat_death_save_service import turn_token
from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_enemy_spell_shield_counters_188 import enemy_row, saved
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('departure', ['banished', 'defeated'])
async def test_paid_ai_fire_bolt_shield_preserves_zero_damage_when_defender_departs(
        client, db_session, shield_battle, recorded_dice, monkeypatch, departure):
    session, caster, combat, headers, _, observer = shield_battle
    caster.char_class, caster.subclass, caster.level = 'Wizard', None, 5
    caster.ability_scores = {**caster.ability_scores, 'int': 16}
    caster.derived = calc_derived('Wizard', 5, caster.ability_scores)
    caster.equipment = {}
    caster.cantrips = caster.known_spells = caster.prepared_spells = ['Fire Bolt']
    caster.spell_slots = {'1st': 2}
    observer.known_spells = observer.prepared_spells = ['Counterspell']
    observer.equipment, observer.spell_slots = {}, {'3rd': 1}
    set_character_control(session, observer, user_id=session.user_id)
    guard = enemy_row('target', 'Fire Bolt Shield wizard', shield=True)
    backup = enemy_row('backup', 'Uninvolved monster', shield=False)
    session.game_state = {**session.game_state, 'enemies': [guard, backup]}
    combat.entity_positions = {caster.id: {'x': 5, 'y': 5}, observer.id: {'x': 18, 'y': 5},
        'target': {'x': 9, 'y': 8}, 'backup': {'x': 10, 'y': 9}}
    combat.turn_order = [*combat.turn_order, {'character_id': 'backup', 'name': backup['name'], 'is_enemy': True}]
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    await request(client, f'{departure}-controller', f'/game/sessions/{session.id}/characters/{caster.id}/controller',
        headers, {'kind': 'ai', 'policy': 'assist'})
    plan = AsyncMock(return_value={'action_type': 'spell', 'action_name': '火焰射线',
        'spell_level': 0, 'target_id': 'target', '_planned': True})
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', plan)
    monkeypatch.setattr('api.combat.ai_turn_attack.narrate_batch', AsyncMock(return_value=['']))
    monkeypatch.setattr('api.combat.ai_turn_spell.narrate_action', AsyncMock(return_value=None))
    rng, rolls = recorded_dice
    rng(d20=[10], damage=[2, 4])
    await db_session.refresh(combat)
    ai = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    waiting = await request(client, f'{departure}-original-ai', url + '/ai-turn', headers, ai)
    assert waiting['pending_counterspell'] and waiting['reaction_prompt']['caster_id'] == 'target'
    opening = await saved(db_session, session, combat, caster, observer)
    assert opening['enemies']['target']['spell_slots'] == {'1st': 0}
    assert opening['enemies']['target']['hp_current'] == 100 and rolls == [(20, 10)]

    if departure == 'banished':
        # Restore an already-paid concentration effect through its lifecycle.
        caster.concentration = 'Banishment'
        await begin_banishment(db_session, session=session, combat=combat, caster_id=caster.id,
            target_ids=['target'], spell_level=4, cast_id=str(uuid4()))
    else:
        enemies = deepcopy(session.game_state['enemies'])
        enemies[0]['hp_current'] = 0
        session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    guard_prompt = waiting['reaction_prompt']
    decline = counter_choice(observer, combat, guard_prompt, 'decline')
    answer = await request(client, f'{departure}-original-decline', url + '/reaction', headers, decline)
    assert not answer.get('pending_counterspell') and answer['reaction_effect']['cancelled']
    assert not answer['reaction_effect']['hit_blocked'] and answer['damage'] == 0
    assert answer['dice_result']['attack']['d20'] == 10 and answer['dice_result']['attack']['attack_total'] == 16
    assert answer['dice_result']['dice']['cancelled'] and not answer['dice_result']['dice']['damage_applied']
    assert answer['dice_result']['dice']['enemy_shields'][0]['caster_id'] == 'target'
    assert rolls == [(20, 10)] and plan.await_count == 1
    terminal = await request(client, f'{departure}-terminal-ai', url + '/ai-turn', headers, ai)
    assert terminal['next_turn_index'] == 1 and not terminal['pending_save'] and terminal['damage'] == 0
    assert await request(client, f'{departure}-original-decline-replay', url + '/reaction', headers, decline) == answer
    assert await request(client, f'{departure}-terminal-ai-replay', url + '/ai-turn', headers, ai) == terminal
    after = await saved(db_session, session, combat, caster, observer)
    assert after['enemies']['target']['hp_current'] == (100 if departure == 'banished' else 0)
    assert after['enemies']['target']['spell_slots'] == {'1st': 0} and after['operator_slots'] == {'3rd': 1}
    assert after['caster_slots'] == {'1st': 2} and rolls == [(20, 10)]
