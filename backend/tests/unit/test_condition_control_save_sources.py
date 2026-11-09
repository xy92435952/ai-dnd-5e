"""Initial-only control saves keep private strength facts, never new end saves."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from services.combat_spell_effect_service import _apply_condition_to_character, _apply_condition_to_enemy
from services.combat_concentration_effect_service import _source_map, _set_source_map
from services.condition_source_clock_service import project_source_clock
from services.combat_repeat_save_service import resolve_repeat_save_end_of_turn_saves


def actor(enemy=False):
    data = dict(id='target', name='Target', hp_current=20, conditions=[], condition_durations={},
                class_resources={}, ability_scores={}, derived={'saving_throws': {}})
    return data if enemy else SimpleNamespace(**data)


def field(target, key):
    return target.get(key) if isinstance(target, dict) else getattr(target, key)


def control_fact(condition, ability, dc):
    return dict(version=1, effect='ordinary_condition', condition=condition,
                save_ability=ability, save_dc=dc, timing='on_application')


def saved_source(target, caster, *, name='Web', condition='restrained', ability='dex', dc=20, rounds=10):
    """Apply a trusted saved-source fixture; actual initial rolls are HTTP-tested."""
    apply = _apply_condition_to_enemy if isinstance(target, dict) else _apply_condition_to_character
    apply(target, condition, rounds, caster_id=caster, spell_name=name, spell_level=2,
          is_concentration=name not in {'Command', '命令术'},
          source_control_save=control_fact(condition, ability, dc))
    sources = _source_map(target)
    return sources[condition][-1]['condition_instance_id']


@pytest.mark.parametrize('name,condition,ability,enemy,strong_first', [
    ('Web', 'restrained', 'dex', True, True),
    ('Entangle', 'restrained', 'str', False, False),
    ('Faerie Fire', 'faerie_fire', 'dex', True, False),
    ('Command', 'commanded', 'wis', False, True),
])
def test_initial_control_saved_dc_selects_stronger_without_adding_repeat_saves(name, condition, ability, enemy, strong_first):
    target = actor(enemy)
    values = [('strong', 20, 8), ('weak', 12, 10)]
    for caster, dc, rounds in values if strong_first else reversed(values):
        saved_source(target, caster, name=name, condition=condition, ability=ability, dc=dc, rounds=rounds)
    visible = field(target, 'condition_durations')[condition]
    assert visible['source_id'] == 'strong' and visible['duration_rounds'] == 8
    assert not {'source_control_save', 'save_dc', 'repeat_save'} & visible.keys()
    assert sorted(row['source_control_save']['save_dc'] for row in _source_map(target)[condition]) == [12, 20]
    before = deepcopy(target if enemy else vars(target))
    assert resolve_repeat_save_end_of_turn_saves(target) == []
    assert (target if enemy else vars(target)) == before


def test_equal_initial_dc_uses_latest_alias_instance_and_restores_previous():
    from services.combat_concentration_effect_service import clear_concentration_sources_from_target
    target = actor()
    older = saved_source(target, 'same', name='Command', condition='commanded', ability='wis', dc=15, rounds=8)
    newer = saved_source(target, 'same', name='命令术', condition='commanded', ability='wis', dc=15, rounds=3)
    assert older != newer and field(target, 'condition_durations')['commanded']['duration_rounds'] == 3
    clear_concentration_sources_from_target(target, caster_id='same', source_type='spell', condition_instance_id=newer)
    assert field(target, 'condition_durations')['commanded']['duration_rounds'] == 8
    assert _source_map(target)['commanded'][0]['condition_instance_id'] == older


@pytest.mark.parametrize('change', [
    {'version': True}, {'effect': 'future_variant'}, {'condition': 'frightened'},
    {'timing': 'end_of_turn'}, {'save_ability': 'unknown'}, {'save_ability': 'wis'},
    {'save_dc': True}, {'save_dc': '30'}, {'save_dc': 0}, {'save_dc': None},
    {'future_exit_rule': 'new_rule'},
])
def test_unknown_or_incompatible_initial_facts_do_not_acquire_strength(change):
    target = actor()
    saved_source(target, 'old', dc=20)
    sources = _source_map(target)
    sources['restrained'][0]['source_control_save'].update(change)
    _set_source_map(target, sources)
    saved_source(target, 'latest', dc=12)
    assert target.condition_durations['restrained']['source_id'] == 'latest'
    assert all(row['source_control_save'].get(key) == value
               for row in _source_map(target)['restrained'][:1] for key, value in change.items())


def test_missing_old_initial_facts_are_not_reconstructed_from_new_cast():
    target = actor()
    saved_source(target, 'old', dc=20)
    sources = _source_map(target)
    sources['restrained'][0].pop('source_control_save')
    _set_source_map(target, sources)
    saved_source(target, 'latest', dc=12)
    assert target.condition_durations['restrained']['source_id'] == 'latest'
    assert 'source_control_save' not in _source_map(target)['restrained'][0]


def test_invalid_private_control_facts_cannot_borrow_public_repeat_rules():
    target = actor()
    saved_source(target, 'strong', dc=20)
    saved_source(target, 'weak', dc=12)
    sources = _source_map(target)
    for row in sources['restrained']:
        dc = row['source_control_save']['save_dc']
        row['source_control_save'] = None
        row['condition_clock']['duration'].update(save_dc=dc, save_ability='dex', repeat_save='end_of_turn')
    _set_source_map(target, sources)
    project_source_clock(target, 'restrained')
    assert target.condition_durations['restrained']['source_id'] == 'weak'


def test_initial_control_condition_alias_matches_current_map_key():
    target = actor()
    saved_source(target, 'strong', dc=20)
    sources = _source_map(target)
    sources['restrained'][0]['source_control_save']['condition'] = '束缚'
    _set_source_map(target, sources)
    saved_source(target, 'weak', dc=12)
    assert target.condition_durations['restrained']['source_id'] == 'strong'


def test_initial_control_facts_never_merge_different_spells_with_same_condition():
    target = actor()
    saved_source(target, 'web', dc=20)
    saved_source(target, 'entangle', name='Entangle', ability='str', dc=12)
    assert target.condition_durations['restrained']['source_id'] == 'entangle'
    assert len(_source_map(target)['restrained']) == 2


def test_exact_dispel_and_expiration_restore_remaining_saved_strength_and_time():
    from services.combat_condition_duration_service import tick_character_conditions
    from services.dispel_magic_service import spell_sources, end_spell_source
    target = actor()
    strong = saved_source(target, 'same', name='Command', condition='commanded', ability='wis', dc=20, rounds=10)
    tick_character_conditions(target, elapsed_rounds=2, turn_end=False)
    middle = saved_source(target, 'same', name='Command', condition='commanded', ability='wis', dc=17, rounds=8)
    saved_source(target, 'same', name='Command', condition='commanded', ability='wis', dc=12, rounds=2)
    assert target.condition_durations['commanded']['duration_rounds'] == 8
    tick_character_conditions(target, elapsed_rounds=1, turn_end=False)
    groups = spell_sources(target)
    assert len(groups) == 3
    end_spell_source(target, next(group for group in groups if group['refs'][0][2]['condition_instance_id'] == strong))
    assert target.condition_durations['commanded']['duration_rounds'] == 7
    assert next(row for row in _source_map(target)['commanded'] if row['condition_projection'])['condition_instance_id'] == middle
    tick_character_conditions(target, elapsed_rounds=1, turn_end=False)
    assert [row['condition_instance_id'] for row in _source_map(target)['commanded']] == [middle]
    assert target.condition_durations['commanded']['duration_rounds'] == 6


def test_initial_control_source_keeps_turn_period_when_covered_cast_arrives():
    from services.combat_condition_duration_service import tick_character_conditions
    from services.condition_time_service import advance_ordinary_condition_time
    target = actor()
    saved_source(target, 'strong', dc=20, rounds=6)
    tick_character_conditions(target, period='combat:battle:1')
    saved_source(target, 'weak', dc=12, rounds=4)
    advance_ordinary_condition_time(target, elapsed_rounds=1, period='combat:battle:1', combat_boundary=True)
    rows = _source_map(target)['restrained']
    assert [row['condition_clock']['duration']['duration_rounds'] for row in rows] == [5, 3]
    assert target.condition_durations['restrained']['source_id'] == 'strong'


def test_tracking_copies_private_initial_save_facts_without_publishing_them():
    from services.combat_concentration_effect_service import track_concentration_condition
    target = actor()
    target.conditions = ['restrained']
    duration = dict(duration_rounds=5, source_id='caster', spell_name='Web', spell_level=2)
    target.condition_durations = {'restrained': deepcopy(duration)}
    fact = control_fact('restrained', 'dex', 20)
    track_concentration_condition(target, 'restrained', caster_id='caster', spell_name='Web',
        condition_preexisting=False, duration_value=duration, source_control_save=fact)
    fact['save_dc'] = 1
    assert _source_map(target)['restrained'][0]['source_control_save']['save_dc'] == 20
    assert target.condition_durations == {'restrained': duration}
