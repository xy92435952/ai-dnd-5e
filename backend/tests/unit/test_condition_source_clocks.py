from copy import deepcopy
from types import SimpleNamespace

import pytest

from services.combat_spell_effect_service import _apply_condition_to_character, _apply_condition_to_enemy
from services.combat_condition_duration_service import tick_character_conditions, tick_enemy_conditions
from services.combat_concentration_effect_service import clear_concentration_sources_from_target, _source_map


def target(enemy):
    data = dict(id='target', conditions=[], condition_durations={}, class_resources={}, hp_current=20)
    return data if enemy else SimpleNamespace(**data)


def apply(entity, caster, rounds, *, condition='blinded', name='Blindness/Deafness', metadata=None):
    fn = _apply_condition_to_enemy if isinstance(entity, dict) else _apply_condition_to_character
    fn(entity, condition, rounds, caster_id=caster, spell_name=name, spell_level=2,
       condition_metadata=({'save_ability': 'con', 'repeat_save': 'end_of_turn', **metadata}
                           if metadata is not None else None))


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


@pytest.mark.parametrize('enemy', [False, True])
@pytest.mark.parametrize('same_caster', [False, True])
def test_saved_dc_selects_strongest_same_spell_then_next_strongest(enemy, same_caster):
    entity = target(enemy)
    apply(entity, 'first', 10, metadata={'save_dc': 20})
    tick(entity, 2)
    apply(entity, 'first' if same_caster else 'middle', 9, metadata={'save_dc': 17})
    apply(entity, 'first' if same_caster else 'last', 7, name='失明/耳聋', metadata={'save_dc': 12})
    assert field(entity, 'condition_durations')['blinded']['save_dc'] == 20
    tick(entity)
    rows = _source_map(entity)['blinded']
    assert [row['condition_clock']['duration']['duration_rounds'] for row in rows] == [7, 8, 6]
    assert [row['condition_projection'] for row in rows] == [True, False, False]
    for removed, dc, rounds in [(rows[0], 17, 8), (rows[1], 12, 6)]:
        clear_concentration_sources_from_target(entity, caster_id=removed['caster_id'], source_type='spell',
            condition_instance_id=removed['condition_instance_id'])
        visible = field(entity, 'condition_durations')['blinded']
        assert (visible['save_dc'], visible['duration_rounds']) == (dc, rounds)
    assert 'condition_instance_id' not in str(field(entity, 'condition_durations'))
    clear_concentration_sources_from_target(entity, caster_id=rows[2]['caster_id'], source_type='spell',
        condition_instance_id=rows[2]['condition_instance_id'])
    assert not field(entity, 'conditions') and not field(entity, 'condition_durations')


@pytest.mark.parametrize('enemy', [False, True])
@pytest.mark.parametrize('stronger_first', [False, True])
def test_weaker_source_expires_without_changing_stronger_time(enemy, stronger_first):
    entity = target(enemy)
    specs = [('strong', 6, 20), ('weak', 2, 12)]
    for caster, rounds, dc in specs if stronger_first else reversed(specs):
        apply(entity, caster, rounds, metadata={'save_dc': dc})
    assert field(entity, 'condition_durations')['blinded']['save_dc'] == 20
    tick(entity, 2)
    assert [row['caster_id'] for row in _source_map(entity)['blinded']] == ['strong']
    visible = field(entity, 'condition_durations')['blinded']
    assert (visible['save_dc'], visible['duration_rounds']) == (20, 4)


def test_equal_saved_dc_selects_latest_and_different_spell_is_not_compared():
    entity = target(False)
    apply(entity, 'first', 8, metadata={'save_dc': 20})
    apply(entity, 'equal', 4, name='失明/耳聋', metadata={'save_dc': 20})
    assert entity.condition_durations['blinded']['source_id'] == 'equal'
    # Kernel fixture only: no additional spell executor is opened by this test.
    apply(entity, 'other', 3, name='Separate saved effect', metadata={'save_dc': 12})
    assert entity.condition_durations['blinded']['source_id'] == 'other'
    assert len(_source_map(entity)['blinded']) == 3
    clear_concentration_sources_from_target(entity, caster_id='other', source_type='spell')
    assert entity.condition_durations['blinded']['source_id'] == 'equal'


@pytest.mark.parametrize('invalid', [None, 0, -1, True, '30', 30.5])
def test_unknown_saved_dc_retains_legacy_order_without_inventing_strength(invalid):
    entity = target(False)
    apply(entity, 'first', 8, metadata={'save_dc': invalid})
    apply(entity, 'latest', 4, metadata={'save_dc': 12})
    assert entity.condition_durations['blinded']['source_id'] == 'latest'
    assert _source_map(entity)['blinded'][0]['condition_clock']['duration']['save_dc'] == invalid


def test_legacy_dc_key_is_compared_but_ring_and_duration_do_not_infer_strength():
    entity = target(False)
    apply(entity, 'strong', 2, metadata={'dc': 20})
    apply(entity, 'weak', 8, metadata={'save_dc': 12, 'spell_level': 9})
    assert entity.condition_durations['blinded']['source_id'] == 'strong'
    tick(entity, 2)
    assert entity.condition_durations['blinded']['source_id'] == 'weak'
    assert entity.condition_durations['blinded']['duration_rounds'] == 6


@pytest.mark.parametrize('different', [
    {'save_ability': 'wis'}, {'save_ability': None}, {'save_ability': 'unknown'},
    {'repeat_save': 'start_of_turn'}, {'repeat_save': None},
    {'repeat_save_requires': 'no_line_of_sight_to_source'},
])
def test_saved_dc_does_not_compare_incompatible_or_unknown_save_rules(different):
    entity = target(False)
    apply(entity, 'strong', 8, metadata={'save_dc': 20})
    apply(entity, 'latest', 4, metadata={'save_dc': 12, **different})
    assert entity.condition_durations['blinded']['source_id'] == 'latest'


def test_saved_save_ability_and_timing_are_normalized_for_comparison():
    entity = target(False)
    apply(entity, 'strong', 8, metadata={'save_dc': 20, 'save_ability': ' CON ', 'repeat_save': ' END_OF_TURN '})
    apply(entity, 'weak', 4, metadata={'save_dc': 12})
    assert entity.condition_durations['blinded']['source_id'] == 'strong'
