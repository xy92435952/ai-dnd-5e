"""Real ASGI peers receive their own choices through two Ready Missile defenses."""
from contextlib import AsyncExitStack, asynccontextmanager
from copy import deepcopy
from datetime import datetime, timezone
import json
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from api import ws
from api.auth import create_token
from models import SessionMember, User
from services.character_control_service import set_character_control
from services.combat_death_save_service import turn_token
from tests.integration.test_ai_enemy_movement import setup_enemy_move
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_c207_control_presence import ASGIPeer, engine  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_spell_hit_shield import choice as shield_choice, shield_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@asynccontextmanager
async def peers(app, engine, monkeypatch, sid, tokens):
    monkeypatch.setattr(ws, 'AsyncSessionLocal', async_sessionmaker(engine, expire_on_commit=False))
    async with AsyncExitStack() as stack:
        sockets = [ASGIPeer(app, {'sid': sid, 'guest_token': token}) for token in tokens]
        for peer in sockets:
            await peer.start()
            stack.push_async_callback(peer.close)
            await peer.until(lambda frame: frame['type'] == 'websocket.accept')
            await peer.ping()
        yield sockets


def guest_prompt(host, guest, counts, label):
    raw = {role: deepcopy(peer.messages[count:]) for role, peer, count
        in zip(('host', 'guest'), (host, guest), counts)}
    capture(label, raw)
    messages = [[body for frame in frames if frame['type'] == 'websocket.send'
        and (body := json.loads(frame['text'])).get('type') == 'combat_update'] for frames in raw.values()]
    assert all(messages), raw
    host_event, guest_event = [events[-1] for events in messages]
    assert host_event['event_id'] == guest_event['event_id']
    assert host_event['combat_revision'] == guest_event['combat_revision'] and host_event.get('reaction_prompt') is None
    prompt = guest_event['reaction_prompt']
    assert prompt, raw
    assert prompt['pending_reaction_id'] not in json.dumps(host_event)
    assert all(f'"{field}"' not in json.dumps(guest_event)
        for field in ('movement_receipts', 'pending_ready_spell_hit', 'missile_sequence'))
    return prompt


@pytest.mark.integration
async def test_ready_missiles_mixed_npc_and_guest_shield_real_asgi(
        client, app, engine, db_session, shield_battle, combat_turn_intent, recorded_dice, monkeypatch):
    session, caster, combat, headers, _, ward = shield_battle
    url, _, planner = await setup_enemy_move(client, db_session, shield_battle, combat_turn_intent,
                                              monkeypatch, 'dash', ready=False)
    combat.current_turn_index = 0
    caster.char_class, caster.subclass, caster.level = 'Wizard', None, 5
    caster.known_spells = caster.prepared_spells = ['Magic Missile']
    caster.equipment = {}
    ward.known_spells = ward.prepared_spells = ['Shield', 'Counterspell']
    ward.spell_slots, ward.equipment = {'1st': 1, '3rd': 1}, {}
    guest = User(id=str(uuid4()), username=f'guest-195-{uuid4().hex[:10]}', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.host_user_id, session.is_multiplayer = caster.user_id, True
    ward.user_id, ward.is_player = guest.id, True
    set_character_control(session, ward, user_id=guest.id)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    db_session.add_all([SessionMember(session_id=session.id, user_id=caster.user_id,
        character_id=caster.id, role='host', last_seen_at=now),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=ward.id, role='player', last_seen_at=now)])
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0].update(name='Moving Shield wizard', char_class='Wizard', level=5, equipment={},
        class_resources={}, known_spells=['Shield'], prepared_spells=['Shield'], spell_slots={'1st': 1},
        concentration='Bless')
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.entity_positions = {**combat.entity_positions, ward.id: {'x': 18, 'y': 5}}
    await db_session.commit()
    host_token, guest_token = headers['Authorization'].removeprefix('Bearer '), create_token(guest.id, guest.username)
    guest_headers = {'Authorization': f'Bearer {guest_token}'}
    async with peers(app, engine, monkeypatch, session.id, [host_token, guest_token]) as (host, viewer):
        rng, rolls = recorded_dice
        rng(d20=[], damage=[])
        declaration = await combat_turn_intent(session.id, {'entity_id': caster.id, 'action_type': 'spell',
            'target_id': 'target', 'trigger': 'target_moves', 'spell_name': 'Magic Missile', 'spell_level': 1})
        await request(client, 'mixed-asgi-declare', url + '/ready-action', headers, declaration)
        for turn, acting in [(1, headers), (2, guest_headers)]:
            ended = await request(client, f'mixed-asgi-end-{turn}', url + '/end-turn', acting,
                                  await combat_turn_intent(session.id))
            assert ended['next_turn_index'] == turn
        await db_session.refresh(combat)
        ai = {'expected_turn_token': turn_token(combat), 'combat_id': combat.id}
        opening = await request(client, 'mixed-asgi-ai', url + '/ai-turn', headers, ai)
        release = {**ready_choice(caster, combat, opening['reaction_prompt'], 'ready_spell'),
                   'ready_spell_target_ids': ['target', ward.id, 'target']}
        counts = [len(host.messages), len(viewer.messages)]
        waiting = await request(client, 'mixed-asgi-release', url + '/reaction', headers, release)
        assert waiting['pending_counterspell'] and waiting['reaction_prompt'] is None
        own = guest_prompt(host, viewer, counts, 'mixed-asgi-guest-counter-window')
        assert own['reactor_character_id'] == ward.id and own['caster_id'] == 'target'
        decline = counter_choice(ward, combat, own, 'decline')
        await request(client, 'mixed-asgi-host-counter-forbidden', url + '/reaction', headers, decline, status=403)
        counts = [len(host.messages), len(viewer.messages)]
        secondary = await request(client, 'mixed-asgi-guest-decline', url + '/reaction', guest_headers, decline)
        assert secondary['pending_movement'] and secondary['pending_defense'] and not secondary['pending_counterspell']
        own_shield = guest_prompt(host, viewer, counts, 'mixed-asgi-guest-own-shield-window')
        assert own_shield['reactor_character_id'] == ward.id and own_shield['attacker_id'] == caster.id
        assert {'shield'} == {option['type'] for option in own_shield['options']} and not rolls
        protect = shield_choice(ward, combat, own_shield)
        await request(client, 'mixed-asgi-host-shield-forbidden', url + '/reaction', headers, protect, status=403)
        done = await request(client, 'mixed-asgi-guest-protect', url + '/reaction', guest_headers, protect)
        assert not done['pending_movement']
        final = await request(client, 'mixed-asgi-ai-done', url + '/ai-turn', headers, ai)
        result, = final['ready_action_results']
        assert [row['target_id'] for row in result['dice_detail']['missiles']] == ['target', ward.id, 'target']
        assert all(row['spell_blocked'] for row in result['dice_detail']['missiles'])
        for row in (session, combat, caster, ward):
            await db_session.refresh(row)
        assert session.game_state['enemies'][0]['hp_current'] == ward.hp_current == 100
        assert ward.spell_slots == {'1st': 0, '3rd': 1}
        assert planner.await_count == 1 and caster.spell_slots == {'1st': 2} and caster.concentration is None
        assert combat.entity_positions['target'] == {'x': 6, 'y': 5} and not rolls
        capture('mixed-asgi-original-transcript', {'host': host.messages, 'guest': viewer.messages})
