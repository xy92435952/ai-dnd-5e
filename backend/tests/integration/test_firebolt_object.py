"""Author HTTP import, actual encounter binding, and one world damage ledger."""
import json
from copy import deepcopy

import pytest
from sqlalchemy import select

from models import CombatState, Module, Session
from services.authored_module_service import authored_rag_chunks
from services.combat_object_service import (
    apply_fire_bolt_object_damage, object_target, prepare_fire_bolt_object, public_combat_objects,
)
from services.game_combat_setup_service import init_combat
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_authored_module_import import auth, upload, upload_env  # noqa: F401
from tests.unit.test_firebolt_object import content

pytestmark = pytest.mark.integration


async def imported_scene(client, db, user, character):
    raw = content()
    raw['monsters'][0].update({'hp': 20, 'ac': 12, 'cr': '1/4'})
    hidden = deepcopy(raw['gameplay_world']['entities']['crate'])
    hidden.update(id='secret-cache', name='Secret cache', visibility={'scope': 'dm'})
    raw['gameplay_world']['entities']['secret-cache'] = hidden
    raw['scenes'][0]['combat_start']['objects']['secret-cache'] = {'x': 6, 'y': 1}
    package = {'format': 'ai-dnd-5e.module', 'schema_version': 1, 'ruleset_id': 'dnd5e-2014',
        'name': 'Fire Bolt trusted objects', 'content': raw}
    response = await upload(client, user, json.dumps(package).encode())
    assert response.status_code == 200, response.text
    module = await db.get(Module, response.json()['id'])
    created = await client.post('/game/sessions', headers=auth(user), json={
        'module_id': module.id, 'player_character_id': character.id, 'companion_ids': []})
    assert created.status_code == 200, created.text
    session = await db.get(Session, created.json()['session_id'])
    await init_combat(session=session, initial_enemies=[{'monster_id': 'guard', 'name': 'Guard'}],
        characters=[character], module=module, db=db)
    await db.commit()
    combat = await db.scalar(select(CombatState).where(CombatState.session_id == session.id))
    return session, combat, module


async def test_author_http_import_binds_objects_only_to_private_map_and_one_world_ledger(
        client, db_session, sample_user, sample_character, upload_env):
    session, combat, module = await imported_scene(client, db_session, sample_user, sample_character)
    assert set(combat.grid_data['_object_bindings']['object_ids']) == {'crate', 'secret-cache'}
    assert set(combat.entity_positions) == {sample_character.id, session.game_state['enemies'][0]['id']}
    assert {row['character_id'] for row in combat.turn_order} == set(combat.entity_positions)
    assert [row['id'] for row in public_combat_objects(session, combat)] == ['crate']
    assert object_target(session, combat, sample_character, 'crate')['position'] == {'x': 5, 'y': 1}
    assert 'object_combat' not in str(authored_rag_chunks(module.parsed_content))
    assert 'secret-cache' not in str(authored_rag_chunks(module.parsed_content))
    snap = await client.get(f'/game/sessions/{session.id}', headers=auth(sample_user))
    assert snap.status_code == 200
    assert 'object_combat' not in snap.text and 'secret-cache' not in snap.text
    plan = prepare_fire_bolt_object(session, combat, sample_character, 'crate')
    result = apply_fire_bolt_object_damage(session, combat, plan, damage=8, hit=True, hit_id='saved-fire-hit')
    await db_session.commit()
    await db_session.refresh(session)
    assert read_gameplay_state(session).world.entities['crate'].object_combat.hp_current == 10
    frozen = deepcopy(session.game_state)
    assert apply_fire_bolt_object_damage(session, combat, plan, damage=8, hit=True, hit_id='saved-fire-hit') == result
    assert session.game_state == frozen
    assert module.parsed_content['gameplay_world']['entities']['crate']['object_combat']['hp_current'] == 18


async def test_outer_transaction_rollback_removes_both_damage_and_ignition_receipt(
        client, db_session, sample_user, sample_character, upload_env):
    session, combat, module = await imported_scene(client, db_session, sample_user, sample_character)
    plan = prepare_fire_bolt_object(session, combat, sample_character, 'crate')
    frozen = deepcopy(session.game_state)
    with pytest.raises(RuntimeError, match='outer command failed'):
        async with db_session.begin_nested():
            apply_fire_bolt_object_damage(session, combat, plan, damage=18, hit=True, hit_id='rollback-hit')
            await db_session.flush()
            raise RuntimeError('outer command failed')
    await db_session.refresh(session)
    assert session.game_state == frozen
    result = apply_fire_bolt_object_damage(session, combat, plan, damage=18, hit=True, hit_id='rollback-hit')
    await db_session.commit()
    assert result['hp_current'] == 0 and result['ignited'] is True and result['destroyed'] is True
    await db_session.refresh(session)
    assert len(read_gameplay_state(session).world.entities['crate'].object_combat.applications) == 1


async def test_nonauthor_and_mismatched_encounter_never_infer_object_battle_coordinates(
        db_session, sample_session, sample_module, sample_character):
    from services.world_state_service import initialize_module_world
    raw = content()
    raw['authored_schema_version'] = 1
    raw['ruleset_id'] = 'dnd5e-2014'
    sample_module.file_type = 'json'
    sample_module.parsed_content = raw
    sample_session.game_state = {'location_graph': {'current_location_id': 'room'}}
    initialize_module_world(sample_session, raw, authored_physical=True)
    await init_combat(session=sample_session, initial_enemies=[{'name': 'Different monster', 'hp': 10}],
        characters=[sample_character], module=sample_module, db=db_session)
    combat = await db_session.scalar(select(CombatState).where(CombatState.session_id == sample_session.id))
    assert '_object_bindings' not in combat.grid_data
    assert public_combat_objects(sample_session, combat) == []
    assert read_gameplay_state(sample_session).world.entities['crate'].object_combat.hp_current == 18
