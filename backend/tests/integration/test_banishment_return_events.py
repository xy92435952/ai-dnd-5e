"""Persisted return facts; queued effects are consumed by the B2 parent pipeline."""
from copy import deepcopy

import pytest

from services.combat_banishment_service import (
    LEDGER_KEY, begin_banishment, end_banishments_for_caster, advance_banishments,
    retry_banishment_returns,
)
from services.combat_banishment_return_event_service import return_event_id
from tests.integration.test_banishment_lifecycle import begin
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401

pytestmark = pytest.mark.integration


def record(combat, target_id, cast_id='durable-cast'):
    return combat.grid_data[LEDGER_KEY]['casts'][cast_id]['targets'][target_id]


def ready(actor_id, target_id, match='any_movement'):
    return {'action_type': 'attack', 'trigger': 'target_moves', 'trigger_match': match,
        'actor_id': actor_id, 'target_id': target_id, 'condition_text': 'private saved declaration'}


async def reload(db, battle):
    for obj in battle[:3]:
        await db.refresh(obj)


@pytest.mark.parametrize('enemy_caster', [False, True])
@pytest.mark.parametrize('ending', ['concentration', 'duration', 'retry'])
async def test_return_records_one_unrolled_event_across_reload_and_reentry(
        client, db_session, fighter_battle, monkeypatch, enemy_caster, ending):
    session, hero, combat, headers = fighter_battle
    target_id, caster_id = (hero.id, 'target') if enemy_caster else ('target', hero.id)
    origin = deepcopy(combat.entity_positions[target_id])
    original_resources = deepcopy(hero.class_resources)
    await begin(db_session, fighter_battle, enemy_caster=enemy_caster)
    combat.turn_states = {caster_id: {'ready_action': ready(caster_id, target_id),
        'reaction_used': False, 'movement_used': 15, 'action_used': True}}
    combat.grid_data = {**combat.grid_data, f"{origin['x']}_{origin['y']}":
        {'terrain': 'hazard', 'damage_dice': '2d6', 'damage_type': 'fire', 'save_dc': 14, 'save_ability': 'dex'}}
    await db_session.commit()
    before = (hero.hp_current, deepcopy(hero.class_resources), deepcopy(combat.turn_states))

    def no_dice(*args, **kwargs):
        raise AssertionError('capturing a return must not roll damage or saves')
    monkeypatch.setattr('services.combat_hazard_service.roll_dice', no_dice)
    monkeypatch.setattr('services.combat_hazard_service.roll_saving_throw', no_dice)
    if ending == 'duration':
        combat.round_number = 11
        await advance_banishments(db_session, session=session, combat=combat)
    elif ending == 'retry':
        combat.entity_positions = {f'occupier-{x}-{y}': {'x': x, 'y': y}
            for y in range(12) for x in range(20)}
        await end_banishments_for_caster(db_session, session=session, combat=combat, caster_id=caster_id)
        await db_session.commit()
        await reload(db_session, fighter_battle)
        assert record(combat, target_id)['status'] == 'return_pending'
        assert 'return_event' not in record(combat, target_id)
        combat.entity_positions = {key: value for key, value in combat.entity_positions.items()
            if value != origin}
        # Restore the actual Ready source's occupied square; its location is unchanged.
        caster_position = {'x': 6, 'y': 5} if enemy_caster else {'x': 5, 'y': 5}
        combat.entity_positions = {key: value for key, value in combat.entity_positions.items()
            if value != caster_position} | {caster_id: caster_position}
        await retry_banishment_returns(db_session, session=session, combat=combat)
    else:
        await end_banishments_for_caster(db_session, session=session, combat=combat, caster_id=caster_id)
    await db_session.commit()
    await reload(db_session, fighter_battle)
    event = deepcopy(record(combat, target_id)['return_event'])
    assert event['id'] == return_event_id(combat.id, 'durable-cast', target_id)
    assert event['position'] == origin == combat.entity_positions[target_id]
    assert event['sequence'] == 1 and event['status'] == 'queued'
    assert event['timing'] == ('turn_start' if ending == 'duration' else 'command')
    if ending == 'duration' and not enemy_caster:
        assert event['ready_candidates'] == []  # The caster's new turn expires its held Ready.
    else:
        assert event['ready_candidates'][0]['actor_id'] == caster_id
        assert event['ready_candidates'][0]['ready_action'] == ready(caster_id, target_id)
    assert event['hazard']['damage_dice'] == '2d6' and event['hazard']['save_dc'] == 14
    assert not {'damage_roll', 'rolled_damage', 'save_result'} & event['hazard'].keys()
    assert hero.hp_current == before[0] and combat.turn_states == before[2]
    if not enemy_caster:
        from services.concentration_identity_service import public_class_resources, INSTANCE_KEY
        assert public_class_resources(hero) == public_class_resources({'class_resources': before[1]})
        # Ending the original cast changes its private instance tombstone, not
        # the player's paid resources; this has been required since E00-4c6.
        assert hero.concentration is None
        ended = hero.class_resources[INSTANCE_KEY]
        assert ended['id'] != before[1][INSTANCE_KEY]['id'] and ended['spell_name'] is None
        assert ended['ended_spell']['spell_identity']['spell_id'] == '5e_2014:spell:banishment'
    else:
        # Restore the pre-absence location, not the transient location=None
        # marker captured after begin(). All ordinary resources are preserved.
        assert hero.class_resources == {**original_resources, 'native_plane': 'material'}

    # Later grid/declaration changes must not replace the occurrence's facts.
    combat.grid_data = {key: value for key, value in combat.grid_data.items() if key.startswith('_')}
    combat.turn_states = {}
    await db_session.commit()
    for _ in range(2):
        assert await end_banishments_for_caster(db_session, session=session, combat=combat, caster_id=caster_id) == []
        assert await advance_banishments(db_session, session=session, combat=combat) == []
        assert await retry_banishment_returns(db_session, session=session, combat=combat) == []
        snapshot = await client.get(f'/game/combat/{session.id}', headers=headers)
        assert snapshot.status_code == 200, snapshot.text
        assert event['id'] not in snapshot.text and 'return_event' not in snapshot.text
        assert 'private saved declaration' not in snapshot.text
    await reload(db_session, fighter_battle)
    assert record(combat, target_id)['return_event'] == event


@pytest.mark.parametrize('committed', [False, True])
async def test_return_transaction_recovery_retains_identity_and_no_duplicate_event(
        db_session, fighter_battle, committed):
    session, hero, combat, _ = fighter_battle
    await begin(db_session, fighter_battle)
    combat.grid_data = {**combat.grid_data, '6_5': 'hazard'}
    await db_session.commit()
    await end_banishments_for_caster(db_session, session=session, combat=combat, caster_id=hero.id)
    event = deepcopy(record(combat, 'target')['return_event'])
    await db_session.flush()
    if committed:
        await db_session.commit()  # The persisted result is retained after a lost response.
    else:
        await db_session.rollback()
    await reload(db_session, fighter_battle)
    if not committed:
        assert record(combat, 'target')['status'] == 'active'
        assert 'return_event' not in record(combat, 'target')
        assert 'target' not in combat.entity_positions
    await end_banishments_for_caster(db_session, session=session, combat=combat, caster_id=hero.id)
    await db_session.commit()
    await reload(db_session, fighter_battle)
    assert record(combat, 'target')['return_event'] == event
    assert session.game_state['enemies'][0]['hp_current'] == 1000


async def test_departure_and_legacy_return_do_not_create_arrival_events(db_session, fighter_battle):
    session, hero, combat, _ = fighter_battle
    await begin(db_session, fighter_battle, native='astral')
    combat.round_number = 11
    await advance_banishments(db_session, session=session, combat=combat)
    assert record(combat, 'target')['status'] == 'departed'
    assert 'return_event' not in record(combat, 'target')

    # Old already-returned rows cannot retroactively produce damage.
    ledger = deepcopy(combat.grid_data[LEDGER_KEY])
    ledger['casts']['old'] = deepcopy(ledger['casts']['durable-cast'])
    ledger['casts']['old']['targets']['target'].update(status='returned', returned_position={'x': 6, 'y': 5})
    combat.grid_data = {**combat.grid_data, LEDGER_KEY: ledger, '6_5': 'hazard'}
    await db_session.commit()
    await retry_banishment_returns(db_session, session=session, combat=combat)
    await advance_banishments(db_session, session=session, combat=combat)
    assert 'return_event' not in record(combat, 'target', 'old')


async def test_multitarget_returns_reserve_distinct_cells_and_snapshot_after_all_placements(
        db_session, fighter_battle):
    session, hero, combat, _ = fighter_battle
    state = deepcopy(session.game_state)
    state['enemies'].append({**deepcopy(state['enemies'][0]), 'id': 'other', 'name': 'Other',
        'class_resources': {'native_plane': 'astral'}})
    session.game_state = state
    hero.concentration = 'Banishment'
    combat.entity_positions = {**combat.entity_positions, 'other': {'x': 6, 'y': 4}}
    await begin_banishment(db_session, session=session, combat=combat, caster_id=hero.id,
        target_ids=['target', 'other'], spell_level=5, cast_id='multi')
    combat.turn_states = {'other': {'ready_action': ready('other', 'target', 'enters_reach')}}
    combat.entity_positions = {**combat.entity_positions, 'occupier': {'x': 6, 'y': 5}}
    await end_banishments_for_caster(db_session, session=session, combat=combat, caster_id=hero.id)
    await db_session.commit()
    await reload(db_session, fighter_battle)
    first, second = [record(combat, key, 'multi')['return_event'] for key in ('target', 'other')]
    assert first['sequence'] == 1 and second['sequence'] == 2
    assert first['id'] != second['id'] and first['position'] != second['position']
    assert first['ready_candidates'][0]['actor_id'] == 'other'
    assert first['ready_candidates'][0]['actor_position'] == second['position']
    assert second['status'] == 'complete' and second['hazard'] is None
    assert combat.entity_positions['occupier'] == {'x': 6, 'y': 5}


@pytest.mark.parametrize('retry', [False, True])
async def test_real_ai_turn_return_captures_before_reset_but_excludes_expired_ready(
        client, db_session, fighter_battle, monkeypatch, retry):
    from uuid import uuid4
    from unittest.mock import AsyncMock
    session, hero, combat, headers = fighter_battle
    await begin(db_session, fighter_battle)
    # Hero's held Ready expires when the absent enemy skips to the hero's new turn.
    combat.turn_states = {hero.id: {'ready_action': ready(hero.id, 'target'), 'reaction_used': False}}
    if retry:
        combat.entity_positions = {f'occupier-{x}-{y}': {'x': x, 'y': y}
            for y in range(12) for x in range(20)}
        await end_banishments_for_caster(db_session, session=session, combat=combat, caster_id=hero.id)
        combat.entity_positions = {hero.id: {'x': 5, 'y': 5}}
    combat.round_number, combat.current_turn_index = 10, 1
    await db_session.commit()
    forbidden = AsyncMock(side_effect=AssertionError('absent actor cannot call a live model'))
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', forbidden)
    response = await client.post(f'/game/combat/{session.id}/ai-turn', headers=headers,
        json={'expected_turn_token': '10:1:target', 'request_id': str(uuid4())})
    assert response.status_code == 200, response.text
    await reload(db_session, fighter_battle)
    event = record(combat, 'target')['return_event']
    assert event['at_turn'] == {'round': 11, 'index': 0, 'actor_id': hero.id}
    assert event['timing'] == 'turn_start' and event['ready_candidates'] == []
    assert event['status'] == 'complete'
    assert 'ready_action' not in combat.turn_states[hero.id]
    assert 'target' in combat.entity_positions and not forbidden.called
    assert event['id'] not in response.text
