"""E-CLOSE-1 real TCP/WS acceptance; never imported by the application.

Use a fresh BANISHMENT_C_RUN label for each attempt. `seed review|review-human|active|active-private-ready|active-legacy-ready|active-frame-ready|active-elevated-ready`,
`serve`, then `drive` use the isolated C sandbox's offline providers and DB.
Every player mutation goes through HTTP; only seed, dice and DM intent are fixtures.
"""
import asyncio
from copy import deepcopy
import json
import os
from pathlib import Path
import sys
from uuid import uuid4

if not os.environ.get('BANISHMENT_C_RUN', '').startswith('e110-'):
    raise SystemExit('Set a fresh BANISHMENT_C_RUN=e110-<unique-label>.')
os.environ['BANISHMENT_C_CASES'] = 'multiplayer'
from banishment_sandbox import OUT, seed as seed_base, application, record

PORT = int(os.environ.get('BANISHMENT_JOINT_PORT', '8062'))
BASE = f'http://127.0.0.1:{PORT}'


def save(name, value):
    path = OUT / name
    if path.exists():
        raise AssertionError(f'Evidence already exists: {path}')
    path.write_bytes(json.dumps(value, ensure_ascii=False, indent=2).encode())


def plan(name, value):
    (OUT / name).write_bytes(json.dumps(value, ensure_ascii=False).encode())


async def seed(scenario):
    assert scenario in {'review', 'review-human', 'active', 'active-private-ready', 'active-legacy-ready', 'active-frame-ready', 'active-elevated-ready'}
    await seed_base()
    (OUT / 'joint-runner.py').write_bytes(Path(__file__).read_bytes())
    from database import AsyncSessionLocal, engine
    from models import Session, Character, CombatState
    from services.gameplay_domain import read_gameplay_state, write_gameplay_state
    manifest = json.loads((OUT / 'manifest.json').read_text(encoding='utf-8'))
    case = manifest['scenarios'][0]
    async with AsyncSessionLocal() as db:
        session = await db.get(Session, case['session_id'])
        hero = await db.get(Character, case['hero_id'])
        ally = await db.get(Character, case['ally_id'])
        combat = await db.get(CombatState, case['combat_id'])
        hero.equipment = {'gear': ['Component Pouch']}
        ally.class_resources = {**ally.class_resources, 'native_plane': 'astral'}
        ally.concentration = 'Bless' if scenario.startswith('review') else None
        # A real map known before casting; no later teleport or result patching.
        combat.grid_data = {'7_5': {'terrain': 'hazard', 'label': 'Return flame',
            'damage_dice': '1d6', 'damage_type': 'fire', 'save_dc': 20,
            'save_ability': 'dex', 'half_on_save': True}} if scenario.startswith('review') else {}
        combat.turn_states = {key: {k: v for k, v in state.items() if k != 'ready_action'}
            for key, state in combat.turn_states.items()}
        session.current_scene = 'Training ground'
        session.game_state = {**session.game_state, 'multiplayer': {
            'game_started': True, 'online_user_ids': [hero.user_id, ally.user_id],
            'current_speaker_user_id': hero.user_id, 'speak_round': 1, 'pending_actions': []}, 'location_graph': {
            'current_location_id': 'training-ground', 'nodes': [
                {'id': 'training-ground', 'name': 'Training ground'},
                {'id': 'tower', 'name': 'Tower'}], 'edges': []}}
        state = read_gameplay_state(session)
        if scenario in {'active-private-ready', 'active-legacy-ready', 'active-frame-ready', 'active-elevated-ready'}:
            npc = state.world.entities['multiplayer/visitor']
            npc.visibility.scope = 'dm'
            npc.state = {**npc.state, 'hidden': True}
            watcher = await db.get(Character, case['watcher_id'])
            watcher.equipment = {'weapons': [{'name': 'Longbow', 'equipped': True}], 'gear': ['Arrow (20)']}
            combat.grid_data = {'9_5': {'terrain': 'hazard', 'label': 'Return flame',
                'damage_dice': '1d6', 'damage_type': 'fire'}}
        if scenario == 'active-elevated-ready':
            # Initial trusted elevated actor is fixture data. Actual travel
            # invalidates it; all renewal, return and Ready actions use HTTP.
            combat.entity_positions = {**combat.entity_positions,
                'visitor': {**combat.entity_positions['visitor'], 'z': 10}}
        if scenario == 'active-frame-ready':
            from models import Module
            from schemas.authored_module import AuthoredContent
            module = await db.get(Module, session.module_id)
            content = AuthoredContent.model_validate({'setting': 'Training ground', 'plot_summary': 'Travel and return.',
                'scenes': [
                    {'id': 'training-ground', 'name': 'Training ground', 'description': 'Original site.', 'order': 0,
                     'physical_space': {'width': 10, 'height': 8,
                         'party_start': [{'x': 0, 'y': 0}, {'x': 1, 'y': 0}, {'x': 2, 'y': 0}],
                         'entities': {'multiplayer/visitor': {'x': 2, 'y': 2, 'z': 10}}}},
                    {'id': 'tower', 'name': 'Tower', 'description': 'Other site.', 'order': 1}],
                'gameplay_world': {'entities': {**{key: value.model_dump() for key, value in state.world.entities.items()},
                    'training-ground': {'id': 'training-ground', 'name': 'Training ground', 'kind': 'location'},
                    'tower': {'id': 'tower', 'name': 'Tower', 'kind': 'location'}}}}, strict=True)
            module.file_type = 'json'
            module.parsed_content = {**content.model_dump(), 'authored_schema_version': 1, 'ruleset_id': 'dnd5e-2014'}
        write_gameplay_state(session, state)
        await db.commit()
        save('joint-case.json', {**case, 'scenario': scenario, 'host_id': hero.user_id,
            'guest_id': ally.user_id, 'initial_hero_slots': hero.spell_slots,
            'initial_ally_hp': ally.hp_current, 'initial_ally_resources': ally.class_resources})
    await engine.dispose()


async def mechanics():
    from database import AsyncSessionLocal
    from models import Session, Character, CombatState
    from sqlalchemy import select
    from services.banishment_continuation_service import records
    from services.long_casting_clock_service import world_tick
    from services.world_banishment_return_service import journal
    case = json.loads((OUT / 'joint-case.json').read_text(encoding='utf-8'))
    async with AsyncSessionLocal() as db:
        session = await db.get(Session, case['session_id'])
        chars = (await db.scalars(select(Character).where(Character.session_id == session.id))).all()
        combat = await db.scalar(select(CombatState).where(CombatState.session_id == session.id))
        return deepcopy({'tick': world_tick(session), 'casts': records(session), 'return_journal': journal(session),
            'enemies': session.game_state.get('enemies'), 'combat_active': session.combat_active,
            'characters': {c.id: {'hp': c.hp_current, 'slots': c.spell_slots, 'resources': c.class_resources,
                'conditions': c.conditions, 'concentration': c.concentration} for c in chars},
            'combat': {'id': combat.id, 'grid': combat.grid_data, 'positions': combat.entity_positions,
                'order': combat.turn_order, 'round': combat.round_number, 'index': combat.current_turn_index,
                'turn_states': combat.turn_states} if combat else None})


class Peer:
    def __init__(self, role, sid, token):
        self.role, self.sid, self.token = role, sid, token
        self.events, self.changed = [], asyncio.Event()
        self.ws = self.reader = None

    async def connect(self):
        import websockets
        start = len(self.events)
        self.ws = await websockets.connect(f'ws://127.0.0.1:{PORT}/ws/sessions/{self.sid}?token={self.token}')
        async def receive():
            async for raw in self.ws:
                self.events.append(json.loads(raw)); self.changed.set()
        self.reader = asyncio.create_task(receive())
        await self.wait('room_state_updated', start=start)

    async def wait(self, kind, *, start=0, predicate=lambda _: True):
        async def find():
            while True:
                self.changed.clear()
                found = next((e for e in self.events[start:] if e.get('type') == kind and predicate(e)), None)
                if found: return found
                await self.changed.wait()
        return await asyncio.wait_for(find(), 10)

    async def close(self):
        from websockets.exceptions import ConnectionClosed
        try:
            if self.ws: await self.ws.close()
            if self.reader: await self.reader
        except ConnectionClosed:
            pass  # A replaced/disconnected peer must not hide the original failure.
        finally:
            self.ws = self.reader = None

    async def drop(self):
        """Abrupt transport loss, without a WebSocket close handshake."""
        from websockets.exceptions import ConnectionClosed
        self.ws.transport.abort()
        try:
            await self.reader
        except ConnectionClosed:
            pass
        self.ws = self.reader = None


async def drive():
    import httpx
    from database import engine
    case = json.loads((OUT / 'joint-case.json').read_text(encoding='utf-8'))
    manifest = json.loads((OUT / 'manifest.json').read_text(encoding='utf-8'))
    sid, hero, ally = case['session_id'], case['hero_id'], case['ally_id']
    combat_url, session_url = f'/game/combat/{sid}', f'/game/sessions/{sid}'
    peers, headers, calls = {}, {}, []
    async with httpx.AsyncClient(base_url=BASE, timeout=40, trust_env=False) as client:
        # Wait for this local server to listen; no mutation is retried here.
        for attempt in range(100):
            try:
                await client.get('/health', timeout=1)
                break
            except (httpx.ConnectError, httpx.ConnectTimeout):
                if attempt == 99: raise
                await asyncio.sleep(.1)

        async def api(method, path, *, role='host', body=None, status=200):
            response = await client.request(method, path, headers=headers.get(role), json=body)
            value = response.json()
            calls.append({'method': method, 'path': path, 'role': role, 'body': body,
                'status': response.status_code, 'response': value})
            # Keep failed attempts as evidence; never print credentials.
            assert response.status_code == status, (method, path, role, response.status_code, value)
            return value

        async def checkpoint(name):
            current = await mechanics(); save(name + '.json', current); return current

        async def narrative(delta, *, kind='exploration'):
            room = await api('GET', f'/game/rooms/{sid}')
            if room['current_speaker_user_id'] == case['guest_id']:
                start = len(peers['host'].events)
                await peers['guest'].ws.send(json.dumps({'type': 'speak_done'}))
                await peers['host'].wait('dm_speak_turn', start=start,
                    predicate=lambda event: event['user_id'] == case['host_id'])
            plan('dm-plan.json', {'action_type': kind, 'state_delta': {'time_cost_minutes': 0, **delta}})
            return await api('POST', '/game/action', body={'session_id': sid, 'character_id': hero,
                'action_text': '本地联合验收：继续场景', 'idempotency_key': str(uuid4())})

        async def transfer(role, target):
            starts = {key: len(peer.events) for key, peer in peers.items()}
            await api('POST', f'/game/rooms/{sid}/transfer', role=role,
                body={'new_host_user_id': case[target + '_id']})
            for key, peer in peers.items():
                await peer.wait('host_transferred', start=starts[key],
                    predicate=lambda event: event['new_host_user_id'] == case[target + '_id'])

        async def ready_reentry(reentered, handed, review):
            """Declare through the real endpoint, then recover the saved arrival reaction."""
            watcher = case['watcher_id']
            async def ui_command(stage, expected):
                # Only one socket per user is supported. Explicitly yield the
                # fixture peers; the browser leaves before writing its marker.
                for peer in peers.values(): await peer.close()
                save(stage + '-context.json', {'command': expected, 'session_id': sid})
                path = OUT / (stage + '-command.json')
                for _ in range(1200):
                    if path.exists():
                        command = json.loads(path.read_text(encoding='utf-8-sig'))
                        assert all(command.get(key) == expected[key] for key in (
                            ('entity_id', 'target_id', 'combat_id', 'is_ranged') if stage == 'ui-declare'
                            else ('character_id', 'target_id', 'combat_id', 'reaction_type', 'pending_reaction_id')))
                        for peer in peers.values(): await peer.connect()
                        return command
                    await asyncio.sleep(.25)
                raise AssertionError('Browser handoff did not finish within five minutes')
            await transfer('host', 'guest')
            for _ in range(12):
                battle = await api('GET', combat_url)
                actor = battle['turn_order'][battle['current_turn_index']]['character_id']
                token = f"{battle['round_number']}:{battle['current_turn_index']}:{actor}"
                if actor == watcher:
                    break
                body = {'combat_id': battle['combat_id'], 'expected_turn_token': token, 'request_id': str(uuid4())}
                if actor in (hero, ally):
                    await api('POST', combat_url + '/end-turn', role='host' if actor == hero else 'guest', body=body)
                else:
                    await api('POST', combat_url + '/ai-turn', role='guest',
                        body={'combat_id': battle['combat_id'], 'expected_turn_token': token})
            else:
                raise AssertionError('Ready actor never obtained a real turn')
            declaration = {'combat_id': battle['combat_id'], 'expected_turn_token': token,
                'request_id': str(uuid4()), 'entity_id': watcher, 'action_type': 'attack',
                'target_id': 'guard', 'trigger_match': 'any_movement', 'is_ranged': True}
            before = await mechanics()
            await api('POST', combat_url + '/ready-action', role='guest', body=declaration, status=403)
            if os.environ.get('BANISHMENT_JOINT_UI_READY') == '1':
                declaration = await ui_command('ui-declare', declaration)
            declared = await api('POST', combat_url + '/ready-action', body=declaration)
            prepared = await checkpoint('05-ready-declared-through-player-endpoint')
            assert prepared['combat']['turn_states'][watcher]['action_used']
            assert not prepared['combat']['turn_states'][watcher].get('reaction_used')
            assert prepared['characters'] == before['characters'] and prepared['tick'] == before['tick']
            assert (await api('POST', combat_url + '/ready-action', body=declaration)) == declared
            parent = {'combat_id': battle['combat_id'], 'character_id': hero, 'request_id': str(uuid4())}
            plan('dice-plan.json', {'damage': [3]})
            plan('fault-plan.json', {'path': combat_url + '/concentration/end', 'phase': 'after_handler'})
            await api('POST', combat_url + '/concentration/end', body=parent, status=503)
            pending = await checkpoint('06-return-hazard-before-ready-choice')
            guard = next(enemy for enemy in pending['enemies'] if enemy['id'] == 'guard')
            assert guard['hp_current'] == 47
            assert not pending['combat']['turn_states'][watcher].get('reaction_used')
            for peer in peers.values(): await peer.drop()
            for peer in peers.values(): await peer.connect()
            recovered = await api('POST', combat_url + '/concentration/end', body=parent)
            prompt = recovered['reaction_prompt']
            assert prompt and prompt['trigger'] == 'readied_attack' and prompt['reactor_character_id'] == watcher
            assert await mechanics() == pending
            child = {'combat_id': battle['combat_id'], 'character_id': watcher, 'target_id': 'guard',
                'reaction_type': 'ready_attack', 'pending_reaction_id': prompt['pending_reaction_id']}
            await api('POST', combat_url + '/reaction', role='guest', body=child, status=403)
            plan('dice-plan.json', {'d20': [18], 'damage': [4]})
            plan('fault-plan.json', {'path': combat_url + '/reaction', 'phase': 'after_handler'})
            if os.environ.get('BANISHMENT_JOINT_UI_READY') == '1':
                child = await ui_command('ui-react', child)
            else:
                await api('POST', combat_url + '/reaction', body=child, status=503)
            settled = await checkpoint('07-ready-hit-committed-lost-response')
            assert settled['combat']['turn_states'][watcher]['reaction_used']
            assert next(e for e in settled['enemies'] if e['id'] == 'guard')['hp_current'] < 47
            for peer in peers.values(): await peer.drop()
            for peer in peers.values(): await peer.connect()
            result = await api('POST', combat_url + '/reaction', body=child)
            assert not result.get('reaction_prompt')
            for _ in range(2):
                finished = await api('POST', combat_url + '/concentration/end', body=parent)
                assert not finished.get('reaction_prompt')
                assert len(finished['banishment_return']['ready_action_results']) == 1
                await api('POST', combat_url + '/reaction', body=child)
                await api('POST', session_url + '/banishment-return-site', role='guest', body=review)
            assert await mechanics() == settled
            row, = settled['casts']['casts'].values()
            assert all(target['status'] == 'returned' for target in row['cast']['targets'].values())
            assert settled['characters'][hero]['slots'] == handed['characters'][hero]['slots']
            assert settled['tick'] == prepared['tick']
            for evidence in ('private_site_ruling_history', 'frame_translations'):
                assert settled['return_journal'].get(evidence) == reentered['return_journal'].get(evidence)

        async def expire_reentry(handed):
            await transfer('host', 'guest')
            before_disconnect = await mechanics()
            for peer in peers.values(): await peer.drop()
            for peer in peers.values(): await peer.connect()
            assert await mechanics() == before_disconnect
            # Real turns take both targets to their original deadline, with current AI authority.
            for _ in range(100):
                state = await mechanics()
                row, = state['casts']['casts'].values()
                if row['phase'] == 'finished': break
                battle = await api('GET', combat_url, role='guest')
                current = battle['turn_order'][battle['current_turn_index']]
                actor = current['character_id']
                token = f"{battle['round_number']}:{battle['current_turn_index']}:{actor}"
                body = {'combat_id': battle['combat_id'], 'expected_turn_token': token,
                    'request_id': str(uuid4())}
                if actor in (hero, case['watcher_id']):
                    await api('POST', combat_url + '/end-turn', body=body)
                elif actor == ally:
                    await api('POST', combat_url + '/end-turn', role='guest', body=body)
                else:
                    body = {'combat_id': battle['combat_id'], 'expected_turn_token': token}
                    await api('POST', combat_url + '/ai-turn', body=body, status=403)
                    await api('POST', combat_url + '/ai-turn', role='guest', body=body)
            else: raise AssertionError('Effect did not expire through real turns')
            expired = await checkpoint('05-real-turn-expiry')
            row, = expired['casts']['casts'].values()
            assert expired['tick'] == 10
            assert row['cast']['targets'][ally]['status'] == 'departed'
            assert row['cast']['targets']['guard']['status'] == 'returned'
            assert row['cast']['targets'][ally]['full_duration'] and row['cast']['targets']['guard']['full_duration']
            assert expired['characters'][hero]['slots'] == handed['characters'][hero]['slots']
            assert expired['characters'][hero]['concentration'] is None

        try:
            for role in ('host', 'guest'):
                login = await client.post('/auth/login', json={'username': manifest['login'][role],
                    'password': manifest['login']['password']})
                login.raise_for_status()
                token = login.json()['token']; headers[role] = {'Authorization': 'Bearer ' + token}
                peers[role] = Peer(role, sid, token); await peers[role].connect()
            plan('dice-plan.json', {'d20': [1, 1]})
            cast = {'combat_id': case['combat_id'], 'request_id': str(uuid4()), 'caster_id': hero,
                'entity_id': hero, 'expected_turn_token': f'1:0:{hero}', 'spell_name': '驱逐术',
                'spell_level': 5, 'target_ids': [ally, 'guard']}
            await api('POST', combat_url + '/spell', body=cast)
            guest = await api('GET', combat_url, role='guest')
            prompt = guest['turn_states'][ally]['pending_indomitable']
            await api('POST', combat_url + '/reaction', role='guest', body={'combat_id': case['combat_id'],
                'character_id': ally, 'reaction_type': 'decline', 'pending_reaction_id': prompt['pending_reaction_id']})
            battle = await api('GET', combat_url)
            assert ally not in battle['entity_positions'] and 'guard' not in battle['entity_positions']
            paid = await checkpoint('01-paid-upcast')
            assert paid['characters'][hero]['slots']['5th'] == case['initial_hero_slots']['5th'] - 1
            await api('POST', combat_url + '/end', body={'combat_id': case['combat_id'], 'request_id': str(uuid4())})
            handed = await checkpoint('02-world-handoff')
            assert handed['tick'] == 1 and not handed['combat_active']
            row, = handed['casts']['casts'].values()
            assert row['clock']['remaining_rounds'] == 9 and set(row['cast']['targets']) == {ally, 'guard'}
            if case['scenario'].startswith('review'):
                await narrative({}, kind='movement')
                view = await api('GET', session_url + '/banishment-returns/' + hero)
                concentration = view['concentrations'][0]
                await api('POST', session_url + '/banishment-returns', body={'character_id': hero,
                    'return_id': concentration['id'], 'operation': 'end_concentration', 'request_id': str(uuid4())})
                view = await api('GET', session_url + '/banishment-returns/' + hero)
                identity = next(e['id'] for e in view['entries'] if e['kind'] == 'character')
                old_view = await api('GET', session_url + '/banishment-return-site/' + identity)
                await api('GET', session_url + '/banishment-return-site/' + identity, role='guest', status=403)
                await transfer('host', 'guest')
                old_body = {'return_id': identity, 'token': old_view['token'], 'request_id': str(uuid4()),
                    'occupants': [{'id': item['id'], 'position': item['previous_position'], 'confirmed': True}
                        for item in old_view['occupants']]}
                await api('POST', session_url + '/banishment-return-site', body=old_body, status=403)
                current = await api('GET', session_url + '/banishment-return-site/' + identity, role='guest')
                review = {**old_body, 'token': current['token'], 'request_id': str(uuid4()),
                    'occupants': [{'id': item['id'], 'position': item['previous_position'], 'confirmed': True}
                        for item in current['occupants']]}
                plan('fault-plan.json', {'path': session_url + '/banishment-return-site', 'phase': 'after_handler'})
                starts = {key: len(peer.events) for key, peer in peers.items()}
                await api('POST', session_url + '/banishment-return-site', role='guest', body=review, status=503)
                for key, peer in peers.items():
                    await peer.wait('gameplay_updated', start=starts[key],
                        predicate=lambda e: e.get('reason') == 'banishment_site_review')
                after_review = await checkpoint('03-review-committed-lost-response')
                for peer in peers.values(): await peer.drop()
                for peer in peers.values(): await peer.connect()
                recovered = await api('POST', session_url + '/banishment-return-site', role='guest', body=review)
                assert recovered['status'] == 'reviewed'
                assert await mechanics() == after_review
                plan('dice-plan.json', {'d20': [1], 'damage': [5]})
                parent = {'character_id': ally, 'return_id': identity, 'request_id': str(uuid4())}
                first = await api('POST', session_url + '/banishment-returns', role='guest', body=parent)
                assert first['status'] == 'awaiting_choice'
                guest = await api('GET', session_url, role='guest')
                choice = guest['game_state']['pending_exploration_reaction']
                assert not (await api('GET', session_url))['game_state'].get('pending_exploration_reaction')
                assert choice['id'] not in json.dumps(peers['host'].events)
                await peers['guest'].drop(); await peers['guest'].connect()
                assert (await api('GET', session_url, role='guest'))['game_state']['pending_exploration_reaction']['id'] == choice['id']
                await transfer('guest', 'host')
                await api('POST', session_url + f'/characters/{ally}/controller', role='guest', body={'kind': 'ai', 'policy': 'assist'})
                child = {'character_id': ally, 'prompt_id': choice['id'], 'reaction_type': 'indomitable'}
                await api('POST', session_url + '/exploration-reaction', role='guest', body=child, status=403)
                await api('POST', session_url + '/banishment-returns', role='guest', body=parent, status=403)
                assert not (await api('GET', session_url, role='guest'))['game_state'].get('pending_exploration_reaction')
                assert (await api('GET', session_url))['game_state']['pending_exploration_reaction']['id'] == choice['id']
                owner = 'host'
                if case['scenario'] == 'review-human':
                    # The player takes their sheet back before resolving; the
                    # formerly eligible AI operator must now also be refused.
                    await api('POST', session_url + f'/characters/{ally}/controller', role='guest', body={'kind': 'human'})
                    await api('POST', session_url + '/exploration-reaction', body=child, status=403)
                    owner = 'guest'
                plan('dice-plan.json', {'d20': [20, 1]})
                result = await api('POST', session_url + '/exploration-reaction', role=owner, body=child)
                follow = result['exploration_reaction_prompt']
                if owner == 'guest':
                    assert follow['save_kind'] == 'concentration'
                    last_child = {'character_id': ally, 'prompt_id': follow['id'], 'reaction_type': 'decline'}
                    await api('POST', session_url + '/exploration-reaction', role=owner, body=last_child)
                else:
                    # AI control automatically attempts its remaining Indomitable
                    # on a later concentration failure; no human choice is forged.
                    assert follow is None
                    last_child = child
                returned = await api('POST', session_url + '/banishment-returns', role=owner, body=parent)
                assert returned['status'] == 'completed' and returned['damage'] == 2
                view = await api('GET', session_url + '/banishment-returns/' + hero)
                npc = next(e for e in view['entries'] if e['kind'] == 'npc')
                await api('POST', session_url + '/banishment-returns', body={'character_id': hero,
                    'return_id': npc['id'], 'request_id': str(uuid4())})
                settled = await checkpoint('04-all-returns-complete')
                assert settled['characters'][ally]['hp'] == case['initial_ally_hp'] - 2
                assert settled['characters'][ally]['resources']['indomitable_remaining'] == (1 if owner == 'guest' else 0)
                assert settled['characters'][ally]['concentration'] is None
                assert settled['tick'] == 1
                cast_row, = settled['casts']['casts'].values()
                assert cast_row['cast']['targets'][ally]['returned_position'] == {'x': 7, 'y': 5}
                assert cast_row['cast']['targets']['guard']['returned_position'] == {'x': 9, 'y': 5}
                assert settled['characters'][hero]['slots'] == handed['characters'][hero]['slots']
                for _ in range(2):
                    await api('POST', session_url + '/exploration-reaction', role=owner, body=last_child)
                    await api('POST', session_url + '/banishment-returns', role=owner, body=parent)
                    await api('POST', session_url + '/banishment-return-site', body=review)
                assert await mechanics() == settled
                await narrative({'combat_trigger': True, 'initial_enemies': [{'name': 'New patrol', 'hp': 50}]})
                reentered = await checkpoint('05-reentered-after-return')
                assert reentered['combat_active'] and reentered['combat']['id'] != case['combat_id']
                assert reentered['characters'][ally] == settled['characters'][ally]
                assert ally in reentered['combat']['positions']
            else:
                await narrative({'scene_vibe': {'location': 'Tower', 'location_id': 'tower'}}, kind='movement')
                await narrative({'combat_trigger': True, 'initial_enemies': [{'name': 'Tower guard', 'hp': 50}]})
                elsewhere = await checkpoint('03-other-location-battle')
                assert next(iter(elsewhere['casts']['casts'].values()))['phase'] == 'active'
                assert ally not in elsewhere['combat']['positions'] and 'guard' not in elsewhere['combat']['positions']
                await api('POST', combat_url + '/end', body={'combat_id': elsewhere['combat']['id'], 'request_id': str(uuid4())})
                await narrative({'scene_vibe': {'location': 'Training ground', 'location_id': 'training-ground'}}, kind='movement')
                # The old nonparticipant's position was invalidated by travel.
                # Review the actual original site while the spell stays active;
                # never delete the occupant or end concentration to get past it.
                before_site = await mechanics()
                view = await api('GET', session_url + '/banishment-returns/' + hero)
                entry = next(item for item in view['entries'] if item['kind'] == 'character')
                assert entry['status'] == 'active' and entry['can_review_site'] and not entry['can_resolve']
                site_url = session_url + '/banishment-return-site/' + entry['id']
                current = await api('GET', site_url)
                private_ready = case['scenario'] in {'active-private-ready', 'active-legacy-ready', 'active-frame-ready', 'active-elevated-ready'}
                frame_ready = case['scenario'] == 'active-frame-ready'
                if private_ready:
                    assert all(item['name'] != '异界访客' for item in current['occupants'])
                    assert 'private_site_ruling' not in json.dumps(current)
                else:
                    assert any(item['previous_position'] == {'x': 11, 'y': 5} for item in current['occupants'])
                await api('GET', site_url, role='guest', status=403)
                review = {'return_id': entry['id'], 'token': current['token'], 'request_id': str(uuid4()),
                    'occupants': [{'id': item['id'], 'position': item['previous_position'], 'confirmed': True}
                        for item in current['occupants']]}
                await api('POST', session_url + '/banishment-return-site', role='guest', body=review, status=403)
                if private_ready:
                    await api('POST', session_url + '/banishment-return-site', body=review, status=422)
                    if frame_ready:
                        assert current['source_frame'] == {'width': 10, 'height': 8}
                        review['frame_translation'] = {'x': 4, 'y': 3, 'confirmed': True}
                    else:
                        review['allow_private_ruling'] = True
                    if case['scenario'] == 'active-legacy-ready':
                        await api('POST', session_url + '/banishment-return-site', body=review, status=422)
                        review['allow_legacy_repair'] = True
                plan('fault-plan.json', {'path': session_url + '/banishment-return-site', 'phase': 'after_handler'})
                starts = {key: len(peer.events) for key, peer in peers.items()}
                await api('POST', session_url + '/banishment-return-site', body=review, status=503)
                for key, peer in peers.items():
                    await peer.wait('gameplay_updated', start=starts[key],
                        predicate=lambda e: e.get('reason') == 'banishment_site_review')
                reviewed = await checkpoint('03b-active-site-reviewed')
                old_row, = before_site['casts']['casts'].values()
                new_row, = reviewed['casts']['casts'].values()
                assert new_row['phase'] == 'active' and new_row['cast'] == old_row['cast'] and new_row['clock'] == old_row['clock']
                assert reviewed['characters'] == before_site['characters'] and reviewed['tick'] == before_site['tick']
                if frame_ready:
                    assert not reviewed['return_journal'].get('private_site_ruling_history')
                    audit, = reviewed['return_journal']['frame_translations'].values()
                    assert audit['source']['positions']['multiplayer/visitor'] == {'x': 2, 'y': 2, 'z': 10}
                    assert new_row['arena']['positions']['multiplayer/visitor'] == {'x': 6, 'y': 5, 'z': 10}
                elif private_ready:
                    history = reviewed['return_journal']['private_site_ruling_history']['multiplayer/visitor']
                    assert len(history) == 1 and history[0]['rule'] == (
                        'private-site-once-v1' if case['scenario'] == 'active-legacy-ready' else 'private-site-renewal-v2')
                    if case['scenario'] != 'active-legacy-ready':
                        old_position = {'x': 11, 'y': 5}
                        if case['scenario'] == 'active-elevated-ready': old_position['z'] = 10
                        assert history[0]['previous_position_evidence']['position'] == old_position
                for peer in peers.values(): await peer.drop()
                for peer in peers.values(): await peer.connect()
                assert (await api('POST', session_url + '/banishment-return-site', body=review))['status'] == 'reviewed'
                assert await mechanics() == reviewed
                await narrative({'combat_trigger': True, 'initial_enemies': [{'name': 'New patrol', 'hp': 50}]})
                reentered = await checkpoint('04-original-location-battle')
                row, = reentered['casts']['casts'].values()
                assert row['phase'] == 'combat_owned' and row['combat_owner'] == reentered['combat']['id']
                assert row['combat_id'] == case['combat_id']
                assert row['cast']['concentration_instance_id'] == next(iter(handed['casts']['casts'].values()))['cast']['concentration_instance_id']
                for target in (ally, 'guard'):
                    assert [e['character_id'] for e in reentered['combat']['order']].count(target) == 1
                    assert target not in reentered['combat']['positions']
                if private_ready:
                    await ready_reentry(reentered, handed, review)
                else:
                    await expire_reentry(handed)
            final = await checkpoint('final-mechanics')
            if case['scenario'] == 'active-legacy-ready':
                history, = final['return_journal']['legacy_site_repairs'].values()
                assert history['unknown_positions'] == {'visitor': {'x': 11, 'y': 5}}
                row, = final['casts']['casts'].values()
                assert 'visitor' not in row['arena']['positions']
                assert 'multiplayer/visitor' in row['arena']['positions']
            for role in peers:
                public = await api('GET', session_url, role=role)
                for private in ('world_origin_record_id', 'site_reviews', 'before_geometry', 'private_site_ruling_history', 'legacy_site_repairs', 'frame_translations'):
                    assert private not in json.dumps(public)
                start = len(peers[role].events)
                await peers[role].ws.send(json.dumps({'type': 'ping'}))
                await peers[role].wait('pong', start=start)
            save('result.json', {'scenario': case['scenario'], 'passed': True,
                'tick': final['tick'], 'http_requests': len(calls),
                'ws_event_counts': {key: len(peer.events) for key, peer in peers.items()},
                'ui_handoff': os.environ.get('BANISHMENT_JOINT_UI_READY') == '1',
                'limits': 'Offline DM intent/RNG; initial actor/map setup is fixture. ' + (
                    'Only Ready declaration and reaction are handed to the browser; other commands use TCP HTTP.'
                    if os.environ.get('BANISHMENT_JOINT_UI_READY') == '1' else 'No browser UI in this TCP acceptance.')})
        finally:
            for peer in peers.values(): await peer.close()
            save('http-evidence.json', calls)
            for role, peer in peers.items(): save(role + '-ws.json', peer.events)
            await engine.dispose()


if __name__ == '__main__':
    if sys.argv[1] == 'seed': asyncio.run(seed(sys.argv[2]))
    elif sys.argv[1] == 'serve':
        import uvicorn
        case = json.loads((OUT / 'joint-case.json').read_text(encoding='utf-8'))
        if case['scenario'] == 'active-legacy-ready':
            # Reproduce historical writes only; all recovery/return commands
            # use current production services and the same persistent DB.
            from services import banishment_reentry_geometry_service as geometry
            from services import banishment_reentry_occupancy_service as occupancy
            from tests.fixtures.banishment_legacy_site import handoff_arena as legacy_handoff
            current_handoff = geometry.handoff_arena
            def first_handoff(*args, **kwargs):
                geometry.handoff_arena = current_handoff
                return legacy_handoff(*args, **kwargs)
            geometry.handoff_arena = first_handoff
            occupancy.retain_legacy_site_identities = lambda session: None
        uvicorn.run(application(), host='127.0.0.1', port=PORT, lifespan='off')
    elif sys.argv[1] == 'drive': asyncio.run(drive())
    else: raise SystemExit('seed review|review-human|active|active-private-ready|active-legacy-ready|active-frame-ready|active-elevated-ready, serve, or drive')
