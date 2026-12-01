"""A second control spell is enabled by reviewed data through the native commands."""
from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from pydantic import ValidationError

from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_hideous_laughter_414 import post, dice_spy, turn


@pytest.fixture
async def hold_battle(db_session, spell_battle, monkeypatch):
    session, caster, combat, headers, command = spell_battle
    caster.level = 5
    caster.known_spells = caster.prepared_spells = ['Hold Person']
    caster.spell_slots = {'2nd': 2, '3rd': 2}
    monsters = deepcopy(session.game_state['enemies'])
    monsters[0].update(creature_type='Medium humanoid (human)', conditions=['poisoned'],
        ability_scores={'wis': 10})
    monsters.append({**deepcopy(monsters[0]), 'id': 'other', 'name': 'Other', 'creature_type': 'humanoid'})
    session.game_state = {**session.game_state, 'enemies': monsters}
    combat.turn_order = [*combat.turn_order, {'character_id': 'other', 'name': 'Other', 'is_enemy': True}]
    combat.entity_positions = {**combat.entity_positions, 'other': {'x': 12, 'y': 5}}
    monkeypatch.setattr('api.combat.spell_rolls.narrate_action', AsyncMock(return_value=None))
    await db_session.commit()
    return session, caster, combat, headers, {**command, 'spell_name': 'Hold Person'}


@pytest.mark.integration
@pytest.mark.parametrize('scenario, slot, initial, affected', [
    ('base', 2, [2], ['target']),
    ('both_fail', 3, [2, 2], ['target', 'other']),
    ('mixed', 3, [2, 20], ['target']),
    ('both_pass', 3, [20, 20], []),
])
async def test_hold_person_configuration_replays_cast_and_ends_only_owned_targets(
        client, db_session, hold_battle, combat_server_dice, monkeypatch,
        scenario, slot, initial, affected):
    session, caster, combat, headers, command = hold_battle
    targets = ['target'] if slot == 2 else ['target', 'other']
    cast = {**command, 'spell_level': slot, 'target_ids': targets}
    combat_server_dice(d20=[*initial, *([20] * len(affected))])
    spy = dice_spy(monkeypatch)

    first = await post(client, session, headers, 'spell', cast)
    assert await post(client, session, headers, 'spell', cast) == first
    if slot > 2:
        assert [row['target_id'] for row in first['aoe_results']] == targets
        assert [row['target_id'] for row in first['aoe_results'] if 'paralyzed' in row['conditions']] == affected
    else:
        assert first['target_state']['target_id'] == targets[0]
    for obj in (session, caster, combat):
        await db_session.refresh(obj)
    enemies = session.game_state['enemies']
    assert [row['id'] for row in enemies if 'paralyzed' in row['conditions']] == affected
    assert all(row['hp_current'] == 100 for row in enemies)
    assert caster.spell_slots == ({'2nd': 1, '3rd': 2} if slot == 2 else {'2nd': 2, '3rd': 1})
    assert bool(caster.concentration) == bool(affected)
    assert sum(call.args == (1, 20) for call in spy.call_args_list) == len(initial)
    if not affected:
        return

    if scenario == 'both_fail':
        # This control has no damage-triggered save. Pay a real enemy injury
        # through the shared subscriber with the original conditions intact.
        from services.combat_enemy_damage_service import apply_enemy_injury
        actors = deepcopy(enemies)
        settled = await apply_enemy_injury(db_session, session=session, enemy=actors[0],
            enemies=actors, combat=combat, damage=3)
        assert 'paralyzed' in settled['target_state']['conditions']
        assert 'condition_damage_save' not in settled['target_state']
        assert sum(call.args == (1, 20) for call in spy.call_args_list) == 2
        await db_session.commit()

    await post(client, session, headers, 'end-turn', {**turn(combat), 'request_id': str(uuid4())})
    for index, target in enumerate(affected):
        await db_session.refresh(combat)
        assert combat.turn_order[combat.current_turn_index]['character_id'] == target
        command = turn(combat)
        outcome = await post(client, session, headers, 'ai-turn', command)
        assert await post(client, session, headers, 'ai-turn', command) == outcome
        save, = outcome['condition_end_saves']
        assert save['actor_id'] == target and save['condition'] == 'paralyzed'
        assert save['ended'] and save['save']['d20'] == 20 and not save['save']['advantage']
        await db_session.refresh(session)
        await db_session.refresh(caster)
        assert bool(caster.concentration) == (index + 1 < len(affected))
        actor = next(row for row in session.game_state['enemies'] if row['id'] == target)
        assert actor['conditions'] == ['poisoned']
    assert sum(call.args == (1, 20) for call in spy.call_args_list) == len(initial) + len(affected)


@pytest.mark.integration
@pytest.mark.parametrize('invalid', ['type', 'unknown_type', 'number', 'pair_distance', 'material'])
async def test_hold_person_configuration_rejects_invalid_cast_before_payment(
        client, db_session, hold_battle, combat_server_dice, monkeypatch, invalid):
    session, caster, combat, headers, command = hold_battle
    targets, level = ['target', 'other'], 3
    if invalid in {'type', 'unknown_type'}:
        monsters = deepcopy(session.game_state['enemies'])
        if invalid == 'type':
            monsters[1]['creature_type'] = 'undead'
        else:
            monsters[1].pop('creature_type')
        session.game_state = {**session.game_state, 'enemies': monsters}
    elif invalid == 'number':
        level = 2
    elif invalid == 'pair_distance':
        combat.entity_positions = {**combat.entity_positions, 'other': {'x': 13, 'y': 5}}
    else:
        caster.equipment = {}
    await db_session.commit()

    combat_server_dice(d20=[2])
    spy = dice_spy(monkeypatch)
    outcome = await post(client, session, headers, 'spell',
        {**command, 'target_ids': targets, 'spell_level': level}, status=400)
    expected = {'type': '人形', 'unknown_type': '人形', 'number': '不同的生物',
        'pair_distance': '30尺', 'material': '材料'}
    assert expected[invalid] in outcome['detail']
    for obj in (session, caster, combat):
        await db_session.refresh(obj)
    assert caster.spell_slots == {'2nd': 2, '3rd': 2} and not caster.concentration
    assert not combat.turn_states.get(caster.id, {}).get('action_used') and not spy.call_args_list
    assert all(row['conditions'] == ['poisoned'] for row in session.game_state['enemies'])


def test_control_configuration_rejects_unrecognized_operation():
    from services.combat_control_rules_service import ControlRule
    with pytest.raises(ValidationError, match='extra_forbidden'):
        ControlRule.model_validate({'label': 'probe', 'condition': 'paralyzed', 'arbitrary_effect': 'execute'})
