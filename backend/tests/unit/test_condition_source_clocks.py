from copy import deepcopy
from types import SimpleNamespace

import pytest

from services.combat_spell_effect_service import _apply_condition_to_character, _apply_condition_to_enemy
from services.combat_condition_duration_service import tick_character_conditions, tick_enemy_conditions
from services.combat_concentration_effect_service import clear_concentration_sources_from_target, _source_map


def target(enemy):
    data = dict(id='target', conditions=[], condition_durations={}, class_resources={}, hp_current=20)
    return data if enemy else SimpleNamespace(**data)


def apply(entity, caster, rounds, *, condition='blinded', name='Blindness/Deafness'):
    fn = _apply_condition_to_enemy if isinstance(entity, dict) else _apply_condition_to_character
    fn(entity, condition, rounds, caster_id=caster, spell_name=name, spell_level=2)


def field(entity, key):
    return entity.get(key) if isinstance(entity, dict) else getattr(entity, key)


def tick(entity, rounds=1):
    if isinstance(entity, dict):
        for _ in range(rounds): tick_enemy_conditions(entity)
    else:
        tick_character_conditions(entity, elapsed_rounds=rounds, turn_end=False)


@pytest.mark.parametrize('enemy', [False, True])
@pytest.mark.parametrize('first,second', [(6, 2), (2, 6)])
def test_each_source_expires_on_its_own_clock(enemy, first, second):
    entity = target(enemy)
    apply(entity, 'first', first)
    apply(entity, 'second', second)
    tick(entity, 2)
    assert field(entity, 'conditions') == ['blinded']
    remaining = 'first' if first > second else 'second'
    assert [r['caster_id'] for r in _source_map(entity)['blinded']] == [remaining]
    assert field(entity, 'condition_durations')['blinded']['duration_rounds'] == 4
    tick(entity, 4)
    assert not field(entity, 'conditions') and not _source_map(entity)


@pytest.mark.parametrize('enemy', [False, True])
def test_ending_newer_source_restores_aged_older_duration(enemy):
    entity = target(enemy)
    apply(entity, 'first', 8)
    tick(entity, 2)
    apply(entity, 'second', 10)
    tick(entity, 3)
    clear_concentration_sources_from_target(entity, caster_id='second', source_type='spell')
    assert field(entity, 'condition_durations')['blinded']['duration_rounds'] == 3
    tick(entity, 3)
    assert not field(entity, 'conditions')


@pytest.mark.parametrize('baseline', [2, 8, None])
def test_nonspell_baseline_also_ages_while_covered(baseline):
    entity = target(False)
    entity.conditions = ['blinded']
    if baseline is not None: entity.condition_durations = {'blinded': baseline}
    apply(entity, 'first', 5)
    apply(entity, 'second', 3)
    tick(entity, 3)
    assert entity.conditions == ['blinded']
    clear_concentration_sources_from_target(entity, caster_id='first', source_type='spell')
    assert entity.conditions == ([] if baseline == 2 else ['blinded'])
    assert entity.condition_durations == ({'blinded': 5} if baseline == 8 else {})


def test_legacy_identified_timers_are_adopted_without_resetting():
    entity = target(False)
    apply(entity, 'first', 6)
    apply(entity, 'second', 2)
    # The old format contains source identities in the active/restoration timers.
    for row in entity.class_resources['condition_sources']['blinded']:
        row.pop('condition_clock', None)
    tick(entity, 2)
    assert entity.conditions == ['blinded']
    assert entity.condition_durations['blinded']['duration_rounds'] == 4


def test_new_untimed_source_does_not_borrow_the_previous_timer():
    entity = target(False)
    apply(entity, 'first', 2)
    apply(entity, 'second', None)
    tick(entity, 3)
    assert entity.conditions == ['blinded'] and not entity.condition_durations
    assert [r['caster_id'] for r in _source_map(entity)['blinded']] == ['second']
    clear_concentration_sources_from_target(entity, caster_id='second', source_type='spell')
    assert not entity.conditions


@pytest.mark.parametrize('enemy', [False, True])
def test_same_caster_nonconcentration_cast_keeps_older_remaining_time(enemy):
    entity = target(enemy)
    apply(entity, 'first', 6)
    tick(entity, 2)
    apply(entity, 'first', 2)
    assert len(_source_map(entity)['blinded']) == 2
    tick(entity, 2)
    assert field(entity, 'conditions') == ['blinded']
    assert field(entity, 'condition_durations')['blinded']['duration_rounds'] == 2
    tick(entity, 2)
    assert not field(entity, 'conditions') and not _source_map(entity)


@pytest.mark.parametrize('enemy', [False, True])
def test_same_caster_alias_clocks_and_private_restoration_links_stay_independent(enemy):
    entity = target(enemy)
    apply(entity, 'caster', 10)
    tick(entity, 2)
    apply(entity, 'caster', 3, name='失明/耳聋')
    tick(entity)
    rows = _source_map(entity)['blinded']
    assert [row['condition_clock']['duration']['duration_rounds'] for row in rows] == [7, 2]
    clear_concentration_sources_from_target(entity, caster_id='caster', source_type='spell',
        condition_instance_id=rows[-1]['condition_instance_id'])
    assert field(entity, 'condition_durations')['blinded']['duration_rounds'] == 7
    assert 'condition_instance_id' not in str(field(entity, 'condition_durations'))


@pytest.mark.parametrize('enemy', [False, True])
@pytest.mark.parametrize('legacy_before_cast', [False, True])
def test_unbound_legacy_expiration_does_not_remove_same_caster_newer_spell(enemy, legacy_before_cast):
    entity = target(enemy)
    apply(entity, 'caster', 2)
    def make_legacy():
        rows = entity['condition_sources'] if enemy else entity.class_resources['condition_sources']
        rows['blinded'][0].pop('condition_instance_id', None)
        rows['blinded'][0].pop('condition_projection', None)
    if legacy_before_cast:
        make_legacy()
    apply(entity, 'caster', 6)
    if not legacy_before_cast:
        make_legacy()
    newest = _source_map(entity)['blinded'][-1]['condition_instance_id']
    tick(entity, 2)
    rows = _source_map(entity)['blinded']
    assert [row['condition_instance_id'] for row in rows] == [newest]
    assert field(entity, 'conditions') == ['blinded']
    assert field(entity, 'condition_durations')['blinded']['duration_rounds'] == 4


def test_zero_elapsed_is_read_only():
    entity = target(False)
    apply(entity, 'first', 6)
    before = deepcopy(vars(entity))
    tick(entity, 0)
    assert vars(entity) == before


@pytest.mark.parametrize('enemy', [False, True])
@pytest.mark.parametrize('hp', [0, 20])
def test_expired_sleep_clears_magic_but_keeps_zero_hp_unconscious(enemy, hp):
    entity = target(enemy)
    if enemy: entity['hp_current'] = hp
    else: entity.hp_current = hp
    apply(entity, 'first', 2, condition='unconscious', name='Sleep')
    field(entity, 'condition_durations')['magical_sleep'] = True
    tick(entity, 2)
    assert field(entity, 'conditions') == (['unconscious'] if hp == 0 else [])
    assert not field(entity, 'condition_durations') and not _source_map(entity)


@pytest.mark.parametrize('enemy', [False, True])
def test_independent_maneuver_survives_spell_timer(enemy):
    from services.combat_concentration_effect_service import track_concentration_condition
    entity = target(enemy)
    apply(entity, 'first', 2, condition='frightened', name='Fear')
    track_concentration_condition(entity, 'frightened', caster_id='warrior', spell_name='menacing',
        source_type='maneuver', condition_preexisting=True)
    tick(entity, 2)
    assert field(entity, 'conditions') == ['frightened'] and not field(entity, 'condition_durations')
    clear_concentration_sources_from_target(entity, caster_id='warrior', source_type='maneuver')
    assert not field(entity, 'conditions')


def test_unknown_legacy_source_is_not_given_a_guessed_duration():
    from services.combat_concentration_effect_service import track_concentration_condition
    entity = target(False)
    entity.conditions = ['blinded']
    track_concentration_condition(entity, 'blinded', caster_id='legacy', spell_name='Blindness/Deafness',
        source_type='spell', condition_preexisting=False)
    apply(entity, 'new', 2)
    tick(entity, 3)
    assert entity.conditions == ['blinded'] and not entity.condition_durations
    assert 'condition_clock' not in _source_map(entity)['blinded'][0]


@pytest.mark.parametrize('clear_order', [('first', 'second'), ('second', 'first')])
def test_three_sources_after_middle_expiry_never_resurrect(clear_order):
    entity = target(False)
    apply(entity, 'first', 10)
    apply(entity, 'middle', 2)
    apply(entity, 'second', 8)
    tick(entity, 3)
    assert [row['caster_id'] for row in _source_map(entity)['blinded']] == ['first', 'second']
    clear_concentration_sources_from_target(entity, caster_id=clear_order[0], source_type='spell')
    assert entity.condition_durations['blinded']['duration_rounds'] == (5 if clear_order[1] == 'second' else 7)
    clear_concentration_sources_from_target(entity, caster_id=clear_order[1], source_type='spell')
    assert not entity.conditions and not entity.condition_durations
