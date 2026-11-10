"""Explicit targets and the shared-roll/per-dart Magic Missile project rulings."""
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi import HTTPException
import pytest

from services import combat_magic_missile_service as missiles


@pytest.mark.parametrize('level,count', [(1, 3), (4, 6), (9, 11)])
def test_one_target_expands_to_the_original_slot_dart_count(level, count):
    chosen = ['first']
    assert missiles.normalize_magic_missile_targets(level, chosen) == ['first'] * count
    assert chosen == ['first']


def test_invalid_slot_or_incomplete_allocation_is_rejected():
    for level, ids in [(0, ['first']), (True, ['first']), (10, ['first']),
            (1, []), (1, ['first', 'second']), (1, ['first'] * 4),
            (1, ['first', None, 'second']), (1, [' '])]:
        with pytest.raises(HTTPException) as error:
            missiles.normalize_magic_missile_targets(level, ids)
        assert error.value.status_code == 400


def battlefield():
    return dict(db=SimpleNamespace(get=AsyncMock(return_value=None)),
        session=SimpleNamespace(game_state={}),
        caster={'id': 'caster', 'hp_current': 100, 'conditions': []}, caster_id='caster',
        spell_level=1, target_ids=['first', 'second', 'first'],
        enemies=[{'id': 'first', 'hp_current': 100}, {'id': 'second', 'hp_current': 100}],
        positions={'caster': {'x': 0, 'y': 0}, 'first': {'x': 24, 'y': 0},
            'second': {'x': 0, 'y': 24}}, grid={})


async def test_plan_freezes_repeated_dart_order_and_unique_target_set():
    args = battlefield()
    plan = await missiles.prepare_magic_missile_plan(**args)
    expected = {'version': 2, 'spell_level': 1, 'dart_count': 3,
        'dart_target_ids': ['first', 'second', 'first'], 'target_ids': ['first', 'second']}
    assert plan == expected
    args['target_ids'][:] = ['second']
    args['positions']['first']['x'] = 25
    args['enemies'][0]['conditions'] = ['invisible']
    assert plan == expected  # A saved plan does not track mutable selection or live terrain.


@pytest.mark.parametrize('distance,allowed', [(24, True), (25, False)])
async def test_all_allocated_targets_must_be_within_120_feet(distance, allowed):
    args = battlefield()
    args['positions']['second'] = {'x': 0, 'y': distance}
    if allowed:
        assert (await missiles.prepare_magic_missile_plan(**args))['dart_count'] == 3
    else:
        with pytest.raises(HTTPException) as error:
            await missiles.prepare_magic_missile_plan(**args)
        assert error.value.status_code == 400 and '120' in error.value.detail


@pytest.mark.parametrize('condition', ['caster_blinded', 'second_invisible'])
async def test_visibility_is_required_for_each_unique_target(condition):
    args = battlefield()
    subject = args['caster'] if condition == 'caster_blinded' else args['enemies'][1]
    subject['conditions'] = ['blinded' if condition == 'caster_blinded' else 'invisible']
    original = deepcopy({key: args[key] for key in ('caster', 'target_ids', 'enemies', 'positions', 'grid')})
    with pytest.raises(HTTPException) as error:
        await missiles.prepare_magic_missile_plan(**args)
    assert error.value.status_code == 400 and '看见' in error.value.detail
    assert original == {key: args[key] for key in original}


def engine_battle(monkeypatch):
    args = battlefield()
    session = args['session']
    session.id = 'session'
    session.game_state = {'enemies': args['enemies']}
    for target in args['enemies']:
        target.update(name=target['id'], derived={'hp_max': 100})
    roll = AsyncMock()  # The actual damage roller is synchronous and separately counted.
    calls = []

    def shared_roll(notation):
        calls.append(notation)
        return {'notation': notation, 'rolls': [3], 'bonus': 1, 'total': 4}

    monkeypatch.setattr('services.dnd_rules.roll_dice', shared_roll)
    pending = {'spell_name': '魔法飞弹', 'magic_missile_plan': {'version': 2, 'spell_level': 1,
        'dart_count': 3, 'dart_target_ids': ['first', 'second', 'first'], 'target_ids': ['first', 'second']}}
    options = dict(db=args['db'], pending=pending, cast_state={'origin': {'source': 'spell_confirm'}},
        caster=args['caster'], session_id='session', caster_id='caster', enemies=args['enemies'],
        target_ids=['first', 'second', 'first'], is_aoe=False, spell_type='damage', spell_name='魔法飞弹',
        spell_level=1, spell_mod=99, bonus_healing=False,
        spell={'name': '魔法飞弹', 'name_en': 'Magic Missile', 'type': 'damage', 'damage_type': 'force'},
        damage_values=None, spell_save_dc=15, session=session, combat=None,
        resolve_damage=roll, resolve_heal=roll)
    return options, calls, roll


async def test_all_dart_hp_events_precede_aftermath_and_resume_never_rolls_or_applies_again(monkeypatch):
    options, dice, unused_legacy_roll = engine_battle(monkeypatch)
    pending, events = options['pending'], []

    async def before_shield(checkpoint):
        events.append(('shield', checkpoint['target_id']))
        assert [row['hp_current'] for row in options['enemies']] == [100, 100]

    async def before_damage(checkpoint):
        events.append(('defense', checkpoint['target_id']))
        assert [row['hp_current'] for row in options['enemies']] == [100, 100]

    class Waiting(Exception):
        pass

    async def after_damage(checkpoint, application):
        assert [row['hp_current'] for row in options['enemies']] == [92, 96]
        assert len([cp for cp in pending['missile_sequence']['dart_checkpoints'] if cp.get('application')]) == 3
        if not checkpoint.get('resume_witness') and checkpoint['index'] == 0:
            checkpoint['resume_witness'] = True
            options['caster']['hp_current'] = 0
            raise Waiting()
        events.append(('aftermath', checkpoint['target_id']))

    options.update(before_shield_hook=before_shield, before_damage_hook=before_damage, after_damage_hook=after_damage)
    with pytest.raises(Waiting):
        await missiles.apply_magic_missile_targets(**options)
    assert pending['missile_sequence']['phase'] == 'aftermath'
    assert [row['damage'] for row in missiles.missile_results(pending)] == [8, 4]
    result = await missiles.apply_magic_missile_targets(**options)
    assert events == [('shield', 'first'), ('shield', 'second'), ('defense', 'first'), ('defense', 'second'),
        ('aftermath', 'first'), ('aftermath', 'second'), ('aftermath', 'first')]
    assert [row['damage'] for row in result.aoe_results] == [8, 4]
    assert [row['damage'] for row in result.dice_detail['missiles']] == [4, 4, 4]
    assert dice == ['1d4+1'] and unused_legacy_roll.call_count == 0
    again = await missiles.apply_magic_missile_targets(**options)
    assert again.dice_detail == result.dice_detail and dice == ['1d4+1']


async def test_shield_blocks_only_its_allocated_darts_before_shared_roll(monkeypatch):
    options, dice, unused_legacy_roll = engine_battle(monkeypatch)
    after = []

    async def shield(checkpoint):
        if checkpoint['target_id'] == 'first':
            options['enemies'][0]['conditions'] = ['shield_spell']

    async def defense(checkpoint):
        assert checkpoint['target_id'] == 'second'

    async def aftermath(checkpoint, application):
        after.append(checkpoint['target_id'])

    result = await missiles.apply_magic_missile_targets(**options,
        before_shield_hook=shield, before_damage_hook=defense, after_damage_hook=aftermath)
    assert [row['damage'] for row in result.aoe_results] == [0, 4]
    assert [row['damage'] for row in result.dice_detail['missiles']] == [0, 4, 0]
    assert [row['hp_current'] for row in options['enemies']] == [100, 96]
    assert after == ['second'] and dice == ['1d4+1'] and unused_legacy_roll.call_count == 0
    assert result.aoe_results[0]['spell_blocked']
    assert '护盾术抵消' in result.dice_detail['mechanical_summary']


async def test_all_shielded_darts_never_roll_or_apply_damage(monkeypatch):
    options, dice, _ = engine_battle(monkeypatch)
    for target in options['enemies']:
        target['conditions'] = ['shield_spell']
    noop = AsyncMock()
    result = await missiles.apply_magic_missile_targets(**options,
        before_shield_hook=noop, before_damage_hook=noop, after_damage_hook=noop)
    assert result.result_damage == 0 and dice == []
    assert all(row['spell_blocked'] for row in result.aoe_results)
    assert 'base_roll' not in result.dice_detail
    assert [row['hp_current'] for row in options['enemies']] == [100, 100]


async def test_shared_cutting_words_max_can_reduce_every_dart_to_zero(monkeypatch):
    options, dice, _ = engine_battle(monkeypatch)

    async def no_shield(checkpoint):
        pass

    async def defense(checkpoint):
        assert [row['hp_current'] for row in options['enemies']] == [100, 100]
        checkpoint.update(resolved=True, reaction_type='cutting_words_damage',
            reaction_effect={'cutting_words': {'roll': 2 if checkpoint['target_id'] == 'first' else 4}})

    after = AsyncMock(side_effect=AssertionError('zero damage is not a concentration/retaliation event'))
    result = await missiles.apply_magic_missile_targets(**options,
        before_shield_hook=no_shield, before_damage_hook=defense, after_damage_hook=after)
    assert [row['damage'] for row in result.dice_detail['missiles']] == [0, 0, 0]
    assert result.dice_detail['shared_damage_reduction'] == 4
    assert dice == ['1d4+1'] and after.await_count == 0
