"""Formal exploration entry for individual Minor Illusion interaction."""
from datetime import UTC, datetime
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from api.auth import create_token
from models import SessionMember, User
from schemas.gameplay import WorldEntity
from schemas.physical_damage import TouchPosition
from services.character_control_service import set_character_control
from services.dnd_rules import calc_derived
from services.exploration_interval_service import advance_exploration_interval
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.long_casting_clock_service import world_tick
from tests.integration.test_burning_hands_147_acceptance import dice_spy
from tests.integration.test_exploration_narrative_cantrips import add_observer, cantrip_scene, endpoint, make_request  # noqa: F401
from tests.integration.test_mending_targets import companion

pytestmark = pytest.mark.integration


@pytest.fixture
async def two_observers(db_session, cantrip_scene, sample_user):
    session, caster, auth = cantrip_scene
    caster.ability_scores = {**caster.ability_scores, 'int': 20}
    caster.derived = calc_derived(caster.char_class, caster.level, caster.ability_scores)
    user = User(id=str(uuid4()), username='second-illusion-observer', password_hash='fixture-only')
    db_session.add(user)
    await db_session.flush()
    actor = await companion(db_session, session, caster)
    actor.is_player, actor.user_id = True, user.id
    actor.name, actor.cantrips, actor.known_spells, actor.prepared_spells = '来客', [], [], []
    actor.ability_scores = {**actor.ability_scores, 'int': 10}
    actor.derived = calc_derived(actor.char_class, actor.level, actor.ability_scores)
    actor.proficient_skills = []
    session.is_multiplayer, session.host_user_id, session.room_code = True, sample_user.id, 'IMG425'
    session.game_state = {**session.game_state, 'companion_ids': [actor.id],
        'multiplayer': {'game_started': True, 'current_speaker_user_id': sample_user.id}}
    set_character_control(session, actor, user_id=user.id)
    now = datetime.now(UTC).replace(tzinfo=None)
    db_session.add_all([
        SessionMember(session_id=session.id, user_id=sample_user.id, character_id=caster.id, role='host', last_seen_at=now),
        SessionMember(session_id=session.id, user_id=user.id, character_id=actor.id, role='player', last_seen_at=now),
    ])
    state = read_gameplay_state(session)
    scene = state.world.physical_scene
    scene.positions[str(actor.id)] = TouchPosition(x=4, y=5)
    scene.positions['desk'] = TouchPosition(x=10, y=5)
    state.world.entities['desk'] = WorldEntity(id='desk', kind='object', name='实物长桌', location_id=scene.location_id)
    scene.grid_data = {f'{x}_{y}': 'wall' for x in range(3, 12) for y in (4, 6)}
    write_gameplay_state(session, state)
    await db_session.commit()
    observer_auth = {'Authorization': f'Bearer {create_token(user.id, user.username)}'}
    return session, caster, actor, auth, observer_auth


async def cast_image(client, db, setup, *, point=None, description=None):
    session, caster, _, auth, _ = setup
    command = {**make_request(session, caster, 'minor-illusion', ''), 'illusion_mode': 'image'}
    if point is not None:
        command['point'] = point
    if description is not None:
        command['illusion_description'] = description
    response = await client.post(endpoint(session), headers=auth, json=command)
    assert response.status_code == 200 and response.json()['status'] == 'resolved', response.text
    await db.refresh(session)


async def observe(client, session, actor, headers):
    response = await client.get(f'{endpoint(session)}/{actor.id}', headers=headers)
    assert response.status_code == 200
    return response.json()


def interact(session, actor, image_id, operation):
    return {'request_id': str(uuid4()), 'character_id': str(actor.id), 'illusion_id': image_id,
        'operation': operation, 'expected_world_tick': world_tick(session),
        'expected_session_revision': int(session.session_revision or 0)}


async def test_real_approach_traverses_image_and_only_mover_discerns(
        client, db_session, two_observers, monkeypatch, combat_server_dice):
    session, caster, observer, owner_auth, observer_auth = two_observers
    await cast_image(client, db_session, two_observers)
    inactive = await observe(client, session, observer, observer_auth)
    assert inactive['spells'] == [] and not inactive['observed_images'][0]['faint']
    distant_touch = interact(session, observer, inactive['observed_images'][0]['id'], 'touch')
    assert (await client.post(endpoint(session), headers=observer_auth, json=distant_touch)).status_code == 409
    await db_session.refresh(session)
    assert world_tick(session) == 1
    combat_server_dice(d20=[])
    dice = dice_spy(monkeypatch)
    move = {'request_id': str(uuid4()), 'character_id': str(observer.id),
        'target': {'kind': 'world', 'id': 'desk'}, 'expected_world_tick': inactive['world_tick'],
        'expected_session_revision': inactive['session_revision']}
    path = f'/game/sessions/{session.id}'
    result = await client.post(path+'/approach', headers=observer_auth, json=move)
    assert result.status_code == 200, result.text
    assert result.json()['status'] == 'moved' and result.json()['elapsed_seconds'] == 6
    assert '你识破了幻象' in result.json()['narration']
    assert (await client.post(path+'/approach', headers=observer_auth, json=move)).json() == result.json()
    await db_session.refresh(session)
    owner = await observe(client, session, caster, owner_auth)
    visitor = await observe(client, session, observer, observer_auth)
    assert owner['observed_images'][0]['id'] == visitor['observed_images'][0]['id']
    assert visitor['observed_images'][0]['faint'] is True and owner['observed_images'][0]['faint'] is False
    assert world_tick(session) == 2 and not dice.call_args_list
    state = read_gameplay_state(session)
    assert state.world.physical_scene.positions[str(observer.id)] == TouchPosition(x=9, y=5)
    assert not any(point == TouchPosition(x=7, y=5) for point in state.world.physical_scene.positions.values())
    public = await client.get(path, headers=owner_auth)
    assert public.status_code == 200 and '你识破了幻象' not in public.text and 'discerned_by' not in public.text
    observer_log = await client.get(path, headers=observer_auth)
    assert observer_log.status_code == 200 and observer_log.text.count('你识破了幻象') == 1


async def test_investigation_uses_frozen_dc_replays_and_preserves_private_result(
        client, db_session, two_observers, monkeypatch, combat_server_dice):
    session, caster, observer, owner_auth, observer_auth = two_observers
    await cast_image(client, db_session, two_observers)
    original = await observe(client, session, observer, observer_auth)
    image_id = original['observed_images'][0]['id']
    # A later change to the caster's ability cannot change the existing image DC.
    caster.derived = {**caster.derived, 'spell_save_dc': 25}
    await db_session.commit()
    combat_server_dice(d20=[14, 15])
    dice = dice_spy(monkeypatch)
    for face, success in [(14, False), (15, True)]:
        command = interact(session, observer, image_id, 'examine')
        response = await client.post(endpoint(session), headers=observer_auth, json=command)
        assert response.status_code == 200, response.text
        assert response.json()['investigation'] == {'dc': 15, 'd20': face, 'total': face, 'success': success}
        assert (await client.post(endpoint(session), headers=observer_auth, json=command)).json() == response.json()
        await db_session.refresh(session)
        visitor = await observe(client, session, observer, observer_auth)
        assert visitor['observed_images'][0]['faint'] is success
    assert sum(call.args == (1, 20) for call in dice.call_args_list) == 2 and world_tick(session) == 3
    owner = await observe(client, session, caster, owner_auth)
    assert owner['observed_images'][0]['faint'] is False
    public = await client.get(f'/game/sessions/{session.id}', headers=owner_auth)
    assert '一时没发现异常' not in public.text and '变得微弱' not in public.text


async def test_late_observer_touch_and_only_owner_dismiss(
        client, db_session, two_observers):
    session, caster, observer, owner_auth, observer_auth = two_observers
    state = read_gameplay_state(session)
    del state.world.physical_scene.positions[str(observer.id)]
    write_gameplay_state(session, state)
    await db_session.commit()
    await cast_image(client, db_session, two_observers)
    assert not (await observe(client, session, observer, observer_auth)).get('observed_images')

    state = read_gameplay_state(session)
    state.world.physical_scene.positions[str(observer.id)] = TouchPosition(x=6, y=5)
    write_gameplay_state(session, state)
    await db_session.commit()
    visitor = await observe(client, session, observer, observer_auth)
    image, = visitor['observed_images']
    assert image['can_touch'] and not image['faint'] and visitor['world_tick'] == 1
    foreign = interact(session, observer, image['id'], 'dismiss')
    assert (await client.post(endpoint(session), headers=observer_auth, json=foreign)).status_code == 403
    touch = await client.post(endpoint(session), headers=observer_auth,
        json=interact(session, observer, image['id'], 'touch'))
    assert touch.status_code == 200 and '识破' in touch.json()['narration'] and 'investigation' not in touch.json()
    await db_session.refresh(session)
    owner = await observe(client, session, caster, owner_auth)
    assert owner['dismissible_illusion_id'] == image['id'] and not owner['observed_images'][0]['faint']
    dismiss = interact(session, caster, owner['dismissible_illusion_id'], 'dismiss')
    response = await client.post(endpoint(session), headers=owner_auth, json=dismiss)
    assert response.status_code == 200 and response.json()['world_tick'] == 3
    assert (await client.post(endpoint(session), headers=owner_auth, json=dismiss)).json() == response.json()
    assert not (await observe(client, session, observer, observer_auth)).get('observed_images')


async def test_recast_and_expiry_use_distinct_identities(client, db_session, two_observers):
    session, caster, actor, owner_auth, visitor_auth = two_observers
    await cast_image(client, db_session, two_observers)
    owner = await observe(client, session, caster, owner_auth)
    old_id = owner['dismissible_illusion_id']
    await cast_image(client, db_session, two_observers)
    owner = await observe(client, session, caster, owner_auth)
    assert owner['dismissible_illusion_id'] != old_id
    obsolete = interact(session, actor, old_id, 'examine')
    assert (await client.post(endpoint(session), headers=visitor_auth, json=obsolete)).status_code == 409
    await db_session.refresh(session)
    assert world_tick(session) == 2
    for _ in range(10):
        await advance_exploration_interval(db_session, session, f'test-clock:{uuid4()}')
    await db_session.commit()
    after = await observe(client, session, actor, visitor_auth)
    assert not after.get('observed_images') and after['world_tick'] == 12


async def test_scheduled_sounds_follow_real_exploration_time_and_keep_each_observers_discernment(
        client, db_session, two_observers, monkeypatch, combat_server_dice):
    session, caster, visitor, owner, guest = two_observers
    state = read_gameplay_state(session)
    add_observer(state, 'listener', {'x': 8, 'y': 5})
    write_gameplay_state(session, state)
    await db_session.commit()
    model = AsyncMock(return_value='{"choices":{"1":"listen"}}')
    monkeypatch.setattr('services.exploration_npc_ruling_service.request_reactions', model)
    combat_server_dice(d20=[15])
    dice = dice_spy(monkeypatch)
    url = endpoint(session)
    command = {**make_request(session, caster, 'minor-illusion', ''), 'sound_schedule': [
        {'offset_rounds': 3, 'description': '一串金属钥匙声'},
        {'offset_rounds': 1, 'description': '石门响了一下'},
    ]}
    cast = await client.post(url, headers=owner, json=command)
    assert cast.status_code == 200 and cast.json()['world_tick'] == 1
    assert cast.json()['option_id'] == 'scheduled' and cast.json()['selection'] == 'player'
    await db_session.refresh(session)
    view = await observe(client, session, caster, owner)
    assert 'observed_sounds' not in view and not model.called
    hidden = interact(session, visitor, view['dismissible_illusion_id'], 'examine')
    assert (await client.post(url, headers=guest, json=hidden)).status_code == 409
    assert not dice.call_count

    async def advance():
        step = await client.post(url, headers=owner, json=make_request(session, caster, 'mage-hand', ''))
        assert step.status_code == 200, step.text
        await db_session.refresh(session)

    await advance()
    first, = (await observe(client, session, visitor, guest))['observed_sounds']
    assert first['description'] == '石门响了一下' and world_tick(session) == 2
    assert model.await_count == 1 and model.await_args.args[0] == first['description']
    check = interact(session, visitor, first['id'], 'examine')
    result = await client.post(url, headers=guest, json=check)
    assert result.status_code == 200
    assert result.json()['investigation'] == {'d20':15, 'total':15, 'dc':15, 'success':True}
    assert (await client.post(url, headers=guest, json=check)).content == result.content
    await db_session.refresh(session)
    assert world_tick(session) == 3
    assert 'observed_sounds' not in await observe(client, session, visitor, guest)

    await advance()
    guest_sound, = (await observe(client, session, visitor, guest))['observed_sounds']
    own_sound, = (await observe(client, session, caster, owner))['observed_sounds']
    assert guest_sound['id'] == own_sound['id'] == first['id']
    assert guest_sound['description'] == own_sound['description'] == '一串金属钥匙声'
    assert guest_sound['faint'] and not own_sound['faint']
    assert model.await_count == 1 and sum(call.args == (1,20) for call in dice.call_args_list) == 1
    assert (await client.post(url, headers=owner, json=command)).content == cast.content
    public = await client.get(f'/game/sessions/{session.id}', headers=guest)
    assert all(cue['description'] not in public.text for cue in command['sound_schedule'])
    assert world_tick(session) == 4


async def test_invalid_sound_schedules_fail_before_exploration_time(client, db_session, cantrip_scene):
    session, caster, owner = cantrip_scene
    url = endpoint(session)
    cue = {'offset_rounds': 0, 'description': '开门声'}
    command = {**make_request(session, caster, 'minor-illusion', ''), 'sound_schedule': [cue]}
    cases = [
        {'sound_schedule': []}, {'sound_schedule': [cue, cue]},
        {'sound_schedule': [{**cue, 'offset_rounds': 10}]},
        {'sound_schedule': [{**cue, 'offset_rounds': True}]},
        {'illusion_mode': 'image'}, {'illusion_description': '预设的背景声'},
        {'intent': '让主持选择一个铃声'}, {'spell': 'mage-hand'},
        {'sound_volume': 'whisper'}, {'sound_schedule': [{**cue, 'sound_volume': 'louder'}]},
    ]
    for change in cases:
        response = await client.post(url, headers=owner, json={**command, **change})
        assert response.status_code == 422, (change, response.text)
    await db_session.refresh(session)
    assert not world_tick(session) and not read_gameplay_state(session).adjudication.narrative_cantrips


async def test_successful_recast_replaces_sound_before_its_due_cue(
        client, db_session, two_observers, monkeypatch):
    session, caster, visitor, owner, guest = two_observers
    state = read_gameplay_state(session)
    add_observer(state, 'listener', {'x': 8, 'y': 5})
    write_gameplay_state(session, state)
    await db_session.commit()
    model = AsyncMock(return_value='{"choices":{"1":"listen"}}')
    monkeypatch.setattr('services.exploration_npc_ruling_service.request_reactions', model)
    url = endpoint(session)
    old = {**make_request(session, caster, 'minor-illusion', ''), 'sound_schedule': [
        {'offset_rounds': 1, 'description': '将被替换的钟声'}]}
    assert (await client.post(url, headers=owner, json=old)).json()['status'] == 'resolved'
    await db_session.refresh(session)
    fresh = {**make_request(session, caster, 'minor-illusion', ''), 'illusion_mode': 'image'}
    assert (await client.post(url, headers=owner, json=fresh)).json()['status'] == 'resolved'
    view = await observe(client, session, visitor, guest)
    assert view['world_tick'] == 2 and view['observed_images'][0]['object_name'] == '木箱'
    assert 'observed_sounds' not in view and not model.called
