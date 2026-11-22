"""Actual FastAPI ASGI WebSocket route, not raw TCP/browser evidence."""
import asyncio
from copy import deepcopy
from datetime import datetime
import json
import os
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from api.auth import create_token
from models import Character, CombatState, Session, SessionMember, User
from services.character_control_service import set_character_control
from services.combat_ice_storm_terrain_service import SOURCE_KEY
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_burning_hands_147_acceptance import burning_battle, dice_spy  # noqa: F401
from tests.integration.test_ice_storm_152_acceptance import ice_battle, assert_public  # noqa: F401
from tests.integration.test_ice_storm_receipt_152 import engine  # noqa: F401

pytestmark = pytest.mark.integration
TIMEOUT = 10


class RoutedPeer:
    def __init__(self, app, sid, token, label, events):
        self.app, self.sid, self.token, self.label, self.events = app, sid, token, label, events
        self.incoming, self.outgoing = asyncio.Queue(), asyncio.Queue()
        self.task = None

    def record(self, direction, message):
        self.events.append({'sequence': len(self.events), 'peer': self.label,
            'direction': direction, 'message': deepcopy(message)})

    async def put(self, message):
        self.record('client_to_app', message)
        await self.incoming.put(message)

    async def start(self):
        path = f'/ws/sessions/{self.sid}'
        scope = {'type': 'websocket', 'asgi': {'version': '3.0', 'spec_version': '2.3'},
            'scheme': 'ws', 'path': path, 'raw_path': path.encode(), 'root_path': '',
            'query_string': f'token={self.token}'.encode() if self.token else b'',
            'headers': [], 'client': ('127.0.0.1', 10001), 'server': ('test', 80),
            'subprotocols': [], 'state': {}}
        async def send(message):
            self.record('app_to_client', message)
            await self.outgoing.put(message)
        self.task = asyncio.create_task(self.app(scope, self.incoming.get, send), name='c-ice-ws-'+self.label)
        await self.put({'type': 'websocket.connect'})

    async def until(self, predicate):
        async def receive():
            while True:
                message = await self.outgoing.get()
                if predicate(message):
                    return message
        return await asyncio.wait_for(receive(), TIMEOUT)

    async def event(self, kind, predicate=lambda _: True):
        message = await self.until(lambda frame: frame['type'] == 'websocket.send'
            and json.loads(frame.get('text', '{}')).get('type') == kind
            and predicate(json.loads(frame['text'])))
        return json.loads(message['text'])

    async def connected(self):
        await self.start()
        await self.until(lambda frame: frame['type'] == 'websocket.accept')
        await self.event('room_state_updated')

    async def close(self):
        if self.task is not None and not self.task.done():
            await self.put({'type': 'websocket.disconnect', 'code': 1000})
            try:
                await asyncio.wait_for(self.task, TIMEOUT)
            finally:
                if not self.task.done():
                    self.task.cancel()
                    await asyncio.gather(self.task, return_exceptions=True)


async def test_actual_asgi_two_members_reconnect_keep_public_hail_and_deny_outsider(
        app, client, db_session, engine, ice_battle, combat_turn_intent, monkeypatch):
    from api import ws
    from services.room_group_service import ensure_multiplayer_state
    from services.ws_manager import ws_manager
    session, caster, combat, host_headers, body, ward = ice_battle
    sid, cid, wid, bid = session.id, caster.id, ward.id, combat.id
    guest = User(id=str(uuid4()), username='ice-ws-'+uuid4().hex, password_hash='unused')
    outsider = User(id=str(uuid4()), username='ice-ws-outside-'+uuid4().hex, password_hash='unused')
    db_session.add_all([guest, outsider])
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, caster.user_id
    ward.user_id, ward.is_player = guest.id, True
    set_character_control(session, caster, user_id=caster.user_id)
    set_character_control(session, ward, user_id=guest.id)
    db_session.add_all([
        SessionMember(session_id=sid, user_id=caster.user_id, character_id=cid,
            role='host', last_seen_at=datetime.utcnow()),
        SessionMember(session_id=sid, user_id=guest.id, character_id=wid,
            role='player', last_seen_at=datetime.utcnow())])
    combat.entity_positions = {cid: {'x': 3, 'y': 5}, wid: {'x': 3, 'y': 8},
        'target': {'x': 19, 'y': 8}, 'keepalive': {'x': 19, 'y': 10}}
    await db_session.commit()
    await ensure_multiplayer_state(db_session, sid)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(ws, 'AsyncSessionLocal', factory)
    guest_token = create_token(guest.id, guest.username)
    guest_headers = {'Authorization': 'Bearer '+guest_token}
    events, http = [], []
    host = RoutedPeer(app, sid, host_headers['Authorization'].removeprefix('Bearer '), 'host', events)
    member = RoutedPeer(app, sid, guest_token, 'guest', events)
    reconnected = RoutedPeer(app, sid, guest_token, 'guest-reconnected', events)
    anonymous = RoutedPeer(app, sid, None, 'anonymous', events)
    nonmember = RoutedPeer(app, sid, create_token(outsider.id, outsider.username), 'nonmember', events)
    peers = [host, member, reconnected, anonymous, nonmember]
    url = f'/game/combat/{sid}'
    rolls = dice_spy(monkeypatch)

    async def record_http(label, response):
        http.append({'label': label, 'status_code': response.status_code, 'body': response.text})
        assert response.status_code == 200, response.text
        assert_public(response.json())
        return response.json()

    async def facts():
        async with factory() as db:
            saved = await db.get(Session, sid)
            source = await db.get(Character, cid)
            target = await db.get(Character, wid)
            battle = await db.get(CombatState, bid)
            return deepcopy({'hail': saved.game_state.get(SOURCE_KEY),
                'combat_revision': saved.combat_revision, 'slots': source.spell_slots,
                'hp': [source.hp_current, target.hp_current], 'turns': battle.turn_states,
                'grid': battle.grid_data, 'round': battle.round_number,
                'turn': battle.current_turn_index})

    try:
        await anonymous.start()
        denied = await anonymous.until(lambda frame: frame['type'] == 'websocket.close')
        assert denied['code'] == 1008
        await nonmember.start()
        denied = await nonmember.until(lambda frame: frame['type'] == 'websocket.close')
        assert denied['code'] == 4403
        for peer in (anonymous, nonmember):
            await asyncio.wait_for(peer.task, TIMEOUT)
            assert not any(event['peer'] == peer.label and event['message']['type'] in
                {'websocket.accept', 'websocket.send'} for event in events)
        await host.connected()
        await member.connected()
        assert set(await ws_manager.online_users(sid)) == {caster.user_id, guest.id}
        prepared = await record_http('prepare', await client.post(url+'/spell-roll', headers=host_headers, json=body))
        command = {'pending_spell_id': prepared['pending_spell_id']}
        result = await record_http('confirm', await client.post(url+'/spell-confirm', headers=host_headers, json=command))
        assert result['damage'] == 0 and result['target_results'] == [] and rolls.call_count == 0

        def has_hail(event):
            return bool((event.get('combat') or {}).get('grid_data', {}).get('_terrain_overlays'))

        updates = await asyncio.gather(host.event('combat_update', has_hail), member.event('combat_update', has_hail))
        overlay = updates[0]['combat']['grid_data']['_terrain_overlays']
        assert updates[1]['combat']['grid_data']['_terrain_overlays'] == overlay
        assert len(overlay) == 1 and overlay[0]['effect'] == 'ice_storm'
        assert '10_5' in overlay[0]['cells'] and overlay[0]['min_z'] == 0 and overlay[0]['max_z'] == 40
        assert overlay[0]['expires_on'] == 'caster_turn_end'
        assert updates[0]['log_id'] == updates[1]['log_id'] == result['log_id']
        assert updates[0]['combat_revision'] == updates[1]['combat_revision']
        for event in updates:
            assert_public(event)
        before = await facts()
        assert before['slots'] == {'4th': 1, '5th': 1}
        assert len(before['hail']['applications']) == 1
        await member.close()
        await host.event('member_offline', lambda event: event['user_id'] == guest.id)
        await reconnected.connected()
        # Room reconnect sends room state; the public combat GET is the existing
        # client's authoritative recovery step, not an invented WS full snapshot.
        recovered = await record_http('reconnected-combat-get', await client.get(url, headers=guest_headers))
        assert recovered['grid_data']['_terrain_overlays'] == overlay
        await record_http('reconnected-session-get', await client.get(f'/game/sessions/{sid}', headers=guest_headers))
        assert await facts() == before
        replay = await record_http('original-confirm-replay', await client.post(url+'/spell-confirm', headers=host_headers, json=command))
        assert replay == result and await facts() == before and rolls.call_count == 0
        ended = await record_http('end-original-caster-turn', await client.post(url+'/end-turn',
            headers=host_headers, json=await combat_turn_intent(sid)))
        assert not ended.get('combat_over')
        moved_updates = await asyncio.gather(host.event('turn_changed', has_hail), reconnected.event('turn_changed', has_hail))
        for event in moved_updates:
            assert event['combat']['grid_data']['_terrain_overlays'] == overlay
            assert_public(event)
        assert rolls.call_count == 0
        for event in events:
            if event['message']['type'] == 'websocket.send':
                assert_public(json.loads(event['message']['text']))
    finally:
        for peer in reversed(peers):
            await peer.close()
        assert sid not in ws_manager.rooms
        folder = os.environ.get('C_COMBINED_WS_ARTIFACT_DIR')
        if folder:
            destination = Path(folder)
            destination.mkdir(parents=True, exist_ok=True)
            with (destination/'c-ws-raw-asgi.jsonl').open('x', encoding='utf-8', newline='\n') as stream:
                for event in events:
                    stream.write(json.dumps(event, ensure_ascii=False)+'\n')
            with (destination/'c-ws-http.json').open('x', encoding='utf-8', newline='\n') as stream:
                json.dump(http, stream, ensure_ascii=False, indent=2)
                stream.write('\n')
