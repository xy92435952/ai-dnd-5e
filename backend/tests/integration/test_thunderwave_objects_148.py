"""Real author/create/GET boundaries around one transactional object displacement."""
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from models import CombatState, Module, Session
from services.game_combat_setup_service import init_combat
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_authored_module_import import auth, upload, upload_env  # noqa: F401
from tests.unit.test_firebolt_object import content
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_burning_hands_147_acceptance import burning_battle, dice_spy, refresh  # noqa: F401
from tests.integration.test_thunderwave_148_acceptance import thunder_battle, assert_public  # noqa: F401

pytestmark = pytest.mark.integration


async def test_author_displacement_rollback_commit_reentry_and_public_get(
        client, db_session, sample_user, sample_character, upload_env):
    from services.combat_thunderwave_object_service import prepare_thunderwave_object_targets, apply_thunderwave_object_push
    raw = content()
    raw['monsters'][0].update(hp=20, ac=12, cr='1/4')
    raw['gameplay_world']['entities']['crate']['object_combat'].update(
        secured=False, footprint={'width_ft': 4.0, 'depth_ft': 4.0})
    package = {'format': 'ai-dnd-5e.module', 'schema_version': 1, 'ruleset_id': 'dnd5e-2014',
        'name': 'Trusted Thunderwave objects', 'content': raw}
    uploaded = await upload(client, sample_user, json.dumps(package).encode())
    assert uploaded.status_code == 200, uploaded.text
    module = await db_session.get(Module, uploaded.json()['id'])
    response = await client.post('/game/sessions', headers=auth(sample_user), json={
        'module_id': module.id, 'player_character_id': sample_character.id, 'companion_ids': []})
    assert response.status_code == 200, response.text
    sid = response.json()['session_id']
    session = await db_session.get(Session, sid)
    await init_combat(session=session, initial_enemies=[{'monster_id': 'guard', 'name': 'Guard'}],
        characters=[sample_character], module=module, db=db_session)
    await db_session.commit()
    combat = await db_session.scalar(select(CombatState).where(CombatState.session_id == sid))
    area = {'kind': 'thunderwave', 'version': 3, 'center': {'x': 3, 'y': 1},
        'direction': {'x': 1, 'y': 0}, 'face_offset_ft': 0.0, 'include_origin': False}
    snapshot, = prepare_thunderwave_object_targets(session, combat, area_plan=area)
    plan = {'from': {'x': 5, 'y': 1}, 'to': {'x': 7, 'y': 1},
        'path': [{'x': 6, 'y': 1}, {'x': 7, 'y': 1}], 'distance_ft': 10,
        'requested_distance_ft': 10, 'blocked_by': None}
    original_enemies, original_turns = deepcopy(session.game_state['enemies']), deepcopy(combat.turn_states)
    apply_thunderwave_object_push(session, combat, snapshot, application_id='rollback', movement_plan=plan)
    await db_session.flush()
    await db_session.rollback()
    await db_session.refresh(session)
    await db_session.refresh(combat)
    profile = read_gameplay_state(session).world.entities['crate'].object_combat
    assert profile.battle_position is None and not profile.movement_applications and profile.hp_current == 18
    assert combat.grid_data['_object_bindings']['positions']['crate'] == plan['from']
    result = apply_thunderwave_object_push(session, combat, snapshot, application_id='committed', movement_plan=plan)
    await db_session.commit()
    await db_session.refresh(session)
    saved = deepcopy(session.game_state)
    assert apply_thunderwave_object_push(session, combat, snapshot, application_id='committed', movement_plan=plan) == result
    assert session.game_state == saved
    assert session.game_state['enemies'] == original_enemies and combat.turn_states == original_turns
    await db_session.refresh(sample_character)
    await db_session.refresh(module)
    await init_combat(session=session, initial_enemies=[{'monster_id': 'guard', 'name': 'Guard'}],
        characters=[sample_character], module=module, db=db_session)
    await db_session.commit()
    await db_session.refresh(sample_user)
    for url in (f'/game/sessions/{sid}', f'/game/combat/{sid}'):
        response = await client.get(url, headers=auth(sample_user))
        assert response.status_code == 200, response.text
        assert not any(key in response.text for key in ('movement_applications', 'battle_position', 'snapshot_fingerprint'))
        if '/combat/' in url:
            obj, = response.json()['objects']
            assert obj['position'] == plan['to'] and obj['hp_current'] == 18 and not obj['burning']
    profile = read_gameplay_state(session).world.entities['crate'].object_combat
    assert len(profile.movement_applications) == 1 and profile.battle_position.position == plan['to']


async def native_objects(db, battle, *, carried):
    from schemas.gameplay import WorldEntity
    from services.gameplay_domain import write_gameplay_state
    from services.combat_object_service import bind_authored_combat_objects
    session, caster, combat, headers, body, ward = battle
    session.game_state = {**session.game_state, 'location_graph': {'current_location_id': 'object-room'}}
    combat.entity_positions = {caster.id: {'x': 4, 'y': 5}, ward.id: {'x': 2, 'y': 5},
        'target': {'x': 6 if carried else 12, 'y': 5}, 'outside': {'x': 14, 'y': 5}}
    if carried:
        session.game_state = {**session.game_state, 'enemies': [
            {**enemy, 'source_monster_id': 'carrier-npc'} if enemy['id'] == 'target' else enemy
            for enemy in session.game_state['enemies']]}
    world = read_gameplay_state(session)
    world.world.entities['carrier-npc'] = WorldEntity(id='carrier-npc', kind='npc', name='Carrier', location_id='object-room')
    positions = {'crate': {'x': 6, 'y': 5}}
    profiles = {'crate': {'secured': False, 'footprint': {'width_ft': 4.0, 'depth_ft': 4.0}}}
    if not carried:
        positions.update(fixed={'x': 6, 'y': 4}, partial={'x': 7, 'y': 6}, unrelated={'x': 14, 'y': 1})
        profiles.update(fixed={'secured': True}, partial={'secured': False, 'footprint': {'width_ft': 4.0, 'depth_ft': 4.0}}, unrelated={})
    for identity, facts in profiles.items():
        world.world.entities[identity] = WorldEntity.model_validate({'id': identity, 'kind': 'object',
            'name': identity, 'location_id': 'object-room', 'object_combat': {
                'material': 'wood', 'ac': 15, 'hp_max': 30, 'hp_current': 30, 'flammable': True,
                'worn_or_carried': carried, 'carrier_entity_id': 'carrier-npc' if carried else None,
                'magical': True, 'thunder_response': 'immune', **facts}})
    write_gameplay_state(session, world)
    module = SimpleNamespace(file_type='json', parsed_content={'authored_schema_version': 1,
        'ruleset_id': 'dnd5e-2014', 'scenes': [{'id': 'object-room', 'combat_start': {
            'party': [combat.entity_positions[caster.id], combat.entity_positions[ward.id]],
            'enemies': {'target': [combat.entity_positions['target']], 'outside': [combat.entity_positions['outside']]},
            'objects': positions}}]})
    assert bind_authored_combat_objects(session, combat, module, authored_positions=True)
    await db.commit()
    return session, caster, combat, headers, body, ward


async def test_native_pure_objects_move_without_damage_rolls_and_replay_once(client,
        db_session, thunder_battle, monkeypatch):
    session, caster, combat, headers, body, ward = await native_objects(db_session, thunder_battle, carried=False)
    rolls = dice_spy(monkeypatch)
    url = f'/game/combat/{session.id}'
    prepared = await client.post(url+'/spell-roll', headers=headers, json=body)
    assert prepared.status_code == 200, prepared.text
    command = {'pending_spell_id': prepared.json()['pending_spell_id']}
    response = await client.post(url+'/spell-confirm', headers=headers, json=command)
    assert response.status_code == 200, response.text
    result = response.json()
    assert_public(result)
    assert result['target_results'] == [] and result['damage'] == 0 and rolls.call_count == 0
    obj, = result['dice_result']['dice']['object_results']
    assert obj['id'] == 'crate' and obj['distance_ft'] == 10 and obj['to'] == {'x': 8, 'y': 5}
    assert not {'damage', 'save', 'attack'} & obj.keys()
    await refresh(db_session, session, caster, ward, combat)
    profile = read_gameplay_state(session).world.entities['crate'].object_combat
    assert profile.hp_current == 30 and not profile.burning and len(profile.movement_applications) == 1
    assert caster.spell_slots == {'1st': 2, '2nd': 2} and caster.hp_current == ward.hp_current == 100
    saved = deepcopy((session.game_state, combat.grid_data, combat.turn_states, caster.spell_slots))
    replay = await client.post(url+'/spell-confirm', headers=headers, json=command)
    assert replay.status_code == 200 and replay.json() == result, replay.text
    await refresh(db_session, session, caster, combat)
    assert saved == (session.game_state, combat.grid_data, combat.turn_states, caster.spell_slots)
    for path in (url, f'/game/sessions/{session.id}'):
        public = await client.get(path, headers=headers)
        assert public.status_code == 200, public.text
        assert_public(public.json())
    assert rolls.call_count == 0


async def test_native_carrier_push_detaches_original_object_before_creature_and_keeps_collision(client,
        db_session, thunder_battle, combat_server_dice, monkeypatch):
    session, caster, combat, headers, body, _ = await native_objects(db_session, thunder_battle, carried=True)
    combat_server_dice(d20=[1], damage=[3])
    rolls = dice_spy(monkeypatch)
    url = f'/game/combat/{session.id}'
    response = await client.post(url+'/spell', headers=headers, json=body)
    assert response.status_code == 200, response.text
    result = response.json()
    assert_public(result)
    creature, = result['target_results']
    assert creature['target_id'] == 'target' and creature['damage'] == 6
    assert creature['position'] == {'x': 8, 'y': 5}
    obj, = result['dice_result']['dice']['object_results']
    assert obj['from'] == {'x': 6, 'y': 5} and obj['to'] == {'x': 7, 'y': 5}
    assert obj['distance_ft'] == 5 and obj['blocked_by'] == 'occupied'
    await refresh(db_session, session, caster, combat)
    profile = read_gameplay_state(session).world.entities['crate'].object_combat
    assert profile.hp_current == 30 and profile.carrier_entity_id is None and not profile.worn_or_carried
    assert len(profile.movement_applications) == 1 and profile.battle_position.position == obj['to']
    assert [call.args for call in rolls.call_args_list].count((1, 20)) == 1
    assert [call.args for call in rolls.call_args_list].count((1, 8)) == 2
    count = rolls.call_count
    replay = await client.post(url+'/spell', headers=headers, json=body)
    assert replay.status_code == 200 and replay.json() == result, replay.text
    assert rolls.call_count == count
