"""Authored exploration group fallout retains the paid level and parent action."""
from copy import deepcopy
from datetime import datetime
import json
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from api.auth import create_token
from models import CombatState, GameLog, SessionMember, User
from sqlalchemy import delete, select
from services.character_control_service import set_character_control
from services.dnd_rules import calc_derived
from services.exploration_fall_group_service import KEY as GROUP_LEDGER, PARENT as GROUP_PARENT
from services.exploration_reaction_service import pending_exploration_reaction, persist_pending_exploration_reaction
from services.feather_fall_motion_service import KEY as MOTION_LEDGER
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.instant_counterspell_service import windows
from services.long_casting_clock_service import world_tick
from services.ws_manager import ws_manager
from tests.integration.test_exploration_subtle_feather_fall_289 import install_countering_enemy
from tests.integration.test_feather_fall_group_166 import authored_group, public_only, snapshot  # noqa: F401
from tests.integration.test_feather_fall_materials import falling  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('case', ['fail-14', 'pass-14', 'legacy-window'])
async def test_exploration_group_paid_ring_and_parent_replay(client, db_session, authored_group, monkeypatch, case):
    session, caster, first, second, host, url, root, queues, rolls, dm = authored_group
    guest = User(id=str(uuid4()), username='exploration-group-observer', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, session.user_id
    session.game_state = {**session.game_state, 'multiplayer': {
        'game_started': True, 'current_speaker_user_id': session.user_id,
        'online_user_ids': [session.user_id, guest.id], 'speak_round': 1}}
    db_session.add_all([
        SessionMember(session_id=session.id, user_id=session.user_id, character_id=first.id,
            role='host', last_seen_at=datetime.utcnow()),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=second.id,
            role='player', last_seen_at=datetime.utcnow()),
    ])
    second.user_id, second.char_class, second.level = guest.id, 'Wizard', 5
    second.known_spells = second.prepared_spells = ['Counterspell']
    second.spell_slots = {'3rd': 1}
    second.conditions, second.class_resources, second.equipment = [], {}, {}
    second.derived = calc_derived('Wizard', 5, second.ability_scores)
    set_character_control(session, caster, user_id=session.user_id)
    set_character_control(session, first, user_id=session.user_id)
    set_character_control(session, second, user_id=guest.id)
    caster.char_class, caster.level = 'Wizard', 7
    caster.known_spells = caster.prepared_spells = ['Feather Fall']
    caster.spell_slots = {'1st': 2, '4th': 1}
    install_countering_enemy(session, caster, {actor.id: {'x': 5 + offset, 'y': 5, 'z': 20}
        for offset, actor in enumerate((caster, first, second))})
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    send = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', send)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[session.user_id, guest.id]))
    path = url + '/exploration-reaction'

    async def post(endpoint, body, *, headers=host, status=200):
        reply = await client.post(endpoint, headers=headers, json=body)
        assert reply.status_code == status, reply.text
        return reply.json()

    async def prompt_for(headers):
        reply = await client.get(url, headers=headers)
        assert reply.status_code == 200, reply.text
        return reply.json()['game_state'].get('pending_exploration_reaction')

    start = await post('/game/action', root)
    offered = start['exploration_reaction_prompt']
    assert offered and offered['reactor_character_id'] == caster.id
    assert {row['id'] for row in offered['falling_targets']} == {first.id, second.id}
    assert [row['spell_slot_level'] for row in offered['options']] == [1, 4]
    assert await prompt_for(guest_headers) is None
    assert await prompt_for(host) == offered
    original_rolls = deepcopy(rolls)
    assert original_rolls == [(20, 1), (6, 3), (6, 3), (20, 1), (6, 4), (6, 4)]
    actors = [caster, first, second]
    before = await snapshot(db_session, session, actors)
    legacy = case == 'legacy-window'
    ring = 1 if legacy else 4
    cast = {'character_id': caster.id, 'prompt_id': offered['id'], 'reaction_type': 'feather_fall',
        'target_ids': [second.id]}
    if legacy:
        # The old group prompt had no explicit ring option. Its durable ID and targets remain authoritative.
        saved = deepcopy(pending_exploration_reaction(session))
        for name in ('options', 'available_reactions'):
            saved[name] = [{key: value for key, value in saved[name][0].items() if key != 'spell_slot_level'}]
        persist_pending_exploration_reaction(session, saved)
        await db_session.commit()
        assert [row['spell_slot_level'] for row in (await prompt_for(host))['options']] == [1, 4]
        before = await snapshot(db_session, session, actors)
    else:
        cast['spell_slot_level'] = ring
    await post(path, cast, headers=guest_headers, status=403)
    await post(path, {**cast, 'spell_slot_level': 2}, status=409)
    assert await snapshot(db_session, session, actors) == before
    if case == 'pass-14':
        key = root['idempotency_key']
        game = deepcopy(session.game_state)
        expected = game['action_idempotency'][key]['fingerprint']
        game['action_idempotency'][key]['fingerprint'] = 'different original action'
        session.game_state = game
        await db_session.commit()
        rejected = await snapshot(db_session, session, actors)
        await post(path, cast, status=409)
        assert await snapshot(db_session, session, actors) == rejected
        game = deepcopy(session.game_state)
        game['action_idempotency'][key]['fingerprint'] = expected
        session.game_state = game
        await db_session.commit()
        assert await snapshot(db_session, session, actors) == before
    send.reset_mock()
    paid = await post(path, cast)
    assert paid['pending_damage'] and paid['exploration_reaction_prompt'] is None
    assert paid['reaction_effect']['slot_level_number'] == ring
    assert paid['reaction_effect']['target_ids'] == [second.id]
    await snapshot(db_session, session, actors)
    assert caster.spell_slots == ({'1st': 1, '4th': 1} if legacy else {'1st': 2, '4th': 0})
    assert first.hp_current == second.hp_current == 30
    window, = windows(session).values()
    assert window.stack[0].spell_level == ring and window.stack[1].spell_level == 3
    assert session.game_state['enemies'][0]['spell_slots'] == {'3rd': 0}
    if legacy:
        # Re-read a paid pre-slot request with the field absent from its fingerprinted snapshot.
        from services.combat_command_service import combat_command_fingerprint
        from services.instant_counterspell_service import save
        original, payment, request = (window.cast_state[key] for key in ('original', 'payment', 'request'))
        request.pop('spell_slot_level')
        window.pending_snapshot['paid_fingerprint'] = combat_command_fingerprint([original, payment, request])
        save(session, window)
        game = deepcopy(session.game_state)
        old_group = game[GROUP_LEDGER][original[GROUP_PARENT]]
        for key in ('answered_casters', 'protections', 'cast_effects'):
            old_group.pop(key)
        session.game_state = game
        await db_session.commit()
    counter = await prompt_for(guest_headers)
    assert counter and counter['id'] == window.reaction_id and counter['caster_id'] == '!npc-feather-counter'
    assert counter['spell_level'] == 3 and counter['reactor_character_id'] == second.id
    assert await prompt_for(host) is None
    seen = [(call.args[1], call.args[2]) for call in send.await_args_list
        if getattr(call.args[2], 'type', None) == 'exploration_reaction_prompt']
    assert [(user_id, body.prompt['id']) for user_id, body in seen] == [(guest.id, counter['id'])]
    assert await post(path, cast) == paid
    assert (await post('/game/action', root))['exploration_reaction_prompt'] is None
    declining = {'character_id': second.id, 'prompt_id': counter['id'], 'reaction_type': 'decline'}
    await post(path, declining, headers=host, status=403)
    if not legacy:
        queues[20].append(10 if case == 'fail-14' else 11)
    done = await post(path, declining, headers=guest_headers)
    followup = None
    if case == 'fail-14':
        live = done['exploration_reaction_prompt']
        assert done['pending_damage'] and live['caster_id'] == caster.id and live['spell_level'] == 4
        await db_session.refresh(session)
        check, = [event for window in windows(session).values() for event in window.events
            if event['kind'] == 'resolved']
        assert (check['dc'], check['d20'], check['success']) == (14, 10, False)
        followup = {**declining, 'prompt_id': live['id']}
        done = await post(path, followup, headers=guest_headers)
    assert not done['pending_damage'] and not done['exploration_reaction_prompt']
    result_state = await snapshot(db_session, session, actors)
    protected = case == 'fail-14'  # The NPC's +3 gives 13 on 10 and 14 on 11.
    assert (first.hp_current, second.hp_current) == (24, 30 if protected else 22)
    assert second.spell_slots == {'3rd': 1} and not windows(session)
    assert caster.spell_slots == ({'1st': 1, '4th': 1} if legacy else {'1st': 2, '4th': 0})
    assert not any(queues.values()) and rolls == original_rolls + ([] if legacy else [(20, 10 if protected else 11)])
    assert {row['target_id']: bool(row.get('protected')) for row in done['target_results']} == {
        first.id: False, second.id: protected}
    position = read_gameplay_state(session).world.physical_scene.positions
    assert position[first.id].z == 0 and position[second.id].z == (20 if protected else 0)
    final_cast = await post(path, cast)
    assert final_cast['reaction_effect']['slot_level_number'] == ring
    assert bool(final_cast['reaction_effect'].get('counterspelled')) is not protected
    assert not final_cast['exploration_reaction_prompt'] and not final_cast['pending_damage']
    replayed_counter = await post(path, declining, headers=guest_headers)
    assert not replayed_counter['pending_damage'] and not replayed_counter['exploration_reaction_prompt']
    if followup:
        assert await post(path, followup, headers=guest_headers) == done
    else:
        assert replayed_counter == done
    assert await post(path, cast) == final_cast
    logs = (await db_session.scalars(select(GameLog).where(GameLog.session_id == session.id))).all()
    settled_counters = [log.dice_result for log in logs if (log.dice_result or {}).get('type') == 'instant_counterspell']
    assert len(settled_counters) == 1
    check, = [event for event in settled_counters[0]['events'] if event['kind'] == 'resolved']
    assert check['success'] is (not protected)
    if not legacy:
        assert (check['dc'], check['d20']) == (14, 10 if protected else 11)
    await post(path, {**cast, 'spell_slot_level': 1 if not legacy else 4}, status=409)
    await post(path, {**cast, 'target_ids': [first.id]}, status=409)
    parent = await post('/game/action', root)
    assert not parent['exploration_reaction_prompt']
    assert done['player_choices'] and parent['player_choices'] == done['player_choices']
    assert done['dice_display'] and parent['dice_display'] == [*start['dice_display'], *done['dice_display']], (
        'the original action receipt omitted its finalized fall outcome', parent['dice_display'], done['dice_display'])
    for payload in (start, offered, counter, paid, done, final_cast, parent):
        public_only(payload)
        assert '_exploration_feather_fall_counterspell' not in str(payload)
    assert await snapshot(db_session, session, actors) == result_state
    dm.assert_awaited_once()


@pytest.mark.integration
@pytest.mark.parametrize('first_choice', ['decline', 'countered', 'partial', 'partial-expiry'])
async def test_same_world_fall_reaches_another_owned_caster(client, db_session, authored_group,
        monkeypatch, first_choice):
    session, support, first, second, host, url, root, queues, rolls, dm = authored_group
    first_caster = first
    partial = first_choice in {'partial', 'partial-expiry'}
    support.known_spells = support.prepared_spells = []
    guest = User(id=str(uuid4()), username='second-feather-caster', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, session.user_id
    session.game_state = {**session.game_state, 'multiplayer': {
        'game_started': True, 'current_speaker_user_id': session.user_id,
        'online_user_ids': [session.user_id, guest.id], 'speak_round': 1}}
    db_session.add_all([
        SessionMember(session_id=session.id, user_id=session.user_id, character_id=first.id,
            role='host', joined_at=datetime(2026, 1, 1), last_seen_at=datetime.utcnow()),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=second.id,
            role='player', joined_at=datetime(2026, 1, 2), last_seen_at=datetime.utcnow()),
    ])
    second.user_id = guest.id
    for caster, owner in ((first_caster, session.user_id), (second, guest.id)):
        caster.char_class, caster.level = 'Wizard', 7
        caster.known_spells = caster.prepared_spells = ['Feather Fall']
        caster.conditions, caster.class_resources, caster.equipment = [], {}, {'gear': ['Small Feather']}
        caster.spell_slots = {'1st': 2, '4th': 1}
        set_character_control(session, caster, user_id=owner)
    set_character_control(session, first, user_id=session.user_id)
    if first_choice == 'countered':
        install_countering_enemy(session, first_caster, {actor.id: {'x': 5 + offset, 'y': 5, 'z': 20}
            for offset, actor in enumerate((support, first, second))})
    if first_choice == 'partial-expiry':
        await db_session.execute(delete(CombatState).where(CombatState.session_id == session.id))
        world = read_gameplay_state(session)
        for actor in (support, first, second):
            world.world.physical_scene.positions[actor.id].z = 660
        write_gameplay_state(session, world)
        authored = json.loads(dm.return_value['result'])
        authored['state_delta']['trap_triggers'][0]['trap']['fall_distance_ft'] = 660
        dm.return_value = {**dm.return_value, 'result': json.dumps(authored)}
        first.concentration = second.concentration = None
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    send = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', send)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[session.user_id, guest.id]))
    path = url + '/exploration-reaction'

    async def post(endpoint, body, *, headers=host, status=200):
        reply = await client.post(endpoint, headers=headers, json=body)
        assert reply.status_code == status, reply.text
        return reply.json()

    start = await post('/game/action', root)
    original = start['exploration_reaction_prompt']
    assert original and original['reactor_character_id'] == first_caster.id
    frozen = deepcopy(rolls)
    if first_choice == 'countered':
        queues[20].append(11)
        frozen.append((20, 11))
    primary = {'character_id': first_caster.id, 'prompt_id': original['id'],
        'reaction_type': 'decline' if first_choice == 'decline' else 'feather_fall'}
    if first_choice != 'decline':
        primary.update(target_ids=[first.id], spell_slot_level=4)
    send.reset_mock()
    waiting = await post(path, primary)
    assert waiting['pending_damage'], (
        'the first caster completed its choice while another legal caster could protect falling creatures',
        first_choice, waiting['target_results'])
    assert not waiting['exploration_reaction_prompt']
    guest_view = await client.get(url, headers=guest_headers)
    prompt = guest_view.json()['game_state'].get('pending_exploration_reaction')
    assert prompt and prompt['id'] != original['id'] and prompt['reactor_character_id'] == second.id
    expected_targets = {second.id} if partial else {first.id, second.id}
    assert {row['id'] for row in prompt['falling_targets']} == expected_targets
    await snapshot(db_session, session, [support, first, second])
    assert first.hp_current == second.hp_current == 30
    assert first_caster.spell_slots == {'1st': 2, '4th': int(first_choice == 'decline')}
    assert second.spell_slots == {'1st': 2, '4th': 1} and rolls == frozen
    assert not windows(session)
    seen = [(call.args[1], call.args[2]) for call in send.await_args_list
        if getattr(call.args[2], 'type', None) == 'exploration_reaction_prompt']
    assert [(user_id, body.prompt['id']) for user_id, body in seen] == [(guest.id, prompt['id'])]
    assert await post(path, primary) == waiting

    backup = {'character_id': second.id, 'prompt_id': prompt['id'], 'reaction_type': 'feather_fall',
        'target_ids': [second.id], 'spell_slot_level': 1}
    await post(path, backup, status=403)
    if partial:
        await post(path, {**backup, 'target_ids': [first.id, second.id]}, headers=guest_headers, status=409)
    settled = await post(path, backup, headers=guest_headers)
    assert not settled['pending_damage'] and not settled['exploration_reaction_prompt']
    assert settled['reaction_effect']['caster_id'] == second.id
    assert settled['reaction_effect']['slot_level_number'] == 1
    result = await snapshot(db_session, session, [support, first, second])
    assert (first.hp_current, second.hp_current) == (30 if partial else 24, 30)
    assert second.spell_slots == {'1st': 1, '4th': 1} and rolls == frozen
    assert {row['target_id']: bool(row.get('protected')) for row in settled['target_results']} == {
        first.id: partial, second.id: True}
    replay = await post(path, primary)
    assert not replay['pending_damage'] and not replay['exploration_reaction_prompt']
    effect = replay['reaction_effect']
    if first_choice == 'decline':
        assert effect is None
    else:
        assert (effect['caster_id'], effect['slot_level_number'], effect['target_ids']) == (first_caster.id, 4, [first.id])
        assert bool(effect.get('counterspelled')) is (first_choice == 'countered')
    assert await post(path, backup, headers=guest_headers) == settled
    assert await snapshot(db_session, session, [support, first, second]) == result
    dm.assert_awaited_once()
    if first_choice == 'partial-expiry':
        motions = session.game_state[MOTION_LEDGER]['casts']
        group_id, = session.game_state[GROUP_LEDGER]
        assert set(motions) == {f"{group_id}:{original['id']}", f"{group_id}:{prompt['id']}"}
        before = world_tick(session)
        dm.return_value = {'success': True, 'result': json.dumps({'action_type': 'exploration',
            'narrative': 'One minute passes at the original site.',
            'needs_check': {'required': False}, 'state_delta': {'time_cost_minutes': 1}})}
        speaker = session.game_state['multiplayer']['current_speaker_user_id']
        active_actor, active_headers = (first, host) if speaker == session.user_id else (second, guest_headers)
        minute = {**root, 'character_id': active_actor.id, 'action_text': 'Let one minute pass here.',
            'idempotency_key': str(uuid4())}
        expired = await post('/game/action', minute, headers=active_headers)
        assert expired['exploration_reaction_prompt'] is None
        terminal = await snapshot(db_session, session, [support, first, second])
        assert (first.hp_current, second.hp_current) == (24, 22)
        heights = read_gameplay_state(session).world.physical_scene.positions
        assert heights[first.id].z == 0 and heights[second.id].z == 0
        assert world_tick(session) == before + 10 and rolls == frozen
        assert await post('/game/action', minute, headers=active_headers) == expired
        assert await post(path, primary) == replay and await post(path, backup, headers=guest_headers) == settled
        assert await snapshot(db_session, session, [support, first, second]) == terminal
        assert dm.await_count == 2
