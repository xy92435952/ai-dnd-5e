"""Ray of Sickness preserves its independent save, source and exact expiry."""
from copy import deepcopy
import json

import pytest

from models import CombatState
from services import combat_ray_sickness_service as sickness
from services.combat_concentration_effect_service import _source_map, clear_concentration_sources_from_target
from services.combat_condition_duration_service import tick_enemy_conditions
from services.combat_spell_effect_service import _apply_condition_to_enemy
from services.gameplay_domain import read_gameplay_state, write_gameplay_state

SPELL = {'name': 'Ray of Sickness', 'name_en': 'Ray of Sickness', 'level': 1,
         'type': 'damage', 'range': 12, 'save': None, 'damage_dice': '2d8'}


@pytest.fixture
def battle(sample_session):
    sample_session.game_state = {**sample_session.game_state, 'enemies': [{
        'id': 'recipient', 'name': 'Recipient', 'hp_current': 50,
        'derived': {'hp_max': 100}, 'conditions': [], 'condition_durations': {}}]}
    combat = CombatState(id='sickness-combat', session_id=sample_session.id,
        round_number=1, current_turn_index=0,
        turn_order=[{'character_id': 'original'}, {'character_id': 'other'}],
        entity_positions={}, turn_states={})
    return sample_session, combat


def actor(session):
    return session.game_state['enemies'][0]


def tick_world(session, value):
    state = read_gameplay_state(session)
    state.world.clock.elapsed_minutes, state.world.clock.subminute_rounds = divmod(value, 10)
    write_gameplay_state(session, state)


async def apply(db, session, combat, *, caster='original', dc=15, hit='hit-one', success=False):
    enemies = deepcopy(session.game_state['enemies'])
    result = await sickness.apply_ray_sickness_poison(db, session=session, combat=combat,
        target_id='recipient', enemies=enemies, caster_id=caster,
        spell_name='Ray of Sickness', spell=SPELL, spell_level=1,
        save_result={'ability': 'con', 'dc': dc, 'success': success}, hit_instance_id=hit)
    session.game_state = {**session.game_state, 'enemies': enemies}
    return result


async def test_only_original_next_turn_end_expires_poison(db_session, battle):
    session, combat = battle
    await apply(db_session, session, combat)
    saved = deepcopy(sickness.sources(actor(session)))
    await sickness.advance_ray_sickness_caster_turn(db_session, session, combat,
        caster_id='original', phase='end')
    assert sickness.sources(actor(session)) == saved
    combat.current_turn_index = 1
    await sickness.advance_ray_sickness_caster_turn(db_session, session, combat,
        caster_id='other', phase='end')
    assert sickness.sources(actor(session)) == saved
    combat.round_number, combat.current_turn_index = 2, 0
    await sickness.advance_ray_sickness_caster_turn(db_session, session, combat,
        caster_id='original', phase='start')
    assert actor(session)['conditions'] == ['poisoned']
    assert sickness.sources(actor(session))[0]['condition_instance_id'] == saved[0]['condition_instance_id']
    await sickness.advance_ray_sickness_caster_turn(db_session, session, combat,
        caster_id='original', phase='end')
    assert not sickness.sources(actor(session)) and not actor(session)['conditions']


async def test_saved_dc_priority_tie_and_suppressed_source_clocks(db_session, battle):
    session, combat = battle
    await apply(db_session, session, combat, dc=18)
    first = sickness.sources(actor(session))[0]['condition_instance_id']
    combat.current_turn_index = 1
    await apply(db_session, session, combat, caster='other', dc=12, hit='low')
    rows = sickness.sources(actor(session))
    assert [row['condition_instance_id'] for row in rows if row['condition_projection']] == [first]
    await apply(db_session, session, combat, caster='other', dc=18, hit='tie')
    latest = sickness.sources(actor(session))[-1]['condition_instance_id']
    assert [row['condition_instance_id'] for row in sickness.sources(actor(session))
            if row['condition_projection']] == [latest]
    combat.round_number, combat.current_turn_index = 2, 0
    await sickness.advance_ray_sickness_caster_turn(db_session, session, combat,
        caster_id='original', phase='start')
    await sickness.advance_ray_sickness_caster_turn(db_session, session, combat,
        caster_id='original', phase='end')
    assert len(sickness.sources(actor(session))) == 2
    assert all(row['caster_id'] == 'other' for row in sickness.sources(actor(session)))
    public = json.dumps(actor(session)['condition_durations'])
    assert all(key not in public for key in ('source_id', 'caster_id', 'save_dc', 'condition_instance_id', 'repeat_save'))


async def test_mixed_ordinary_poison_counts_time_without_shortening_sickness(db_session, battle):
    session, combat = battle
    _apply_condition_to_enemy(actor(session), 'poisoned', 2, caster_id='ordinary',
        spell_name='An independent poison', spell_level=1)
    await apply(db_session, session, combat)
    saved = deepcopy(sickness.sources(actor(session))[0]['ray_sickness_clock'])
    tick_enemy_conditions(actor(session), period='combat:sickness-combat:1')
    rows = _source_map(actor(session))['poisoned']
    ordinary = next(row for row in rows if row['caster_id'] == 'ordinary')
    assert ordinary['condition_clock']['duration']['duration_rounds'] == 1
    tick_enemy_conditions(actor(session), period='combat:sickness-combat:1')
    assert next(row for row in _source_map(actor(session))['poisoned']
                if row['caster_id'] == 'ordinary')['condition_clock']['duration']['duration_rounds'] == 1
    tick_enemy_conditions(actor(session), period='combat:sickness-combat:2')
    assert len(_source_map(actor(session))['poisoned']) == 1
    assert sickness.sources(actor(session))[0]['ray_sickness_clock'] == saved
    assert actor(session)['condition_durations']['poisoned']['expires_on'] == 'caster_turn_end'


@pytest.mark.parametrize('baseline', [1, 5, None])
async def test_covered_nonspell_poison_baseline_ages_without_becoming_spell(db_session, battle, baseline):
    session, combat = battle
    actor(session)['conditions'] = ['poisoned']
    if baseline is not None:
        actor(session)['condition_durations'] = {'poisoned': baseline}
    await apply(db_session, session, combat)
    tick_enemy_conditions(actor(session), period='combat:sickness-combat:1')
    source = sickness.sources(actor(session))[0]
    clear_concentration_sources_from_target(actor(session), caster_id='original', source_type='spell',
        condition_instance_id=source['condition_instance_id'])
    assert not _source_map(actor(session))
    assert actor(session)['conditions'] == ([] if baseline == 1 else ['poisoned'])
    assert actor(session)['condition_durations'] == ({'poisoned': 4} if baseline == 5 else {})


async def test_later_ordinary_poison_restores_sickness_then_expires_exact_source(db_session, battle):
    session, combat = battle
    await apply(db_session, session, combat)
    _apply_condition_to_enemy(actor(session), 'poisoned', 1, caster_id='ordinary',
        spell_name='An independent poison', spell_level=1)
    assert actor(session)['condition_durations']['poisoned']['duration_rounds'] == 1
    tick_enemy_conditions(actor(session))
    assert len(_source_map(actor(session))['poisoned']) == 1
    assert actor(session)['condition_durations']['poisoned']['expires_on'] == 'caster_turn_end'
    assert not actor(session)['condition_durations']['poisoned'].get('source_id')


@pytest.mark.parametrize('success,condition_immune', [(True, False), (False, True)])
async def test_success_or_explicit_condition_immunity_creates_no_source(db_session, battle, success, condition_immune):
    session, combat = battle
    actor(session)['condition_immunities'] = ['poisoned'] if condition_immune else []
    assert await apply(db_session, session, combat, success=success) is None
    assert not sickness.sources(actor(session)) and actor(session)['hp_current'] == 50


async def test_same_saved_hit_is_idempotent_but_a_new_hit_retains_original_source(db_session, battle):
    session, combat = battle
    await apply(db_session, session, combat)
    before = deepcopy(actor(session))
    await apply(db_session, session, combat)
    assert actor(session) == before
    await apply(db_session, session, combat, hit='new-hit')
    assert len(sickness.sources(actor(session))) == 2
    assert sickness.sources(actor(session))[0]['condition_instance_id'] == sickness.sources(before)[0]['condition_instance_id']


@pytest.mark.parametrize('elapsed', [0, 1])
async def test_world_policy_preserves_zero_time_and_original_deadline(db_session, battle, elapsed):
    session, combat = battle
    tick_world(session, 9)
    await apply(db_session, session, combat)
    saved_id = sickness.sources(actor(session))[0]['condition_instance_id']
    tick_world(session, 9 + elapsed)
    await sickness.handoff_ray_sickness_sources(db_session, session, combat, final_elapsed_rounds=elapsed)
    if elapsed:
        assert not sickness.sources(actor(session))
        return
    saved = deepcopy(sickness.sources(actor(session)))
    assert saved[0]['condition_instance_id'] == saved_id
    assert saved[0]['ray_sickness_clock']['world_expires_at_tick'] == 10
    assert actor(session)['condition_durations']['poisoned']['expires_on'] == 'world_time'
    combat.id, combat.round_number = 'new-combat', 4
    await sickness.handoff_ray_sickness_sources(db_session, session, combat, final_elapsed_rounds=0)
    await sickness.advance_ray_sickness_caster_turn(db_session, session, combat,
        caster_id='original', phase='end')
    await sickness.advance_world_ray_sickness(db_session, session, combat=combat)
    assert sickness.sources(actor(session)) == saved
    tick_world(session, 10)
    await sickness.advance_world_ray_sickness(db_session, session, combat=combat)
    assert not sickness.sources(actor(session)) and not actor(session)['conditions']


def test_old_poison_labels_do_not_gain_cast_identity_from_readers():
    old = {'id': 'old', 'conditions': ['poisoned'], 'condition_durations': {'poisoned': 1}}
    before = deepcopy(old)
    assert sickness.sources(old) == [] and sickness.needed_ray_sickness_entities([old]) == set()
    assert not sickness.instantaneous_consequence({'spell_name': 'Ray of Sickness'})
    assert old == before


async def test_dispel_ends_only_other_ongoing_poison_spell(db_session, battle, sample_character):
    from services.dispel_magic_service import spell_sources, apply_dispel_magic
    session, combat = battle
    _apply_condition_to_enemy(actor(session), 'poisoned', 5, caster_id='ongoing',
        spell_name='An ongoing poison spell', spell_level=1)
    await apply(db_session, session, combat)
    original = deepcopy(sickness.sources(actor(session)))
    groups = spell_sources(actor(session))
    assert len(groups) == 1 and groups[0]['spell_name'] == 'An ongoing poison spell'
    def no_roll(*_):
        raise AssertionError('The one level1 ongoing source needs no Dispel ability roll')
    await apply_dispel_magic(db_session, caster=sample_character, target=actor(session),
        spell_level=3, spell_mod=3, roller=no_roll)
    remaining = sickness.sources(actor(session))
    assert len(remaining) == 1
    for key in ('condition_instance_id', 'ray_sickness_clock', 'source_control_save'):
        assert remaining[0][key] == original[0][key]
    assert actor(session)['conditions'] == ['poisoned'] and actor(session)['hp_current'] == 50


@pytest.mark.parametrize('baseline', [1, 5, None])
async def test_new_hit_preserves_unowned_chinese_poison_baseline(db_session, battle, baseline):
    session, combat = battle
    actor(session)['conditions'] = ['中毒']
    if baseline is not None:
        actor(session)['condition_durations'] = {'中毒': baseline}
    await apply(db_session, session, combat)
    tick_enemy_conditions(actor(session), period='combat:sickness-combat:1')
    source = sickness.sources(actor(session))[0]
    clear_concentration_sources_from_target(actor(session), caster_id='original', source_type='spell',
        condition_instance_id=source['condition_instance_id'])
    from services.dnd_rules import normalize_conditions
    assert normalize_conditions(actor(session)['conditions']) == ([] if baseline == 1 else ['poisoned'])
    assert actor(session)['condition_durations'] == ({'poisoned': 4} if baseline == 5 else {})
