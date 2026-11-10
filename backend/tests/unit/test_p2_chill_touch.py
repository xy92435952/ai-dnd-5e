"""Independent Chill Touch rules and exact two-part source lifetimes."""
from copy import deepcopy
import json

import pytest

from models import CombatState
from services import combat_chill_touch_service as chill
from services.spell_service import spell_service
from services.gameplay_domain import read_gameplay_state, write_gameplay_state


def tick(session, value):
    state = read_gameplay_state(session)
    state.world.clock.elapsed_minutes, state.world.clock.subminute_rounds = divmod(value, 10)
    write_gameplay_state(session, state)


def target(session):
    return session.game_state['enemies'][0]


@pytest.fixture
def battle(sample_session):
    sample_session.game_state = {**sample_session.game_state, 'enemies': [{
        'id': 'recipient', 'name': 'Undead recipient', 'creature_type': 'undead',
        'hp_current': 50, 'derived': {'hp_max': 100},
        'conditions': [], 'condition_durations': {}, 'class_resources': {}}]}
    combat = CombatState(id='chill-combat', session_id=sample_session.id,
        round_number=1, current_turn_index=0,
        turn_order=[{'character_id': 'original'}, {'character_id': 'other'}],
        entity_positions={}, turn_states={})
    return sample_session, combat


async def hit(db, session, combat, caster='original'):
    enemies = deepcopy(session.game_state['enemies'])
    await chill.apply_chill_touch_hit(db, session=session, combat=combat,
        target_id='recipient', enemies=enemies, caster_id=caster,
        spell_name='冰刃', spell=spell_service.get('冰刃'))
    session.game_state = {**session.game_state, 'enemies': enemies}
    return deepcopy(chill.sources(target(session))[-1])


@pytest.mark.parametrize('level,count', [(1, 1), (5, 2), (11, 3), (17, 4)])
def test_chill_touch_growth_range_and_necrotic_identity(combat_server_dice, level, count):
    from services.combat_spell_damage_type_service import resolve_spell_damage_type
    from services.combat_spell_roll_service import spell_attack_is_ranged
    spell = spell_service.get('冰刃')
    assert spell['name_en'] == 'Chill Touch' and spell['range'] == 24
    assert spell_attack_is_ranged(spell)
    assert resolve_spell_damage_type('冰刃', spell) == 'necrotic'
    combat_server_dice(damage=[2])
    damage, dice = spell_service.resolve_damage('冰刃', 9, 5, character_level=level)
    assert damage == count * 2 and dice['base_roll']['notation'] == f'{count}d8'


async def test_two_effects_keep_one_source_but_end_at_distinct_original_events(db_session, battle):
    session, combat = battle
    original = await hit(db_session, session, combat)
    assert chill.healing_blocked(target(session))
    assert chill.undead_attack_disadvantage(target(session), 'original')
    assert not chill.undead_attack_disadvantage(target(session), 'other')
    await chill.advance_chill_touch_caster_turn(db_session, session, combat,
        caster_id='original', phase='end')
    assert chill.sources(target(session)) == [original]  # Not the casting turn's end.
    combat.current_turn_index = 1
    await chill.advance_chill_touch_caster_turn(db_session, session, combat,
        caster_id='other', phase='start')
    assert chill.healing_blocked(target(session))
    combat.round_number, combat.current_turn_index = 2, 0
    await chill.advance_chill_touch_caster_turn(db_session, session, combat,
        caster_id='original', phase='start')
    assert not chill.healing_blocked(target(session))
    assert chill.undead_attack_disadvantage(target(session), 'original')
    assert chill.sources(target(session))[0]['condition_instance_id'] == original['condition_instance_id']
    before = deepcopy(target(session))
    chill.healing_blocked(target(session)); chill.undead_attack_disadvantage(target(session), 'other')
    assert target(session) == before
    await chill.advance_chill_touch_caster_turn(db_session, session, combat,
        caster_id='original', phase='end')
    assert not chill.sources(target(session)) and 'chill_touch' not in target(session)['conditions']


async def test_latest_active_part_and_exact_dispel_do_not_transfer_caster(db_session, battle, sample_character):
    from services.dispel_magic_service import spell_sources, end_spell_source
    session, combat = battle
    first = await hit(db_session, session, combat)
    combat.current_turn_index = 1
    second = await hit(db_session, session, combat, 'other')
    assert not chill.undead_attack_disadvantage(target(session), 'original')
    assert chill.undead_attack_disadvantage(target(session), 'other')
    combat.round_number = 2
    await chill.advance_chill_touch_caster_turn(db_session, session, combat,
        caster_id='other', phase='start')
    assert chill.healing_blocked(target(session))  # Older still-active healing part returns.
    assert chill.undead_attack_disadvantage(target(session), 'other')
    groups = spell_sources(target(session))
    current = next(row for row in groups if any(kind == 'source'
        and record.get('condition_instance_id') == second['condition_instance_id']
        for kind, _, record in row['refs']))
    end_spell_source(target(session), current)
    assert len(chill.sources(target(session))) == 1
    assert chill.sources(target(session))[0]['condition_instance_id'] == first['condition_instance_id']
    assert chill.undead_attack_disadvantage(target(session), 'original')
    assert target(session)['hp_current'] == 50
    from services.dispel_magic_service import apply_dispel_magic
    def no_roll(*_):
        raise AssertionError('A cantrip ongoing effect is automatically dispelled at level3')
    await apply_dispel_magic(db_session, caster=sample_character, target=target(session),
        spell_level=3, spell_mod=3, roller=no_roll)
    assert not chill.sources(target(session)) and target(session)['hp_current'] == 50


@pytest.mark.parametrize('elapsed', [0, 1])
async def test_world_handoff_uses_actual_time_and_original_source(db_session, battle, elapsed):
    session, combat = battle
    tick(session, 9)
    original = await hit(db_session, session, combat)
    tick(session, 9 + elapsed)
    result = await chill.handoff_chill_touch_sources(db_session, session, combat, final_elapsed_rounds=elapsed)
    assert original['condition_instance_id'] not in json.dumps(result)
    if elapsed:
        assert not chill.sources(target(session))
    else:
        saved = chill.sources(target(session))[0]
        assert saved['condition_instance_id'] == original['condition_instance_id']
        assert saved['chill_touch_clock']['world_expires_at_tick'] == 10
        duration = target(session)['condition_durations']['chill_touch']
        assert duration['healing_expires_on'] == duration['undead_expires_on'] == 'world_time'
        assert duration['healing_remaining_seconds'] == duration['undead_remaining_seconds'] == 6


async def test_world_keeps_only_remaining_part_and_never_restarts_on_reentry(db_session, battle):
    session, combat = battle
    await hit(db_session, session, combat)
    combat.round_number = 2
    await chill.advance_chill_touch_caster_turn(db_session, session, combat,
        caster_id='original', phase='start')
    tick(session, 19)
    await chill.handoff_chill_touch_sources(db_session, session, combat, final_elapsed_rounds=0)
    await db_session.commit()
    await db_session.refresh(session)
    saved = deepcopy(chill.sources(target(session)))
    combat.id = 'another-combat'
    await chill.handoff_chill_touch_sources(db_session, session, combat, final_elapsed_rounds=0)
    await chill.advance_chill_touch_caster_turn(db_session, session, combat,
        caster_id='original', phase='end')
    await chill.advance_world_chill_touch(db_session, session, combat=combat)
    assert chill.sources(target(session)) == saved
    assert not chill.healing_blocked(target(session))
    assert chill.undead_attack_disadvantage(target(session), 'original')
    tick(session, 20)
    await chill.advance_world_chill_touch(db_session, session, combat=combat)
    assert not chill.sources(target(session))


def test_old_unbound_label_is_not_adopted_or_used_as_new_fact():
    actor = {'id': 'old', 'conditions': ['chill_touch'],
        'condition_durations': {'chill_touch': 1}, 'class_resources': {}}
    before = deepcopy(actor)
    assert not chill.healing_blocked(actor)
    assert not chill.undead_attack_disadvantage(actor, 'somebody')
    assert actor == before
