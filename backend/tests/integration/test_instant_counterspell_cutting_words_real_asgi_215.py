"""The live board sends each blind Counterspell check to its current observer."""

import json
from copy import deepcopy
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from sqlalchemy import select

from api.auth import create_token
from models import GameLog, SessionMember, User
from services.character_control_service import set_character_control
from services.dnd_rules import calc_derived
from services.instant_counterspell_service import windows
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_c207_control_presence import engine  # noqa: F401
from tests.integration.test_instant_counterspell import counter_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_mending_targets import companion
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_ready_missiles_mixed_shields_real_asgi_195 import peers
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
async def test_two_lore_observers_receive_only_their_current_original_check(
        client, app, engine, db_session, counter_battle, recorded_dice, monkeypatch):
    session, caster, combat, host_headers, body = counter_battle
    caster.known_spells = caster.prepared_spells = ['Magic Missile']
    caster.spell_slots = {**caster.spell_slots, '4th': 1}
    body['spell_level'] = 4
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0].update(hp_current=100, spell_slots={'3rd': 1}, conditions=[], class_resources={})
    session.game_state = {**session.game_state, 'enemies': enemies}
    session.host_user_id, session.is_multiplayer = caster.user_id, True
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    db_session.add(SessionMember(session_id=session.id, user_id=caster.user_id, character_id=caster.id,
        role='host', last_seen_at=now))
    participants, tokens = [], [host_headers['Authorization'].removeprefix('Bearer ')]
    for index in range(2):
        guest = User(id=str(uuid4()), username=f'lore-{uuid4().hex[:8]}', password_hash='unused')
        db_session.add(guest)
        await db_session.flush()
        bard = await companion(db_session, session, caster)
        bard.user_id, bard.is_player, bard.name = guest.id, True, f'Lore observer {index + 1}'
        bard.char_class, bard.subclass, bard.level = 'Bard', 'Lore', 4
        bard.derived = calc_derived('Bard', 4, bard.ability_scores, 'Lore')
        bard.hp_current, bard.conditions, bard.equipment = 12, [], {}
        bard.known_spells = bard.prepared_spells = []
        bard.class_resources = {'bardic_inspiration_remaining': 2}
        set_character_control(session, bard, user_id=guest.id)
        combat.entity_positions = {**combat.entity_positions, bard.id: {'x': 5 + index, 'y': 6}}
        combat.turn_order = [*combat.turn_order, {'character_id': bard.id, 'name': bard.name, 'is_player': True}]
        db_session.add(SessionMember(session_id=session.id, user_id=guest.id, character_id=bard.id,
            role='player', last_seen_at=now))
        participants.append(bard)
        tokens.append(create_token(guest.id, guest.username))
    await db_session.commit()

    configure, rolls = recorded_dice
    configure(d20=[11], damage=[2, 5, 3])
    url = f'/game/combat/{session.id}'
    prepared = await request(client, 'lore-board-prepare', url+'/spell-roll', host_headers, body)
    original = {'pending_spell_id': prepared['pending_spell_id']}
    bard_headers = [{'Authorization': f'Bearer {token}'} for token in tokens[1:]]

    async with peers(app, engine, monkeypatch, session.id, tokens) as sockets:
        async def current_events(label, starts, receiver):
            for socket in sockets:
                await socket.ping()
            frames = [deepcopy(socket.messages[start:]) for socket, start in zip(sockets, starts)]
            capture(label, frames)
            current = [[payload for frame in stream if frame['type'] == 'websocket.send'
                and (payload := json.loads(frame['text'])).get('type') == 'combat_update'][-1] for stream in frames]
            private = current[receiver]['reaction_prompt']
            assert private['type'] == 'cutting_words_counterspell_check'
            assert private['reactor_character_id'] == participants[receiver - 1].id
            assert private['check_roll']['d20'] == 11 and private['check_roll']['total'] == 14
            assert 'success' not in private['check_roll'] and private['options'][0]['inspiration_die'] == 'd6'
            assert len({event['event_id'] for event in current}) == 1
            assert len({event['combat_revision'] for event in current}) == 1
            assert 'cutting_words_fingerprint' not in json.dumps(current)
            assert 'cutting_words_reduction' not in json.dumps(current)
            for role, event in enumerate(current):
                if role != receiver:
                    public = json.dumps(event)
                    assert event['reaction_prompt'] is None and 'check_roll' not in public
                    assert private['pending_reaction_id'] not in public
            return private

        offsets = [len(socket.messages) for socket in sockets]
        waiting = await request(client, 'lore-board-confirm', url+'/spell-confirm', host_headers, original)
        assert waiting['pending_counterspell'] and waiting['reaction_prompt'] is None
        assert waiting['pending_save'] and rolls == [(20, 11)]
        first = await current_events('lore-board-first-actual-asgi', offsets, 1)
        first_choice = choice(participants[0], combat, first, 'cutting_words_counterspell_check')
        await request(client, 'lore-board-owner-required', url+'/reaction', bard_headers[1], first_choice, status=403)

        offsets = [len(socket.messages) for socket in sockets]
        first_answer = await request(client, 'lore-board-first-use', url+'/reaction', bard_headers[0], first_choice)
        assert first_answer['pending_counterspell'] and first_answer['reaction_prompt'] is None
        assert rolls == [(20, 11), (6, 2)]
        second = await current_events('lore-board-second-actual-asgi', offsets, 2)
        assert second['check_roll'] == first['check_roll']
        assert second['pending_reaction_id'] != first['pending_reaction_id']
        assert await request(client, 'lore-board-first-exact', url+'/reaction', bard_headers[0], first_choice) == first_answer
        second_choice = choice(participants[1], combat, second, 'cutting_words_counterspell_check')
        final = await request(client, 'lore-board-second-use', url+'/reaction', bard_headers[1], second_choice)
        assert not final.get('pending_counterspell') and final['damage'] == 24
        assert await request(client, 'lore-board-second-exact', url+'/reaction', bard_headers[1], second_choice) == final
        earlier = await request(client, 'lore-board-first-follows-terminal', url+'/reaction', bard_headers[0], first_choice)
        assert earlier['damage'] == 24 and not earlier.get('pending_counterspell')
        host_final = await request(client, 'lore-board-parent-follows-terminal', url+'/spell-confirm', host_headers, original)
        assert host_final['damage'] == 24 and not host_final.get('pending_counterspell')

    for instance in (session, combat, caster, *participants):
        await db_session.refresh(instance)
    assert not windows(session) and session.game_state['enemies'][0]['hp_current'] == 76
    assert caster.spell_slots['4th'] == 0 and session.game_state['enemies'][0]['spell_slots']['3rd'] == 0
    for bard in participants:
        assert bard.class_resources['bardic_inspiration_remaining'] == 1
        assert combat.turn_states[bard.id]['reaction_used']
    logs = (await db_session.execute(select(GameLog).where(GameLog.session_id == session.id))).scalars().all()
    results = [event for log in logs if (log.dice_result or {}).get('type') == 'instant_counterspell'
        for event in log.dice_result['events'] if event['kind'] == 'resolved' and event['caster_id'] == 'target']
    resolved, = results
    assert resolved['d20'] == 11 and resolved['total'] == 9
    assert [item['roll'] for item in resolved['cutting_words']] == [2, 5]
    assert resolved['cutting_words_reduction'] == 5 and not resolved['success']
    assert rolls == [(20, 11), (6, 2), (6, 5), (4, 3)]
