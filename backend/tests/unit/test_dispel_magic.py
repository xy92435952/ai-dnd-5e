from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from services.dispel_magic_service import apply_dispel_magic, spell_sources, dispel_check
from services.combat_spell_effect_service import _apply_condition_to_enemy, _apply_condition_to_character
from services.combat_concentration_effect_service import clear_concentration_sources_from_target, _source_map
from services.dnd_rules import calc_derived, get_effective_derived, get_temporary_hp


def creature(enemy=False, **kw):
    scores = {'str': 10, 'dex': 14, 'con': 12, 'int': 18, 'wis': 12, 'cha': 16}
    data = dict(id='target', name='Target', char_class='Wizard', subclass=None, level=7,
        ability_scores=scores, derived=calc_derived('Wizard', 7, scores, equipment={}), equipment={},
        hp_current=20, conditions=[], condition_durations={}, class_resources={}, concentration=None,
        death_saves={'successes': 0, 'failures': 0, 'stable': False})
    data.update(kw)
    return data if enemy else SimpleNamespace(**data)


def affect(target, condition='blessed', name='Bless', level=1, caster='source', concentration=True):
    apply = _apply_condition_to_enemy if isinstance(target, dict) else _apply_condition_to_character
    apply(target, condition, 10, caster_id=caster, spell_name=name, spell_level=level, is_concentration=concentration)


async def dispel(target, *, slot=3, rolls=(10,), caster=None):
    iterator = iter(rolls)
    def roll(notation):
        value = next(iterator)
        return {'rolls': [value], 'total': value, 'notation': notation}
    roller = Mock(side_effect=roll)
    result = await apply_dispel_magic(AsyncMock(), caster=caster or creature(), target=target,
        spell_level=slot, spell_mod=4, roller=roller)
    return result, roller


@pytest.mark.parametrize('enemy', [False, True])
@pytest.mark.parametrize('slot,source_level,d20,ended,calls', [
    (3, 0, 1, True, 0), (3, 3, 1, True, 0), (5, 5, 1, True, 0),
    (3, 5, 10, False, 1), (3, 5, 11, True, 1), (3, None, 20, False, 0),
])
async def test_actual_level_and_upcast(enemy, slot, source_level, d20, ended, calls):
    target = creature(enemy)
    affect(target, level=source_level)
    result, roller = await dispel(target, slot=slot, rolls=[d20])
    assert ('blessed' not in result.target_state['conditions']) is ended
    assert roller.call_count == calls
    assert result.dice_detail['dispel_results'][0]['spell_level'] == source_level
    if source_level is None:
        assert result.dice_detail['dispel_results'][0]['status'] == 'unknown_level'


async def test_one_check_per_source_and_only_selected_bless_target():
    target, other = creature(True), creature(True, id='other')
    for entity in (target, other):
        affect(entity, level=5)
    affect(target, condition='guided', name='祝福术', level=5)  # Registry alias when available is tested below.
    target['condition_sources']['guided'][0]['spell_name'] = 'Bless'
    target['condition_durations']['guided']['spell_name'] = 'Bless'
    before = deepcopy(other)
    result, roller = await dispel(target, rolls=[11])
    assert not target['conditions'] and other == before
    assert len(result.dice_detail['dispel_results']) == 1 and roller.call_count == 1


@pytest.mark.parametrize('remove_newer', [False, True])
async def test_overlapping_sources_do_not_return_after_remaining_concentration_ends(remove_newer):
    target = creature(True)
    affect(target, 'blinded', 'Blindness/Deafness', 7 if remove_newer else 1, 'old')
    affect(target, 'blinded', 'Blindness/Deafness', 1 if remove_newer else 7, 'new')
    result, _ = await dispel(target, rolls=[1])
    assert target['conditions'] == ['blinded']
    kept = 'old' if remove_newer else 'new'
    assert target['condition_sources']['blinded'][0]['caster_id'] == kept
    assert target['condition_durations']['blinded']['source_id'] == kept
    clear_concentration_sources_from_target(target, caster_id=kept)
    assert target['conditions'] == [] and target['condition_durations'] == {}
    assert [r['status'] for r in result.dice_detail['dispel_results']].count('ended') == 1


@pytest.mark.parametrize('enemy', [False, True])
@pytest.mark.parametrize('remove_newer', [False, True])
async def test_same_caster_ordinary_casts_keep_their_actual_dispel_levels(enemy, remove_newer):
    from services.condition_source_clock_service import tick_source_clocks
    target = creature(enemy, conditions=['blinded'], condition_durations={'blinded': 8})
    affect(target, 'blinded', 'Blindness/Deafness', 5 if remove_newer else 2, concentration=False)
    tick_source_clocks(target, elapsed_rounds=1, turn_end=True)
    affect(target, 'blinded', 'Blindness/Deafness', 2 if remove_newer else 5, concentration=False)
    original = _source_map(target)['blinded']
    assert len(original) == 2
    kept = original[0 if remove_newer else 1]['condition_instance_id']

    result, roller = await dispel(target, rolls=[1])

    assert [row['status'] for row in result.dice_detail['dispel_results']] == (
        ['failed', 'ended'] if remove_newer else ['ended', 'failed'])
    assert roller.call_count == 1
    remaining = _source_map(target)['blinded']
    assert [row['condition_instance_id'] for row in remaining] == [kept]
    duration = result.target_state['condition_durations']['blinded']
    assert duration['duration_rounds'] == (9 if remove_newer else 10)
    assert duration['spell_level'] == 5
    # Internal instance bindings must not become part of the public dice result.
    assert all(row['condition_instance_id'] not in str(result.dice_detail) for row in original)

    ended, roller = await dispel(target, slot=5)
    assert not roller.called and not _source_map(target)
    assert ended.target_state['conditions'] == ['blinded']
    assert ended.target_state['condition_durations'] == {'blinded': 7}


@pytest.mark.parametrize('enemy', [False, True])
@pytest.mark.parametrize('rolls,kept_index', [([11, 1], 1), ([1, 11], 0)])
async def test_same_caster_same_level_ordinary_casts_get_separate_dispel_checks(enemy, rolls, kept_index):
    target = creature(enemy)
    for _ in range(2):
        affect(target, 'blinded', 'Blindness/Deafness', 5, concentration=False)
    original = _source_map(target)['blinded']
    assert len(original) == 2

    result, roller = await dispel(target, rolls=rolls)

    assert roller.call_count == 2
    assert [row['status'] for row in result.dice_detail['dispel_results']] == (
        ['ended', 'failed'] if kept_index else ['failed', 'ended'])
    assert [row['condition_instance_id'] for row in _source_map(target)['blinded']] == [
        original[kept_index]['condition_instance_id']]
    assert result.target_state['conditions'] == ['blinded']
    ended, _ = await dispel(target, slot=5)
    assert not _source_map(target) and not ended.target_state['conditions']
    assert not ended.target_state['condition_durations']


@pytest.mark.parametrize('enemy', [False, True])
async def test_dispelling_legacy_ordinary_source_does_not_end_a_new_bound_cast(enemy):
    target = creature(enemy)
    affect(target, 'blinded', 'Blindness/Deafness', 2, concentration=False)
    resources = target if enemy else target.class_resources
    legacy = resources['condition_sources']['blinded'][0]
    legacy.pop('condition_instance_id')
    legacy.pop('condition_projection')
    affect(target, 'blinded', 'Blindness/Deafness', 5, concentration=False)
    newer_id = _source_map(target)['blinded'][-1]['condition_instance_id']
    before = deepcopy(target if enemy else vars(target))
    assert len(spell_sources(target)) == 2
    assert (target if enemy else vars(target)) == before

    result, roller = await dispel(target, rolls=[1])

    assert roller.call_count == 1
    assert [row['status'] for row in result.dice_detail['dispel_results']] == ['ended', 'failed']
    assert [row['condition_instance_id'] for row in _source_map(target)['blinded']] == [newer_id]
    assert result.target_state['conditions'] == ['blinded']
    assert result.target_state['condition_durations']['blinded']['spell_level'] == 5


@pytest.mark.parametrize('enemy', [False, True])
async def test_dispelling_strongest_restores_highest_dc_remaining_source(enemy):
    from services.combat_spell_effect_service import apply_control_spell_to_target
    from services.condition_source_clock_service import tick_source_clocks
    target = creature(enemy)
    db = AsyncMock()
    db.get.return_value = target
    for index, (dc, level) in enumerate(((20, 2), (17, 5), (12, 5))):
        await apply_control_spell_to_target(db, [target] if enemy else [], 'target', session_id='s',
            condition_name='blinded', save_ability='con', spell_save_dc=dc, duration_rounds=10,
            caster_id=f'caster-{index}', spell_name='Blindness/Deafness', is_concentration=False,
            spell_level=level, d20_roller=lambda _: {'rolls': [1], 'total': 1})
        if index < 2:
            tick_source_clocks(target, elapsed_rounds=1, turn_end=True)
    result, roller = await dispel(target, rolls=[1, 1])
    assert roller.call_count == 2
    assert [row['status'] for row in result.dice_detail['dispel_results']] == ['ended', 'failed', 'failed']
    assert [row['caster_id'] for row in _source_map(target)['blinded']] == ['caster-1', 'caster-2']
    remaining = result.target_state['condition_durations']['blinded']
    assert remaining['save_dc'] == 17 and remaining['source_id'] == 'caster-1'
    assert remaining['duration_rounds'] == 9


@pytest.mark.parametrize('concentration', [False, True])
async def test_nonspell_preexisting_blindness_is_restored(concentration):
    target = creature(True, conditions=['blinded'], condition_durations={'blinded': 8})
    affect(target, 'blinded', 'Blindness/Deafness', 2, concentration=concentration)
    await dispel(target)
    assert target['conditions'] == ['blinded'] and target['condition_durations'] == {'blinded': 8}


async def test_maneuver_and_nonspell_effects_are_not_dispellable():
    target = creature(True, conditions=['frightened', 'raging'], condition_durations={'raging': 10},
        condition_sources={'frightened': [{'source_type': 'maneuver', 'caster_id': 'enemy',
            'spell_name': 'menacing', 'spell_level': 1, 'added_condition': True}]})
    before = deepcopy(target)
    result, roller = await dispel(target)
    assert target == before and not result.dice_detail['dispel_results'] and not roller.called


async def test_mage_armor_and_shield_change_actual_ac():
    from services.mage_armor_service import apply_mage_armor
    target = creature()
    baseline = get_effective_derived(target)['ac']
    apply_mage_armor(target, 'other', spell_level=4)
    target.conditions.append('shield_spell')
    target.condition_durations['shield_spell'] = {'spell_level': 1, 'rounds': 1}
    result, _ = await dispel(target, rolls=[9])
    assert 'shield_spell' not in target.conditions and 'mage_armor' in target.conditions
    assert result.target_state['ac'] == baseline + 3
    result, _ = await dispel(target, slot=4)
    assert result.target_state['ac'] == baseline and not target.conditions


@pytest.mark.parametrize('hp', [0, 12])
async def test_sleep_preserves_prone_and_zero_hp_unconsciousness(hp):
    target = creature(True, hp_current=hp, conditions=['unconscious', 'prone'],
        condition_durations={'unconscious': 10, 'magical_sleep': {'spell_name': 'Sleep', 'spell_level': 1, 'source_id': 's'}})
    await dispel(target)
    assert target['conditions'] == (['unconscious', 'prone'] if hp == 0 else ['prone'])
    assert not target['condition_durations']


@pytest.mark.parametrize('other_pool', [False, True])
async def test_agathys_ends_its_pool_and_retaliation_only(other_pool):
    from services.combat_temporary_hp_service import apply_armor_of_agathys_to_character, get_armor_of_agathys_retaliation_damage
    target = creature()
    apply_armor_of_agathys_to_character(target, spell_level=3)
    if other_pool:
        target.class_resources.update(temporary_hp=30, temporary_hp_source='rally')
    result, _ = await dispel(target)
    assert get_temporary_hp(target) == (30 if other_pool else 0)
    assert get_armor_of_agathys_retaliation_damage(target) == 0
    assert result.target_state['temporary_hp'] == (30 if other_pool else 0)


async def test_absorb_instances_are_independent_and_preserve_innate_resistance():
    from services.combat_absorb_elements_service import apply_absorb_elements_state, _instances
    target = creature(conditions=['fire_resistance'])
    combat = SimpleNamespace(id='battle', turn_order=[{'character_id': 'target'}], round_number=1, current_turn_index=0)
    apply_absorb_elements_state(target, 'fire', 2, combat=combat)
    apply_absorb_elements_state(target, 'cold', 5, combat=combat)
    result, roller = await dispel(target, rolls=[1])
    assert len(_instances(target)) == 1 and _instances(target)[0]['slot_level'] == 5
    assert set(target.conditions) == {'fire_resistance', 'cold_resistance'}
    assert len(result.dice_detail['dispel_results']) == 2 and roller.call_count == 1
    await dispel(target, slot=5)
    assert target.conditions == ['fire_resistance'] and not _instances(target)


@pytest.mark.parametrize('cls,level,sub,bonus', [('Wizard', 9, 'Evocation', 0), ('Bard', 9, None, 2),
    ('Wizard', 9, 'Abjuration', 0), ('Wizard', 10, 'Abjuration', 4)])
def test_check_uses_ability_and_only_eligible_feature_proficiency(cls, level, sub, bonus):
    actor = creature(char_class=cls, level=level, subclass=sub)
    actor.derived = calc_derived(cls, level, actor.ability_scores, sub, equipment={})
    result = dispel_check(actor, 19, 4, lambda _: {'rolls': [10], 'total': 10})
    assert result['feature_bonus'] == bonus and result['total'] == 14 + bonus


def test_no_automatic_natural_one_or_twenty_success_and_condition_disadvantage():
    actor = creature(conditions=['poisoned'])
    rolls = iter([20, 2])
    result = dispel_check(actor, 15, 4, lambda _: {'rolls': [next(rolls)]})
    assert result['rolls'] == [20, 2] and result['total'] == 6 and not result['success']
    actor.conditions = []
    assert dispel_check(actor, 15, 14, lambda _: {'rolls': [1]})['success']
    assert not dispel_check(actor, 19, -2, lambda _: {'rolls': [20]})['success']


async def test_guidance_consumed_once_for_multiple_checks_and_not_on_auto_success():
    actor, target = creature(conditions=['guided']), creature(True)
    affect(target, level=3)
    _, roller = await dispel(target, caster=actor)
    assert actor.conditions == ['guided'] and not roller.called
    affect(target, level=5)
    affect(target, 'blinded', 'Blindness/Deafness', 5, caster='second')
    result, roller = await dispel(target, caster=actor, rolls=[10, 2, 10])
    assert [x['status'] for x in result.dice_detail['dispel_results']] == ['ended', 'failed']
    assert actor.conditions == [] and roller.call_count == 3


@pytest.mark.parametrize('friend,condition,name,known,useful', [
    (True, 'restrained', 'Web', True, True), (True, 'blessed', 'Bless', True, False),
    (False, 'blessed', 'Bless', True, True), (False, 'blinded', 'Blindness/Deafness', True, False),
    (False, 'blessed', 'Bless', False, False),
])
def test_ai_only_plans_dispel_for_known_useful_effects(friend, condition, name, known, useful):
    from services.combat_ai_options import build_decision_options
    actor = creature(True, id='actor', prepared_spells=['消除魔法'], spell_slots={'3rd': 1}, known_spells=['消除魔法'])
    target = creature(True)
    affect(target, condition, name, 1 if known else None)
    options = build_decision_options(actor=actor, actor_is_enemy=False,
        all_characters=[actor, target] if friend else [actor], all_enemies=[] if friend else [target],
        positions={'actor': {'x': 5, 'y': 5}, 'target': {'x': 7, 'y': 5}})
    assert any(o.get('action_name') == '消除魔法' and o.get('target_id') == 'target' for o in options) is useful
    blocked = build_decision_options(actor=actor, actor_is_enemy=False,
        all_characters=[actor, target] if friend else [actor], all_enemies=[] if friend else [target],
        positions={'actor': {'x': 5, 'y': 5}, 'target': {'x': 7, 'y': 5}}, grid_data={'6_5': 'wall'})
    assert not any(o.get('action_name') == '消除魔法' for o in blocked)
