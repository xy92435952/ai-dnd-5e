import asyncio
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from api.auth import create_token
from models import SessionMember, User
from schemas.gameplay import CharacterController, CreatureStatistics, FactVisibility, WorldEntity, WorldEvent, WorldPatch
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_weapon_bond_endpoints import request_body
from tests.integration.test_authored_module_import import PACKAGE, upload, upload_env  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.fixture
async def observer(db_session, sample_character, sample_session, sample_user):
    actor, session = sample_character, sample_session
    actor.char_class, actor.subclass, actor.level = 'Fighter', 'Battle Master', 7
    actor.ability_scores = dict(str=16, dex=14, con=12, int=10, wis=10, cha=10)
    actor.derived = calc_derived('Fighter', 7, actor.ability_scores, actor.subclass)
    actor.hp_current, actor.conditions, actor.class_resources = 30, [], {'superiority_dice_remaining': 5}
    session.game_state = {**session.game_state, 'location_graph': {'current_location_id': 'camp'}, 'enemies': []}
    state = read_gameplay_state(session)
    state.world.entities = {'guard': WorldEntity(id='guard', kind='npc', name='营地守卫', location_id='camp',
        statistics=CreatureStatistics(ability_scores=dict(str=18, dex=14, con=8), ac=18, hp_current=30,
            class_levels={'Fighter': 3, 'Wizard': 2})),
        'hidden': WorldEntity(id='hidden', kind='npc', name='未发现的密探', location_id='camp', visibility=FactVisibility(scope='dm')),
        'far': WorldEntity(id='far', kind='npc', name='远方卫兵', location_id='tower'),
        'object': WorldEntity(id='object', kind='object', name='木箱', location_id='camp')}
    write_gameplay_state(session, state)
    await db_session.commit()
    return actor, session, {'Authorization': f'Bearer {create_token(sample_user.id, sample_user.username)}'}


@pytest.mark.parametrize('fields,relations', [(['str', 'dex'], ['higher', 'equal']),
    (['con', 'ac'], ['lower', 'higher']), (['hp_current', 'class_levels'], ['equal', 'lower']),
    (['fighter_levels', 'str'], ['lower', 'higher'])])
async def test_observation_compares_only_selected_traits_and_replays_one_minute(
        client, db_session, observer, fields, relations):
    actor, session, headers = observer
    url = f'/characters/{actor.id}/know-your-enemy'
    options = (await client.get(url, headers=headers)).json()
    assert [target['id'] for target in options['targets']] == ['world:guard']
    assert len(options['characteristics']) == 7
    assert 'statistics' not in str(options) and 'class_levels' not in str(options['targets'])
    body = await request_body(client, actor, headers, target_id='world:guard', characteristics=fields)
    results = await asyncio.gather(*(client.post(url, headers=headers, json=body) for _ in range(2)))
    assert all(result.status_code == 200 for result in results), [result.text for result in results]
    first = results[0].json()
    assert first == results[1].json()
    assert first['status'] == 'completed' and first['elapsed_minutes'] == 1
    assert [row['relation'] for row in first['comparisons']] == relations
    assert [row['characteristic'] for row in first['comparisons']] == fields
    assert all(set(row) == {'characteristic', 'label', 'relation'} for row in first['comparisons'])
    await db_session.refresh(session)
    await db_session.refresh(actor)
    assert read_gameplay_state(session).world.clock.elapsed_minutes == 1
    assert actor.class_resources['superiority_dice_remaining'] == 5
    reports = (await client.get(url, headers=headers)).json()['reports']
    assert len(reports) == 1 and reports[0]['text'] == first['narration']
    public = (await client.get(f'/game/sessions/{session.id}', headers=headers)).json()['game_state']['gameplay']['world']
    assert 'statistics' not in str(public)
    assert 'hidden' not in public['entities'] and not public['events']
    conflict = await client.post(url, headers=headers, json={**body, 'characteristics': ['con', 'hp_current']})
    assert conflict.status_code == 409


@pytest.mark.parametrize('invalid', ['low_level', 'wrong_subclass', 'wrong_class', 'combat', 'zero_hp',
    'hidden', 'far', 'object', 'self', 'duplicate', 'third_field', 'wrong_field', 'stale', 'reaction'])
async def test_invalid_observation_never_advances_world_time(client, db_session, observer, invalid):
    actor, session, headers = observer
    body = await request_body(client, actor, headers, target_id='world:guard', characteristics=['str', 'dex'])
    if invalid == 'low_level': actor.level = 6
    if invalid == 'wrong_subclass': actor.subclass = 'Champion'
    if invalid == 'wrong_class': actor.char_class = 'Wizard'
    if invalid == 'combat': session.combat_active = True
    if invalid == 'zero_hp': actor.hp_current = 0
    if invalid in {'hidden', 'far', 'object'}: body['target_id'] = f'world:{invalid}'
    if invalid == 'self': body['target_id'] = f'character:{actor.id}'
    if invalid == 'duplicate': body['characteristics'] = ['str', 'str']
    if invalid == 'third_field': body['characteristics'] = ['str', 'dex', 'ac']
    if invalid == 'wrong_field': body['characteristics'] = ['resistances', 'ac']
    if invalid == 'stale': body['expected_session_revision'] += 1
    if invalid == 'reaction': session.game_state = {**session.game_state, 'pending_exploration_reaction': {'id': 'fall'}}
    await db_session.commit()
    response = await client.post(f'/characters/{actor.id}/know-your-enemy', headers=headers, json=body)
    assert response.status_code in {400, 409, 422}, response.text
    await db_session.refresh(session)
    assert read_gameplay_state(session).world.clock.elapsed_minutes == 0
    assert not read_gameplay_state(session).world.facts


@pytest.mark.parametrize('mode,expected', [('missing', 'completed'), ('leaves', 'interrupted'),
    ('interrupt_here', 'interrupted'), ('interrupt_elsewhere', 'completed'), ('interrupt_now', 'interrupted'),
    ('leaves_returns', 'interrupted')])
async def test_unknown_data_and_timed_observation_interruptions(client, db_session, observer, mode, expected):
    actor, session, headers = observer
    state = read_gameplay_state(session)
    if mode == 'missing': state.world.entities['guard'].statistics = None
    else:
        state.world.events['event'] = WorldEvent(id='event', due_minute=0 if mode in {'interrupt_now', 'leaves_returns'} else 1,
            description='Private authored event', visibility=FactVisibility(scope='dm'),
            interrupts_observation=mode.startswith('interrupt'),
            observation_location_ids=['tower' if mode == 'interrupt_elsewhere' else 'camp'],
            effects=WorldPatch(entities=[WorldEntity(id='guard', kind='npc', name='营地守卫', location_id='tower')]
                if mode in {'leaves', 'leaves_returns'} else []))
        if mode == 'leaves_returns':
            state.world.events['return'] = WorldEvent(id='return', due_minute=1, description='Guard returns',
                effects=WorldPatch(entities=[WorldEntity(id='guard', kind='npc', name='营地守卫', location_id='camp')]))
    write_gameplay_state(session, state)
    await db_session.commit()
    url = f'/characters/{actor.id}/know-your-enemy'
    body = await request_body(client, actor, headers, target_id='world:guard', characteristics=['str', 'fighter_levels'])
    response = await client.post(url, headers=headers, json=body)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['status'] == expected
    assert 'Private authored event' not in str(result)
    if mode == 'missing': assert [row['relation'] for row in result['comparisons']] == ['unknown', 'unknown']
    if expected == 'interrupted': assert result['comparisons'] == []
    assert result['elapsed_minutes'] == (0 if mode in {'interrupt_now', 'leaves_returns'} else 1)
    assert (await client.post(url, headers=headers, json=body)).json() == result


@pytest.mark.parametrize('method,blocked', [('observe', True), ('interact', False)])
async def test_blind_observer_can_interact_but_cannot_watch(client, db_session, observer, method, blocked):
    actor, session, headers = observer
    actor.conditions = ['blinded']
    await db_session.commit()
    url = f'/characters/{actor.id}/know-your-enemy'
    options = (await client.get(url, headers=headers)).json()
    assert options['targets'][0]['methods'] == ['interact']
    body = await request_body(client, actor, headers, target_id='world:guard', characteristics=['str', 'ac'], method=method)
    response = await client.post(url, headers=headers, json=body)
    assert response.status_code == (409 if blocked else 200), response.text


@pytest.mark.parametrize('hp_patch', [False, True])
async def test_saved_world_event_keeps_other_statistics_when_updating_location_or_hp(
        client, db_session, observer, hp_patch):
    actor, session, headers = observer
    state = read_gameplay_state(session)
    changes = {'statistics': CreatureStatistics(hp_current=1)} if hp_patch else {}
    state.world.events['guard-update'] = WorldEvent(id='guard-update', due_minute=1, description='Guard update',
        effects=WorldPatch(entities=[WorldEntity(id='guard', kind='npc', name='营地守卫', location_id='camp',
            state={'alert': True}, **changes)]))
    write_gameplay_state(session, state)
    await db_session.commit()
    body = await request_body(client, actor, headers, target_id='world:guard', characteristics=['str', 'hp_current'])
    result = await client.post(f'/characters/{actor.id}/know-your-enemy', headers=headers, json=body)
    assert result.status_code == 200, result.text
    assert [row['relation'] for row in result.json()['comparisons']] == ['higher', 'lower' if hp_patch else 'equal']
    await db_session.refresh(session)
    stats = read_gameplay_state(session).world.entities['guard'].statistics
    assert stats.ac == 18 and stats.class_levels == {'Fighter': 3, 'Wizard': 2}
    assert stats.hp_current == (1 if hp_patch else 30)


@pytest.mark.parametrize('stage', ['before', 'after'])
async def test_observation_commit_failures_restore_one_report_and_minute(client, db_session, observer, monkeypatch, stage):
    actor, session, headers = observer
    body = await request_body(client, actor, headers, target_id='world:guard', characteristics=['str', 'dex'])
    url = f'/characters/{actor.id}/know-your-enemy'
    commit = AsyncSession.commit
    async def fault(db):
        if not db.info.get('character_mutation_deferred_commit'): return await commit(db)
        if stage == 'after': await commit(db)
        raise RuntimeError('observation commit fault')
    monkeypatch.setattr(AsyncSession, 'commit', fault)
    with pytest.raises(RuntimeError, match='observation commit fault'):
        await client.post(url, headers=headers, json=body)
    monkeypatch.setattr(AsyncSession, 'commit', commit)
    await db_session.refresh(session)
    assert read_gameplay_state(session).world.clock.elapsed_minutes == (1 if stage == 'after' else 0)
    response = await client.post(url, headers=headers, json=body)
    assert response.status_code == 200, response.text
    assert len((await client.get(url, headers=headers)).json()['reports']) == 1
    await db_session.refresh(session)
    assert read_gameplay_state(session).world.clock.elapsed_minutes == 1


async def test_private_report_follows_current_controller_without_public_ws_leak(
        client, db_session, observer, sample_user, monkeypatch):
    from unittest.mock import AsyncMock
    from services.ws_manager import ws_manager
    actor, session, host = observer
    guest = User(id=str(uuid4()), username='observer-guest', password_hash='not-used')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    db_session.add_all([SessionMember(session_id=session.id, user_id=sample_user.id, character_id=actor.id, role='host'),
        SessionMember(session_id=session.id, user_id=guest.id, role='player')])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'broadcast', sent)
    url = f'/characters/{actor.id}/know-your-enemy'
    body = await request_body(client, actor, host, target_id='world:guard', characteristics=['str', 'ac'])
    assert (await client.get(url)).status_code == 401
    assert (await client.get(url, headers=guest_headers)).status_code == 403
    response = await client.post(url, headers=host, json=body)
    assert response.status_code == 200, response.text
    assert sent.await_count and response.json()['narration'] not in str(sent.await_args_list)
    guest_snapshot = (await client.get(f'/game/sessions/{session.id}', headers=guest_headers)).json()
    assert '了解敌人 ·' not in str(guest_snapshot)
    await db_session.refresh(session)
    state = read_gameplay_state(session)
    state.controllers[actor.id] = CharacterController(kind='human', user_id=guest.id)
    write_gameplay_state(session, state)
    await db_session.commit()
    assert (await client.get(url, headers=host)).status_code == 403
    assert (await client.post(url, headers=host, json=body)).status_code == 403
    recovered = await client.post(url, headers=guest_headers, json=body)
    assert recovered.status_code == 200, recovered.text
    assert recovered.json() == response.json()
    assert len((await client.get(url, headers=guest_headers)).json()['reports']) == 1


async def test_authored_npc_statistics_survive_upload_session_creation_and_observation(
        client, db_session, sample_user, sample_character, upload_env):
    import json
    actor = sample_character
    actor.char_class, actor.subclass, actor.level = 'Fighter', 'Battle Master', 7
    actor.derived = calc_derived('Fighter', 7, actor.ability_scores, actor.subclass)
    await db_session.commit()
    package = json.loads(PACKAGE.read_text(encoding='utf-8'))
    package['content']['level_max'] = 20
    package['content']['gameplay_world']['entities']['observer-guard'] = {
        'id': 'observer-guard', 'kind': 'npc', 'name': '码头守卫', 'location_id': 'harbor',
        'statistics': {'ability_scores': {'str': 30}, 'ac': 18, 'hp_current': 35, 'class_levels': {}}}
    imported = await upload(client, sample_user, json.dumps(package).encode())
    assert imported.status_code == 200, imported.text
    headers = {'Authorization': f'Bearer {create_token(sample_user.id, sample_user.username)}'}
    created = await client.post('/game/sessions', headers=headers, json={
        'module_id': imported.json()['id'], 'player_character_id': actor.id, 'companion_ids': []})
    assert created.status_code == 200, created.text
    sid = created.json()['session_id']
    snapshot = (await client.get(f'/game/sessions/{sid}', headers=headers)).json()
    assert 'statistics' not in str(snapshot['game_state'])
    url = f'/characters/{actor.id}/know-your-enemy'
    options = (await client.get(url, headers=headers)).json()
    assert 'world:observer-guard' in [target['id'] for target in options['targets']]
    body = await request_body(client, actor, headers, target_id='world:observer-guard', characteristics=['str', 'fighter_levels'])
    result = await client.post(url, headers=headers, json=body)
    assert result.status_code == 200, result.text
    assert [row['relation'] for row in result.json()['comparisons']] == ['higher', 'lower']
    upload_env[1].assert_not_called()


async def test_authored_observation_event_rejects_unknown_location(client, sample_user, upload_env):
    import json
    package = json.loads(PACKAGE.read_text(encoding='utf-8'))
    package['content']['gameplay_world']['events']['fog-arrives']['observation_location_ids'] = ['typo-room']
    result = await upload(client, sample_user, json.dumps(package).encode())
    assert result.status_code == 422, result.text
    assert 'observation_location_ids' in result.text
