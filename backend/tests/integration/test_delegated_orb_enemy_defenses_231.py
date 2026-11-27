"""Native AI Chromatic Orb retains its paid type through enemy defenses."""

from copy import deepcopy
import json
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from api.combat.schemas import ReactionRequest
from services.ai_counterspell_service import identity
from services.character_control_service import is_ai_controlled
from services.combat_death_save_service import turn_token
from services.combat_reaction_command_service import reaction_command_payload
from services.instant_counterspell_service import windows
from tests.integration.test_counterspell_check_210 import origin
from tests.integration.test_enemy_absorb_direct_or_ray_218 import authentic_absorber, upload_env  # noqa: F401
from tests.integration.test_enemy_spell_shield_counters_188 import saved
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize(('mode', 'damage_type', 'level', 'attack', 'expected_damage'), [
    ('absorb-decline', 'fire', 1, 14, 4),
    ('absorb-counter-upcast', 'cold', 2, 14, 14),
    ('shield-first-decline', 'fire', 1, 10, 0),
    ('shield-first-counter', 'fire', 1, 10, 9),
    ('poison', 'poison', 1, 14, 9),
    ('miss', 'fire', 1, 1, 0),
])
async def test_delegated_orb_uses_diamond_and_original_typed_attack_for_defense(
        client, db_session, monkeypatch, authentic_absorber, mode, damage_type, level, attack, expected_damage):
    if evidence := os.environ.get('C231_EVIDENCE_DIR'):
        monkeypatch.setenv('C189_EVIDENCE_DIR', evidence)
    session, combat, caster, observer, enemy_id, host, guest, queue_dice, rolls = authentic_absorber
    shield = mode.startswith('shield-')
    absorbs = mode.startswith('absorb-')
    countered = 'counter' in mode
    waiting = shield or absorbs
    slot = '2nd' if level == 2 else '1st'
    caster.cantrips = []
    caster.known_spells = caster.prepared_spells = ['Chromatic Orb']
    caster.spell_slots = {slot: 2}
    equipment = {'gear': [{'name': 'Identified diamond', 'material_kind': 'diamond',
                           'material_value_cp': 5000, 'quantity': 1}]}
    caster.equipment = deepcopy(equipment)
    defender, = deepcopy(session.game_state['enemies'])
    if shield:
        defender.update(known_spells=['Absorb Elements', 'Shield'], prepared_spells=['Absorb Elements', 'Shield'],
                        ac=15, derived={**defender['derived'], 'ac': 15})
    session.game_state = {**session.game_state, 'enemies': [defender]}
    await db_session.commit()
    url = f'/game/combat/{session.id}'

    async def native(step, route='', payload=None, *, headers=host, status=200):
        return await request(client, f'orb-{mode}-{step}', url + route, headers, payload, status=status)

    assert not is_ai_controlled(session, caster)
    controller = await request(client, f'orb-{mode}-controller',
        f'/game/sessions/{session.id}/characters/{caster.id}/controller', host, {'kind': 'ai', 'policy': 'assist'})
    assert controller['controller']['kind'] == 'ai'
    await db_session.refresh(session)
    assert is_ai_controlled(session, caster) and not is_ai_controlled(session, observer)
    selections = []

    async def choose(messages):
        line = next(row for row in messages[-1].content.splitlines() if row.startswith('本轮候选行动'))
        (selected,) = [row for row in json.loads(line.partition('：')[2]) if row['action_type'] == 'spell'
                        and row['target_id'] == enemy_id and damage_type in row.get('reason', '')]
        selections.append(selected)
        return SimpleNamespace(content=json.dumps({'option_id': selected['option_id']}))

    planner = AsyncMock(side_effect=choose)
    monkeypatch.setattr('services.ai_combat_agent.get_llm', lambda **_: SimpleNamespace(ainvoke=planner))
    monkeypatch.setattr('api.combat.ai_turn_spell.narrate_action', AsyncMock(return_value=None))
    damage_dice = [2, 3, 4, 5][:level + 2]
    queue_dice(d20=[attack], damage=damage_dice)
    rolls.clear()
    attack_roll = [(20, attack)]
    typed_roll = attack_roll + [(8, die) for die in damage_dice]
    rolled = attack_roll if mode in {'shield-first-decline', 'miss'} else typed_roll

    command = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    ai_key = identity(str(combat.id), command['expected_turn_token'])
    opening = await native('original', '/ai-turn', command)
    state = await saved(db_session, session, combat, caster, observer)
    capture(f'orb-{mode}-opening-facts', {
        'selected': selections, 'rolls': rolls, 'hp': state['enemies'][enemy_id]['hp_current'],
        'slots': state['enemies'][enemy_id]['spell_slots'], 'caster_slots': state['caster_slots'],
        'reaction_used': bool(state['turn_states'].get(enemy_id, {}).get('reaction_used')),
        'pending_counterspell': bool(opening.get('pending_counterspell')),
    })
    assert len(selections) == planner.await_count == 1 and selections[0]['spell_level'] == level
    assert opening['actor_id'] == caster.id and state['turn_states'][caster.id]['action_used']
    assert state['caster_slots'] == {slot: 1} and caster.equipment == equipment
    assert bool(opening.get('pending_counterspell')) is waiting
    final = opening
    if waiting:
        prefix = attack_roll if shield else typed_roll
        assert rolls == prefix and combat.current_turn_index == 0 and state['operator_slots'] == {'3rd': 1}
        assert state['enemies'][enemy_id]['hp_current'] == 100
        assert state['enemies'][enemy_id]['spell_slots'] == {'1st': 1}
        assert state['turn_states'][enemy_id]['reaction_used']
        context = state['turn_states'][caster.id]['ai_spell_continuation']['hit_resolution']
        assert context['spell_target'] == enemy_id and context['attack_roll']['d20'] == attack
        expected_plan = {'version': 1, 'spell_id': '5e_2014:spell:chromatic-orb', 'spell_level': level,
                         'damage_type': damage_type, 'damage_dice': f'{level + 2}d8'}
        assert context['chromatic_orb_plan'] == expected_plan and context['spell_data']['damage_type'] == damage_type
        assert bool(context.get('single_damage', {}).get('rolled')) is absorbs
        if absorbs:
            assert context['single_damage']['raw_damage'] == sum(damage_dice)
            assert not context['single_damage'].get('application')
        (window,) = windows(session).values()
        assert window.caster_id == enemy_id and window.reactor_id == observer.id
        assert window.pending_snapshot['chromatic_orb_plan'] == expected_plan

        board = await native('guest-board', headers=guest)
        prompt = board['turn_states'][observer.id]['pending_spell_reaction']
        assert prompt['spell_name'] in ({'Shield', '护盾术'} if shield else {'Absorb Elements', '吸收元素'})
        assert prompt['caster_id'] == enemy_id and prompt['spell_level'] == 1
        assert [option['spell_slot_level'] for option in prompt['options']] == [3]
        public = await native('host-board')
        assert prompt['pending_reaction_id'] not in json.dumps([opening, public])
        for field in ('chromatic_orb_plan', 'single_attack', 'ai_spell_continuation', 'pending_snapshot'):
            assert not any(f'"{field}"' in json.dumps(payload) for payload in (opening, board, public))

        fp = origin(session, combat, ai_key, caster.id, command)
        assert await native('pending-original-replay', '/ai-turn', command) == opening
        response = choice(observer, combat, prompt, 'counterspell' if countered else 'decline',
                          **({'spell_slot_level': 3} if countered else {}))
        await native('unauthorized-choice', '/reaction', response, status=403)
        await native('changed-target', '/reaction', {**response, 'target_id': caster.id}, headers=guest, status=409)
        assert await saved(db_session, session, combat, caster, observer) == state and rolls == prefix
        child = await native('guest-choice', '/reaction', response, headers=guest)
        assert not child.get('pending_counterspell') and not child.get('pending_defense')
        final = await native('terminal-original', '/ai-turn', command)

    assert not final.get('pending_counterspell') and not final.get('pending_defense')
    original_attack = final['dice_result']['attack']
    assert final['damage'] == expected_damage and original_attack['d20'] == attack
    assert original_attack['hit'] is (expected_damage > 0)
    details = final['dice_result']['dice']
    if expected_damage:
        assert details['base_roll']['rolls'] == damage_dice and details['base_roll']['notation'] == f'{level + 2}d8'
        assert {row['damage_type'] for row in details['damage_components']} == {damage_type}
        assert final['dice_result']['damage_type'] == damage_type
    else:
        assert not details.get('base_roll')
    settled = await saved(db_session, session, combat, caster, observer)
    enemy = settled['enemies'][enemy_id]
    assert enemy['hp_current'] == 100 - expected_damage
    assert enemy['spell_slots'] == {'1st': 1 if waiting else 2}
    assert settled['operator_slots'] == {'3rd': 0 if countered else 1}
    assert settled['caster_slots'] == {slot: 1} and caster.equipment == equipment
    assert combat.current_turn_index == final['next_turn_index'] == 1
    assert not windows(session) and not settled['turn_states'][caster.id].get('ai_spell_continuation')
    if absorbs:
        effect, = details['enemy_absorptions']
        assert effect['reactor_id'] == enemy_id and effect['damage_type'] == damage_type
        assert effect['original_damage'] == sum(damage_dice) and effect['reduced_damage'] == expected_damage
        assert effect['counterspelled'] is countered and not details.get('enemy_shields')
        assert child['reaction_effect']['type'] == 'absorb_elements'
    else:
        assert not details.get('enemy_absorptions')
        if shield:
            effect, = details['enemy_shields']
            assert effect['caster_id'] == enemy_id and effect['hit_blocked'] is not countered
            assert effect['counterspelled'] is countered
            assert child['reaction_effect']['type'] == 'shield'

    if waiting:
        assert origin(session, combat, ai_key, caster.id, command) == fp
        origin(session, combat, f"reaction:{response['pending_reaction_id']}", observer.id,
               reaction_command_payload(ReactionRequest(**response)))
        assert await native('terminal-original-replay', '/ai-turn', command) == final
        assert await native('terminal-child-replay', '/reaction', response, headers=guest) == child
    assert await saved(db_session, session, combat, caster, observer) == settled
    assert rolls == rolled and planner.await_count == 1
    capture(f'orb-{mode}-terminal-facts', {
        'rolls': rolls, 'damage': final['damage'], 'damage_type': damage_type,
        'hp': enemy['hp_current'], 'slots': enemy['spell_slots'], 'caster_slots': caster.spell_slots,
        'observer_slots': observer.spell_slots, 'diamond': caster.equipment,
    })
