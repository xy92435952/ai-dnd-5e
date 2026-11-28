"""Exact earlier replies to a paid Counterspell in a live long-casting window."""
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from sqlalchemy import select

from api.auth import create_token
from models import GameLog, SessionMember, User
from services.character_control_service import set_character_control
from services.combat_turn_state_service import get_turn_state
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_exploration_counterspell import (
    counter, pair, response_choice,
)
from tests.integration.test_fighter_advanced_endpoints import fighter_battle
from tests.integration.test_long_casting_counterspell import choice, prompt, react, setup
from tests.integration.test_long_casting_player import body, player_cast, post, start, view
from tests.integration.test_mending_targets import companion
from tests.integration.test_mending_executor import broken, world_tick


pytestmark = pytest.mark.integration


async def add_guest(db, session, owner, peer):
    guest = User(id=str(uuid4()), username=f'c313-{uuid4().hex[:8]}', password_hash='unused')
    db.add(guest)
    await db.flush()
    peer.user_id, peer.is_player = guest.id, True
    session.is_multiplayer, session.host_user_id, session.room_code = True, session.user_id, 'CS313C'
    state = session.game_state or {}
    session.game_state = {**state, 'multiplayer': {'game_started': True, 'current_speaker_user_id': session.user_id}}
    set_character_control(session, peer, user_id=guest.id)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    db.add_all([
        SessionMember(session_id=session.id, user_id=session.user_id, character_id=owner.id, role='host', last_seen_at=now),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=peer.id, role='player', last_seen_at=now),
    ])
    await db.commit()
    return {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}


async def refresh(db, *rows):
    for row in rows:
        await db.refresh(row)


@pytest.mark.parametrize('ending', ['counter-back', 'let-counter-succeed'])
async def test_earlier_exploration_counter_receipt_tracks_its_own_window(client, db_session, pair, ending):
    session, caster, reactor, host_headers = pair
    guest_headers = await add_guest(db_session, session, caster, reactor)
    original, opening = await start(client, session, caster, host_headers)
    assert opening['credited_rounds'] == 1 and opening['awaiting_reaction']
    first = await response_choice(client, session, reactor, guest_headers, slot=3)
    first_result = await post(client, session, guest_headers, 'reaction', first)
    assert first_result['phase'] == 'casting' and first_result['awaiting_reaction']
    assert await post(client, session, guest_headers, 'reaction', first) == first_result
    follow = await response_choice(client, session, caster, host_headers,
        kind='counterspell' if ending == 'counter-back' else 'decline', slot=4)
    terminal = await post(client, session, host_headers, 'reaction', follow)
    phase = 'casting' if ending == 'counter-back' else 'interrupted'
    assert terminal['phase'] == phase and not terminal['awaiting_reaction']
    origin = await post(client, session, host_headers, 'start', original)
    assert origin['phase'] == phase and not origin['awaiting_reaction']
    assert await post(client, session, host_headers, 'reaction', follow) == terminal
    denied = await client.post(f'/game/sessions/{session.id}/casting/reaction', headers=host_headers, json=first)
    assert denied.status_code == 403
    await refresh(db_session, session, caster, reactor)
    assert world_tick(session) == 1 and not broken(caster)[0].get('repaired')
    assert caster.spell_slots == {'3rd': 2, '4th': int(ending != 'counter-back')}
    assert reactor.spell_slots == {'3rd': 1, '4th': 1}
    earlier = await post(client, session, guest_headers, 'reaction', first)
    assert (earlier['phase'], earlier['awaiting_reaction'], earlier['credited_rounds']) == (phase, False, 1), (
        'Earlier Counterspell replay still describes a closed stack', first_result, earlier, terminal)

    if ending == 'counter-back':
        step = body(caster, await view(client, session, caster, host_headers), casting_id=opening['casting_id'])
        next_interval = await post(client, session, host_headers, 'continue', step)
        assert next_interval['awaiting_reaction'] and next_interval['credited_rounds'] == 2
        earlier = await post(client, session, guest_headers, 'reaction', first)
        assert (earlier['phase'], earlier['awaiting_reaction'], earlier['credited_rounds']) == ('casting', False, 1)
        await refresh(db_session, session)
        assert world_tick(session) == 2
        assert read_gameplay_state(session).adjudication.long_castings[opening['casting_id']].counter_window


async def test_earlier_combat_counter_receipt_tracks_paid_npc_and_player_stack(client, db_session, fighter_battle):
    session, caster, combat, host_headers = await setup(db_session, fighter_battle)
    reactor = await companion(db_session, session, caster)
    counter(reactor)
    session.game_state = {**session.game_state, 'companion_ids': [reactor.id]}
    combat.entity_positions = {**combat.entity_positions, reactor.id: {'x': 5, 'y': 6}}
    guest_headers = await add_guest(db_session, session, caster, reactor)
    original, opened = await start(client, session, caster, host_headers)
    assert opened['awaiting_reaction'] and opened['credited_rounds'] == 1
    first = await prompt(client, session, caster, host_headers)
    decline_result = await react(client, session, host_headers, choice(caster, combat, first, 'decline'))
    assert decline_result['awaiting_reaction']
    invitation = await prompt(client, session, reactor, guest_headers)
    pay = choice(reactor, combat, invitation, spell_slot_level=3)
    elected = await react(client, session, guest_headers, pay)
    assert elected['awaiting_reaction'] and elected['actor_state']['spell_slots'] == {'3rd': 1, '4th': 1}
    assert await react(client, session, guest_headers, pay) == elected
    last = await prompt(client, session, caster, host_headers)
    follow = choice(caster, combat, last, spell_slot_level=4)
    terminal = await react(client, session, host_headers, follow)
    assert terminal['phase'] == 'interrupted' and not terminal['awaiting_reaction']
    origin = await post(client, session, host_headers, 'start', original)
    assert origin['phase'] == 'interrupted' and not origin['awaiting_reaction']
    assert await react(client, session, host_headers, follow) == terminal
    await refresh(db_session, session, caster, reactor, combat)
    assert world_tick(session) == 0 and not broken(caster)[0].get('repaired')
    assert caster.spell_slots == {'3rd': 2, '4th': 0} and reactor.spell_slots == {'3rd': 1, '4th': 1}
    assert session.game_state['enemies'][0]['spell_slots'] == {'3rd': 1}
    assert get_turn_state(combat, caster.id)['action_used']
    assert all(get_turn_state(combat, identity)['reaction_used'] for identity in (caster.id, reactor.id, 'target'))
    logs = await db_session.scalars(select(GameLog).where(GameLog.session_id == session.id))
    events, = [log.dice_result['events'] for log in logs if (log.dice_result or {}).get('type') == 'long_casting_counterspell']
    assert len([event for event in events if event['kind'] == 'paid']) == 3
    earlier = await react(client, session, guest_headers, pay)
    assert earlier['actor_state']['spell_slots'] == elected['actor_state']['spell_slots']
    assert (earlier['phase'], earlier['awaiting_reaction'], earlier['credited_rounds']) == ('interrupted', False, 1), (
        'Earlier Counterspell replay still describes a closed stack', elected, earlier, terminal)


async def test_exploration_cancel_closes_prior_counter_without_erasing_paid_six_seconds(client, db_session, pair):
    from services.combat_command_service import combat_receipt

    session, caster, reactor, host_headers = pair
    guest_headers = await add_guest(db_session, session, caster, reactor)
    _, first = await start(client, session, caster, host_headers)
    skip = await response_choice(client, session, reactor, guest_headers, kind='decline')
    await post(client, session, guest_headers, 'reaction', skip)
    step = body(caster, await view(client, session, caster, host_headers), casting_id=first['casting_id'])
    before = await post(client, session, host_headers, 'continue', step)
    assert before['awaiting_reaction'] and before['credited_rounds'] == 2
    paid_key = f"long-casting-step:{step['request_id']}"
    await refresh(db_session, session)
    assert combat_receipt(session, paid_key).response['elapsed_seconds'] == 6
    paid = await response_choice(client, session, reactor, guest_headers, slot=3)
    first_reply = await post(client, session, guest_headers, 'reaction', paid)
    assert first_reply['awaiting_reaction']
    await refresh(db_session, session)
    waiting_seconds = combat_receipt(session, paid_key).response['elapsed_seconds']
    cancel = {'character_id': caster.id, 'casting_id': first['casting_id'], 'request_id': str(uuid4())}
    stopped = await post(client, session, host_headers, 'cancel', cancel)
    assert stopped['phase'] == 'interrupted' and not stopped['awaiting_reaction']
    assert await post(client, session, host_headers, 'cancel', cancel) == stopped
    replayed_step = await post(client, session, host_headers, 'continue', step)
    assert replayed_step['phase'] == 'interrupted' and not replayed_step['awaiting_reaction']
    remote = await post(client, session, guest_headers, 'reaction', paid)
    await refresh(db_session, session, caster, reactor)
    assert world_tick(session) == 2 and not broken(caster)[0].get('repaired')
    assert reactor.spell_slots == {'3rd': 1, '4th': 1} and caster.spell_slots == {'3rd': 2, '4th': 1}
    final_seconds = combat_receipt(session, paid_key).response['elapsed_seconds']
    assert (remote['phase'], remote['awaiting_reaction'], waiting_seconds, final_seconds) == (
        'interrupted', False, 6, 6), 'Cancelled cast replay lost paid progress or kept the old reaction waiting'
