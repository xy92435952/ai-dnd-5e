"""Delegated 2014 damage spells resolve an NPC Shield before the saved hit."""

from copy import deepcopy
import json
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from api.combat.schemas import ReactionRequest
from services.ai_counterspell_service import identity
from services.character_control_service import is_ai_controlled
from services.combat_chill_touch_service import healing_blocked
from services.combat_death_save_service import turn_token
from services.combat_ray_sickness_service import sources as poison_sources
from services.combat_reaction_command_service import reaction_command_payload
from services.combat_shocking_grasp_service import reactions_blocked
from services.instant_counterspell_service import windows
from tests.integration.test_counterspell_check_210 import origin
from tests.integration.test_enemy_absorb_direct_or_ray_218 import authentic_absorber, upload_env  # noqa: F401
from tests.integration.test_enemy_spell_shield_counters_188 import saved
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize(('spell', 'level', 'character_level', 'damage_type', 'mode'), [
    pytest.param('Chill Touch', 0, 11, 'necrotic', 'decline', id='chill-decline'),
    pytest.param('Chill Touch', 0, 11, 'necrotic', 'counterspell', id='chill-counter'),
    pytest.param('Ray of Sickness', 1, 5, 'poison', 'decline', id='sickness-decline'),
    pytest.param('Ray of Sickness', 1, 5, 'poison', 'counterspell', id='sickness-counter'),
    pytest.param('Shocking Grasp', 0, 5, 'lightning', 'decline', id='grasp-decline'),
    pytest.param('Shocking Grasp', 0, 5, 'lightning', 'counterspell', id='grasp-counter'),
    pytest.param('Shocking Grasp', 0, 5, 'lightning', 'absorb-only', id='grasp-absorb-suppressed'),
])
async def test_delegated_legacy_single_spell_npc_shield_precedes_hit(
        client, db_session, monkeypatch, authentic_absorber, spell, level, character_level, damage_type, mode):
    if evidence := os.environ.get('C232_EVIDENCE_DIR'):
        monkeypatch.setenv('C189_EVIDENCE_DIR', evidence)
    session, combat, caster, observer, enemy_id, host, guest, queue_dice, rolls = authentic_absorber
    cast_label = spell.lower().replace(' ', '-')
    tag = f'{cast_label}-{mode}'
    waiting = mode != 'absorb-only'
    was_countered = mode == 'counterspell'
    hit = mode != 'decline'
    caster.level = character_level
    caster.cantrips = [] if level else [spell]
    caster.known_spells = caster.prepared_spells = [spell] if level else []
    caster.spell_slots = {'1st': 2} if level else {}
    defender, = deepcopy(session.game_state['enemies'])
    prepared = ['Shield', 'Absorb Elements'] if waiting else ['Absorb Elements']
    defender.update(known_spells=prepared, prepared_spells=prepared, ac=15,
                    derived={**defender['derived'], 'ac': 15})
    session.game_state = {**session.game_state, 'enemies': [defender]}
    if spell == 'Shocking Grasp':
        # The human observer can see the NPC within 60 ft, but not the original caster within range.
        combat.entity_positions = {**combat.entity_positions, enemy_id: {'x': 3, 'y': 5, 'z': 0}}
    # Read real rider state before the NPC's next turn starts and resets its reaction.
    by_id = {row['character_id']: row for row in combat.turn_order}
    combat.turn_order = [by_id[caster.id], by_id[observer.id], by_id[enemy_id]]
    await db_session.commit()
    url = f'/game/combat/{session.id}'

    async def native(step, route='', payload=None, *, headers=host, status=200):
        return await request(client, f'{tag}-{step}', url + route, headers, payload, status=status)

    assert not is_ai_controlled(session, caster)
    controller = await request(client, f'{tag}-controller',
        f'/game/sessions/{session.id}/characters/{caster.id}/controller', host, {'kind': 'ai', 'policy': 'assist'})
    assert controller['controller']['kind'] == 'ai'
    await db_session.refresh(session)
    assert is_ai_controlled(session, caster) and not is_ai_controlled(session, observer)
    selections = []

    async def choose(messages):
        line = next(row for row in messages[-1].content.splitlines() if row.startswith('本轮候选行动'))
        (selected,) = [row for row in json.loads(line.partition('：')[2]) if row['action_type'] == 'spell'
                        and row['target_id'] == enemy_id and row['spell_level'] == level]
        selections.append(selected)
        return SimpleNamespace(content=json.dumps({'option_id': selected['option_id']}))

    planner = AsyncMock(side_effect=choose)
    monkeypatch.setattr('services.ai_combat_agent.get_llm', lambda **_: SimpleNamespace(ainvoke=planner))
    monkeypatch.setattr('api.combat.ai_turn_spell.narrate_action', AsyncMock(return_value=None))
    damage_dice = [3, 4, 5] if character_level == 11 else [3, 4]
    queue_dice(d20=[10, 1] if level else [10], damage=damage_dice)
    rolls.clear()
    expected_damage = sum(damage_dice) if hit else 0
    original_d20 = [(20, 10)]
    expected_rolls = original_d20 + ([(8, die) for die in damage_dice] if hit else [])
    if level and hit:
        expected_rolls += [(20, 1)]

    command = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    ai_key = identity(str(combat.id), command['expected_turn_token'])
    opening = await native('original', '/ai-turn', command)
    state = await saved(db_session, session, combat, caster, observer)
    enemy = state['enemies'][enemy_id]
    capture(f'{tag}-opening-facts', {
        'selected': selections, 'rolls': rolls, 'hp': enemy['hp_current'],
        'slots': enemy['spell_slots'], 'caster_slots': state['caster_slots'], 'conditions': enemy['conditions'],
        'reaction_used': bool(state['turn_states'].get(enemy_id, {}).get('reaction_used')),
        'pending_counterspell': bool(opening.get('pending_counterspell')),
    })
    assert len(selections) == planner.await_count == 1 and selections[0]['spell_level'] == level
    assert opening['actor_id'] == caster.id and state['turn_states'][caster.id]['action_used']
    assert state['caster_slots'] == ({'1st': 1} if level else {})
    assert bool(opening.get('pending_counterspell')) is waiting
    final = opening
    if waiting:
        assert rolls == original_d20 and combat.current_turn_index == 0
        assert enemy['hp_current'] == 100 and enemy['spell_slots'] == {'1st': 1}
        assert state['operator_slots'] == {'3rd': 1} and state['turn_states'][enemy_id]['reaction_used']
        assert not healing_blocked(enemy) and not poison_sources(enemy) and not reactions_blocked(enemy)
        context = state['turn_states'][caster.id]['ai_spell_continuation']['hit_resolution']
        attack = context['attack_roll']
        assert context['spell_target'] == enemy_id and context['single_attack']['target_id'] == enemy_id
        assert attack['d20'] == 10 and attack['attack_total'] == 16 and attack['target_ac'] == 15 and attack['hit']
        assert not context.get('single_damage', {}).get('rolled')
        if not level:
            assert context['spell_data']['ai_hit_cantrip_damage_snapshot'] == {
                'version': 1, 'character_level': character_level, 'damage_dice': f'{len(damage_dice)}d8',
                'damage_type': damage_type,
            }
        (window,) = windows(session).values()
        assert window.caster_id == enemy_id and window.reactor_id == observer.id
        assert window.pending_snapshot['attack_roll'] == attack

        board = await native('guest-board', headers=guest)
        prompt = board['turn_states'][observer.id]['pending_spell_reaction']
        assert prompt['spell_name'] in {'Shield', '护盾术'}
        assert prompt['caster_id'] == enemy_id and prompt['spell_level'] == 1
        assert [option['spell_slot_level'] for option in prompt['options']] == [3]
        public = await native('host-board')
        assert prompt['pending_reaction_id'] not in json.dumps([opening, public])
        for field in ('single_attack', 'ai_spell_continuation', 'pending_snapshot', 'ai_hit_cantrip_damage_snapshot'):
            assert not any(f'"{field}"' in json.dumps(payload) for payload in (opening, board, public))

        fingerprint = origin(session, combat, ai_key, caster.id, command)
        assert await native('pending-original-replay', '/ai-turn', command) == opening
        response = choice(observer, combat, prompt, mode, **({'spell_slot_level': 3} if was_countered else {}))
        await native('unauthorized-choice', '/reaction', response, status=403)
        await native('changed-target', '/reaction', {**response, 'target_id': caster.id}, headers=guest, status=409)
        assert await saved(db_session, session, combat, caster, observer) == state and rolls == original_d20
        child = await native('guest-choice', '/reaction', response, headers=guest)
        assert not child.get('pending_counterspell') and not child.get('pending_defense')
        assert child['reaction_effect']['type'] == 'shield'
        final = await native('terminal-original', '/ai-turn', command)

    assert not final.get('pending_counterspell') and not final.get('pending_defense')
    assert final['damage'] == expected_damage and final['dice_result']['attack']['d20'] == 10
    assert final['dice_result']['attack']['hit'] is hit
    details = final['dice_result']['dice']
    assert not details.get('enemy_absorptions')
    if hit:
        assert details['base_roll']['rolls'] == damage_dice
        assert details['base_roll']['notation'] == f'{len(damage_dice)}d8'
        assert {component['damage_type'] for component in details['damage_components']} == {damage_type}
    else:
        assert not details.get('base_roll')
    if level and hit:
        save = details['condition_save']
        assert save['d20'] == 1 and save['ability'] == 'con' and save['success'] is False
    else:
        assert not details.get('condition_save')
    settled = await saved(db_session, session, combat, caster, observer)
    enemy = settled['enemies'][enemy_id]
    assert enemy['hp_current'] == 100 - expected_damage
    assert enemy['spell_slots'] == {'1st': 1 if waiting else 2}
    assert settled['operator_slots'] == {'3rd': 0 if was_countered else 1}
    assert settled['caster_slots'] == ({'1st': 1} if level else {})
    assert bool(settled['turn_states'].get(enemy_id, {}).get('reaction_used')) is waiting
    assert healing_blocked(enemy) is (hit and spell == 'Chill Touch')
    assert len(poison_sources(enemy)) == (1 if hit and level else 0)
    assert reactions_blocked(enemy) is (hit and spell == 'Shocking Grasp')
    assert combat.current_turn_index == final['next_turn_index'] == 1
    assert not windows(session) and not settled['turn_states'][caster.id].get('ai_spell_continuation')

    if waiting:
        effect, = details['enemy_shields']
        assert effect['caster_id'] == enemy_id and effect['hit_blocked'] is not was_countered
        assert effect['counterspelled'] is was_countered
        assert origin(session, combat, ai_key, caster.id, command) == fingerprint
        origin(session, combat, f"reaction:{response['pending_reaction_id']}", observer.id,
               reaction_command_payload(ReactionRequest(**response)))
        assert await native('terminal-original-replay', '/ai-turn', command) == final
        assert await native('terminal-child-replay', '/reaction', response, headers=guest) == child
    assert await saved(db_session, session, combat, caster, observer) == settled
    assert rolls == expected_rolls and planner.await_count == 1
    capture(f'{tag}-terminal-facts', {
        'rolls': rolls, 'damage': final['damage'], 'damage_type': damage_type,
        'hp': enemy['hp_current'], 'slots': enemy['spell_slots'], 'caster_slots': caster.spell_slots,
        'observer_slots': observer.spell_slots, 'conditions': enemy['conditions'],
    })
