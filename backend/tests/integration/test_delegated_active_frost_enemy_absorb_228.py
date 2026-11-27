"""Resolve a delegated ally Frost hit from its original paid AI turn."""
import os
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from services.combat_banishment_service import begin_banishment
from services.character_control_service import is_ai_controlled, set_character_control
from services.combat_death_save_service import turn_token
from services.combat_reaction_service import resolve_counterspell_eligibility
from services.dnd_rules import calc_derived
from services.ray_of_frost_service import sources
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_enemy_spell_shield_counters_188 import enemy_row, saved
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('mode', ['decline', 'counterspell', 'departed', 'exhausted', 'shield-first'])
async def test_delegated_frost_offers_real_enemy_absorb_before_hp(
        client, db_session, shield_battle, recorded_dice, monkeypatch, mode):
    shield_first = mode == 'shield-first'
    slot = 2 if shield_first else int(mode != 'exhausted')
    if directory := os.environ.get('B228_EVIDENCE_DIR'):
        monkeypatch.setenv('C189_EVIDENCE_DIR', directory)
    session, caster, combat, headers, _, observer = shield_battle
    caster.char_class, caster.subclass, caster.level = 'Wizard', None, 5
    caster.ability_scores = {**caster.ability_scores, 'int': 16}
    caster.derived = calc_derived('Wizard', 5, caster.ability_scores)
    caster.known_spells, caster.prepared_spells, caster.cantrips = [], [], ['Ray of Frost']
    caster.equipment, caster.spell_slots = {}, {}
    observer.char_class, observer.level = 'Wizard', 5
    observer.derived = calc_derived('Wizard', 5, observer.ability_scores)
    observer.known_spells = observer.prepared_spells = ['Counterspell']
    observer.equipment, observer.spell_slots = {}, {'3rd': 1}
    set_character_control(session, observer, user_id=session.user_id)
    target = enemy_row('target', 'Cold ward', shield=False)
    defenses = ['Absorb Elements', *(['Shield'] if shield_first else [])]
    target.update(known_spells=defenses, prepared_spells=defenses, spell_slots={'1st': slot})
    session.game_state = {**session.game_state, 'enemies': [target]}
    combat.entity_positions = {caster.id: {'x': 5, 'y': 5}, observer.id: {'x': 18, 'y': 5}, 'target': {'x': 9, 'y': 8}}
    await db_session.commit()
    label = f'frost-active-delegated-{mode}'
    url = f'/game/combat/{session.id}'
    controlled = await request(client, f'{label}-controller',
        f'/game/sessions/{session.id}/characters/{caster.id}/controller', headers, {'kind': 'ai', 'policy': 'assist'})
    await db_session.refresh(session)
    assert controlled['controller']['kind'] == 'ai' and is_ai_controlled(session, caster)
    assert resolve_counterspell_eligibility(reactor=observer, caster_id=caster.id, combat=combat)['distance_ft'] == 65
    assert resolve_counterspell_eligibility(reactor=observer, caster_id='target', combat=combat)['distance_ft'] == 45
    plan = AsyncMock(return_value={'action_type': 'spell', 'action_name': 'Ray of Frost',
        'spell_level': 0, 'target_id': 'target', '_planned': True})
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', plan)
    monkeypatch.setattr('api.combat.ai_turn_spell.narrate_action', AsyncMock(return_value=None))
    queue, rolls = recorded_dice
    queue(d20=[10], damage=[3, 5])
    original = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    result = await request(client, f'{label}-actual-ai-turn', url + '/ai-turn', headers, original)
    after = await saved(db_session, session, combat, caster, observer)
    target = after['enemies']['target']
    facts = {'hp': target['hp_current'], 'slots': target['spell_slots'], 'dice': rolls, 'slow': sources(target),
        'pending_counterspell': bool(result.get('pending_counterspell')), 'damage': result['damage']}
    capture(f'{label}-facts', facts)
    assert plan.await_count == 1
    assert after['turn_states'][caster.id]['action_used'] and after['caster_slots'] == {}
    rolled_hit = [(20, 10)]
    rolled_damage = [(20, 10), (8, 3), (8, 5)]
    if not slot:
        assert rolls == rolled_damage
        assert not facts['pending_counterspell'] and result['damage'] == 8
        assert target['hp_current'] == 92 and target['spell_slots'] == {'1st': 0}
        source, = sources(target)
        assert source['caster_id'] == caster.id
        return

    assert facts['pending_counterspell'] and result['pending_defense'], facts
    assert result['pending_save'] and not result['damage']
    assert rolls == (rolled_hit if shield_first else rolled_damage)
    assert target['hp_current'] == 100 and target['spell_slots'] == {'1st': slot - 1} and not sources(target)
    assert after['turn_states']['target']['reaction_used'] and not after['turn_states'][observer.id]['reaction_used']
    prompt = result['reaction_prompt']
    assert prompt['caster_id'] == 'target' and prompt['reactor_character_id'] == observer.id
    assert prompt['spell_name'] in ({'护盾术', 'Shield'} if shield_first else {'吸收元素', 'Absorb Elements'})
    assert await request(client, f'{label}-pending-replay', url + '/ai-turn', headers, original) == result
    assert await saved(db_session, session, combat, caster, observer) == after
    assert rolls == (rolled_hit if shield_first else rolled_damage) and plan.await_count == 1

    if mode == 'departed':
        # Restore the state produced by a real already-paid Banishment before the choice.
        caster.concentration = 'Banishment'
        await begin_banishment(db_session, session=session, combat=combat, caster_id=caster.id,
            target_ids=['target'], spell_level=4, cast_id=str(uuid4()))
        await db_session.commit()
    countered = mode in {'counterspell', 'shield-first'}
    action = 'counterspell' if countered else 'decline'
    args = {'spell_slot_level': 3} if countered else {}
    command = choice(observer, combat, prompt, action, **args)
    answer = await request(client, f'{label}-choice', url + '/reaction', headers, command)
    terminal = await request(client, f'{label}-terminal', url + '/ai-turn', headers, original)
    effect = {key: value for key, value in answer['reaction_effect'].items() if key != 'class_resources'}
    damage = {'decline': 4, 'counterspell': 8, 'departed': 0, 'shield-first': 8}[mode]
    assert terminal['damage'] == answer['damage'] == damage
    assert not terminal.get('pending_counterspell') and not terminal.get('pending_save')
    assert effect['counterspelled'] is countered and effect['cancelled'] is (mode == 'departed')
    assert terminal['dice_result']['attack']['d20'] == 10
    dice = terminal['dice_result']['dice']
    if shield_first:
        assert effect['type'] == 'shield' and effect['caster_id'] == 'target'
        assert dice['enemy_shields'] == [effect] and 'enemy_absorptions' not in dice
    else:
        assert effect['type'] == 'absorb_elements' and effect['reactor_id'] == 'target'
        assert effect['original_damage'] == 8 and dice['enemy_absorptions'] == [effect]
        if mode != 'departed':
            assert effect['reduced_damage'] == damage
    if mode == 'departed':
        assert dice['cancelled'] and not dice['damage_applied'] and dice['total'] == 8

    final = await saved(db_session, session, combat, caster, observer)
    defender = final['enemies']['target']
    assert ('cold_resistance' in defender['conditions']) is (mode == 'decline')
    assert defender['hp_current'] == 100 - damage and defender['spell_slots'] == {'1st': slot - 1}
    assert final['caster_slots'] == {} and final['operator_slots'] == {'3rd': int(not countered)}
    if mode == 'departed':
        assert not sources(defender)
    else:
        source, = sources(defender)
        assert source['caster_id'] == caster.id
    assert await request(client, f'{label}-child-replay', url + '/reaction', headers, command) == answer
    assert await request(client, f'{label}-terminal-replay', url + '/ai-turn', headers, original) == terminal
    assert await saved(db_session, session, combat, caster, observer) == final
    assert rolls == rolled_damage and plan.await_count == 1
