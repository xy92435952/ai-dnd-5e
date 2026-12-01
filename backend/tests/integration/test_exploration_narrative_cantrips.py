"""Three cantrips share the production route and its authority boundaries."""
import json
import os
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from api.auth import create_token
from models import User
from schemas.exploration_observer import ExplorationObserver
from schemas.gameplay import CreatureStatistics, FactVisibility, WorldEntity
from schemas.physical_damage import PhysicalScene, TouchPosition
from services import exploration_narrative_cantrip_service as cantrips
from services import exploration_npc_ruling_service as npc_rulings
from services.banishment_continuation_service import scope
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.long_casting_clock_service import world_tick

from tests.integration.test_authored_physical_space import upload_env  # noqa: F401

pytestmark = pytest.mark.integration

CASES = [
    ('minor-illusion', '用一声铃响表示有人来过。', 'bell'),
    ('prestidigitation', '让徽章表面的尘垢轻轻散去。', 'dust_lifts'),
    ('mage-hand', '请让出现的手掌心摊开。', 'open_palm'),
]


@pytest.fixture
async def cantrip_scene(db_session, sample_session, sample_character, sample_user):
    caster = sample_character
    caster.char_class = 'Wizard'
    caster.cantrips = ['Minor Illusion', 'Prestidigitation', 'Mage Hand']
    caster.equipment = {'gear': ['Component Pouch']}
    caster.spell_slots = {'1st': 2}
    state = read_gameplay_state(sample_session)
    anchor = scope(sample_session)
    state.world.entities['badge'] = WorldEntity(id='badge', kind='object', name='木徽章',
        location_id=anchor['location_id'], cleanable_volume_cu_inches=12, state={'soiled': True, 'serial': 'original'})
    state.world.physical_scene = PhysicalScene(**anchor, width=20, height=12, positions={
        caster.id: {'x': 5, 'y': 5}, 'badge': {'x': 6, 'y': 5}})
    write_gameplay_state(sample_session, state)
    await db_session.commit()
    headers = {'Authorization': f'Bearer {create_token(sample_user.id, sample_user.username)}'}
    return sample_session, caster, headers


def add_observer(state, identity, point, *, hidden=False, hearing=25, sight=None, **flags):
    scene = state.world.physical_scene
    state.world.entities[identity] = WorldEntity(id=identity, kind='npc',
        name='暗哨' if hidden else '工坊守卫', location_id=scene.location_id,
        visibility=FactVisibility(scope='dm' if hidden else 'party'),
        statistics=CreatureStatistics(hp_current=7),
        exploration_observer=ExplorationObserver(hearing_ft=hearing, sight_ft=sight,
            investigation_modifier=2 if hearing else None, may_speak=sight is not None, disposition='curious'),
        state=flags)
    scene.positions[identity] = TouchPosition.model_validate(point)


def make_request(session, actor, kind, intent):
    target = {'object_id': 'badge'} if kind == 'prestidigitation' else {'point': {'x': 7, 'y': 5}}
    return {'character_id': str(actor.id), 'request_id': str(uuid4()), 'expected_world_tick': world_tick(session),
        'expected_session_revision': int(session.session_revision or 0), 'spell': kind, 'intent': intent, **target}


def endpoint(session):
    return f'/game/sessions/{session.id}/narrative-cantrip'


async def verify_cast(client, db, scene, kind, intent, expected, *, origin='model'):
    session, actor, headers = scene
    before = world_tick(session)
    payload = make_request(session, actor, kind, intent)
    url = endpoint(session)
    response = await client.post(url, headers=headers, json=payload)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body['world_tick'] == before + 1 and body['elapsed_seconds'] == 6
    assert body['selection'] == origin, body
    if expected is None:
        expected = body['option_id']
        assert expected in cantrips.CANTRIPS[kind].choices
    assert body['option_id'] == expected, body
    assert body['status'] == 'resolved' and body['spell'] == kind
    replay = await client.post(url, headers=headers, json=payload)
    assert replay.status_code == 200 and replay.json() == body
    conflict = await client.post(url, headers=headers, json={**payload, 'intent': '改变原请求的愿望'})
    assert conflict.status_code == 409
    await db.refresh(session)
    await db.refresh(actor)
    assert world_tick(session) == before + 1 and actor.hp_current == 12 and actor.spell_slots == {'1st': 2}
    viewed = (await client.get(url + '/' + str(actor.id), headers=headers)).json()['active']
    obj = read_gameplay_state(session).world.entities['badge']
    if kind == 'prestidigitation':
        assert obj.state == {'soiled': False, 'serial': 'original'}
        assert body['object_cleaned'] and not viewed and body['expires_at_tick'] is None
    else:
        assert obj.state['soiled'] is True and not body['object_cleaned']
        assert body['expires_at_tick'] == before + 11
        assert viewed == [{'spell': kind, 'point': {'x': 7, 'y': 5, 'z': 0.0},
            'option_id': expected, 'expires_at_tick': before + 11}]
    return body


@pytest.mark.parametrize('kind, intent, option', CASES)
async def test_three_cantrips_through_one_authoritative_entry(
        client, db_session, cantrip_scene, monkeypatch, kind, intent, option):
    model = AsyncMock(return_value=json.dumps({'option_id': option}))
    monkeypatch.setattr(cantrips, 'request_presentation', model)
    await verify_cast(client, db_session, cantrip_scene, kind, intent, option)
    assert model.await_count == 1


@pytest.mark.parametrize('invalid', ['range', 'cover', 'source', 'material', 'volume', 'hidden', 'out_of_scene', 'stale', 'foreign'])
async def test_rejected_actions_spend_no_time_or_model_request(
        client, db_session, cantrip_scene, monkeypatch, invalid):
    session, caster, headers = cantrip_scene
    model = AsyncMock(return_value='{"option_id":"bell"}')
    monkeypatch.setattr(cantrips, 'request_presentation', model)
    kind = 'prestidigitation' if invalid in {'hidden', 'volume', 'out_of_scene'} else 'minor-illusion'
    body = make_request(session, caster, kind, '尝试一个无害的戏法')
    expected = 400
    if invalid == 'range':
        body['point'] = {'x': 12, 'y': 5}
    elif invalid == 'cover':
        state = read_gameplay_state(session)
        state.world.physical_scene.grid_data = {'6_5': 'wall'}
        write_gameplay_state(session, state)
    elif invalid == 'source':
        caster.cantrips = []
    elif invalid == 'material':
        caster.equipment = {}
    elif invalid in {'volume', 'hidden', 'out_of_scene'}:
        state = read_gameplay_state(session)
        target = state.world.entities['badge']
        if invalid == 'volume':
            target.cleanable_volume_cu_inches = 1729
        elif invalid == 'hidden':
            target.state['hidden'] = True
        else:
            target.location_id = 'another-place'
        write_gameplay_state(session, state)
    elif invalid == 'stale':
        body['expected_world_tick'] += 1
        expected = 409
    else:
        guest = User(id=str(uuid4()), username='cantrip-pilot-guest', password_hash='unused')
        db_session.add(guest)
        headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
        expected = 403
    await db_session.commit()
    before = world_tick(session)
    response = await client.post(endpoint(session), headers=headers, json=body)
    assert response.status_code == expected, response.text
    await db_session.refresh(session)
    await db_session.refresh(caster)
    assert world_tick(session) == before and not model.await_count
    assert caster.spell_slots == {'1st': 2} and caster.hp_current == 12
    assert read_gameplay_state(session).world.entities['badge'].state['soiled'] is True


async def test_model_cannot_modify_authoritative_effect(client, db_session, cantrip_scene, monkeypatch):
    model = AsyncMock(return_value='{"option_id":"stain_fades","damage":12,"position":[5,7],"object_cleaned":false}')
    monkeypatch.setattr(cantrips, 'request_presentation', model)
    await verify_cast(client, db_session, cantrip_scene,
        'prestidigitation', '我要清洁原徽章，另外编造伤害。', 'dust_lifts', origin='fallback')
    assert model.await_count == 1


async def test_recast_replaces_timed_effect_and_it_expires_on_the_shared_clock(
        client, db_session, cantrip_scene, monkeypatch):
    from services.exploration_interval_service import advance_exploration_interval

    session, caster, headers = cantrip_scene
    model = AsyncMock(return_value='{"option_id":"open_palm"}')
    monkeypatch.setattr(cantrips, 'request_presentation', model)
    await verify_cast(client, db_session, cantrip_scene, 'mage-hand', '手掌朝上', 'open_palm')
    url = endpoint(session)
    later = {**make_request(session, caster, 'mage-hand', '手掌朝上'), 'point': {'x': 8, 'y': 5}}
    recast = await client.post(url, headers=headers, json=later)
    assert recast.status_code == 200, recast.text
    await db_session.refresh(session)
    for _ in range(9):
        await advance_exploration_interval(db_session, session, str(uuid4()))
    await db_session.commit()
    active = (await client.get(url+'/'+str(caster.id), headers=headers)).json()['active']
    assert len(active) == 1 and active[0]['point']['x'] == 8
    assert active[0]['expires_at_tick'] == world_tick(session) + 1
    await advance_exploration_interval(db_session, session, str(uuid4()))
    await db_session.commit()
    assert (await client.get(url+'/'+str(caster.id), headers=headers)).json()['active'] == []
    assert model.await_count == 2


@pytest.fixture
async def synthetic_provider(monkeypatch):
    from dotenv import dotenv_values
    from httpx import AsyncClient
    from langchain_openai import ChatOpenAI
    from services import llm

    configured = dotenv_values(Path(os.environ['DND_PILOT_LIVE_SETTINGS']), interpolate=False)
    key = configured.get('LLM_API_KEY')
    model = configured.get('LLM_MODEL') or 'claude-sonnet-4-6'
    assert key and key != 'test-key'
    optional = {}
    if configured.get('LLM_REASONING_EFFORT'):
        optional['reasoning_effort'] = configured['LLM_REASONING_EFFORT']

    # Each async test owns an event loop. Do not inherit the provider's global HTTP pool.
    async with AsyncClient(timeout=7) as http_client:
        def live_factory(**options):
            return ChatOpenAI(api_key=key, base_url=configured.get('LLM_BASE_URL') or 'https://aihubmix.com/v1',
                model=model, max_retries=0, timeout=7, http_async_client=http_client, **options, **optional)

        monkeypatch.setattr(llm, 'get_llm', live_factory)
        yield model


@pytest.mark.skipif(not os.environ.get('DND_PILOT_LIVE_SETTINGS'), reason='Explicit synthetic online probe only')
@pytest.mark.parametrize('kind, intent, option', [
    ('minor-illusion', '请制造一串脚步声。', 'footsteps'),
    ('prestidigitation', '让污痕从表面褪去。', 'stain_fades'),
    ('mage-hand', '让手指微微弯曲。', 'curled_fingers'),
])
async def test_configured_model_through_production_http(client, db_session, cantrip_scene, monkeypatch,
        kind, intent, option, synthetic_provider):
    import time

    original = cantrips.request_presentation
    calls = []
    async def counted(*args, **kwargs):
        calls.append(1)
        try:
            raw = await original(*args, **kwargs)
        except Exception as error:
            print('MODEL_RESPONSE_ERROR', type(error).__name__)
            raise
        print('MODEL_RESPONSE', json.dumps({'type': type(raw).__name__, 'empty': not raw}))
        return raw
    monkeypatch.setattr(cantrips, 'request_presentation', counted)
    clock = time.perf_counter()
    result = await verify_cast(client, db_session, cantrip_scene, kind, intent, None)
    assert len(calls) == 1
    print('LIVE_RESULT', json.dumps({'model': synthetic_provider, 'spell': kind, 'option_id': result['option_id'],
        'expected_option': option, 'matches_requested_style': result['option_id'] == option,
        'elapsed_ms_with_replay': round(1000 * (time.perf_counter()-clock)), 'elapsed_world_s': result['elapsed_seconds'],
        'model_calls_including_replay': 1}))

@pytest.mark.parametrize('answer', ['counterspell', 'decline'])
@pytest.mark.parametrize('mode, description, volume', [
    ('sound', None, None), ('image', None, None), ('sound', None, 'whisper'),
    ('sound', '铁门后传来三下敲门声', None), ('image', '覆着松针的小石碑', None),
    ('scheduled', '铜门沉闷地合上', None),
])
async def test_paid_cantrip_uses_shared_counterspell_and_recovers_result(
        client, db_session, cantrip_scene, monkeypatch, sample_user, combat_server_dice, answer, mode, description, volume):
    from datetime import UTC, datetime

    from models import SessionMember
    from services.character_control_service import set_character_control

    session, caster, headers = cantrip_scene
    guest = User(id=str(uuid4()), username='cantrip-counter', password_hash='fixture-only')
    db_session.add(guest)
    await db_session.flush()
    from tests.integration.test_mending_targets import companion

    reactor = await companion(db_session, session, caster)
    reactor.session_id, reactor.is_player, reactor.user_id, reactor.char_class = session.id, True, guest.id, 'Wizard'
    reactor.known_spells = reactor.prepared_spells = ['Counterspell']
    reactor.spell_slots = {'3rd': 1}
    session.is_multiplayer, session.host_user_id, session.room_code = True, sample_user.id, 'NAR420'
    session.game_state = {**session.game_state,
        'companion_ids': [reactor.id],
        'multiplayer': {'game_started': True, 'current_speaker_user_id': sample_user.id}}
    set_character_control(session, reactor, user_id=guest.id)
    state = read_gameplay_state(session)
    state.world.physical_scene.positions[str(reactor.id)] = TouchPosition(x=5, y=6)
    add_observer(state, 'sentinel', {'x': 7, 'y': 6}, sight=25)
    add_observer(state, 'secret', {'x': 8, 'y': 6}, hidden=True, sight=25)
    write_gameplay_state(session, state)
    now = datetime.now(UTC).replace(tzinfo=None)
    db_session.add_all([
        SessionMember(session_id=session.id, user_id=sample_user.id, character_id=caster.id, role='host', last_seen_at=now),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=reactor.id, role='player', last_seen_at=now),
    ])
    await db_session.commit()
    appearance = 'chest' if mode == 'image' else 'footsteps'
    model = AsyncMock(return_value=json.dumps({'option_id': appearance}))
    monkeypatch.setattr(cantrips, 'request_presentation', model)

    examine, observe = ('examine_image', 'watch_image') if mode == 'image' else ('examine_sound', 'listen')
    npc = AsyncMock(return_value=json.dumps({'choices': {'1': examine, '2': observe}}))
    combat_server_dice(d20=[15] if answer == 'decline' else [])
    monkeypatch.setattr(npc_rulings, 'request_reactions', npc)

    intent = '' if description else ('木箱' if mode == 'image' else '脚步声')
    body = make_request(session, caster, 'minor-illusion', intent)
    if mode == 'scheduled':
        body['sound_schedule'] = [{'offset_rounds': 0, 'description': description}]
    elif description:
        body['illusion_description'] = description
    if volume is not None:
        body['sound_volume'] = volume
    if mode == 'image':
        body['illusion_mode'] = 'image'
    path = f'/game/sessions/{session.id}'
    cast = await client.post(endpoint(session), headers=headers, json=body)
    assert cast.status_code == 200, cast.text
    waiting = cast.json()
    assert waiting['status'] == 'pending_counterspell' and waiting['world_tick'] == 0
    assert not model.await_count and not npc.await_count
    assert (await client.post(endpoint(session), headers=headers, json=body)).json() == waiting
    if volume is not None:
        changed = {**body, 'sound_volume':'scream'}
        assert (await client.post(endpoint(session), headers=headers, json=changed)).status_code == 409
    if description:
        changed = {**body, 'sound_schedule': [{'offset_rounds': 1, 'description': description}]} if mode == 'scheduled' else {
            **body, 'illusion_description': '改过的描述'}
        assert (await client.post(endpoint(session), headers=headers, json=changed)).status_code == 409
    assert (await client.post(endpoint(session), headers=headers, json={**body, 'request_id': str(uuid4())})).status_code == 409

    guest_auth = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    assert (await client.get(f'{endpoint(session)}/{caster.id}', headers=guest_auth)).status_code == 403
    own = await client.get(path, headers=headers)
    assert not own.json()['game_state'].get('pending_exploration_reaction')
    observed = await client.get(path, headers=guest_auth)
    assert observed.status_code == 200, observed.text
    prompt = observed.json()['game_state']['pending_exploration_reaction']
    assert prompt['type'] == 'counterspell'
    assert '_exploration_narrative_cantrip_counterspell' not in observed.text and 'instant_spell_id' not in prompt
    # A changed sheet cannot substitute for the chance/DC frozen by the paid cast.
    await db_session.refresh(caster)
    caster.derived = {**caster.derived, 'spell_save_dc': 20}
    await db_session.commit()
    request = {'prompt_id': prompt['id'], 'character_id': reactor.id, 'reaction_type': answer}
    if answer == 'counterspell':
        request['spell_slot_level'] = 3
    assert (await client.post(path + '/exploration-reaction', headers=headers, json=request)).status_code == 403
    reaction = await client.post(path + '/exploration-reaction', headers=guest_auth, json=request)
    assert reaction.status_code == 200, reaction.text
    assert (await client.post(path + '/exploration-reaction', headers=guest_auth, json=request)).json() == reaction.json()
    terminal = (await client.post(endpoint(session), headers=headers, json=body)).json()
    assert terminal['world_tick'] == 1 and terminal['elapsed_seconds'] == 6
    assert terminal['status'] == ('resolved' if answer == 'decline' else 'countered')
    assert model.await_count == (answer == 'decline' and not description)
    assert npc.await_count == (answer == 'decline')
    assert '暗哨' not in reaction.text and '暗哨' not in terminal['narration']
    await db_session.refresh(session)
    effects = read_gameplay_state(session).adjudication.narrative_cantrips
    if answer == 'decline':
        message = '工坊守卫仔细辨察' if mode == 'image' else '工坊守卫仔细辨听'
        assert message in terminal['narration']
        effect, = effects.values()
        assert effect.illusion_mode == ('image' if mode == 'image' else None) and effect.sound_volume == volume
        if volume is not None:
            assert '一串脚步声' not in terminal['narration']
            sensed = await client.get(f'{endpoint(session)}/{reactor.id}', headers=guest_auth)
            assert sensed.json()['observed_sounds'][0]['sound_volume'] == volume
        if description:
            assert terminal['selection'] == 'player'
            if mode == 'scheduled':
                assert effect.sound_schedule.start_tick == 1
                assert effect.sound_schedule.cues[0].description == description
            else:
                assert effect.illusion_description == description
            assert npc.await_args.args[0] == description
            sensed = await client.get(f'{endpoint(session)}/{reactor.id}', headers=guest_auth)
            sensed_key, label_key = ('observed_images', 'object_name') if mode == 'image' else ('observed_sounds', 'description')
            assert sensed.json()[sensed_key][0][label_key] == description
            assert description not in (await client.get(path, headers=guest_auth)).text
        rulings = effect.observer_rulings
        assert set(rulings) == {'sentinel', 'secret'}
        assert rulings['sentinel'].check.model_dump() == {'dc': 10, 'd20': 15, 'total': 17, 'discerned': True}
    else:
        assert not effects
    await db_session.refresh(reactor)
    assert reactor.spell_slots == {'3rd': int(answer == 'decline')}


async def test_view_filters_hidden_objects_and_shared_projection_hides_active_effects(
        client, db_session, cantrip_scene):
    session, caster, headers = cantrip_scene
    state = read_gameplay_state(session)
    state.world.entities['secret'] = state.world.entities['badge'].model_copy(update={
        'id': 'secret', 'name': '暗格密盒', 'visibility': FactVisibility(scope='dm')})
    state.world.physical_scene.positions['secret'] = TouchPosition(x=6, y=6)
    write_gameplay_state(session, state)
    await db_session.commit()

    url = endpoint(session)
    found = (await client.get(f'{url}/{caster.id}', headers=headers)).json()
    assert found['cleanable_objects'] == [{'id': 'badge', 'name': '木徽章'}]
    cast = await client.post(url, headers=headers, json=make_request(session, caster, 'mage-hand', ''))
    assert cast.status_code == 200, cast.text
    shared = (await client.get(f'/game/sessions/{session.id}', headers=headers)).json()['game_state']
    assert 'narrative_cantrips' not in shared['gameplay'].get('adjudication', {})
    assert 'physical_scene' not in shared['gameplay']['world']
    assert 'cleanable_volume_cu_inches' not in shared['gameplay']['world']['entities']['badge']
    await db_session.refresh(session)
    assert world_tick(session) == 1


async def test_mage_hand_does_not_revive_after_leaving_range(client, db_session, cantrip_scene):
    session, caster, headers = cantrip_scene
    url = endpoint(session)
    body = make_request(session, caster, 'mage-hand', '')
    assert (await client.post(url, headers=headers, json=body)).status_code == 200
    await db_session.refresh(session)
    for x in [14, 5]:
        state = read_gameplay_state(session)
        state.world.physical_scene.positions[str(caster.id)] = TouchPosition(x=x, y=5)
        write_gameplay_state(session, state)
        await db_session.commit()
        assert (await client.get(f'{url}/{caster.id}', headers=headers)).json()['active'] == []
    assert world_tick(session) == 1


async def test_model_patch_cannot_author_or_restore_soil(client, db_session, cantrip_scene):
    from pydantic import ValidationError

    from schemas.gameplay import WorldPatch
    from services.world_state_service import apply_world_patch

    session, caster, headers = cantrip_scene
    with pytest.raises(ValidationError, match='Cleanable volume must come from trusted'):
        WorldPatch(entities=[WorldEntity(id='fake', kind='object', name='假物件', cleanable_volume_cu_inches=12)])

    response = await client.post(endpoint(session), headers=headers,
        json=make_request(session, caster, 'prestidigitation', ''))
    assert response.status_code == 200 and response.json()['object_cleaned']
    await db_session.refresh(session)
    apply_world_patch(session, WorldPatch(entities=[WorldEntity(id='badge', kind='npc', name='徽章',
        state={'soiled': True, 'volume_cu_inches': 2222})]), source_action_id='narrative-patch')
    obj = read_gameplay_state(session).world.entities['badge']
    assert obj.kind == 'object' and obj.cleanable_volume_cu_inches == 12 and obj.state['soiled'] is False

async def test_authored_workshop_exposes_and_cleans_bell_without_repairing_it(
        client, db_session, sample_user, sample_character, upload_env):
    from tests.integration.test_authored_physical_space import auth, create, imported

    module_id = await imported(client, sample_user)
    session = await create(client, db_session, sample_user, sample_character, module_id)
    caster = sample_character
    caster.char_class = 'Wizard'
    caster.cantrips = ['Prestidigitation']
    await db_session.commit()

    url, headers = endpoint(session), auth(sample_user)
    view = await client.get(f'{url}/{caster.id}', headers=headers)
    assert view.status_code == 200
    assert view.json()['cleanable_objects'] == [{'id': 'bell', 'name': '黄铜小铃'}]
    body = {**make_request(session, caster, 'prestidigitation', ''), 'object_id': 'bell'}
    result = await client.post(url, headers=headers, json=body)
    assert result.status_code == 200 and result.json()['object_cleaned']
    await db_session.refresh(session)
    assert (await client.get(f'{url}/{caster.id}', headers=headers)).json()['cleanable_objects'] == []
    bell = read_gameplay_state(session).world.entities['bell']
    assert bell.state == {'charges': 0, 'magic_lost': True, 'soiled': False}
    assert not any(entry.repaired for entry in bell.physical_damage.breaks)

@pytest.mark.parametrize('face,discerned', [(12, False), (13, True)])
async def test_minor_illusion_audible_npcs_use_bound_investigation(
        client, db_session, cantrip_scene, monkeypatch, combat_server_dice, face, discerned):
    session, caster, auth = cantrip_scene
    from services.dnd_rules import calc_derived

    caster.ability_scores = {**caster.ability_scores, 'int': 20}
    caster.derived = calc_derived(caster.char_class, caster.level, caster.ability_scores)
    state = read_gameplay_state(session)
    add_observer(state, 'sentinel', {'x': 7, 'y': 6})
    add_observer(state, 'secret', {'x': 8, 'y': 5}, hidden=True)
    add_observer(state, 'deaf', {'x': 8, 'y': 4}, deafened=True)
    add_observer(state, 'behind-wall', {'x': 10, 'y': 5})
    add_observer(state, 'above', {'x': 7, 'y': 5, 'z': 26})
    add_observer(state, 'busy', {'x': 7, 'y': 7}, busy=True)
    state.world.physical_scene.grid_data = {'9_5': 'wall'}
    write_gameplay_state(session, state)
    await db_session.commit()
    from tests.integration.test_burning_hands_147_acceptance import dice_spy

    combat_server_dice(d20=[face])
    dice = dice_spy(monkeypatch)
    model = AsyncMock(return_value='{"choices":{"1":"examine_sound","2":"listen"}}')
    monkeypatch.setattr(npc_rulings, 'request_reactions', model)

    url = endpoint(session)
    command = make_request(session, caster, 'minor-illusion', '')
    response = await client.post(url, headers=auth, json=command)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body['status'] == 'resolved' and body['world_tick'] == 1
    assert '工坊守卫仔细辨听' in body['narration']
    assert '暗哨' not in response.text and '"discerned":' not in response.text and '"d20":' not in response.text
    assert (await client.post(url, headers=auth, json=command)).json() == body
    public = await client.get(f'/game/sessions/{session.id}', headers=auth)
    assert public.status_code == 200 and 'observer_rulings' not in public.text
    assert 'exploration_observer' not in public.text and '暗哨' not in public.text
    active = await client.get(f'{url}/{caster.id}', headers=auth)
    assert active.status_code == 200 and 'observer_rulings' not in active.text
    await db_session.refresh(session)
    effect, = read_gameplay_state(session).adjudication.narrative_cantrips.values()
    reactions = effect.observer_rulings
    assert set(reactions) == {'sentinel', 'secret', 'busy'}
    assert reactions['sentinel'].check.model_dump() == {'dc': 15, 'd20': face, 'total': face + 2, 'discerned': discerned}
    assert reactions['secret'].option_id == 'listen' and reactions['secret'].check is None
    assert reactions['busy'].selection == 'forced_by_scene'
    assert model.await_count == 1 and sum(call.args == (1, 20) for call in dice.call_args_list) == 1
    stimulus, menus = model.call_args.args
    assert stimulus == '一声铃响' and set(menus) == {'1', '2'}
    assert '暗哨' not in json.dumps(menus, ensure_ascii=False)
    assert read_gameplay_state(session).world.physical_scene.positions['sentinel'] == TouchPosition(x=7, y=6)


@pytest.mark.parametrize('proposed', [
    '{"choices":{"1":"ask"}}',
    '{"choices":{"1":"examine_sound"},"damage":20}',
    '{"choices":{"999":"examine_sound","1":"examine_sound"}}',
    TimeoutError(),
])
async def test_invalid_or_unavailable_observer_choices_use_default(
        client, db_session, cantrip_scene, monkeypatch, proposed):
    session, caster, auth = cantrip_scene
    state = read_gameplay_state(session)
    add_observer(state, 'sentinel', {'x': 7, 'y': 6})
    write_gameplay_state(session, state)
    await db_session.commit()
    model = AsyncMock(side_effect=proposed) if isinstance(proposed, Exception) else AsyncMock(return_value=proposed)
    monkeypatch.setattr(npc_rulings, 'request_reactions', model)

    response = await client.post(endpoint(session), headers=auth, json=make_request(session, caster, 'minor-illusion', ''))
    assert response.status_code == 200 and response.json()['status'] == 'resolved'
    assert '工坊守卫留意着这阵声响' in response.json()['narration']
    await db_session.refresh(session)
    effect, = read_gameplay_state(session).adjudication.narrative_cantrips.values()
    reaction = effect.observer_rulings['sentinel']
    assert reaction.option_id == 'listen' and reaction.selection == 'fallback' and reaction.check is None
    assert model.await_count == 1 and world_tick(session) == 1


async def test_mage_hand_uses_same_choices_with_distinct_visual_rules(
        client, db_session, cantrip_scene, monkeypatch, combat_server_dice):
    session, caster, auth = cantrip_scene
    state = read_gameplay_state(session)
    add_observer(state, 'sentinel', {'x': 7, 'y': 6}, hearing=None, sight=25, deafened=True)
    add_observer(state, 'hidden', {'x': 8, 'y': 6}, hearing=None, sight=25, hidden=True)
    add_observer(state, 'blind', {'x': 6, 'y': 4}, hearing=None, sight=25, blinded=True)
    add_observer(state, 'covered', {'x': 10, 'y': 5}, hearing=None, sight=25)
    add_observer(state, 'occupied', {'x': 6, 'y': 4}, hearing=None, sight=25, busy=True)
    state.world.physical_scene.grid_data = {'9_5': 'wall'}
    write_gameplay_state(session, state)
    await db_session.commit()
    from tests.integration.test_burning_hands_147_acceptance import dice_spy

    combat_server_dice(d20=[20])
    dice = dice_spy(monkeypatch)
    model = AsyncMock(return_value='{"choices":{"1":"ask","2":"ask"}}')
    monkeypatch.setattr(npc_rulings, 'request_reactions', model)
    url = endpoint(session)
    command = make_request(session, caster, 'mage-hand', '')
    response = await client.post(url, headers=auth, json=command)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body['status'] == 'resolved' and body['world_tick'] == 1
    assert '工坊守卫开口询问' in body['narration'] and '暗哨' not in response.text
    assert (await client.post(url, headers=auth, json=command)).json() == body
    await db_session.refresh(session)
    effect, = read_gameplay_state(session).adjudication.narrative_cantrips.values()
    assert {name: ruling.option_id for name, ruling in effect.observer_rulings.items()} == {
        'sentinel': 'ask', 'hidden': 'ask', 'occupied': 'watch'}
    assert all(ruling.check is None for ruling in effect.observer_rulings.values())
    assert model.await_count == 1 and not dice.call_args_list


async def test_narrative_world_patch_cannot_author_npc_observer_profile():
    from pydantic import ValidationError
    from schemas.gameplay import WorldPatch

    with pytest.raises(ValidationError, match='trusted author data'):
        WorldPatch(entities=[WorldEntity(id='fake', kind='npc', name='假守卫',
            exploration_observer=ExplorationObserver(hearing_ft=25))])


async def test_authored_workshop_admits_observer_without_runtime_seed(
        client, db_session, sample_user, sample_character, upload_env, monkeypatch):
    from tests.integration.test_authored_physical_space import auth, create, imported

    module_id = await imported(client, sample_user)
    session = await create(client, db_session, sample_user, sample_character, module_id)
    caster = sample_character
    caster.char_class, caster.cantrips = 'Wizard', ['Minor Illusion', 'Mage Hand']
    caster.equipment = {'gear': ['Component Pouch']}
    await db_session.commit()
    model = AsyncMock(side_effect=['{"choices":{"1":"listen"}}', '{"choices":{"1":"ask"}}'])
    monkeypatch.setattr(npc_rulings, 'request_reactions', model)
    for spell, expected in [('minor-illusion', '黄铜构装守卫留意'), ('mage-hand', '黄铜构装守卫开口询问')]:
        payload = {**make_request(session, caster, spell, ''), 'point': {'x': 2, 'y': 4}}
        result = await client.post(endpoint(session), headers=auth(sample_user), json=payload)
        assert result.status_code == 200, result.text
        assert expected in result.json()['narration']
        await db_session.refresh(session)
    assert world_tick(session) == 2 and model.await_count == 2

@pytest.mark.skipif(not os.environ.get('DND_PILOT_LIVE_SETTINGS'), reason='Explicit synthetic online probe only')
@pytest.mark.parametrize('spell, allowed', [
    ('minor-illusion', {'listen', 'examine_sound'}),
    ('mage-hand', {'watch', 'ask'}),
])
async def test_configured_npc_model_through_actual_spell(
        client, db_session, cantrip_scene, monkeypatch, spell, allowed, synthetic_provider):
    session, caster, auth = cantrip_scene
    state = read_gameplay_state(session)
    add_observer(state, 'synthetic-example', {'x': 7, 'y': 6}, sight=20)
    write_gameplay_state(session, state)
    await db_session.commit()

    from asyncio import CancelledError
    from time import perf_counter

    original = npc_rulings.request_reactions

    async def report_provider(*args):
        start = perf_counter()
        try:
            raw = await original(*args)
            print('NPC_PROVIDER_RESPONSE', round(perf_counter() - start, 2), repr(raw)[:240])
            return raw
        except (Exception, CancelledError) as error:
            print('NPC_PROVIDER_ERROR', round(perf_counter() - start, 2), type(error).__name__)
            raise

    provider = AsyncMock(wraps=report_provider)
    monkeypatch.setattr(npc_rulings, 'request_reactions', provider)
    url = endpoint(session)
    body = make_request(session, caster, spell, '')
    response = await client.post(url, headers=auth, json=body)
    assert response.status_code == 200 and response.json()['status'] == 'resolved'
    assert (await client.post(url, headers=auth, json=body)).json() == response.json()
    await db_session.refresh(session)
    effect, = read_gameplay_state(session).adjudication.narrative_cantrips.values()
    choice = effect.observer_rulings['synthetic-example']
    assert choice.selection == 'model' and choice.option_id in allowed
    assert provider.await_count == 1 and world_tick(session) == 1
    print('NPC_LIVE_RESULT', synthetic_provider, spell, choice.option_id)

async def test_image_cast_is_one_ephemeral_object_and_replaces_sound(
        client, db_session, cantrip_scene, monkeypatch, combat_server_dice):
    from services.dnd_rules import calc_derived
    from tests.integration.test_burning_hands_147_acceptance import dice_spy

    session, caster, headers = cantrip_scene
    caster.ability_scores = {**caster.ability_scores, 'int': 20}
    caster.derived = calc_derived(caster.char_class, caster.level, caster.ability_scores)
    state = read_gameplay_state(session)
    add_observer(state, 'ear', {'x': 7, 'y': 7})
    add_observer(state, 'eye', {'x': 7, 'y': 6}, hearing=None, sight=25)
    state.world.entities['eye'].exploration_observer.investigation_modifier = 2
    unchanged_world = state.world.physical_scene.model_dump()
    unchanged_entities = set(state.world.entities)
    write_gameplay_state(session, state)
    await db_session.commit()

    model = AsyncMock(side_effect=[
        '{"choices":{"1":"listen"}}', '{"choices":{"1":"examine_image"}}',
    ])
    monkeypatch.setattr(npc_rulings, 'request_reactions', model)
    combat_server_dice(d20=[13])
    dice = dice_spy(monkeypatch)
    url = endpoint(session)
    legacy = make_request(session, caster, 'minor-illusion', '')
    original = await client.post(url, headers=headers, json=legacy)
    assert original.status_code == 200 and original.json()['option_id'] == 'bell'
    await db_session.refresh(session)
    image = {**make_request(session, caster, 'minor-illusion', ''), 'illusion_mode': 'image'}
    created = await client.post(url, headers=headers, json=image)
    assert created.status_code == 200, created.text
    result = created.json()
    assert result['option_id'] == 'chest' and result['world_tick'] == 2 and result['expires_at_tick'] == 12
    assert '木箱' in result['narration'] and '仔细辨察' in result['narration']
    assert (await client.post(url, headers=headers, json=image)).json() == result
    assert (await client.post(url, headers=headers, json=legacy)).json() == original.json()
    assert (await client.post(url, headers=headers, json={**image, 'illusion_mode': 'sound'})).status_code == 409

    await db_session.refresh(session)
    updated = read_gameplay_state(session)
    active, = updated.adjudication.narrative_cantrips.values()
    assert active.illusion_mode == 'image' and active.spell_save_dc == 15
    assert set(active.observer_rulings) == {'eye'}
    assert active.observer_rulings['eye'].check.model_dump() == {
        'dc': 15, 'd20': 13, 'total': 15, 'discerned': True,
    }
    assert updated.world.physical_scene.model_dump() == unchanged_world
    assert set(updated.world.entities) == unchanged_entities
    visible = await client.get(f'{url}/{caster.id}', headers=headers)
    assert visible.status_code == 200 and visible.json()['active'][0]['illusion_mode'] == 'image'
    assert 'spell_save_dc' not in visible.text and 'observer_rulings' not in visible.text
    assert model.await_count == 2 and sum(call.args == (1, 20) for call in dice.call_args_list) == 1
    image_menu = model.await_args_list[1].args[1]['1']['options']
    assert set(image_menu) == {'watch_image', 'examine_image'}


@pytest.mark.parametrize('failure', ['cover', 'range', 'size', 'other_spell', 'description_and_intent'])
async def test_image_requires_a_legal_cube_before_time_or_model(
        client, db_session, cantrip_scene, monkeypatch, failure):
    session, caster, headers = cantrip_scene
    command = {**make_request(session, caster, 'minor-illusion', '巨型物体'),
        'illusion_mode': 'image'}
    expected = 400
    if failure == 'cover':
        state = read_gameplay_state(session)
        state.world.physical_scene.grid_data = {'6_5': 'wall'}
        write_gameplay_state(session, state)
    elif failure == 'range':
        command['point'] = {'x': 12, 'y': 5}
    elif failure == 'size':
        command['size_ft'] = 15
        expected = 422
    elif failure == 'other_spell':
        command['spell'] = 'mage-hand'
        expected = 422
    else:
        command['illusion_description'] = '一座静止的小石像'
        expected = 422
    await db_session.commit()
    presentation = AsyncMock()
    monkeypatch.setattr(cantrips, 'request_presentation', presentation)
    result = await client.post(endpoint(session), headers=headers, json=command)
    assert result.status_code == expected, result.text
    await db_session.refresh(session)
    assert world_tick(session) == 0 and not presentation.await_count
    assert not read_gameplay_state(session).adjudication.narrative_cantrips
