"""Saved effect identities survive catalog renames without mutating history."""
from copy import deepcopy

import pytest
from fastapi import HTTPException

from services.combat_concentration_effect_service import clear_concentration_sources_from_target
from services.spell_reference_service import SpellReferenceIndex, reference_identity
from services.spell_service import SPELL_REGISTRY
from tests.unit.test_dispel_magic import creature, affect, dispel


def rename(monkeypatch, english, new_name):
    old = SpellReferenceIndex().canonical(english)
    definition = SPELL_REGISTRY[old]
    monkeypatch.delitem(SPELL_REGISTRY, old)
    monkeypatch.setitem(SPELL_REGISTRY, new_name, definition)
    return old


@pytest.mark.parametrize('enemy', [False, True])
@pytest.mark.parametrize('legacy', [False, True])
async def test_renamed_aliases_share_one_dispel_check(enemy, legacy, monkeypatch):
    target = creature(enemy)
    name = SpellReferenceIndex().canonical('Blindness/Deafness')
    affect(target, 'blinded', name, 5)
    affect(target, 'deafened', 'Blindness/Deafness', 5)
    if legacy:
        sources = target['condition_sources'] if enemy else target.class_resources['condition_sources']
        durations = target['condition_durations'] if enemy else target.condition_durations
        for records in sources.values():
            for record in records:
                record.pop('spell_identity', None)
        for duration in durations.values():
            duration.pop('spell_identity', None)
    rename(monkeypatch, 'Blindness/Deafness', '新译目盲')
    result, roller = await dispel(target, rolls=[11])
    assert result.target_state['conditions'] == []
    assert roller.call_count == 1 and len(result.dice_detail['dispel_results']) == 1


def test_concentration_cleanup_recognizes_frozen_alias_after_definition_removed(monkeypatch):
    target = creature(True)
    name = SpellReferenceIndex().canonical('Web')
    affect(target, 'restrained', name, 2)
    monkeypatch.delitem(SPELL_REGISTRY, name)
    removed = clear_concentration_sources_from_target(target, caster_id='source', spell_name='Web')
    assert removed == ['restrained'] and not target['conditions']


async def test_pinned_custom_effect_can_be_dispelled_after_its_definition_disappears(monkeypatch):
    rename(monkeypatch, 'Blindness/Deafness', '一次性旧译')
    target = creature(True)
    affect(target, 'blinded', '一次性旧译', 2)
    record = target['condition_sources']['blinded'][0]
    expected = {'version': 1, 'spell_id': reference_identity('Blindness/Deafness')['spell_id']}
    assert record['spell_identity'] == expected
    assert target['condition_durations']['blinded']['spell_identity'] == expected
    monkeypatch.delitem(SPELL_REGISTRY, '一次性旧译')
    result, roller = await dispel(target)
    assert result.dice_detail['dispel_results'][0]['spell_name'] == 'Blindness/Deafness'
    assert not target['conditions'] and not roller.called


@pytest.mark.parametrize('pin', [{'version': 1, 'spell_id': '5e_2014:spell:shield'}, {'version': 8, 'spell_id': '5e_2014:spell:web'}])
async def test_conflicting_effect_pin_keeps_target_untouched(pin):
    target = creature(True)
    affect(target, 'restrained', 'Web', 2)
    target['condition_sources']['restrained'][0]['spell_identity'] = pin
    before = deepcopy(target)
    with pytest.raises(HTTPException) as error:
        await dispel(target)
    assert error.value.status_code == 409 and target == before


def test_nonspell_source_names_are_never_merged_with_spell_aliases():
    from services.combat_concentration_effect_service import track_concentration_condition
    target = creature(True, conditions=['restrained'])
    track_concentration_condition(target, 'restrained', caster_id='source', spell_name='蛛网',
        condition_preexisting=False, source_type='maneuver')
    clear_concentration_sources_from_target(target, caster_id='source', spell_name='Web', source_type='maneuver')
    assert target['conditions'] == ['restrained']
    assert 'spell_identity' not in target['condition_sources']['restrained'][0]


async def test_saved_control_snapshot_pins_effect_and_repeat_save_without_relabeling(monkeypatch):
    from unittest.mock import AsyncMock
    from services.combat_spell_effect_service import apply_control_spell_to_target
    from services.spell_effect_identity_service import effect_identity_fields
    original = SpellReferenceIndex().canonical('Blindness/Deafness')
    spell = deepcopy(SPELL_REGISTRY[original])
    target = creature(True)
    await apply_control_spell_to_target(AsyncMock(), [target], target['id'], session_id='s',
        caster_id='source', spell_name='已删除的私有旧译', condition_name='blinded', duration_rounds=10,
        save_ability='con', spell_save_dc=99, spell_level=2, d20_roller=lambda _: {'rolls': [1], 'total': 1},
        **effect_identity_fields('已删除的私有旧译', spell=spell))
    source = target['condition_sources']['blinded'][0]
    duration = target['condition_durations']['blinded']
    assert source['spell_identity'] == duration['spell_identity'] == {'version': 1, 'spell_id': reference_identity('Blindness/Deafness')['spell_id']}
    assert source['spell_name'] == duration['spell_name'] == '已删除的私有旧译'
    await dispel(target)
    assert not target['conditions']


def test_reapplied_saved_pin_does_not_duplicate_an_opaque_source(monkeypatch):
    from services.combat_spell_effect_service import _apply_condition_to_enemy
    rename(monkeypatch, 'Web', '第一次自订译名')
    target = creature(True)
    affect(target, 'restrained', '第一次自订译名', 2)
    pin = deepcopy(target['condition_sources']['restrained'][0]['spell_identity'])
    monkeypatch.delitem(SPELL_REGISTRY, '第一次自订译名')
    _apply_condition_to_enemy(target, 'restrained', 600, caster_id='source', spell_name='第二次旧译',
        spell_level=2, is_concentration=True, spell_identity=pin)
    assert len(target['condition_sources']['restrained']) == 1
    clear_concentration_sources_from_target(target, caster_id='source', spell_name='Web')
    assert target['conditions'] == [] and target['condition_durations'] == {}


def test_nonspell_restoration_metadata_has_no_dispellable_identity():
    from services.dispel_magic_service import _identity
    assert _identity({'spell_name': 'Web', 'source_type': 'maneuver', 'caster_id': 's'}) is None


@pytest.mark.parametrize('baseline', [False, True])
@pytest.mark.parametrize('old_first', [False, True])
def test_ending_middle_source_never_restores_ended_spell_metadata(baseline, old_first):
    target = creature(True, conditions=['blinded'] if baseline else [], condition_durations={'blinded': 8} if baseline else {})
    for caster in ['first', 'middle', 'last']:
        affect(target, 'blinded', 'Blindness/Deafness', 2, caster)
    clear_concentration_sources_from_target(target, caster_id='middle', spell_name='Blindness/Deafness')
    for caster in (['first', 'last'] if old_first else ['last', 'first']):
        clear_concentration_sources_from_target(target, caster_id=caster, spell_name='Blindness/Deafness')
    assert target['conditions'] == (['blinded'] if baseline else [])
    assert target['condition_durations'] == ({'blinded': 8} if baseline else {})
