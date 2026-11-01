"""Explicit tactile inspection is paid, private, and never revived by a retry."""
from copy import deepcopy
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from services.gameplay_domain import read_gameplay_state, write_gameplay_state, public_gameplay_state
from services.long_casting_clock_service import world_tick
from services.state_revision_service import commit_revisioned
from tests.integration.test_long_casting_player import player_cast, view, body, post  # noqa: F401
from tests.integration.test_mending_perception import arrange
from tests.integration.test_mending_targets import world_target
from tests.integration.test_mending_fragments import fragments, finish  # noqa: F401
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def touch(client, setup, target):
    s, c, h = setup
    req = body(c, await view(client, s, c, h), target=target)
    return req, await post(client, s, h, 'touch', req)


async def start_and_finish(client, setup, target):
    s, c, h = setup
    req = body(c, await view(client, s, c, h), spell_name='Mending', target=target)
    first = await post(client, s, h, 'start', req)
    return await finish(client, setup, first)


@pytest.mark.parametrize('holder', ['world', 'peer', 'ground'])
async def test_touch_then_blind_new_cast_persists_private_preparation_and_single_cost(
        client, db_session, player_cast, holder):
    s, c, h = player_cast
    target = await arrange(db_session, s, c, holder)
    await db_session.commit()
    req, result = await touch(client, player_cast, target)
    assert result['status'] == 'touched' and result['elapsed_seconds'] == 6
    await db_session.refresh(s)
    await db_session.refresh(c)
    assert world_tick(s) == 1 and c.concentration is None
    before = deepcopy(s.game_state)
    state = await view(client, s, c, h)
    assert next(row for row in state['targets'] if row['target'] == target)['touch_prepared']
    assert 'mending_contacts' not in str(public_gameplay_state(s, viewer_character_id=c.id))
    assert 'contacts' not in str(state) and s.game_state == before
    c.conditions = ['blinded']
    await db_session.commit()
    assert [row['target'] for row in (await view(client, s, c, h))['targets']] == [target]
    assert (await start_and_finish(client, player_cast, target))['phase'] == 'completed'
    await db_session.refresh(s)
    assert world_tick(s) == 11
    # A receipt confirms the past inspection; it cannot inspect/restore again.
    assert (await post(client, s, h, 'touch', req))['status'] == 'touched'
    await db_session.refresh(s)
    assert world_tick(s) == 11 and not read_gameplay_state(s).adjudication.mending_contacts


@pytest.mark.parametrize('change', ['actor', 'target', 'height', 'scene', 'grid_wall', 'private', 'inaccessible'])
async def test_leave_and_return_does_not_revive_prepared_touch_or_original_touch_receipt(
        client, db_session, player_cast, change):
    s, c, h = player_cast
    target = world_target(s, c)
    await db_session.commit()
    req, _ = await touch(client, player_cast, target)
    await db_session.refresh(s)
    state = read_gameplay_state(s)
    original = state.model_copy(deep=True)
    if change == 'actor': state.world.physical_scene.positions[c.id].y = 6
    if change == 'target': state.world.physical_scene.positions['physical-1'].y = 6
    if change == 'height': state.world.physical_scene.positions['physical-1'].z = 1
    if change == 'scene': s.current_scene = state.world.physical_scene.scene = 'Elsewhere'
    if change == 'grid_wall': state.world.physical_scene.grid_data = {'6_5': 'wall'}
    if change == 'private': state.world.entities['physical-1'].visibility.scope = 'dm'
    if change == 'inaccessible': state.world.entities['physical-1'].state['inaccessible'] = True
    write_gameplay_state(s, state)
    await commit_revisioned(db_session, s, session_changed=True, combat_changed=False)
    assert not read_gameplay_state(s).adjudication.mending_contacts
    # Return only the physical state, never restore a stale whole ledger.
    state = read_gameplay_state(s)
    state.world = original.world
    s.current_scene = original.world.physical_scene.scene
    write_gameplay_state(s, state)
    await db_session.refresh(c)
    c.conditions = ['blinded']
    await commit_revisioned(db_session, s, session_changed=True, combat_changed=False)
    assert not (await view(client, s, c, h))['targets']
    assert (await post(client, s, h, 'touch', req))['status'] == 'touched'
    assert not (await view(client, s, c, h))['targets']
    new_req = body(c, await view(client, s, c, h), spell_name='Mending', target=target)
    assert (await client.post(f'/game/sessions/{s.id}/casting/start', headers=h, json=new_req)).status_code == 409


async def test_active_cast_also_forgets_contact_after_geometry_returns(client, db_session, player_cast):
    s, c, h = player_cast
    target = world_target(s, c)
    await db_session.commit()
    req = body(c, await view(client, s, c, h), spell_name='Mending', target=target)
    first = await post(client, s, h, 'start', req)
    await db_session.refresh(s)
    stale_execution = read_gameplay_state(s).adjudication.long_castings[first['casting_id']].execution
    for y in (6, 5):
        state = read_gameplay_state(s)
        state.world.physical_scene.positions[c.id].y = y
        write_gameplay_state(s, state)
    state = read_gameplay_state(s)
    state.adjudication.long_castings[first['casting_id']].execution = stale_execution
    write_gameplay_state(s, state)
    await db_session.refresh(c)
    c.conditions = ['blinded']
    await db_session.commit()
    assert not read_gameplay_state(s).adjudication.long_castings[first['casting_id']].execution.contacts
    assert (await finish(client, player_cast, first))['phase'] == 'interrupted'


@pytest.mark.parametrize('change', ['wall', 'private', 'inaccessible'])
async def test_temporary_world_access_loss_between_writes_cannot_reactivate_contact(
        client, db_session, player_cast, change):
    s, c, h = player_cast
    target = world_target(s, c)
    await db_session.commit()
    await touch(client, player_cast, target)
    await db_session.refresh(s)
    for lost in (True, False):
        state = read_gameplay_state(s)
        if change == 'wall': state.world.physical_scene.grid_data = {'6_5':'wall'} if lost else {}
        if change == 'private': state.world.entities['physical-1'].visibility.scope = 'dm' if lost else 'party'
        if change == 'inaccessible': state.world.entities['physical-1'].state['inaccessible'] = lost
        write_gameplay_state(s, state)
    assert not read_gameplay_state(s).adjudication.mending_contacts
    await db_session.refresh(c)
    c.conditions = ['blinded']
    await db_session.commit()
    assert not (await view(client, s, c, h))['targets']


@pytest.mark.parametrize('after_commit', [False, True])
async def test_touch_commit_fault_retry_is_atomic_without_duplicate_time(
        client, db_session, player_cast, monkeypatch, after_commit):
    s, c, h = player_cast
    target = world_target(s, c)
    await db_session.commit()
    req = body(c, await view(client, s, c, h), target=target)
    commit = AsyncSession.commit
    async def fail(db):
        if after_commit:
            await commit(db)
        raise RuntimeError('touch commit fault')
    with monkeypatch.context() as patch:
        patch.setattr(AsyncSession, 'commit', fail)
        with pytest.raises(RuntimeError, match='touch commit fault'):
            await post(client, s, h, 'touch', req)
    await db_session.refresh(s)
    assert world_tick(s) == int(after_commit)
    assert bool(read_gameplay_state(s).adjudication.mending_contacts) == after_commit
    assert (await post(client, s, h, 'touch', req))['status'] == 'touched'
    await db_session.refresh(s)
    assert world_tick(s) == 1


async def test_touch_is_not_a_spell_and_does_not_replace_concentration(client, db_session, player_cast):
    from services.combat_concentration_effect_service import set_concentration_with_cleanup
    s, c, h = player_cast
    target = world_target(s, c)
    c.cantrips, c.conditions = [], ['silenced']
    c.equipment = {**c.equipment, 'gear': []}
    await set_concentration_with_cleanup(db_session, s, c, 'Existing concentration')
    await db_session.commit()
    assert (await touch(client, player_cast, target))[1]['status'] == 'touched'
    await db_session.refresh(c)
    assert c.concentration == 'Existing concentration' and c.spell_slots == {'1st':4, '2nd':2}


@pytest.mark.parametrize('invalid', ['blind', 'hidden', 'private', 'far', 'incapacitated', 'stale', 'injected'])
async def test_touch_never_discovers_unknown_or_illegal_objects(client, db_session, player_cast, invalid):
    s, c, h = player_cast
    target = world_target(s, c)
    state = read_gameplay_state(s)
    if invalid == 'blind': c.conditions = ['blinded']
    if invalid == 'hidden': state.world.entities['physical-1'].state['hidden'] = True
    if invalid == 'private': state.world.entities['physical-1'].visibility.scope = 'dm'
    if invalid == 'far': state.world.physical_scene.positions['physical-1'].x = 15
    if invalid == 'incapacitated': c.conditions = ['incapacitated']
    write_gameplay_state(s, state)
    await db_session.commit()
    req = body(c, await view(client, s, c, h), target=target)
    if invalid == 'stale': req['expected_world_tick'] = 99
    if invalid == 'injected': req['contacts'] = []
    response = await client.post(f'/game/sessions/{s.id}/casting/touch', headers=h, json=req)
    assert response.status_code == (422 if invalid == 'injected' else 409), response.text
    await db_session.refresh(s)
    assert world_tick(s) == 0 and not read_gameplay_state(s).adjudication.mending_contacts


async def test_required_fragments_can_be_touched_before_blind_cast(client, db_session, fragments):
    setup, target = fragments
    s, c, h = setup
    await touch(client, setup, target)
    await db_session.refresh(s)
    assert len(read_gameplay_state(s).adjudication.mending_contacts[c.id].contacts) == 2
    await db_session.refresh(c)
    c.conditions = ['blinded']
    await db_session.commit()
    assert (await start_and_finish(client, setup, target))['phase'] == 'completed'


async def test_combat_touch_spends_one_action_and_replay_keeps_current_turn_state(
        client, db_session, fighter_battle):
    from services.combat_turn_state_service import get_turn_state
    from services.long_casting_clock_service import enter_combat_clock
    s, c, combat, h = fighter_battle
    target = world_target(s, c)
    combat.entity_positions = {**combat.entity_positions, c.id:{'x':5,'y':5}, 'physical-1':{'x':6,'y':5}}
    enter_combat_clock(s, combat)
    await db_session.commit()
    req, result = await touch(client, (s,c,h), target)
    assert result['elapsed_seconds'] == 0 and result['status'] == 'touched'
    await db_session.refresh(combat)
    assert get_turn_state(combat, c.id)['action_used']
    fresh = await view(client, s, c, h)
    assert fresh['touch_disabled_reason'] and fresh['start_disabled_reason']
    new_req = {**req, 'request_id': str(uuid4())}
    assert (await client.post(f'/game/sessions/{s.id}/casting/touch', headers=h, json=new_req)).status_code == 409
    assert (await post(client, s, h, 'touch', req))['status'] == 'touched'


@pytest.mark.parametrize('change', ['moved', 'unconscious'])
async def test_interrupted_inspection_keeps_elapsed_time_without_granting_contact(
        client, db_session, player_cast, monkeypatch, change):
    from services import exploration_interval_service as intervals
    s, c, h = player_cast
    target = world_target(s, c)
    await db_session.commit()
    advance = intervals.advance_exploration_interval
    async def altered(db, session, *args, **kwargs):
        from models import Character
        result = await advance(db, session, *args, **kwargs)
        if change == 'unconscious':
            actor = await db.get(Character, c.id)
            actor.conditions = ['unconscious']
        else:
            state = read_gameplay_state(session)
            state.world.physical_scene.positions['physical-1'].x = 15
            write_gameplay_state(session, state)
        return result
    with monkeypatch.context() as patch:
        patch.setattr(intervals, 'advance_exploration_interval', altered)
        req, result = await touch(client, player_cast, target)
    assert result['status'] == 'interrupted' and result['elapsed_seconds'] == 6
    await db_session.refresh(s)
    assert world_tick(s) == 1 and not read_gameplay_state(s).adjudication.mending_contacts
    assert (await post(client, s, h, 'touch', req))['status'] == 'interrupted'


async def test_transfer_away_and_back_permanently_loses_contact(client, db_session, player_cast):
    from models import Character
    from sqlalchemy import select
    from services.inventory_trade_service import transfer_item
    s, c, h = player_cast
    target = await arrange(db_session, s, c, 'peer')
    await db_session.commit()
    req, _ = await touch(client, player_cast, target)
    await db_session.refresh(s)
    peer = await db_session.scalar(select(Character).where(Character.session_id == s.id, Character.id != c.id))
    await db_session.refresh(c)
    for source, dest in [(peer, c), (c, peer)]:
        moved = transfer_item(source.equipment, dest.equipment, item_name='Broken magic key', item_category='gear')
        source.equipment, dest.equipment = moved['source_equipment'], moved['target_equipment']
        await commit_revisioned(db_session, s, session_changed=True, combat_changed=False)
    assert not read_gameplay_state(s).adjudication.mending_contacts
    c.conditions = ['blinded']
    await db_session.commit()
    assert not (await view(client, s, c, h))['targets']
    await post(client, s, h, 'touch', req)
    assert not (await view(client, s, c, h))['targets']


async def test_prepared_touch_follows_character_control_and_never_the_old_user(
        client, db_session, player_cast, sample_user):
    from datetime import datetime
    from api.auth import create_token
    from models import User, SessionMember
    s, c, h = player_cast
    target = world_target(s, c)
    host = User(id=str(uuid4()), username='precontact-host', password_hash='unused')
    db_session.add(host)
    await db_session.flush()
    s.is_multiplayer, s.host_user_id, s.room_code = True, host.id, 'TOUCH79'
    s.game_state = {**s.game_state, 'multiplayer': {'game_started': True, 'current_speaker_user_id': sample_user.id}}
    db_session.add_all([
        SessionMember(session_id=s.id,user_id=sample_user.id,character_id=c.id,role='player',last_seen_at=datetime.utcnow()),
        SessionMember(session_id=s.id,user_id=host.id,role='host',last_seen_at=datetime.utcnow())])
    await db_session.commit()
    host_headers = {'Authorization': f'Bearer {create_token(host.id,host.username)}'}
    req, _ = await touch(client, player_cast, target)
    await db_session.refresh(c)
    c.conditions = ['blinded']
    await db_session.commit()
    assert (await client.post(f'/game/sessions/{s.id}/casting/touch', headers=host_headers, json=req)).status_code == 403
    assert (await client.post(f'/game/rooms/{s.id}/leave', headers=h)).status_code == 200
    assert (await client.post(f'/game/rooms/{s.id}/claim-character', headers=host_headers,
        json={'character_id':c.id})).status_code == 200
    assert (await client.post(f'/game/sessions/{s.id}/casting/touch', headers=h, json=req)).status_code == 403
    assert (await view(client, s, c, host_headers))['targets'][0]['touch_prepared']
    assert (await start_and_finish(client, (s,c,host_headers), target))['phase'] == 'completed'
