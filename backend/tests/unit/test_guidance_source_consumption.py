"""Dispel's existing automatic Guidance use consumes only its current source."""
from copy import deepcopy
from unittest.mock import Mock
from uuid import uuid4

import pytest

from services.combat_concentration_effect_service import _source_map, _set_source_map
from services.combat_condition_duration_service import tick_character_conditions, tick_enemy_conditions
from services.dispel_magic_service import dispel_check
from tests.unit.test_dispel_magic import creature, affect, dispel


def field(entity, key):
    return entity.get(key) if isinstance(entity, dict) else getattr(entity, key)


def snapshot(entity):
    return deepcopy(entity if isinstance(entity, dict) else vars(entity))


def guidance(entity, caster, name='Guidance'):
    affect(entity, condition='guided', name=name, level=0, caster=caster)


def tick(entity, rounds):
    if isinstance(entity, dict):
        for _ in range(rounds): tick_enemy_conditions(entity)
    else:
        tick_character_conditions(entity, elapsed_rounds=rounds, turn_end=False)


def roller():
    return Mock(side_effect=lambda notation: {'rolls': [3 if notation == '1d4' else 10],
        'total': 3 if notation == '1d4' else 10, 'notation': notation})


@pytest.mark.parametrize('enemy', [False, True])
def test_consuming_current_guidance_restores_other_source_remaining_time(enemy):
    caster = creature(enemy, id='dispel-caster')
    guidance(caster, 'older')
    tick(caster, 2)
    old_id = _source_map(caster)['guided'][0]['condition_instance_id']
    guidance(caster, 'newer', name='引导')
    tick(caster, 1)
    dice = roller()
    check = dispel_check(caster, 15, 4, dice)
    assert check['guidance'] == 3 and check['total'] == 17
    assert [call.args[0] for call in dice.call_args_list] == ['1d20', '1d4']
    assert [row['condition_instance_id'] for row in _source_map(caster).get('guided', [])] == [old_id]
    assert field(caster, 'condition_durations')['guided']['duration_rounds'] == 7
    assert field(caster, 'conditions') == ['guided']
    assert 'condition_instance_id' not in str(check)
    # Another independent check may consume the restored source later.
    assert dispel_check(caster, 15, 4, roller())['guidance'] == 3
    assert not _source_map(caster) and not field(caster, 'conditions')


async def test_one_dispel_never_reuses_restored_guidance_on_later_spell_checks():
    caster, target = creature(), creature(True)
    guidance(caster, 'older')
    guidance(caster, 'newer')
    old_id = _source_map(caster)['guided'][0]['condition_instance_id']
    affect(target, level=5, caster='first')
    affect(target, 'blinded', 'Blindness/Deafness', 5, caster='second', concentration=False)
    result, dice = await dispel(target, caster=caster, rolls=[10, 2, 10])
    checks = [row['check'] for row in result.dice_detail['dispel_results']]
    assert [check['guidance'] for check in checks] == [2, 0]
    assert [row['status'] for row in result.dice_detail['dispel_results']] == ['ended', 'failed']
    assert dice.call_count == 3
    assert [row['condition_instance_id'] for row in _source_map(caster).get('guided', [])] == [old_id]


@pytest.mark.parametrize('level', [3, None])
async def test_auto_success_or_unknown_level_does_not_consume_any_guidance_source(level):
    caster, target = creature(), creature(True)
    guidance(caster, 'older')
    guidance(caster, 'newer')
    before = snapshot(caster)
    affect(target, level=level)
    _, dice = await dispel(target, caster=caster, rolls=[])
    assert not dice.called and snapshot(caster) == before


@pytest.mark.parametrize('condition', ['guided', 'guidance'])
def test_untracked_legacy_guidance_keeps_existing_single_use_behavior(condition):
    caster = creature(conditions=[condition, 'blessed'], condition_durations={condition: 5, 'blessed': 9})
    assert dispel_check(caster, 15, 4, roller())['guidance'] == 3
    assert caster.conditions == ['blessed'] and caster.condition_durations == {'blessed': 9}
    assert not _source_map(caster)


@pytest.mark.parametrize('invalid', ['duplicate_uuid', 'ambiguous_legacy', 'missing_caster', 'wrong_duration', 'other_spell', 'alias_groups'])
def test_unresolved_guidance_does_not_roll_bonus_or_mutate_sources(invalid):
    caster = creature()
    guidance(caster, 'one')
    sources = _source_map(caster)
    row = sources['guided'][0]
    if invalid == 'duplicate_uuid':
        sources['guided'].append(deepcopy(row))
    elif invalid == 'ambiguous_legacy':
        row.pop('condition_projection')
        sources['guided'].append({**deepcopy(row), 'condition_instance_id': str(uuid4())})
    elif invalid == 'missing_caster':
        row.pop('caster_id')
    elif invalid == 'wrong_duration':
        caster.condition_durations['guided']['source_id'] = 'unrelated'
    elif invalid == 'other_spell':
        row['spell_name'] = caster.condition_durations['guided']['spell_name'] = 'Bless'
        row.pop('spell_identity', None)
        caster.condition_durations['guided'].pop('spell_identity', None)
    else:
        sources['guidance'] = [deepcopy(row)]
    _set_source_map(caster, sources)
    before, dice = snapshot(caster), roller()
    check = dispel_check(caster, 15, 4, dice)
    assert check['guidance'] == 0 and check['total'] == 14
    assert [call.args[0] for call in dice.call_args_list] == ['1d20']
    assert snapshot(caster) == before


def test_unique_legacy_source_without_uuid_can_be_consumed_without_claiming_others():
    caster = creature()
    guidance(caster, 'older')
    guidance(caster, 'newer')
    sources = _source_map(caster)
    older = deepcopy(sources['guided'][0])
    older['condition_projection'] = True
    sources['guided'][-1].pop('condition_instance_id')
    _set_source_map(caster, sources)
    assert dispel_check(caster, 15, 4, roller())['guidance'] == 3
    assert _source_map(caster).get('guided') == [older]


def test_consumption_restores_preexisting_untracked_baseline_and_last_owned_aliases_clear():
    caster = creature(conditions=['guided'], condition_durations={'guided': 5})
    guidance(caster, 'new')
    assert dispel_check(caster, 15, 4, roller())['guidance'] == 3
    assert caster.conditions == ['guided'] and caster.condition_durations == {'guided': 5}
    assert not _source_map(caster)
    owned = creature()
    guidance(owned, 'only')
    owned.conditions = ['guidance', 'guided']
    assert dispel_check(owned, 15, 4, roller())['guidance'] == 3
    assert not owned.conditions and not _source_map(owned)


def test_expired_saved_guidance_is_not_used_or_repaired_during_the_check():
    caster = creature()
    guidance(caster, 'expired')
    caster.condition_durations['guided']['duration_rounds'] = 0
    before, dice = snapshot(caster), roller()
    assert dispel_check(caster, 15, 4, dice)['guidance'] == 0
    assert snapshot(caster) == before and dice.call_count == 1
