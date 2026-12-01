"""Spell work remains recoverable by its operator without a public casting cue."""

from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from services.gameplay_domain import read_gameplay_state
from tests.integration.test_ai_illusions import command as ai_command, pick
from tests.integration.test_combat_disguise import command, open_battle
from tests.integration.test_combat_minor_illusion import send
from tests.integration.test_disguise_joint_acceptance import configure_sorcerer
from tests.integration.test_exploration_disguise import apparent, cast_command, submit
from tests.integration.test_exploration_illusion_interaction import observe, two_observers  # noqa: F401
from tests.integration.test_exploration_narrative_cantrips import cantrip_scene, endpoint  # noqa: F401
from tests.integration.test_ready_illusions import declaration, end_turn, movement, waiting_choice
from tests.integration.test_ready_trigger_choice import choice


pytestmark = pytest.mark.integration


def assert_hidden(value):
    for name in ('易容术', 'Disguise Self', '_subtle_disguise_ready_owner'):
        assert name not in str(value)


async def view(client, path, headers):
    response = await client.get(path, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def observe_frames(monkeypatch, caster, visitor):
    from services.ws_manager import ws_manager

    frames = {caster.user_id: [], visitor.user_id: []}

    async def deliver(session_id, user_id, payload):
        frames[user_id].append(payload)

    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=list(frames)))
    monkeypatch.setattr(ws_manager, 'send_to_user', deliver)
    return frames


@pytest.mark.parametrize('direct', [False, True])
async def test_subtle_disguise_combat_owner_recovers_cast_but_guest_sees_no_casting_log_or_frame(
        client, db_session, two_observers, monkeypatch, direct):
    session, caster, visitor, owner, guest = two_observers
    await configure_sorcerer(db_session, caster, points=1)
    combat = await open_battle(client, db_session, two_observers)
    frames = observe_frames(monkeypatch, caster, visitor)
    route = f'/game/combat/{session.id}'
    body = {**command(caster, combat), 'metamagic': 'subtle'}
    if direct:
        suffix = '/spell'
    else:
        stage = await send(client, route+'/spell-roll', owner, body)
        assert '易容术' in stage.json()['narration']
        assert (await send(client, route+'/spell-roll', owner, body)).content == stage.content
        assert (await client.post(route+'/spell-roll', headers=guest, json=body)).status_code == 403
        suffix = '/spell-confirm'
        body = {'pending_spell_id': stage.json()['pending_spell_id']}
        assert not read_gameplay_state(session).adjudication.disguises

    settled = await send(client, route+suffix, owner, body)
    assert '易容术' in settled.json()['narration']
    assert (await send(client, route+suffix, owner, body)).json() == settled.json()
    assert (await client.post(route+suffix, headers=guest, json=body)).status_code == 403
    await db_session.refresh(caster)
    assert caster.spell_slots['1st'] == 1 and caster.class_resources['sorcery_points'] == 0
    assert len(frames[visitor.user_id]) >= 2
    for frame in frames[visitor.user_id]:
        assert_hidden({field:frame.get(field) for field in ('action', 'narration', 'dice_result', 'spell_result',
            'special_action', 'log_id', 'actor_id', 'target_id')})
    session_path = f'/game/sessions/{session.id}'
    hidden = await view(client, session_path, guest)
    assert_hidden(hidden['logs'])
    actor_view = await view(client, session_path, owner)
    assert sum('易容术' in row['content'] for row in actor_view['logs']) == 2
    assert apparent(await observe(client, session, visitor, guest), caster)['description'] == '一件整洁的礼服，身形矮小，体态纤细'


async def test_subtle_exploration_disguise_keeps_description_with_the_operator(
        client, db_session, two_observers):
    session, caster, visitor, owner, guest = two_observers
    await configure_sorcerer(db_session, caster, points=1)
    owned_view = await observe(client, session, caster, owner)
    body = cast_command(owned_view, caster, metamagic='subtle')
    applied = await submit(client, session, owner, body)
    assert applied.json()['expires_at_tick'] == 601
    assert (await submit(client, session, owner, body)).content == applied.content
    assert (await client.post(endpoint(session), headers=guest, json=body)).status_code == 403
    session_path = f'/game/sessions/{session.id}'
    published = await view(client, session_path, guest)
    assert_hidden(published['logs'])
    actor_view = await view(client, session_path, owner)
    assert sum('易容术' in row['content'] for row in actor_view['logs']) == 1
    assert apparent(await observe(client, session, visitor, guest), caster)['description'] == '一件整洁的礼服，体态纤细'


async def test_subtle_ready_release_shields_shared_motion_and_private_concentration(
        client, db_session, two_observers, monkeypatch):
    session, caster, visitor, owner, guest = two_observers
    await configure_sorcerer(db_session, caster, points=1)
    combat = await open_battle(client, db_session, two_observers)
    frames = observe_frames(monkeypatch, caster, visitor)
    route = f'/game/combat/{session.id}'
    stage = {**declaration(caster, combat, visitor.id, 'disguise'), 'metamagic': 'subtle'}
    prepared = await send(client, route+'/ready-action', owner, stage)
    assert prepared.json()['ready_action']['spell_name'] == '易容术'
    stage_guest = await view(client, route, guest)
    assert stage_guest['entities'][caster.id]['concentration'] == '准备法术'
    assert_hidden(stage_guest['turn_states'][caster.id]['ready_action'])
    assert '易容术' in (await view(client, route, owner))['entities'][caster.id]['concentration']
    await db_session.refresh(combat)
    await end_turn(client, route, owner, combat)
    await db_session.refresh(combat)
    move = movement(combat, visitor, 3)
    queued = await send(client, route+'/move', guest, move)
    assert queued.json()['pending_movement']
    offered = await waiting_choice(client, route, owner, caster)
    accept = choice(caster, combat, offered, 'ready_spell')
    settled = await send(client, route+'/reaction', owner, accept)
    assert (await send(client, route+'/reaction', owner, accept)).json() == settled.json()
    moved = await send(client, route+'/move', guest, move)
    assert moved.json()['ready_action_results'] == []
    assert (await send(client, route+'/move', guest, move)).json() == moved.json()
    assert_hidden((await view(client, route, guest))['turn_states'][caster.id]['ready_action_resolved'])
    owner_state = (await view(client, route, owner))['turn_states'][caster.id]['ready_action_resolved']
    assert owner_state['spell_name'] == '易容术'
    assert apparent(await observe(client, session, visitor, guest), caster)['description'] == '一身旅行斗篷，身形高挑，体态宽厚'
    assert_hidden((await view(client, f'/game/sessions/{session.id}', guest))['logs'])
    for frame in frames[visitor.user_id]:
        assert_hidden({field:frame.get(field) for field in ('narration', 'dice_result', 'spell_result',
            'special_action', 'ready_action_results', 'concentration_spell_name')})


@pytest.mark.parametrize('expiry', [False, True])
async def test_subtle_ready_discards_private_hold_details_on_public_end(
        client, db_session, two_observers, monkeypatch, expiry):
    session, caster, visitor, owner, guest = two_observers
    await configure_sorcerer(db_session, caster, points=1)
    combat = await open_battle(client, db_session, two_observers)
    frames = observe_frames(monkeypatch, caster, visitor)
    route = f'/game/combat/{session.id}'
    stage = {**declaration(caster, combat, visitor.id, 'disguise'), 'metamagic': 'subtle'}
    await send(client, route+'/ready-action', owner, stage)
    await db_session.refresh(combat)
    if expiry:
        await end_turn(client, route, owner, combat)
        await db_session.refresh(combat)
        await end_turn(client, route, guest, combat)
        await db_session.refresh(combat)
        pick(monkeypatch, None, action='dodge')
        await send(client, route+'/ai-turn', owner, ai_command(combat))
        resolved_key = 'ready_action_expired'
    else:
        body = {'character_id': caster.id, 'request_id': str(uuid4()), 'combat_id': combat.id}
        response = await send(client, route+'/concentration/end', owner, body)
        assert '易容术' in response.json()['narration']
        assert (await send(client, route+'/concentration/end', owner, body)).json() == response.json()
        resolved_key = 'ready_action_failed'
    private = await view(client, route, owner)
    assert private['turn_states'][caster.id][resolved_key]['spell_name'] == '易容术'
    public = await view(client, route, guest)
    assert_hidden(public['turn_states'][caster.id])
    assert_hidden((await view(client, f'/game/sessions/{session.id}', guest))['logs'])
    for frame in frames[visitor.user_id]:
        assert_hidden({field:frame.get(field) for field in ('narration', 'dice_result', 'special_action',
            'ready_action_failed', 'expired_ready_action', 'ready_action_expired_log', 'concentration_spell_name')})
