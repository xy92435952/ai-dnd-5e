"""A paid instant check exposes its original dice only to their actual controller."""

from copy import deepcopy
from datetime import datetime, timezone
import json
from uuid import uuid4

import pytest

from api.auth import create_token
from models import SessionMember, User
from services.bardic_inspiration_service import get_bardic_inspiration_die
from services.character_control_service import set_character_control
from services.combat_death_save_service import turn_token
from services.dnd_rules import calc_derived
from services.instant_counterspell_service import windows
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_c207_control_presence import engine  # noqa: F401
from tests.integration.test_counterspell_check_210 import install_target_counter
from tests.integration.test_instant_counterspell import counter_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_mending_targets import companion
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_ready_missiles_mixed_shields_real_asgi_195 import peers
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
async def test_guest_attributed_inspiration_check_is_private_and_paid_once(
        client, app, engine, db_session, counter_battle, combat_turn_intent, recorded_dice, monkeypatch):
    session, caster, combat, host_headers, body = counter_battle
    await install_target_counter(db_session, session)
    caster.known_spells = caster.prepared_spells = ['Magic Missile']
    guest = User(id=str(uuid4()), username=f'counter-guest-{uuid4().hex[:8]}', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    counter = await companion(db_session, session, caster)
    counter.name, counter.user_id, counter.is_player = 'Inspired guest wizard', guest.id, True
    counter.char_class, counter.level = 'Wizard', 7
    counter.ability_scores = {**caster.ability_scores, 'int': 16}
    counter.derived = calc_derived('Wizard', 7, counter.ability_scores)
    counter.known_spells = counter.prepared_spells = ['Counterspell']
    counter.spell_slots, counter.conditions, counter.class_resources = {'3rd': 1}, ['poisoned'], {}
    bard = await companion(db_session, session, caster)
    bard.name, bard.user_id, bard.char_class = 'Bard donor', caster.user_id, 'Bard'
    bard.derived = calc_derived('Bard', 1, bard.ability_scores)
    bard.class_resources = {'bardic_inspiration_remaining': 1}
    session.host_user_id, session.is_multiplayer = caster.user_id, True
    session.game_state = {**session.game_state, 'companion_ids': [bard.id]}
    set_character_control(session, bard, user_id=caster.user_id)
    set_character_control(session, counter, user_id=guest.id)
    combat.turn_order = [{'character_id': bard.id, 'name': bard.name}, combat.turn_order[0],
        {'character_id': counter.id, 'name': counter.name, 'is_player': True}, combat.turn_order[1]]
    combat.entity_positions = {**combat.entity_positions,
        'target': {'x': 9, 'y': 5}, counter.id: {'x': 18, 'y': 5}, bard.id: {'x': 17, 'y': 5}}
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    db_session.add_all([
        SessionMember(session_id=session.id, user_id=caster.user_id, character_id=caster.id, role='host',
                      last_seen_at=now),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=counter.id, role='player',
                      last_seen_at=now),
    ])
    await db_session.commit()

    url = f'/game/combat/{session.id}'
    guest_token = create_token(guest.id, guest.username)
    guest_headers = {'Authorization': f'Bearer {guest_token}'}
    host_token = host_headers['Authorization'].removeprefix('Bearer ')
    configure, dice = recorded_dice
    configure(d20=[12, 9], damage=[4, 3])
    grant = await combat_turn_intent(session.id, {'entity_id': bard.id, 'target_id': counter.id,
        'feature_name': 'bardic_inspiration'})
    await request(client, 'counter-real-grant', url+'/class-feature', host_headers, grant)
    await db_session.refresh(counter)
    await db_session.refresh(bard)
    assert bard.class_resources['bardic_inspiration_remaining'] == 0
    assert get_bardic_inspiration_die(counter) == 'd6' and dice == []
    ended = await request(client, 'counter-bard-end', url+'/end-turn', host_headers, await combat_turn_intent(session.id))
    assert ended['next_turn_index'] == 1
    await db_session.refresh(combat)
    body = {**body, 'expected_turn_token': turn_token(combat)}
    prepared = await request(client, 'bardic-counter-spell-roll', url+'/spell-roll', host_headers, body)
    original = {'pending_spell_id': prepared['pending_spell_id']}
    pending = await request(client, 'bardic-counter-spell-confirm', url+'/spell-confirm', host_headers, original)
    assert pending['pending_save'] and pending['reaction_prompt'] is None and dice == []
    before = await request(client, 'bardic-counter-guest-initial-board', url, guest_headers)
    initial_prompt = before['turn_states'][counter.id]['pending_spell_reaction']
    assert initial_prompt['spell_level'] == 4 and initial_prompt['caster_id'] == 'target'
    paid = choice(counter, combat, initial_prompt, 'counterspell', spell_slot_level=3)

    async with peers(app, engine, monkeypatch, session.id, [host_token, guest_token]) as (host_ws, guest_ws):
        before_host, before_guest = len(host_ws.messages), len(guest_ws.messages)
        waiting = await request(client, 'bardic-counter-paid', url+'/reaction', guest_headers, paid)
        assert waiting['pending_counterspell']
        await host_ws.ping()
        await guest_ws.ping()
        raw = {'host': deepcopy(host_ws.messages[before_host:]), 'guest': deepcopy(guest_ws.messages[before_guest:])}
        capture('bardic-counter-private-real-asgi', raw)
        events = {role: [body for frame in frames if frame['type'] == 'websocket.send'
            and (body := json.loads(frame['text'])).get('type') == 'combat_update'] for role, frames in raw.items()}
        visible, hidden = events['guest'][-1], events['host'][-1]
        assert visible['combat_revision'] == hidden['combat_revision'] and visible['event_id'] == hidden['event_id']
        private = visible['reaction_prompt']
        assert private['type'] == 'bardic_counterspell_check' and private['target_id'] == 'target'
        assert private['reactor_character_id'] == counter.id
        assert private['check_roll']['d20'] == 9 and private['check_roll']['rolls'] == [12, 9]
        assert private['check_roll']['modifier'] == 3 and private['check_roll']['total'] == 12
        assert 'success' not in private['check_roll'] and private['options'][0]['inspiration_die'] == 'd6'
        assert hidden['reaction_prompt'] is None and '"check_roll"' not in json.dumps(hidden)
        assert private['pending_reaction_id'] not in json.dumps(hidden)
        assert '"bardic_check"' not in json.dumps(visible)
        assert waiting['reaction_prompt']['pending_reaction_id'] == private['pending_reaction_id']
        assert dice == [(20, 12), (20, 9)]

        for row in (counter, session, combat):
            await db_session.refresh(row)
        active, = windows(session).values()
        assert active.bardic_check.check['result']['d20'] == 9 and len(active.stack) == 3
        assert not any(event['kind'] == 'resolved' and event['caster_id'] == counter.id for event in active.events)
        assert counter.spell_slots == {'3rd': 0} and get_bardic_inspiration_die(counter) == 'd6'
        assert session.game_state['enemies'][0]['hp_current'] == 100
        assert await request(client, 'bardic-counter-paid-replay', url+'/reaction', guest_headers, paid) == waiting
        host_pending = await request(client, 'bardic-counter-host-parent-replay', url+'/spell-confirm', host_headers, original)
        assert host_pending['pending_counterspell'] and host_pending['reaction_prompt'] is None

        answer = choice(counter, combat, private, 'bardic_counterspell_check')
        await request(client, 'bardic-counter-unauthorized', url+'/reaction', host_headers, answer, status=403)
        await request(client, 'bardic-counter-wrong-target', url+'/reaction', guest_headers,
            {**answer, 'target_id': caster.id}, status=409)
        terminal = await request(client, 'bardic-counter-use-real-die', url+'/reaction', guest_headers, answer)
        assert not terminal.get('pending_counterspell') and terminal['damage'] == 12
        assert await request(client, 'bardic-counter-die-replay', url+'/reaction', guest_headers, answer) == terminal
        await request(client, 'bardic-counter-different-choice', url+'/reaction', guest_headers,
            {**answer, 'reaction_type': 'decline'}, status=409)

    for row in (counter, caster, session, combat):
        await db_session.refresh(row)
    assert not windows(session) and session.game_state['enemies'][0]['hp_current'] == 88
    assert session.game_state['enemies'][0]['spell_slots'] == {'4th': 0}
    assert caster.spell_slots['1st'] == 2 and counter.spell_slots == {'3rd': 0}
    assert combat.turn_states[counter.id]['reaction_used'] and not get_bardic_inspiration_die(counter)
    assert dice == [(20, 12), (20, 9), (6, 4), (4, 3)]
