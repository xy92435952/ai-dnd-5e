"""Real Mending execution across physical owners, world objects and constructs."""
from copy import deepcopy
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from models import Character, GameLog
from schemas.gameplay import WorldEntity, WorldPatch
from schemas.physical_damage import PhysicalScene
from services.gameplay_domain import read_gameplay_state, write_gameplay_state, public_gameplay_state
from services.mending_service import start_mending
from services.world_state_service import apply_world_patch, current_location_id
from services.weapon_bond_service import plane_of
from services.inventory_trade_service import transfer_item
from tests.integration.test_mending_executor import equip, start_request, begin, record, request, command, world_tick
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401

pytestmark = pytest.mark.integration


def scene(s, c, positions):
    state = read_gameplay_state(s)
    state.world.physical_scene = PhysicalScene.model_validate({'scene': s.current_scene,
        'location_id': current_location_id(s), 'plane': plane_of(c, s),
        'positions': {str(c.id): {'x': 5, 'y': 5}, **positions}})
    write_gameplay_state(s, state)


def world_target(s, c, kind='object'):
    equip(c)
    item = deepcopy(c.equipment['gear'].pop())
    state = read_gameplay_state(s)
    state.world.entities['physical-1'] = WorldEntity(id='physical-1', kind=kind,
        name='Broken statue' if kind == 'object' else 'Construct', location_id=current_location_id(s),
        state={'creature_type': 'construct', 'hp_current': 3, 'magic_lost': True}, physical_damage=item['physical_damage'])
    write_gameplay_state(s, state)
    scene(s, c, {'physical-1': {'x': 6, 'y': 5}})
    return {'kind': 'world', 'entity_id': 'physical-1', 'break_id': 'split'}


async def complete(db, s, c, req, combat=None):
    from services.long_casting_clock_service import advance_combat_clock
    from services.combat_turn_state_service import save_turn_state
    for _ in range(9):
        if combat:
            previous = combat.round_number
            combat.round_number += 1
            await advance_combat_clock(db, s, combat, previous_round=previous)
            save_turn_state(combat, c.id, {'action_used': False, 'attacks_made': 0})
        result = await command(db, s, request(s, c, record(s, req), combat))
    return result


async def companion(db, s, c):
    peer = Character(id=str(uuid4()), session_id=s.id, name='Other holder', race='Human',
        char_class='Fighter', level=1, hp_current=12, is_player=False,
        ability_scores=deepcopy(c.ability_scores), derived=deepcopy(c.derived), equipment={})
    db.add(peer)
    await db.flush()
    return peer


def transfer(c, peer):
    moved = transfer_item(c.equipment, peer.equipment, item_name='Broken magic key', item_category='gear')
    c.equipment, peer.equipment = moved['source_equipment'], moved['target_equipment']


@pytest.mark.parametrize('kind', ['object', 'npc'])
async def test_world_repairs_persist_without_healing_or_narrative_erasure(db_session, sample_session, sample_character, kind):
    db, s, c = db_session, sample_session, sample_character
    target = world_target(s, c, kind)
    await db.commit()
    req = start_request(s, c, target=target)
    await begin(db, s, req)
    result = await complete(db, s, c, req)
    assert result['phase'] == 'completed' and result['result']['entity_id'] == target['entity_id']
    await db.refresh(s)
    entity = read_gameplay_state(s).world.entities['physical-1']
    assert entity.physical_damage.breaks[0].repaired and not entity.physical_damage.breaks[1].repaired
    assert entity.state['hp_current'] == 3 and entity.state['magic_lost']
    # A real serialized event/narrative patch retains the authoritative repair.
    patch = WorldPatch.model_validate(WorldPatch(entities=[WorldEntity(id=entity.id, kind=kind,
        name=entity.name, state={'mood': 'still'})]).model_dump())
    apply_world_patch(s, patch, source_action_id='after-repair')
    await db.commit()
    await db.refresh(s)
    assert read_gameplay_state(s).world.entities[entity.id].physical_damage.breaks[0].repaired
    public = public_gameplay_state(s, viewer_character_id=c.id)
    assert 'physical_damage' not in str(public) and 'physical_scene' not in str(public)
    assert (await begin(db, s, req))['result'] == result['result'] and world_tick(s) == 10
    logs = (await db.scalars(select(GameLog).where(GameLog.session_id == s.id))).all()
    repair_logs = [log for log in logs if (log.dice_result or {}).get('type') == 'mending']
    assert len(repair_logs) == 1
    assert repair_logs[0].visibility == {'scope': 'characters', 'character_ids': [c.id]}


@pytest.mark.parametrize('invalid', ['missing_geometry', 'far', 'height', 'wall', 'corner', 'stale_scene',
    'stale_location', 'stale_plane', 'hidden', 'private_other', 'location', 'plane', 'away', 'inaccessible', 'not_construct'])
async def test_world_start_rejects_without_spending_or_leaking_hidden_data(db_session, sample_session, sample_character, invalid):
    db, s, c = db_session, sample_session, sample_character
    target = world_target(s, c, 'npc')
    state = read_gameplay_state(s)
    entity, geometry = state.world.entities['physical-1'], state.world.physical_scene
    if invalid == 'missing_geometry': geometry.positions.pop(c.id)
    if invalid == 'far': geometry.positions['physical-1'].x = 7
    if invalid == 'height': geometry.positions['physical-1'].z = 5.1
    if invalid == 'wall': geometry.grid_data['6_5'] = 'wall'
    if invalid == 'corner':
        geometry.positions['physical-1'].y = 6
        geometry.grid_data = {'6_5': 'wall', '5_6': 'total_cover'}
    if invalid == 'stale_scene': geometry.scene = 'old scene'
    if invalid == 'stale_location': geometry.location_id = 'old room'
    if invalid == 'stale_plane': geometry.plane = 'ethereal'
    if invalid == 'hidden': entity.visibility.scope = 'dm'
    if invalid == 'private_other':
        entity.visibility.scope, entity.visibility.character_ids = 'characters', ['another-character']
    if invalid == 'location': entity.location_id = 'other-room'
    if invalid == 'plane': entity.state['current_plane'] = 'ethereal'
    if invalid == 'away': entity.state['banishment_status'] = 'return_pending'
    if invalid == 'inaccessible': entity.state['inaccessible'] = True
    if invalid == 'not_construct': entity.state['creature_type'] = 'humanoid'
    entity.name = 'secret name'
    write_gameplay_state(s, state)
    await db.commit()
    before = deepcopy((s.game_state, c.equipment, c.concentration, c.spell_slots))
    with pytest.raises(HTTPException) as exc:
        await start_mending(db, s, start_request(s, c, target=target), user_id=s.user_id)
    assert 'secret name' not in str(exc.value.detail)
    await db.commit()
    assert (s.game_state, c.equipment, c.concentration, c.spell_slots) == before


@pytest.mark.parametrize('returns', [False, True])
async def test_target_may_move_away_during_cast_but_must_be_touchable_at_finish(db_session, sample_session, sample_character, returns):
    db, s, c = db_session, sample_session, sample_character
    target = world_target(s, c)
    await db.commit()
    req = start_request(s, c, target=target)
    await begin(db, s, req)
    state = read_gameplay_state(s)
    state.world.physical_scene.positions['physical-1'].x = 15
    write_gameplay_state(s, state)
    for _ in range(8):
        assert (await command(db, s, request(s, c, record(s, req))))['phase'] == 'casting'
    if returns:
        state = read_gameplay_state(s)
        state.world.physical_scene.positions['physical-1'].x = 6
        write_gameplay_state(s, state)
    final_req = request(s, c, record(s, req))
    result = await command(db, s, final_req)
    assert result['phase'] == ('completed' if returns else 'interrupted')
    assert world_tick(s) == 10 and c.concentration is None
    assert read_gameplay_state(s).world.entities['physical-1'].physical_damage.breaks[0].repaired == returns
    assert await command(db, s, final_req) == result


@pytest.mark.parametrize('version', [1, 2])
async def test_transfer_tracks_same_item_and_old_requests_remain_compatible(db_session, sample_session, sample_character, version):
    db, s, c = db_session, sample_session, sample_character
    equip(c)
    c.equipment['gear'][1]['exposed'] = True
    peer = await companion(db, s, c)
    scene(s, c, {peer.id: {'x': 6, 'y': 5}})
    await db.commit()
    req = start_request(s, c)
    assert req.model_dump()['target'] == {'item_id': 'key-1', 'break_id': 'split'}
    await begin(db, s, req)
    state = read_gameplay_state(s)
    state.adjudication.long_castings[req.request_id].execution.version = version
    state.adjudication.long_castings[req.request_id].execution.learning_source = None
    write_gameplay_state(s, state)
    transfer(c, peer)
    await db.commit()
    assert (await begin(db, s, req))['phase'] == 'casting'
    result = await complete(db, s, c, req)
    await db.refresh(c)
    await db.refresh(peer)
    assert result['phase'] == 'completed' and len(c.equipment['gear']) == 1
    item = peer.equipment['gear'][0]
    assert item['physical_damage']['breaks'][0]['repaired'] and item['charges'] == 0 and item['magic_lost']


@pytest.mark.parametrize('holder', ['party', 'enemy', 'ground'])
@pytest.mark.parametrize('invalid', [False, True])
async def test_external_item_start_and_completion_use_current_real_location(db_session, sample_session, sample_character, holder, invalid):
    db, s, c = db_session, sample_session, sample_character
    equip(c)
    item = deepcopy(c.equipment['gear'].pop())
    item['exposed'] = True
    owner_id = 'holder-1'
    peer = None
    if holder == 'party':
        peer = await companion(db, s, c)
        peer.equipment = {'gear': [item]}
        owner_id = peer.id
    elif holder == 'enemy':
        s.game_state = {**s.game_state, 'enemies': [{'id': owner_id, 'name': 'Holder', 'hp_current': 9,
            'equipment': {'gear': [item]}, 'conditions': []}]}
    else:
        s.game_state = {**s.game_state, 'ground_items': [{'id': owner_id, 'status': 'available', 'holder': 'ground',
            'item': item, 'category': 'gear', 'plane': plane_of(c, s), 'location_id': current_location_id(s)}]}
    scene(s, c, {owner_id: {'x': 15 if invalid else 6, 'y': 5}})
    await db.commit()
    req = start_request(s, c)
    if invalid:
        with pytest.raises(HTTPException): await begin(db, s, req)
        assert world_tick(s) == 0
        return
    await begin(db, s, req)
    result = await complete(db, s, c, req)
    assert result['phase'] == 'completed'
    await db.refresh(s)
    if peer:
        await db.refresh(peer)
        item = peer.equipment['gear'][0]
    elif holder == 'enemy': item = s.game_state['enemies'][0]['equipment']['gear'][0]
    else: item = s.game_state['ground_items'][0]['item']
    assert item['physical_damage']['breaks'][0]['repaired']


@pytest.mark.parametrize('pool', ['ground_items', 'world_weapon_locations', 'thrown_weapon_recovery_pool'])
async def test_duplicate_real_item_anywhere_rejects_before_start(db_session, sample_session, sample_character, pool):
    db, s, c = db_session, sample_session, sample_character
    equip(c)
    entries = [{'status': 'available', 'item': deepcopy(c.equipment['gear'][1])}]
    s.game_state = {**s.game_state, pool: {'items': entries} if pool == 'thrown_weapon_recovery_pool' else entries}
    await db.commit()
    with pytest.raises(HTTPException): await begin(db, s, start_request(s, c))
    assert world_tick(s) == 0 and c.concentration is None


@pytest.mark.parametrize('pick_up', [False, True])
async def test_combat_drop_and_pickup_preserve_same_target(db_session, fighter_battle, pick_up):
    from services.combat_held_item_service import drop_held_item, pickup_ground_item
    from services.long_casting_clock_service import enter_combat_clock
    db = db_session
    s, c, combat, _ = fighter_battle
    equip(c)
    c.equipment['gear'][1]['held'] = True
    enter_combat_clock(s, combat)
    await db.commit()
    req = start_request(s, c, combat)
    await begin(db, s, req)
    dropped = drop_held_item(session=s, combat=combat, entity=c, item_id='key-1', source='voluntary')
    if pick_up:
        enemy = deepcopy(s.game_state['enemies'][0])
        pickup_ground_item(session=s, combat=combat, entity=enemy, ground_item_id=dropped['ground_item_id'])
    await db.commit()
    result = await complete(db, s, c, req, combat)
    assert result['phase'] == 'completed'
    await db.refresh(s)
    if pick_up:
        item = s.game_state['enemies'][0]['equipment']['gear'][0]
        assert s.game_state['ground_items'][0]['status'] == 'picked_up'
        assert not s.game_state['ground_items'][0]['item']['physical_damage']['breaks'][0].get('repaired')
    else: item = s.game_state['ground_items'][0]['item']
    assert item['physical_damage']['breaks'][0]['repaired']


@pytest.mark.parametrize('ambiguous', [False, True])
async def test_construct_battle_uses_explicit_world_link_and_live_position(db_session, fighter_battle, ambiguous):
    from services.long_casting_clock_service import enter_combat_clock
    db = db_session
    s, c, combat, _ = fighter_battle
    target = world_target(s, c, 'npc')
    enemies = deepcopy(s.game_state['enemies'])
    enemies[0]['entity_id'] = 'physical-1'
    if ambiguous: enemies.append({**enemies[0], 'id': 'other-instance'})
    s.game_state = {**s.game_state, 'enemies': enemies}
    enter_combat_clock(s, combat)
    await db.commit()
    req = start_request(s, c, combat, target=target)
    if ambiguous:
        with pytest.raises(HTTPException): await begin(db, s, req)
        return
    await begin(db, s, req)
    result = await complete(db, s, c, req, combat)
    assert result['phase'] == 'completed'
    assert s.game_state['enemies'][0]['hp_current'] == 1000
    assert read_gameplay_state(s).world.entities['physical-1'].state['hp_current'] == 3


@pytest.mark.parametrize('stage', ['write', 'commit'])
async def test_other_owner_final_failure_rolls_back_repair_time_and_log(db_session, sample_session, sample_character, monkeypatch, stage):
    from services.long_casting_action_service import resolve_long_casting_step
    from services.mending_target_service import LocatedBreak
    db, s, c = db_session, sample_session, sample_character
    equip(c)
    c.equipment['gear'][1]['exposed'] = True
    peer = await companion(db, s, c)
    transfer(c, peer)
    scene(s, c, {peer.id: {'x': 6, 'y': 5}})
    await db.commit()
    req = start_request(s, c)
    await begin(db, s, req)
    for _ in range(8): await command(db, s, request(s, c, record(s, req)))
    final_req = request(s, c, record(s, req))
    original_repair = LocatedBreak.repair
    def fail_repair(self, session):
        original_repair(self, session)
        raise RuntimeError('injected after other-owner repair')
    with monkeypatch.context() as patch:
        if stage == 'write': patch.setattr(LocatedBreak, 'repair', fail_repair)
        with pytest.raises(RuntimeError):
            await resolve_long_casting_step(db, s, final_req, user_id=s.user_id)
            raise RuntimeError('injected before outer commit')
    await db.rollback()
    for entity in (s, c, peer): await db.refresh(entity)
    assert world_tick(s) == 9 and record(s, req).phase == 'casting'
    assert not peer.equipment['gear'][0]['physical_damage']['breaks'][0].get('repaired')
    assert not [log for log in (await db.scalars(select(GameLog).where(GameLog.session_id == s.id))).all()
        if (log.dice_result or {}).get('type') == 'mending']
    assert (await command(db, s, final_req))['phase'] == 'completed'
    await db.refresh(peer)
    assert peer.equipment['gear'][0]['physical_damage']['breaks'][0]['repaired']


@pytest.mark.parametrize('invalid', ['packed', 'inaccessible', 'away', 'other_plane', 'other_session'])
async def test_carried_target_requires_access_and_session_scope(db_session, sample_session, sample_character, invalid):
    db, s, c = db_session, sample_session, sample_character
    equip(c)
    peer = await companion(db, s, c)
    transfer(c, peer)
    item = peer.equipment['gear'][0]
    item['exposed'] = invalid != 'packed'
    if invalid == 'inaccessible': item['inaccessible'] = True
    if invalid == 'away': peer.class_resources = {'current_location_id': 'somewhere-else'}
    if invalid == 'other_plane': peer.class_resources = {'current_plane': 'ethereal'}
    if invalid == 'other_session': peer.session_id = None
    scene(s, c, {peer.id: {'x': 6, 'y': 5}})
    await db.commit()
    with pytest.raises(HTTPException): await begin(db, s, start_request(s, c))
    assert world_tick(s) == 0


@pytest.mark.parametrize('bucket', ['weapons', 'armor', 'shield'])
async def test_other_holder_equipped_buckets_and_armor_list(db_session, sample_session, sample_character, bucket):
    db, s, c = db_session, sample_session, sample_character
    equip(c)
    item = deepcopy(c.equipment['gear'].pop())
    peer = await companion(db, s, c)
    peer.equipment = {bucket: item if bucket == 'shield' else [item]}
    scene(s, c, {peer.id: {'x': 6, 'y': 5}})
    await db.commit()
    req = start_request(s, c)
    await begin(db, s, req)
    assert (await complete(db, s, c, req))['phase'] == 'completed'
    await db.refresh(peer)
    item = peer.equipment[bucket] if bucket == 'shield' else peer.equipment[bucket][0]
    assert item['physical_damage']['breaks'][0]['repaired']


async def test_final_world_event_can_remove_target_and_ends_without_repair(db_session, sample_session, sample_character):
    from schemas.gameplay import WorldEvent
    db, s, c = db_session, sample_session, sample_character
    target = world_target(s, c)
    state = read_gameplay_state(s)
    state.world.events['departure'] = WorldEvent(id='departure', due_minute=1, description='Object transported',
        effects=WorldPatch(entities=[WorldEntity(id='physical-1', kind='object', name='Broken statue', location_id='away')]))
    write_gameplay_state(s, state)
    await db.commit()
    req = start_request(s, c, target=target)
    await begin(db, s, req)
    assert (await complete(db, s, c, req))['phase'] == 'interrupted'
    await db.refresh(s)
    state = read_gameplay_state(s)
    assert state.world.events['departure'].fired and world_tick(s) == 10
    assert not state.world.entities['physical-1'].physical_damage.breaks[0].repaired


async def test_private_known_world_target_can_be_repaired_without_public_metadata(db_session, sample_session, sample_character):
    from services.campaign_visibility_service import public_game_state
    db, s, c = db_session, sample_session, sample_character
    target = world_target(s, c)
    state = read_gameplay_state(s)
    entity = state.world.entities['physical-1']
    entity.visibility.scope, entity.visibility.character_ids = 'characters', [c.id]
    write_gameplay_state(s, state)
    await db.commit()
    req = start_request(s, c, target=target)
    await begin(db, s, req)
    assert (await complete(db, s, c, req))['phase'] == 'completed'
    public = public_game_state(s.game_state, s.campaign_state, viewer_character_id='someone-else')
    assert 'physical-1' not in str(public) and 'Broken statue' not in str(public)


async def test_combat_transitions_discard_exploration_coordinates(db_session, fighter_battle):
    from services.long_casting_clock_service import enter_combat_clock, leave_combat_clock
    db = db_session
    s, c, combat, _ = fighter_battle
    world_target(s, c)
    enter_combat_clock(s, combat)
    assert read_gameplay_state(s).world.physical_scene is None
    scene(s, c, {'physical-1': {'x': 6, 'y': 5}})
    await leave_combat_clock(db, s, combat)
    await db.commit()
    await db.refresh(s)
    assert read_gameplay_state(s).world.physical_scene is None


@pytest.mark.parametrize('action', ['movement', 'scene_advance', 'conversation'])
async def test_narrative_movement_cannot_reuse_exploration_coordinates(db_session, sample_session, sample_character, action):
    import json
    from services.state_applicator import StateApplicator
    db, s, c = db_session, sample_session, sample_character
    world_target(s, c)
    payload = {'narrative': 'Local deterministic result', 'action_type': action if action != 'scene_advance' else 'exploration'}
    if action == 'scene_advance': payload['state_delta'] = {'scene_advance': True, 'new_scene_hint': 'Elsewhere'}
    await StateApplicator(db).apply(s, json.dumps(payload), characters=[c], source_action_id=str(uuid4()))
    await db.commit()
    await db.refresh(s)
    assert (read_gameplay_state(s).world.physical_scene is None) == (action != 'conversation')
