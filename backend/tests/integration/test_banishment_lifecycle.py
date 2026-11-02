"""B06a internal lifecycle persistence. Casting remains deliberately unsupported.

These are real DB/HTTP-read tests, not a claim that spell/turn hooks are wired.
"""
from copy import deepcopy
from uuid import uuid4

import pytest
from sqlalchemy.orm.attributes import flag_modified

from services.combat_banishment_service import (
    LEDGER_KEY, begin_banishment, end_banishments_for_caster, advance_banishments,
    finish_combat_banishments, retry_banishment_returns,
)
from services.dnd_rules import calc_derived
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def begin(db, battle, *, native='material', enemy_caster=False):
    session, hero, combat, _ = battle
    state = deepcopy(session.game_state)
    if enemy_caster:
        state['enemies'][0]['concentration'] = 'Banishment'
        hero.class_resources = {**hero.class_resources, 'native_plane': native}
        caster_id, target_id = 'target', hero.id
    else:
        hero.concentration = '驱逐术'
        state['enemies'][0]['class_resources'] = {'native_plane': native}
        caster_id, target_id = hero.id, 'target'
    session.game_state = state
    await db.commit()
    return await begin_banishment(db, session=session, combat=combat,
        caster_id=caster_id, target_ids=[target_id], spell_level=4, cast_id='durable-cast')


@pytest.mark.parametrize('enemy_caster', [False, True])
@pytest.mark.parametrize('native', ['material', 'astral'])
async def test_json_reload_and_return_preserve_hp_positions_and_planes(db_session, fighter_battle, native, enemy_caster):
    session, hero, combat, _ = fighter_battle
    original_hp = hero.hp_current
    original_positions = deepcopy(combat.entity_positions)
    await begin(db_session, fighter_battle, native=native, enemy_caster=enemy_caster)
    await db_session.commit()
    for obj in (session, hero, combat):
        await db_session.refresh(obj)
    target_id = hero.id if enemy_caster else 'target'
    assert target_id not in combat.entity_positions
    assert hero.hp_current == original_hp
    await end_banishments_for_caster(db_session, session=session, combat=combat,
        caster_id='target' if enemy_caster else hero.id)
    await db_session.commit()
    for obj in (session, hero, combat):
        await db_session.refresh(obj)
    assert combat.entity_positions == original_positions and hero.hp_current == original_hp
    resources = hero.class_resources if enemy_caster else session.game_state['enemies'][0]['class_resources']
    assert 'banishment' not in resources and 'current_plane' not in resources
    assert resources['native_plane'] == native
    assert combat.grid_data[LEDGER_KEY]['casts']['durable-cast']['targets'][target_id]['status'] == 'returned'


@pytest.mark.parametrize('ending', [False, True])
async def test_transaction_rollback_restores_every_affected_json_field(db_session, fighter_battle, ending):
    session, hero, combat, _ = fighter_battle
    await begin(db_session, fighter_battle, enemy_caster=True)
    if ending:
        await db_session.commit()
        before = (deepcopy(session.game_state), deepcopy(combat.grid_data), deepcopy(combat.entity_positions),
            deepcopy(hero.class_resources), list(hero.conditions))
        await end_banishments_for_caster(db_session, session=session, combat=combat, caster_id='target')
    await db_session.flush()
    await db_session.rollback()
    for obj in (session, hero, combat):
        await db_session.refresh(obj)
    if ending:
        assert (session.game_state, combat.grid_data, combat.entity_positions, hero.class_resources, hero.conditions) == before
    else:
        assert LEDGER_KEY not in combat.grid_data and hero.id in combat.entity_positions
        assert 'banishment' not in hero.class_resources and 'incapacitated' not in hero.conditions
        assert session.game_state['enemies'][0]['concentration'] == 'Banishment'


async def test_due_record_survives_get_without_advance_and_hides_private_ledger(client, db_session, fighter_battle):
    session, hero, combat, headers = fighter_battle
    await begin(db_session, fighter_battle, native='astral')
    combat.round_number = 11
    await db_session.commit()
    before = deepcopy(combat.grid_data)
    for _ in range(3):
        result = await client.get(f'/game/combat/{session.id}', headers=headers)
        assert result.status_code == 200, result.text
        assert LEDGER_KEY not in result.json()['grid_data']
        assert 'target' not in result.json()['entity_positions']
    await db_session.refresh(combat)
    assert combat.grid_data == before
    await advance_banishments(db_session, session=session, combat=combat)
    await db_session.commit()
    for obj in (combat, session, hero):
        await db_session.refresh(obj)
    target = session.game_state['enemies'][0]
    assert target['hp_current'] == 1000 and target['class_resources']['current_plane'] == 'astral'
    assert target['class_resources']['banishment']['status'] == 'departed' and hero.concentration is None
    assert await advance_banishments(db_session, session=session, combat=combat) == []


async def test_no_free_space_survives_reload_and_later_retries(db_session, fighter_battle):
    session, hero, combat, _ = fighter_battle
    await begin(db_session, fighter_battle, enemy_caster=True)
    combat.entity_positions = {f'occupier-{x}-{y}': {'x': x, 'y': y} for x in range(20) for y in range(12)}
    await end_banishments_for_caster(db_session, session=session, combat=combat, caster_id='target')
    assert not await finish_combat_banishments(db_session, session=session, combat=combat)
    await db_session.commit()
    for obj in (combat, session, hero):
        await db_session.refresh(obj)
    assert hero.class_resources['banishment']['status'] == 'return_pending'
    positions = deepcopy(combat.entity_positions)
    positions.pop('occupier-5-5')
    combat.entity_positions = positions
    flag_modified(combat, 'entity_positions')
    assert await retry_banishment_returns(db_session, session=session, combat=combat)
    await db_session.commit()
    for obj in (combat, session, hero):
        await db_session.refresh(obj)
    assert combat.entity_positions[hero.id] == {'x': 5, 'y': 5}
    assert 'banishment' not in hero.class_resources


@pytest.mark.parametrize('two_stage', [False, True])
async def test_c_public_admission_casts_and_replays_without_override(client, db_session, fighter_battle,
        two_stage, combat_server_dice):
    session, hero, combat, headers = fighter_battle
    hero.level, hero.subclass = 19, 'Eldritch Knight'
    hero.derived = calc_derived('Fighter', 19, hero.ability_scores, hero.subclass)
    hero.known_spells = hero.prepared_spells = ['驱逐术']
    hero.equipment = {**(hero.equipment or {}), 'gear': ['Component Pouch']}
    hero.spell_slots = {'4th': 1}
    await db_session.commit()
    combat_server_dice(d20=[1])
    url = f'/game/combat/{session.id}/'
    body = {'request_id': str(uuid4()), 'combat_id': combat.id,
            'expected_turn_token': f'1:0:{hero.id}', 'caster_id': hero.id, 'entity_id': hero.id,
            'spell_name': '驱逐术', 'spell_level': 4, 'target_id': 'target'}
    endpoint = 'spell-roll' if two_stage else 'spell'
    result = await client.post(url + endpoint, headers=headers, json=body)
    assert result.status_code == 200, result.text
    if two_stage:
        await db_session.refresh(hero)
        assert hero.spell_slots == {'4th': 1}
        body = {'pending_spell_id': result.json()['pending_spell_id']}
        endpoint = 'spell-confirm'
        result = await client.post(url + endpoint, headers=headers, json=body)
        assert result.status_code == 200, result.text
    replay = await client.post(url + endpoint, headers=headers, json=body)
    assert replay.status_code == 200 and replay.json() == result.json()
    for obj in (session, hero, combat):
        await db_session.refresh(obj)
    assert hero.spell_slots == {'4th': 0} and hero.concentration == '驱逐术'
    assert 'target' not in combat.entity_positions
    assert LEDGER_KEY in combat.grid_data and combat.turn_states[hero.id]['action_used']
