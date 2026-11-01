"""A saved Banishment must not borrow the lifetime of a later same-name cast.

Stale-ledger cases deliberately simulate an interrupted historical cleanup;
normal HTTP casting still goes through the existing cleanup/payment path.
"""
from copy import deepcopy

import pytest
from fastapi import HTTPException
from sqlalchemy.orm.attributes import flag_modified

from services.combat_banishment_service import (
    LEDGER_KEY, advance_banishments, begin_banishment, end_banishments_for_caster,
)
from services.concentration_identity_service import INSTANCE_KEY, record_concentration_transition
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def setup(db, battle, *, enemy_caster=False):
    session, hero, combat, _ = battle
    enemies = deepcopy(session.game_state['enemies'])
    caster = enemies[0] if enemy_caster else hero
    if enemy_caster:
        caster['concentration'] = 'Banishment'
        hero.class_resources = {**hero.class_resources, 'native_plane': 'astral'}
    else:
        hero.concentration = 'Banishment'
        enemies[0]['class_resources'] = {'native_plane': 'astral'}
    record_concentration_transition(caster, 'Banishment')
    session.game_state = {**session.game_state, 'enemies': enemies}
    flag_modified(session, 'game_state')
    source, target = ('target', hero.id) if enemy_caster else (hero.id, 'target')
    await begin_banishment(db, session=session, combat=combat, caster_id=source,
        target_ids=[target], spell_level=4, cast_id='original-cast')
    await db.commit()
    return source, target


def current_caster(session, hero, enemy_caster):
    return session.game_state['enemies'][0] if enemy_caster else hero


def identity(actor):
    resources = actor.get('class_resources', {}) if isinstance(actor, dict) else actor.class_resources
    return deepcopy(resources[INSTANCE_KEY])


@pytest.mark.parametrize('enemy_caster', [False, True])
@pytest.mark.parametrize('due', [False, True])
async def test_later_same_name_cast_cannot_mature_old_target_or_be_ended(
        db_session, fighter_battle, enemy_caster, due):
    session, hero, combat, _ = fighter_battle
    source, target = await setup(db_session, fighter_battle, enemy_caster=enemy_caster)
    caster = current_caster(session, hero, enemy_caster)
    old = identity(caster)
    record_concentration_transition(caster, 'Banishment')
    newer = identity(caster)
    assert newer['id'] != old['id']
    if enemy_caster:
        flag_modified(session, 'game_state')
    combat.round_number = 11 if due else 1
    await db_session.commit()
    await advance_banishments(db_session, session=session, combat=combat)
    await db_session.commit()
    for obj in (session, hero, combat):
        await db_session.refresh(obj)
    record = combat.grid_data[LEDGER_KEY]['casts']['original-cast']['targets'][target]
    assert record['status'] == 'returned'
    assert record['full_duration'] is False and record['ended_reason'] == 'concentration_lost'
    assert target in combat.entity_positions
    assert identity(current_caster(session, hero, enemy_caster)) == newer
    assert await advance_banishments(db_session, session=session, combat=combat) == []


@pytest.mark.parametrize('enemy_caster', [False, True])
async def test_old_save_adopts_once_on_command_and_read_does_not_mutate(
        client, db_session, fighter_battle, enemy_caster):
    session, hero, combat, headers = fighter_battle
    source, target = await setup(db_session, fighter_battle, enemy_caster=enemy_caster)
    ledger = deepcopy(combat.grid_data)
    ledger[LEDGER_KEY]['casts']['original-cast'].pop('concentration_instance_id', None)
    combat.grid_data = ledger
    flag_modified(combat, 'grid_data')
    await db_session.commit()
    before = deepcopy(combat.grid_data)
    response = await client.get(f'/game/combat/{session.id}', headers=headers)
    assert response.status_code == 200, response.text
    assert 'concentration_instance_id' not in response.text
    await db_session.refresh(combat)
    assert combat.grid_data == before
    assert await advance_banishments(db_session, session=session, combat=combat) == []
    await db_session.commit()
    for obj in (session, hero, combat):
        await db_session.refresh(obj)
    pinned = combat.grid_data[LEDGER_KEY]['casts']['original-cast']['concentration_instance_id']
    assert pinned == identity(current_caster(session, hero, enemy_caster))['id']
    await advance_banishments(db_session, session=session, combat=combat)
    assert combat.grid_data[LEDGER_KEY]['casts']['original-cast']['concentration_instance_id'] == pinned
    record_concentration_transition(current_caster(session, hero, enemy_caster), 'Banishment')
    if enemy_caster:
        flag_modified(session, 'game_state')
    await advance_banishments(db_session, session=session, combat=combat)
    assert combat.grid_data[LEDGER_KEY]['casts']['original-cast']['targets'][target]['status'] == 'returned'


@pytest.mark.parametrize('ending', [False, True])
async def test_identity_adoption_and_end_roll_back_with_original_transaction(
        db_session, fighter_battle, ending):
    session, hero, combat, _ = fighter_battle
    source, _ = await setup(db_session, fighter_battle)
    ledger = deepcopy(combat.grid_data)
    ledger[LEDGER_KEY]['casts']['original-cast'].pop('concentration_instance_id', None)
    combat.grid_data = ledger
    resources = deepcopy(hero.class_resources)
    resources.pop(INSTANCE_KEY)
    hero.class_resources = resources
    await db_session.commit()
    before = deepcopy((session.game_state, combat.grid_data, combat.entity_positions,
        hero.class_resources, hero.concentration))
    if ending:
        await end_banishments_for_caster(db_session, session=session, combat=combat, caster_id=source)
    else:
        await advance_banishments(db_session, session=session, combat=combat)
        assert combat.grid_data[LEDGER_KEY]['casts']['original-cast']['concentration_instance_id']
    await db_session.flush()
    await db_session.rollback()
    for obj in (session, hero, combat):
        await db_session.refresh(obj)
    assert (session.game_state, combat.grid_data, combat.entity_positions,
        hero.class_resources, hero.concentration) == before


@pytest.mark.parametrize('two_stage', [False, True])
async def test_paid_http_cast_pins_private_identity_and_original_replay_keeps_it(
        client, db_session, fighter_battle, monkeypatch, combat_server_dice, two_stage):
    from tests.integration.test_banishment_cast import setup as setup_http
    session, hero, combat, headers = fighter_battle
    url, body = await setup_http(db_session, fighter_battle, monkeypatch)
    combat_server_dice(d20=[1])
    if two_stage:
        proposal = await client.post(url + '/spell-roll', headers=headers, json=body)
        assert proposal.status_code == 200, proposal.text
        body = {'pending_spell_id': proposal.json()['pending_spell_id']}
    endpoint = '/spell-confirm' if two_stage else '/spell'
    response = await client.post(url + endpoint, headers=headers, json=body)
    assert response.status_code == 200, response.text
    for obj in (session, hero, combat):
        await db_session.refresh(obj)
    cast = next(iter(combat.grid_data[LEDGER_KEY]['casts'].values()))
    assert cast['concentration_instance_id'] == identity(hero)['id']
    assert hero.spell_slots['4th'] == 1
    before = deepcopy((combat.grid_data, hero.class_resources, hero.spell_slots))
    assert (await client.post(url + endpoint, headers=headers, json=body)).json() == response.json()
    snapshot = await client.get(url, headers=headers)
    assert 'concentration_instance_id' not in snapshot.text
    assert identity(hero)['id'] not in snapshot.text
    assert 'concentration_instance_id' not in response.text
    for obj in (hero, combat):
        await db_session.refresh(obj)
    assert (combat.grid_data, hero.class_resources, hero.spell_slots) == before


@pytest.mark.parametrize('invalid', ['', None, 3, {}])
async def test_corrupt_binding_does_not_silently_adopt_or_remove_target(
        db_session, fighter_battle, invalid):
    session, hero, combat, _ = fighter_battle
    await setup(db_session, fighter_battle)
    ledger = deepcopy(combat.grid_data)
    ledger[LEDGER_KEY]['casts']['original-cast']['concentration_instance_id'] = invalid
    combat.grid_data = ledger
    await db_session.commit()
    before = deepcopy((session.game_state, combat.grid_data, combat.entity_positions, hero.class_resources))
    with pytest.raises(HTTPException) as error:
        await advance_banishments(db_session, session=session, combat=combat)
    assert error.value.status_code == 409
    assert (session.game_state, combat.grid_data, combat.entity_positions, hero.class_resources) == before


@pytest.mark.parametrize('reason', ['combat_end', 'concentration_lost'])
async def test_explicit_old_cleanup_preserves_new_same_name_concentration(
        db_session, fighter_battle, reason):
    session, hero, combat, _ = fighter_battle
    source, target = await setup(db_session, fighter_battle)
    record_concentration_transition(hero, 'Banishment')
    newer = identity(hero)
    combat.round_number = 11
    await end_banishments_for_caster(db_session, session=session, combat=combat,
        caster_id=source, reason=reason)
    record = combat.grid_data[LEDGER_KEY]['casts']['original-cast']['targets'][target]
    assert record['status'] == 'returned' and record['full_duration'] is False
    assert identity(hero) == newer and hero.concentration == 'Banishment'


async def test_lost_private_identity_cannot_be_replaced_by_same_name_on_read_or_tick(
        client, db_session, fighter_battle):
    session, hero, combat, headers = fighter_battle
    await setup(db_session, fighter_battle)
    hero.class_resources = {k: v for k, v in hero.class_resources.items() if k != INSTANCE_KEY}
    combat.round_number = 11
    await db_session.commit()
    assert (await client.get(f'/game/combat/{session.id}', headers=headers)).status_code == 200
    await db_session.refresh(hero)
    assert INSTANCE_KEY not in hero.class_resources
    await advance_banishments(db_session, session=session, combat=combat)
    record = combat.grid_data[LEDGER_KEY]['casts']['original-cast']['targets']['target']
    assert record['status'] == 'returned' and record['full_duration'] is False
    assert INSTANCE_KEY not in hero.class_resources


async def test_late_original_internal_receipt_cannot_rebind_a_new_cast_or_resurrect_target(
        db_session, fighter_battle):
    session, hero, combat, _ = fighter_battle
    source, target = await setup(db_session, fighter_battle)
    await end_banishments_for_caster(db_session, session=session, combat=combat, caster_id=source)
    hero.concentration = 'Banishment'
    record_concentration_transition(hero, 'Banishment')
    newer = identity(hero)
    await begin_banishment(db_session, session=session, combat=combat, caster_id=source,
        target_ids=[target], spell_level=4, cast_id='next-cast')
    before = deepcopy((combat.grid_data, combat.entity_positions, hero.class_resources))
    replay = await begin_banishment(db_session, session=session, combat=combat, caster_id=source,
        target_ids=[target], spell_level=4, cast_id='original-cast')
    assert replay['targets'][0]['status'] == 'returned'
    assert (combat.grid_data, combat.entity_positions, hero.class_resources) == before
    assert combat.grid_data[LEDGER_KEY]['casts']['next-cast']['concentration_instance_id'] == newer['id']


async def test_invalid_target_cannot_create_legacy_concentration_binding(db_session, fighter_battle):
    session, hero, combat, _ = fighter_battle
    hero.concentration = 'Banishment'
    hero.class_resources = {k: v for k, v in hero.class_resources.items() if k != INSTANCE_KEY}
    before = deepcopy((session.game_state, combat.grid_data, hero.class_resources))
    with pytest.raises(HTTPException):
        await begin_banishment(db_session, session=session, combat=combat, caster_id=hero.id,
            target_ids=['missing'], spell_level=4, cast_id='invalid-cast')
    assert (session.game_state, combat.grid_data, hero.class_resources) == before


@pytest.mark.parametrize('empty_board', [False, True])
async def test_stale_source_cannot_mature_during_later_placement_retry(
        db_session, fighter_battle, empty_board):
    from services.combat_banishment_service import retry_banishment_returns
    session, hero, combat, _ = fighter_battle
    await setup(db_session, fighter_battle)
    record_concentration_transition(hero, 'Banishment')
    newer = identity(hero)
    if not empty_board:
        combat.entity_positions = {f'occupant-{x}-{y}': {'x': x, 'y': y}
            for x in range(20) for y in range(12)}
    combat.round_number = 11
    await advance_banishments(db_session, session=session, combat=combat)
    record = combat.grid_data[LEDGER_KEY]['casts']['original-cast']['targets']['target']
    assert record['status'] == ('returned' if empty_board else 'return_pending')
    assert record['full_duration'] is False
    await db_session.commit()
    await db_session.refresh(combat)
    if not empty_board:
        positions = deepcopy(combat.entity_positions)
        positions.pop('occupant-6-5')
        combat.entity_positions = positions
        combat.round_number = 50
        assert await retry_banishment_returns(db_session, session=session, combat=combat)
        assert combat.entity_positions['target'] == {'x': 6, 'y': 5}
    assert identity(hero) == newer
    assert combat.grid_data[LEDGER_KEY]['casts']['original-cast']['targets']['target']['status'] == 'returned'
