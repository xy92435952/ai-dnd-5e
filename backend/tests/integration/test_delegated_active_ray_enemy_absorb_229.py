"""Native delegated Scorching Ray keeps paid elemental defense on its original beam."""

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
from services.combat_turn_state_service import save_turn_state
from services.enemy_absorb_elements_service import enemy_absorb_payment_choice
from services.instant_counterspell_service import windows
from tests.integration.test_c207_control_presence import engine  # noqa: F401
from tests.integration.test_counterspell_check_210 import origin
from tests.integration.test_enemy_absorb_direct_or_ray_218 import authentic_absorber, upload_env  # noqa: F401
from tests.integration.test_enemy_spell_shield_counters_188 import enemy_row, saved
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


pytestmark = pytest.mark.integration


def ray_facts(row):
    attack = row['attack_roll']
    base_roll = (row.get('dice_detail') or {}).get('base_roll') or {}
    return row['target_id'], attack['d20'], attack['hit'], row['damage'], base_roll.get('rolls', [])


@pytest.mark.parametrize('mode', ['decline', 'split-counterspell', 'exhausted', 'shield-first'])
async def test_delegated_active_ray_resolves_paid_enemy_absorb_before_hp(
        client, db_session, monkeypatch, authentic_absorber, mode):
    if evidence := os.environ.get('C229_EVIDENCE_DIR'):
        monkeypatch.setenv('C189_EVIDENCE_DIR', evidence)
    session, combat, caster, observer, enemy_id, host, guest, queue_dice, rolls = authentic_absorber
    countered = mode == 'split-counterspell'
    exhausted = mode == 'exhausted'
    shield = mode == 'shield-first'
    absorb = mode in {'decline', 'split-counterspell'}
    defense = not exhausted
    caster.cantrips = []
    (enemy,) = session.game_state['enemies']
    rival_id = 'ray-plain-guard'
    enemy = deepcopy(enemy)
    if exhausted:
        enemy['spell_slots'] = {'1st': 0}
    if shield:
        enemy.update(ac=15, derived={**(enemy.get('derived') or {}), 'ac': 15},
                     known_spells=['Absorb Elements', 'Shield'],
                     prepared_spells=['Absorb Elements', 'Shield'])
    enemies = [enemy]
    if countered:
        rival = enemy_row(rival_id, 'Plain ray guard', shield=False)
        enemies.append(rival)
        combat.entity_positions = {**combat.entity_positions, rival_id: {'x': 7, 'y': 7}}
        combat.turn_order = [*combat.turn_order,
                             {'character_id': rival_id, 'name': rival['name'], 'is_enemy': True}]
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()

    url = f'/game/combat/{session.id}'
    tag = f'delegated-ray-{mode}'

    async def native(label, endpoint='', payload=None, *, headers=host, status=200):
        return await request(client, f'{tag}-{label}', url + endpoint, headers, payload, status=status)

    assert not is_ai_controlled(session, caster)
    controller = await request(client, f'{tag}-controller',
        f'/game/sessions/{session.id}/characters/{caster.id}/controller', host,
        {'kind': 'ai', 'policy': 'assist'})
    assert controller['controller']['kind'] == 'ai'
    await db_session.refresh(session)
    assert is_ai_controlled(session, caster) and not is_ai_controlled(session, observer)

    targets = [rival_id, enemy_id, enemy_id] if countered else [enemy_id] * 3
    if countered:
        # The built-in candidate generator focuses every beam on one target.
        # Exercise the existing supported tactical split through the same HTTP entry.
        planner = AsyncMock(return_value={'action_type': 'spell', 'action_name': '灼热射线',
            'spell_level': 2, 'target_id': targets[0], '_ray_targets': targets, '_planned': True})
        monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', planner)
    else:
        async def choose(messages):
            line = next(line for line in messages[-1].content.splitlines() if line.startswith('本轮候选行动'))
            (option,) = [row for row in json.loads(line.partition('：')[2])
                if row['action_type'] == 'spell' and row['target_id'] == enemy_id and row['spell_level'] == 2]
            return SimpleNamespace(content=json.dumps({'option_id': option['option_id']}))

        planner = AsyncMock(side_effect=choose)
        monkeypatch.setattr('services.ai_combat_agent.get_llm', lambda **_: SimpleNamespace(ainvoke=planner))
    monkeypatch.setattr('api.combat.ai_turn_spell.narrate_action', AsyncMock(return_value=None))

    d20 = [10, 14, 15] if shield else [14, 11, 12]
    raw_dice = [[], [4, 5], [3, 4]] if shield else [[2, 3], [4, 5], [3, 4]]
    queue_dice(d20=d20, damage=[value for beam in raw_dice for value in beam])
    rolls.clear()
    all_rolls = [value for attack, damage in zip(d20, raw_dice)
                 for value in [(20, attack), *((6, die) for die in damage)]]
    first_hurt = int(countered)
    current_damage = sum(raw_dice[first_hurt])
    payment = enemy_absorb_payment_choice(
        session, combat, enemy, [{'damage_type': 'fire', 'damage': current_damage or 5}])
    assert bool(payment) is defense
    ai = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    ai_key = identity(str(combat.id), ai['expected_turn_token'])
    opening = await native('original-ai-turn', '/ai-turn', ai)
    paid = await saved(db_session, session, combat, caster, observer)
    board = await native('guest-board', headers=guest)
    prompt = board['turn_states'].get(observer.id, {}).get('pending_spell_reaction')
    capture(f'{tag}-observed-start', {
        'rolls': rolls, 'hp': {key: row['hp_current'] for key, row in paid['enemies'].items()},
        'enemy_slots': paid['enemies'][enemy_id]['spell_slots'], 'operator_slots': paid['operator_slots'],
        'caster_slots': paid['caster_slots'], 'turn_index': combat.current_turn_index,
        'prompt': prompt, 'pending_counterspell': bool(opening.get('pending_counterspell')),
        'pending_defense': bool(opening.get('pending_defense')), 'planner_calls': planner.await_count,
    })
    assert paid['turn_states'][caster.id]['action_used'] and paid['caster_slots'] == {'2nd': 1}
    assert opening['actor_id'] == caster.id and planner.await_count == 1
    assert bool(opening.get('pending_counterspell')) is defense
    assert bool(opening.get('pending_defense')) is defense
    terminal = opening
    if defense:
        prefix = all_rolls[:6 if countered else 1 if shield else 3]
        assert rolls == prefix
        assert combat.current_turn_index == 0 and paid['operator_slots'] == {'3rd': 1}
        assert paid['enemies'][enemy_id]['hp_current'] == 100
        if countered:
            assert paid['enemies'][rival_id]['hp_current'] == 95
        assert paid['enemies'][enemy_id]['spell_slots'] == {'1st': 1}
        assert paid['turn_states'][enemy_id]['reaction_used']
        assert not opening.get('reaction_prompt') and prompt['caster_id'] == enemy_id
        expected_names = {'Shield', '护盾术'} if shield else {'Absorb Elements', '吸收元素'}
        assert prompt['spell_name'] in expected_names
        if absorb:
            assert prompt['context'].startswith(enemy['name'])
        assert [option['spell_slot_level'] for option in prompt['options']] == [3]
        (window,) = windows(session).values()
        assert window.caster_id == enemy_id and window.reactor_id == observer.id
        hit = paid['turn_states'][caster.id]['ai_spell_continuation']['hit_resolution']
        seq = hit['ray_sequence']
        assert seq['targets'] == targets and seq['index'] == first_hurt
        assert [ray_facts(row) for row in seq['results']] == (
            [(rival_id, 14, True, 5, [2, 3])] if countered else [])
        saved_attack = hit['attack_roll']
        assert saved_attack['d20'] == d20[first_hurt] and saved_attack['hit']
        checkpoint = hit.get('ray_damage') or {}
        if absorb:
            assert checkpoint['raw_damage'] == current_damage and not checkpoint.get('application')
        else:
            assert not checkpoint.get('rolled')

        fp = origin(session, combat, ai_key, caster.id, ai)
        public = await native('host-board')
        assert prompt['pending_reaction_id'] not in json.dumps([opening, public])
        for field in ('ai_spell_continuation', 'ray_sequence', 'cast_state', 'pending_snapshot'):
            assert field not in json.dumps([opening, public, board])
        for index in (1, 2):
            assert await native(f'waiting-parent-{index}', '/ai-turn', ai) == opening

        kwargs = {'spell_slot_level': 3} if countered else {}
        command = choice(observer, combat, prompt, 'counterspell' if countered else 'decline', **kwargs)
        await native('host-cannot-use-guest-reaction', '/reaction', command, status=403)
        await native('changed-enemy', '/reaction', {**command, 'target_id': caster.id}, headers=guest, status=409)
        assert await saved(db_session, session, combat, caster, observer) == paid and rolls == prefix
        if countered:
            altered = deepcopy(paid['turn_states'][caster.id])
            altered['ai_spell_continuation']['hit_resolution']['ray_sequence']['index'] += 1
            save_turn_state(combat, caster.id, altered)
            await db_session.commit()
            wrong = await saved(db_session, session, combat, caster, observer)
            await native('wrong-ray-cursor', '/reaction', command, headers=guest, status=409)
            assert await saved(db_session, session, combat, caster, observer) == wrong and rolls == prefix
            save_turn_state(combat, caster.id, paid['turn_states'][caster.id])
            await db_session.commit()
        child = await native('guest-choice', '/reaction', command, headers=guest)
        assert not child.get('pending_counterspell') and not child.get('pending_defense')
        terminal = await native('terminal-original-ai', '/ai-turn', ai)

    assert not terminal.get('pending_counterspell') and not terminal.get('pending_defense')
    await db_session.refresh(combat)
    assert terminal['next_turn_index'] == combat.current_turn_index == 1
    expected_damage = [0, 9, 7] if shield else [2, 4, 3] if mode == 'decline' else [5, 9, 7]
    detail = terminal['dice_result']['dice']
    rays = detail['rays']
    hits = [not shield, True, True]
    assert [row['index'] for row in rays] == [1, 2, 3]
    assert [ray_facts(row) for row in rays] == list(zip(targets, d20, hits, expected_damage, raw_dice))
    assert terminal['damage'] == sum(expected_damage) and rolls == all_rolls
    settled = await saved(db_session, session, combat, caster, observer)
    defender = settled['enemies'][enemy_id]
    defender_damage = sum(dmg for key, dmg in zip(targets, expected_damage) if key == enemy_id)
    assert defender['hp_current'] == 100 - defender_damage
    assert defender['spell_slots'] == {'1st': int(defense)}
    assert settled['operator_slots'] == {'3rd': int(not countered)} and settled['caster_slots'] == {'2nd': 1}
    if absorb:
        effect = child['reaction_effect']
        assert effect['type'] == 'absorb_elements' and effect['reactor_id'] == enemy_id
        assert effect['counterspelled'] is countered
        assert (effect['original_damage'], effect['reduced_damage']) == (current_damage, expected_damage[first_hurt])
        (listed,) = detail['enemy_absorptions']
        assert listed['ray_index'] == first_hurt + 1 and listed['reactor_id'] == enemy_id
        assert not detail.get('enemy_shields')
        rider = (defender.get('class_resources') or {}).get('absorb_elements')
        assert bool(rider) is not countered
    else:
        assert not detail.get('enemy_absorptions')
        if shield:
            (effect,) = detail['enemy_shields']
            assert effect['caster_id'] == enemy_id and effect['ray_index'] == 1 and effect['hit_blocked']
    assert not windows(session) and not settled['turn_states'][caster.id].get('ai_spell_continuation')
    if defense:
        assert origin(session, combat, ai_key, caster.id, ai) == fp
        origin(session, combat, f"reaction:{command['pending_reaction_id']}", observer.id,
               reaction_command_payload(ReactionRequest(**command)))
        for index in (1, 2):
            assert await native(f'terminal-parent-{index}', '/ai-turn', ai) == terminal
            assert await native(f'terminal-child-{index}', '/reaction', command, headers=guest) == child
    assert await saved(db_session, session, combat, caster, observer) == settled
    assert rolls == all_rolls and planner.await_count == 1
    capture(f'{tag}-observed-end', {
        'rolls': rolls, 'rays': [ray_facts(row) for row in rays], 'defender_hp': defender['hp_current'],
        'defender_slots': defender['spell_slots'], 'caster_slots': settled['caster_slots'],
        'operator_slots': settled['operator_slots'], 'turn_index': combat.current_turn_index,
    })
