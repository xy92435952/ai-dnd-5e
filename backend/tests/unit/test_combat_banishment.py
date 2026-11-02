from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from services.combat_banishment_service import (
    LEDGER_KEY, begin_banishment, end_banishments_for_caster, advance_banishments,
    finish_combat_banishments, retry_banishment_returns, is_banished,
    permanently_banished, nearest_return_position,
)
from services.combat_concentration_effect_service import track_concentration_condition
from services.combat_action_rules_service import validate_can_take_action, can_take_reaction, CombatActionRuleError
from services.combat_damage_service import check_combat_over
from services.dnd_rules import is_incapacitated
from services.weapon_bond_service import plane_of


@pytest.fixture
def battle():
    def entity(key, **extra):
        return dict(id=key, name=key, session_id='s', hp_current=30,
            conditions=[], condition_durations={}, class_resources={}, concentration=None, **extra)
    caster = SimpleNamespace(**entity('caster'))
    caster.concentration = '驱逐术'
    target = entity('target')
    other = entity('other')
    session = SimpleNamespace(id='s', is_multiplayer=False, player_character_id='caster',
        game_state={'enemies': [target, other]}, combat_active=True)
    combat = SimpleNamespace(id='b', session_id='s', round_number=1, current_turn_index=1,
        turn_order=[{'character_id': key} for key in ('other', 'caster', 'target')],
        entity_positions={'caster': {'x': 5, 'y': 5}, 'target': {'x': 6, 'y': 5}, 'other': {'x': 15, 'y': 5}},
        grid_data={}, turn_states={})
    db = AsyncMock()
    db.get.side_effect = lambda model, key: caster if key == 'caster' else None
    return db, session, combat, caster, target, other


async def cast(battle, targets=('target',), level=4, cast_id='cast'):
    db, session, combat, caster, *_ = battle
    return await begin_banishment(db, session=session, combat=combat, caster_id=caster.id,
        target_ids=targets, spell_level=level, cast_id=cast_id)


async def end(battle, **kwargs):
    db, session, combat, caster, *_ = battle
    return await end_banishments_for_caster(db, session=session, combat=combat, caster_id=caster.id, **kwargs)


async def advance(battle):
    db, session, combat, *_ = battle
    return await advance_banishments(db, session=session, combat=combat)


@pytest.mark.parametrize('native', [None, 'material', 'astral'])
@pytest.mark.parametrize('full_duration', [False, True])
async def test_native_foreign_and_legacy_early_or_full_duration(battle, native, full_duration):
    db, session, combat, caster, target, _ = battle
    if native is not None:
        target['class_resources']['native_plane'] = native
    target['concentration'] = 'Bless'
    initial_hp = target['hp_current']
    result = await cast(battle)
    foreign = native == 'astral'
    assert result['targets'][0]['native_plane_assumed'] is (native is None)
    assert is_banished(target) and 'target' not in combat.entity_positions
    assert is_incapacitated(target) is not foreign
    assert target['concentration'] == ('Bless' if foreign else None)
    assert check_combat_over([target], 10) == (False, None)
    with pytest.raises(CombatActionRuleError, match='banished'):
        validate_can_take_action(target)
    assert not can_take_reaction(target)
    if full_duration:
        combat.round_number = 11
        await advance(battle)
    else:
        await end(battle)
    assert target['hp_current'] == initial_hp
    assert permanently_banished(target) is (full_duration and foreign)
    assert caster.concentration is None
    assert 'incapacitated' not in target['conditions']
    if full_duration and foreign:
        assert 'target' not in combat.entity_positions and plane_of(target, session) == 'astral'
        assert check_combat_over([target], 10) == (True, 'victory')
    else:
        assert combat.entity_positions['target'] == {'x': 6, 'y': 5}
        assert not is_banished(target) and plane_of(target, session) == 'material'
        assert 'current_plane' not in target['class_resources']


async def test_expiry_uses_cast_turn_not_caster_turn_and_no_read_ticks(battle):
    _, _, combat, _, target, _ = battle
    combat.current_turn_index = 2  # A prepared release on the target's turn.
    await cast(battle)
    for index in (0, 1):
        combat.round_number, combat.current_turn_index = 11, index
        assert await advance(battle) == []
        assert is_banished(target)
    from api.deps import serialize_combat
    before = deepcopy(combat.__dict__)
    for _ in range(10):
        snapshot = serialize_combat(combat)
        assert LEDGER_KEY not in snapshot['grid_data']
    assert combat.__dict__ == before
    combat.current_turn_index = 2
    assert await advance(battle)
    assert not is_banished(target)
    finished = deepcopy(combat.__dict__)
    assert await advance(battle) == []
    assert combat.__dict__ == finished


async def test_removed_anchor_expires_on_due_round_boundary(battle):
    _, _, combat, *_ = battle
    await cast(battle)
    combat.turn_order = [{'character_id': 'other'}, {'character_id': 'target'}]
    combat.round_number, combat.current_turn_index = 11, 0
    assert await advance(battle)


async def test_occupied_origin_nearest_stable_free_square_and_no_overwrite(battle):
    _, _, combat, _, target, _ = battle
    await cast(battle)
    combat.entity_positions['other'] = {'x': 6, 'y': 5}
    combat.grid_data.update({'5_4': 'wall', '6_4': {'blocks_movement': True}, '7_4': 'total_cover'})
    await end(battle)
    assert combat.entity_positions['target'] == {'x': 7, 'y': 5}
    assert combat.entity_positions['other'] == {'x': 6, 'y': 5}
    assert not is_banished(target)


async def test_many_returns_reserve_each_square_and_do_not_spend_movement(battle):
    _, _, combat, caster, target, other = battle
    other['class_resources'] = {'native_plane': 'astral'}
    combat.turn_states = {'caster': {'movement_used': 5, 'action_used': True}}
    before = deepcopy(combat.turn_states)
    await cast(battle, ('target', 'other'), level=5)
    assert set(combat.entity_positions) == {'caster'}
    combat.entity_positions['occupier'] = {'x': 6, 'y': 5}
    await end(battle)
    assert len({(p['x'], p['y']) for p in combat.entity_positions.values()}) == 4
    assert combat.turn_states == before and target['hp_current'] == other['hp_current'] == 30


@pytest.mark.parametrize('foreign', [False, True])
async def test_full_board_keeps_durable_return_then_retries_without_permanence(battle, foreign):
    db, session, combat, _, target, _ = battle
    if foreign:
        target['class_resources'] = {'native_plane': 'astral'}
    await cast(battle)
    combat.entity_positions = {f'occupier-{x}-{y}': {'x': x, 'y': y} for y in range(12) for x in range(20)}
    await end(battle)
    assert not await finish_combat_banishments(db, session=session, combat=combat)
    record = combat.grid_data[LEDGER_KEY]['casts']['cast']['targets']['target']
    assert record['status'] == 'return_pending' and record['full_duration'] is False
    assert 'incapacitated' not in target['conditions'] and is_banished(target)
    combat.round_number = 50  # A placement retry is not 49 rounds of concentration.
    combat.entity_positions.pop('occupier-3-7')
    assert await retry_banishment_returns(db, session=session, combat=combat)
    assert combat.entity_positions['target'] == {'x': 3, 'y': 7}
    assert not permanently_banished(target) and not is_banished(target)
    assert await finish_combat_banishments(db, session=session, combat=combat)


async def test_owned_and_other_incapacitation_sources_survive_independently(battle):
    _, _, combat, _, target, _ = battle
    target['conditions'], target['condition_durations'] = ['incapacitated'], {'incapacitated': 3}
    await cast(battle)
    await end(battle)
    assert target['conditions'] == ['incapacitated'] and target['condition_durations'] == {'incapacitated': 3}
    assert 'condition_sources' not in target


async def test_expired_older_incapacitation_does_not_remove_banishment_or_reappear(battle):
    from services.combat_condition_duration_service import tick_enemy_conditions
    _, _, _, _, target, _ = battle
    target['conditions'], target['condition_durations'] = ['incapacitated'], {'incapacitated': 1}
    await cast(battle)
    tick_enemy_conditions(target)
    assert target['conditions'] == ['incapacitated'] and not target['condition_durations']
    await end(battle)
    assert not target['conditions'] and not target['condition_durations']


async def test_new_other_incapacitation_is_not_cured_on_return(battle):
    _, _, _, _, target, _ = battle
    await cast(battle)
    track_concentration_condition(target, 'incapacitated', caster_id='other', spell_name='Other spell',
        condition_preexisting=True, source_type='concentration', spell_level=2)
    target['condition_durations']['incapacitated'] = 8
    await end(battle)
    assert target['conditions'] == ['incapacitated']
    assert target['condition_durations'] == {'incapacitated': 8}
    assert len(target['condition_sources']['incapacitated']) == 1


async def test_native_target_loses_concentration_and_linked_effects(battle):
    _, _, _, _, target, other = battle
    from services.combat_spell_effect_service import _apply_condition_to_enemy
    target['concentration'] = 'Bless'
    _apply_condition_to_enemy(other, 'blessed', 10, caster_id='target', spell_name='Bless', is_concentration=True)
    await cast(battle)
    assert target['concentration'] is None and not other['conditions']


async def test_native_caster_banishment_returns_their_previous_targets(battle):
    db, session, combat, caster, target, other = battle
    caster.concentration = None
    target['concentration'] = 'Banishment'
    await begin_banishment(db, session=session, combat=combat, caster_id='target',
        target_ids=['other'], spell_level=4, cast_id='first')
    caster.concentration = 'Banishment'
    await cast(battle)
    assert is_banished(target) and not is_banished(other)
    assert combat.entity_positions['other'] == {'x': 15, 'y': 5}


async def test_self_banishment_ends_own_concentration_and_returns_every_target(battle):
    _, _, combat, caster, target, _ = battle
    await cast(battle, ('caster', 'target'), level=5)
    assert caster.concentration is None and not is_banished(caster) and not is_banished(target)
    assert len(combat.entity_positions) == 3


async def test_banishment_breaks_only_links_to_departing_entities(battle):
    _, _, _, caster, target, other = battle
    caster.conditions, caster.condition_durations = ['grappled'], with_sources(['target', 'other'])
    target['conditions'], target['condition_durations'] = ['grappled'], with_sources(['caster'])
    caster.class_resources = {'rescue_target': 'target', 'second_wind_used': True}
    target['class_resources'] = {'assisted_by': 'caster'}
    await cast(battle)
    assert caster.conditions == ['grappled'] and caster.condition_durations['grappled']['source_ids'] == ['other']
    assert 'grappled' not in target['conditions'] and 'grappled' not in target['condition_durations']
    from services.concentration_identity_service import public_class_resources
    assert public_class_resources(caster) == {'second_wind_used': True}
    assert caster.class_resources['_concentration_instance']['spell_name'] == caster.concentration
    assert 'assisted_by' not in target['class_resources']


def with_sources(ids):
    from services.combat_grapple_rules_service import with_grapple_sources
    return with_grapple_sources({}, ids)


@pytest.mark.parametrize('override', [None, '', 'material'])
async def test_original_plane_override_is_restored_exactly(battle, override):
    _, _, _, _, target, _ = battle
    target['class_resources'] = {'current_plane': override, 'native_plane': 'astral', 'other_resource': 4}
    await cast(battle)
    await end(battle)
    assert target['class_resources'] == {'current_plane': override, 'native_plane': 'astral', 'other_resource': 4}


async def test_same_cast_reentry_after_return_cannot_banish_twice(battle):
    await cast(battle)
    initial = deepcopy(battle[2].__dict__)
    await cast(battle)
    assert battle[2].__dict__ == initial
    await end(battle)
    initial = deepcopy(battle[2].__dict__)
    result = await cast(battle)
    assert result['targets'][0]['status'] == 'returned' and battle[2].__dict__ == initial
    with pytest.raises(HTTPException, match='同一放逐编号'):
        await cast(battle, targets=('other',))


@pytest.mark.parametrize('invalid', ['slot', 'many', 'duplicate', 'missing', 'no_position', 'plane', 'concentration', 'combat'])
async def test_invalid_internal_inputs_do_not_mutate(battle, invalid):
    db, session, combat, caster, target, _ = battle
    kwargs = {}
    if invalid == 'slot': kwargs['level'] = 3
    if invalid == 'many': kwargs['targets'] = ('target', 'other')
    if invalid == 'duplicate': kwargs.update(targets=('target', 'target'), level=5)
    if invalid == 'missing': kwargs['targets'] = ('unknown',)
    if invalid == 'no_position': combat.entity_positions.pop('target')
    if invalid == 'plane': target['class_resources']['current_plane'] = 'astral'
    if invalid == 'concentration': caster.concentration = 'Bless'
    if invalid == 'combat': combat.session_id = 'another'
    before = deepcopy([session.__dict__, combat.__dict__, caster.__dict__])
    with pytest.raises(HTTPException):
        await cast(battle, **kwargs)
    assert [session.__dict__, combat.__dict__, caster.__dict__] == before


async def test_deleted_target_is_not_silently_dropped(battle):
    _, session, combat, _, _, other = battle
    await cast(battle)
    session.game_state['enemies'] = [other]
    before = deepcopy(combat.__dict__)
    with pytest.raises(HTTPException, match='缺失'):
        await end(battle)
    assert combat.__dict__ == before


def test_nearest_space_is_not_path_movement_and_can_use_half_cover():
    assert nearest_return_position({'x': 5, 'y': 5}, {}, {'5_5': 'half_cover'}) == {'x': 5, 'y': 5}


async def test_no_failed_saves_does_not_invent_target_effects(battle):
    before = deepcopy(battle[2].entity_positions)
    assert (await cast(battle, targets=()))['targets'] == []
    assert battle[2].entity_positions == before


async def test_missing_concentration_cannot_be_declared_continuous_after_deadline(battle):
    _, _, combat, caster, target, _ = battle
    target['class_resources']['native_plane'] = 'astral'
    await cast(battle)
    caster.concentration = None
    combat.round_number = 20
    await advance(battle)
    assert not permanently_banished(target) and not is_banished(target)
    assert combat.entity_positions['target'] == {'x': 6, 'y': 5}


async def test_replay_still_checks_battle_session(battle):
    await cast(battle)
    battle[2].session_id = 'another'
    with pytest.raises(HTTPException, match='战役'):
        await cast(battle)


async def test_old_grapple_without_known_source_ends_when_target_leaves(battle):
    target = battle[4]
    target['conditions'], target['condition_durations'] = ['grappled'], {'grappled': 3}
    await cast(battle)
    assert 'grappled' not in target['conditions'] and 'grappled' not in target['condition_durations']


async def test_explicit_incapacitated_immunity_preserves_concentration_but_not_position(battle):
    target = battle[4]
    target.update(condition_immunities=['失能'], concentration='Bless')
    await cast(battle)
    assert not is_incapacitated(target) and is_banished(target)
    assert target['concentration'] == 'Bless' and 'target' not in battle[2].entity_positions
    await end(battle)
    assert target['concentration'] == 'Bless' and target['conditions'] == []


async def test_other_timer_continues_while_banished_without_reset_on_return(battle):
    from services.combat_condition_duration_service import tick_enemy_conditions
    target = battle[4]
    target['conditions'], target['condition_durations'] = ['incapacitated'], {'incapacitated': 3}
    await cast(battle)
    tick_enemy_conditions(target)
    await end(battle)
    assert target['conditions'] == ['incapacitated'] and target['condition_durations'] == {'incapacitated': 2}


async def test_unexpected_present_target_is_not_teleported_over_other_state(battle):
    await cast(battle)
    battle[2].entity_positions['target'] = {'x': 1, 'y': 1}
    before = deepcopy([battle[1].__dict__, battle[2].__dict__, battle[3].__dict__])
    with pytest.raises(HTTPException, match='坐标'):
        await end(battle)
    assert [battle[1].__dict__, battle[2].__dict__, battle[3].__dict__] == before
