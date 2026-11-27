"""An authored fire trap gives its live choice only to the injured guest."""
from copy import deepcopy
from datetime import datetime, timezone
import json
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from api.auth import create_token
from models import SessionMember, User
from schemas.gameplay import WorldEntity
from services.character_control_service import set_character_control
from services.dnd_rules import calc_derived
from services.exploration_counter_context import budget
from services.exploration_reaction_service import pending_exploration_reaction
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.instant_counterspell_service import windows
from services.langgraph_client import langgraph_client
from tests.integration.test_c207_control_presence import engine  # noqa: F401
from tests.integration.test_mending_targets import companion, scene
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_ready_missiles_mixed_shields_real_asgi_195 import peers
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('mode', ('ordinary', 'enemy-counter', 'counter-counter', 'decline-counter', 'subtle'))
async def test_authored_trap_absorb_is_private_to_actual_injured_guest(
        client, app, engine, db_session, sample_user, sample_session, sample_character,
        monkeypatch, recorded_dice, mode):
    session, host = sample_session, sample_character
    host_responds = mode in {'counter-counter', 'decline-counter'}
    injury = 6 if mode in {'enemy-counter', 'decline-counter'} else 3
    ward = await companion(db_session, session, host)
    user = User(id=str(uuid4()), username=f'trap-ward-{uuid4().hex[:8]}', password_hash='unused')
    db_session.add(user)
    await db_session.flush()
    ward.user_id, ward.is_player = user.id, True
    ward.name, ward.char_class, ward.level, ward.hp_current = 'Warded guest', 'Wizard', 5, 30
    ward.ability_scores = {'str': 10, 'dex': 10, 'con': 14, 'int': 16, 'wis': 10, 'cha': 10}
    ward.derived = {**calc_derived('Wizard', 5, ward.ability_scores), 'hp_max': 30}
    ward.known_spells = ward.prepared_spells = ['Absorb Elements']
    ward.spell_slots = {'1st': 2, '3rd': 1}
    ward.class_resources, ward.equipment, ward.conditions = {}, {}, []
    if mode == 'subtle':
        ward.char_class, ward.subclass = 'Sorcerer', 'Draconic Bloodline'
        ward.derived = {**calc_derived(ward.char_class, ward.level, ward.ability_scores, ward.subclass), 'hp_max': 30}
        ward.prepared_spells = []
        ward.class_resources = {'metamagic_known': ['subtle', 'quickened'], 'sorcery_points': 5}
        ward.equipment = {'gear': [{'name': 'Chalk', 'held': True}, {'name': 'Torch', 'held': True}]}
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    session.game_state = {**session.game_state, 'multiplayer': {
        'current_speaker_user_id': sample_user.id, 'speak_round': 1,
        'party_groups': [{'id': 'main', 'name': 'Main', 'member_user_ids': [sample_user.id, user.id]}],
        'active_group_id': 'main',
    }}
    set_character_control(session, ward, user_id=user.id)
    observer_id = 'trap-counter-mage'
    positions = {ward.id: {'x': 6, 'y': 5}}
    if mode != 'ordinary':
        enemy = {'id': observer_id, 'source_monster_id': 'furnace-mage', 'name': 'Counter mage',
            'hp_current': 10, 'char_class': 'Wizard', 'known_spells': ['Counterspell'],
            'prepared_spells': ['Counterspell'], 'spell_slots': {'3rd': 1},
            'derived': {'spell_ability': 'int', 'ability_modifiers': {'int': 3}},
            'conditions': [], 'equipment': {}, 'class_resources': {}}
        session.game_state = {**session.game_state, 'enemies': [enemy]}
        state = read_gameplay_state(session)
        state.world.entities['furnace-mage'] = WorldEntity(id='furnace-mage', kind='npc', name='Counter mage')
        write_gameplay_state(session, state)
        positions = {ward.id: {'x': 20, 'y': 5}, 'furnace-mage': {'x': 12, 'y': 5}}
    if host_responds:
        host.char_class, host.level = 'Wizard', 5
        host.known_spells = host.prepared_spells = ['Counterspell']
        host.spell_slots = {'3rd': 1}
        host.equipment, host.class_resources = {}, {}
    scene(session, host, positions)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    db_session.add_all([
        SessionMember(session_id=session.id, user_id=sample_user.id, character_id=host.id, role='host',
                      last_seen_at=now),
        SessionMember(session_id=session.id, user_id=user.id, character_id=ward.id, role='player',
                      last_seen_at=now),
    ])
    await db_session.commit()
    sid = session.id
    trap = {'id': str(uuid4()), 'name': 'Charcoal valve trap', 'save_ability': 'dex', 'save_dc': 15,
        'half_on_save': False, 'damage_dice': '1d6', 'damage_type': 'fire'}
    dm = AsyncMock(return_value={'success': True, 'result': json.dumps({
        'action_type': 'exploration', 'narrative': 'The hot valve strikes the nearby wizard.',
        'needs_check': {'required': False}, 'state_delta': {'trap_triggers': [{
            'target_id': ward.id, 'trap': trap}]},
        'player_choices': [{'text': 'Inspect the sprung valve', 'kind': 'explore'}],
    })})
    monkeypatch.setattr(langgraph_client, 'call_dm_agent', dm)
    rng, dice = recorded_dice
    rng(d20=[1], damage=[6])
    host_token = create_token(sample_user.id, sample_user.username)
    guest_token = create_token(user.id, user.username)
    host_headers = {'Authorization': f'Bearer {host_token}'}
    guest_headers = {'Authorization': f'Bearer {guest_token}'}
    async def frames(label, offsets):
        await guest_ws.ping()
        await host_ws.ping()
        raw = {role: deepcopy(peer.messages[offset:]) for role, peer, offset
            in zip(('host', 'guest'), (host_ws, guest_ws), offsets)}
        capture(label, raw)
        return {role: [json.loads(frame['text']) for frame in messages
            if frame['type'] == 'websocket.send'] for role, messages in raw.items()}

    main = '/game/action'
    url = f'/game/sessions/{sid}'
    action = {'session_id': sid, 'character_id': host.id,
        'action_text': 'I turn the old furnace valve.', 'idempotency_key': str(uuid4())}

    async with peers(app, engine, monkeypatch, sid, [host_token, guest_token]) as (host_ws, guest_ws):
        offsets = [len(host_ws.messages), len(guest_ws.messages)]
        begun = await request(client, f'{mode}-trapped-native-action', main, host_headers, action)
        assert begun['exploration_reaction_prompt'] is None and not begun['player_choices']
        messages = await frames(f'{mode}-trapped-live-asgi-prompts', offsets)
        guest_event, = [event for event in messages['guest'] if event['type'] == 'exploration_reaction_prompt']
        prompt = guest_event['prompt']
        assert prompt['type'] == 'absorb_elements' and prompt['reactor_character_id'] == ward.id
        assert prompt['id'] not in json.dumps(messages['host'])
        assert not {'trap', 'trap_resolution', '_exploration_trap_absorb'}.intersection(prompt)
        assert (prompt['damage_before'], prompt['damage_after']) == (6, 3)
        assert [option['spell_slot_level'] for option in prompt['options']] == [1, 3]
        assert {option.get('metamagic') for option in prompt['options']} == ({'subtle'} if mode == 'subtle' else {None})
        guest_board = await request(client, f'{mode}-trapped-guest-refresh', url, guest_headers)
        host_board = await request(client, f'{mode}-trapped-host-refresh', url, host_headers)
        assert guest_board['game_state']['pending_exploration_reaction']['id'] == prompt['id']
        assert 'pending_exploration_reaction' not in host_board['game_state']
        assert await request(client, f'{mode}-trapped-native-wait-replay', main, host_headers, action) == begun

        selection = {'prompt_id': prompt['id'], 'character_id': ward.id,
            'reaction_type': 'absorb_elements', 'spell_slot_level': 3}
        if mode == 'subtle':
            selection['metamagic'] = 'subtle'
        child = url+'/exploration-reaction'
        await request(client, f'{mode}-trapped-host-forbidden', child, host_headers, selection, status=403)
        await db_session.refresh(ward)
        assert ward.hp_current == 30 and ward.spell_slots == {'1st': 2, '3rd': 1}
        offsets = [len(host_ws.messages), len(guest_ws.messages)]
        settled = await request(client, f'{mode}-trapped-guest-pays', child, guest_headers, selection)
        assert not settled['exploration_reaction_prompt']
        assert await request(client, f'{mode}-trapped-guest-exact-replay', child, guest_headers, selection) == settled
        if host_responds:
            second_messages = await frames(f'{mode}-trap-host-counter-asgi', offsets)
            witness, = [event['prompt'] for event in second_messages['host']
                if event['type'] == 'exploration_reaction_prompt']
            assert witness['type'] == 'counterspell' and witness['caster_id'] == observer_id
            assert witness['reactor_character_id'] == host.id and witness['target_character_id'] == ward.id
            assert witness['id'] not in json.dumps(second_messages['guest'])
            assert 'instant_spell_id' not in witness and '_exploration_trap_absorb_counterspell' not in witness
            await db_session.refresh(session)
            await db_session.refresh(ward)
            assert ward.hp_current == 30 and ward.spell_slots == {'1st': 2, '3rd': 0}
            assert session.game_state['enemies'][0]['spell_slots'] == {'3rd': 0}
            window, = windows(session).values()
            assert window.caster_id == ward.id and window.reaction_id == witness['id']
            original = window.cast_state['original_absorb_pending']['_exploration_trap_absorb']
            assert original['trap'] == trap and original['resolution']['final_damage'] == 6
            assert original['resolution']['save']['d20'] == 1 and original['target_id'] == ward.id
            assert dice == [(20, 1), (6, 6)]
            undo = {'prompt_id': witness['id'], 'character_id': host.id,
                'reaction_type': 'decline' if mode == 'decline-counter' else 'counterspell'}
            if mode == 'counter-counter':
                undo['spell_slot_level'] = 3
            await request(client, f'{mode}-trap-stranger-counter-forbidden', child, guest_headers, undo, status=403)
            rescued = await request(client, f'{mode}-trap-host-counters-enemy', child, host_headers, undo)
            assert not rescued['exploration_reaction_prompt']
            assert await request(client, f'{mode}-trap-host-counters-enemy-replay', child, host_headers, undo) == rescued
        await request(client, f'{mode}-trapped-altered-slot-replay', child, guest_headers,
            {**selection, 'spell_slot_level': 1}, status=409)
        if mode == 'subtle':
            await request(client, 'subtle-trap-changed-mode', child, guest_headers,
                {**selection, 'metamagic': None}, status=409)
        root = await request(client, f'{mode}-trapped-native-final-replay', main, host_headers, action)
        assert not root['exploration_reaction_prompt']
        assert await request(client, f'{mode}-trapped-native-final-replay-again', main, host_headers, action) == root

    await db_session.refresh(ward)
    await db_session.refresh(session)
    assert ward.hp_current == 30 - injury
    assert ward.spell_slots == {'1st': 2, '3rd': 0}
    assert ('fire_resistance' in ward.conditions) == (injury == 3)
    if mode != 'ordinary':
        assert session.game_state['enemies'][0]['spell_slots'] == {'3rd': int(mode == 'subtle')}
    if mode == 'subtle':
        assert ward.class_resources['sorcery_points'] == 4
    if host_responds:
        await db_session.refresh(host)
        assert host.spell_slots == {'3rd': int(mode == 'decline-counter')}
    assert set(budget(session).used) == (
        {ward.id} | ({observer_id} if mode not in {'ordinary', 'subtle'} else set()) |
        ({host.id} if mode == 'counter-counter' else set()))
    assert pending_exploration_reaction(session) is None and not windows(session)
    assert dice == [(20, 1), (6, 6)]
    dm.assert_awaited_once()

    capture(f'{mode}-trap-final-state', {'hp': ward.hp_current, 'slots': ward.spell_slots,
        'conditions': ward.conditions, 'dice': dice, 'reaction_budget': budget(session).used})
