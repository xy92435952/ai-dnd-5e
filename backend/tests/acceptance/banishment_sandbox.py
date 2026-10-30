"""C acceptance ONLY: isolated SQLite, deterministic intent/RNG, real app/HTTP/WS.

Run from backend: .venv/Scripts/python.exe tests/acceptance/banishment_sandbox.py seed|serve
Nothing imports this module from the production app. All mutable paths are under
the dedicated acceptance output directory; no existing .env or save is changed.
"""
from __future__ import annotations

import asyncio
from copy import deepcopy
from datetime import datetime
import json
import os
import re
from pathlib import Path
import sys
from uuid import uuid5, NAMESPACE_URL

BACKEND = Path(__file__).resolve().parents[2]
ROOT = BACKEND.parent
RUN = os.environ.get('BANISHMENT_C_RUN', '20261030')
if not re.fullmatch(r'[a-z0-9-]{1,40}', RUN):
    raise SystemExit('BANISHMENT_C_RUN must be a short lowercase run label')
OUT = ROOT.parent / 'outputs' / ('banishment-c-'+RUN)
OUT.mkdir(parents=True, exist_ok=True)
sys.path.insert(0, str(BACKEND))
os.environ.update({
    'DATABASE_URL': 'sqlite+aiosqlite:///'+(OUT/'acceptance.db').as_posix(),
    'LANGGRAPH_DB_PATH': str(OUT/'memory.db'), 'LANGGRAPH_DB_URL': '',
    'CHROMADB_PATH': str(OUT/'chroma'), 'UPLOAD_DIR': str(OUT/'uploads'),
    'LLM_API_KEY': 'acceptance-only', 'LLM_BASE_URL': 'http://127.0.0.1:9/unavailable',
    'IMAGE_GENERATION_ENABLED': 'false', 'IMAGE_API_KEY': '', 'IMAGE_BASE_URL': '',
    'JWT_SECRET': 'banishment-acceptance-local-only-secret-20261030',
    'ENV': 'development', 'ENABLE_WS_STALE_CLEANUP': 'false',
    'CORS_ALLOW_ORIGINS': 'http://127.0.0.1:3011,http://localhost:3011',
})


def identity(name):
    return str(uuid5(NAMESPACE_URL, 'banishment-c-acceptance/'+name))


def record(value):
    with (OUT/'server-events.jsonl').open('a', encoding='utf-8') as stream:
        stream.write(json.dumps({'at': datetime.now().isoformat(), **value}, ensure_ascii=False)+'\n')


async def seed():
    if (OUT/'acceptance.db').exists():
        raise SystemExit('This run already has a database. Use a fresh BANISHMENT_C_RUN label; existing evidence is never reset.')
    import bcrypt
    from database import init_db, AsyncSessionLocal, engine
    from models import User, Module, Session, Character, CombatState, SessionMember
    from services.smoke_scenario_seed import seed_smoke_scenario, _build_character
    from services.character_control_service import set_character_control
    from services.character_creation_service import build_starting_equipment
    from services.combat_ready_action_service import build_ready_attack_payload
    from services.combat_turn_state_service import DEFAULT_TURN_STATE
    from services.dnd_rules import calc_derived, get_class_resource_defaults
    from services.gameplay_domain import read_gameplay_state, write_gameplay_state
    from schemas.gameplay import WorldEntity
    await init_db()
    manifest = {'test_only': True, 'database': str(OUT/'acceptance.db'), 'scenarios': []}
    async with AsyncSessionLocal() as db:
        guest = await db.get(User, identity('guest'))
        if guest is None:
            guest = User(id=identity('guest'), username='banishment_guest',
                password_hash=bcrypt.hashpw(b'acceptance-only-password', bcrypt.gensalt()).decode())
            db.add(guest)
            await db.commit()
        labels = {'core': '基础与升环', 'return': '返场与准备', 'multiplayer': '双人恢复',
            'range': '距离遮挡与请求前故障', 'expiry': '完整十轮与世界离场',
            'fullgrid': '满图等待与局面恢复', 'ai_parent': '敌人AI原攻击续算',
            'party_departure': '队友离场后的探索休息与新战斗'}
        cases = os.environ.get('BANISHMENT_C_CASES', 'core,return,multiplayer').split(',')
        if len(set(cases)) != len(cases) or any(kind not in labels for kind in cases):
            raise SystemExit('BANISHMENT_C_CASES contains an unknown or repeated case')
        for kind in cases:
            result = await seed_smoke_scenario(db, slug='banishment_c_'+kind,
                username='banishment_host', password='acceptance-only-password')
            session = await db.get(Session, result.session_id)
            module = await db.get(Module, result.module_id)
            hero = await db.get(Character, result.character_id)
            ally = await db.get(Character, result.companion_ids[0])
            combat = await db.get(CombatState, result.combat_state_id)
            module.name = '放逐验收 · '+labels[kind]
            session.save_name = module.name
            session.current_scene = '石门前的训练场。守卫、异界访客与队员的位置均可见。'
            hero.name, hero.char_class, hero.level, hero.subclass = '奥术师林恩', 'Wizard', 9, None
            hero.ability_scores = dict(str=10, dex=14, con=14, int=18, wis=12, cha=10)
            hero.equipment = build_starting_equipment('Wizard', 0, background='Sage')
            hero.derived = calc_derived('Wizard', 9, hero.ability_scores, equipment=hero.equipment)
            hero.hp_current = hero.derived['hp_max']
            hero.known_spells = hero.prepared_spells = ['驱逐术', '护盾术']
            hero.cantrips = ['火焰射线']
            hero.spell_slots = dict(hero.derived['spell_slots_max'])
            hero.proficient_saves = ['int', 'wis']
            hero.class_resources = get_class_resource_defaults('Wizard', 9)
            ally.name, ally.char_class, ally.level, ally.subclass = '战士艾拉', 'Fighter', 13, 'Champion'
            ally.ability_scores = dict(str=16, dex=12, con=14, int=10, wis=10, cha=8)
            ally.derived = calc_derived('Fighter', 13, ally.ability_scores, subclass='Champion')
            ally.hp_current = ally.derived['hp_max']
            ally.class_resources = get_class_resource_defaults('Fighter', 13, subclass='Champion')
            ally.equipment = build_starting_equipment('Fighter', 0, background='Soldier')
            ally.proficient_saves = ['str', 'con']
            ally.is_player = kind == 'multiplayer'
            ally.user_id = guest.id if ally.is_player else hero.user_id
            ally.known_spells, ally.cantrips, ally.spell_slots = [], [], {}
            watcher = _build_character(character_id=identity(kind+'/watcher'), user_id=hero.user_id,
                name='守望者洛恩', race='Human', char_class='Fighter', subclass='Champion', level=3,
                background='Soldier', ability_scores=dict(str=12, dex=12, con=14, int=10, wis=10, cha=10),
                proficient_skills=['Perception'], fighting_style='Defense', equipment_choice=0, is_player=False)
            watcher.session_id = session.id
            db.add(watcher)
            await db.flush()
            enemies = []
            for suffix, name, plane in [('guard', '石门守卫', 'material'), ('visitor', '异界访客', 'astral')]:
                enemies.append({'id': suffix, 'name': name, 'is_enemy': True,
                    'source_monster_id': kind+'/'+suffix, 'hp_current': 50,
                    'ability_scores': dict(str=12, dex=12, con=10, int=10, wis=10, cha=10),
                    'derived': {'hp_max': 50, 'ac': 12, 'speed': 30, 'attack_bonus': 3, 'damage_dice': '1d6+1'},
                    'conditions': [], 'condition_durations': {}, 'class_resources': {'native_plane': plane},
                    'attacks': [{'name': 'Shortsword', 'attack_bonus': 3, 'damage_dice': '1d6+1', 'damage_type': 'piercing'}]})
            session.game_state = {**session.game_state, 'companion_ids': [ally.id, watcher.id], 'enemies': enemies,
                'location_graph': {'current_location_id': 'training-ground', 'nodes': [], 'edges': []}}
            for person in (hero, ally, watcher):
                set_character_control(session, person, user_id=person.user_id)
            combat.entity_positions = {hero.id: {'x': 4, 'y': 5}, ally.id: {'x': 7, 'y': 5},
                watcher.id: {'x': 7, 'y': 6}, 'guard': {'x': 9, 'y': 5}, 'visitor': {'x': 11, 'y': 5}}
            combat.turn_order = [{'character_id': c.id, 'name': c.name, 'initiative': 20-i, 'is_enemy': False}
                for i, c in enumerate((hero, ally, watcher))]+[
                {'character_id': e['id'], 'name': e['name'], 'initiative': 10-i, 'is_enemy': True}
                for i, e in enumerate(enemies)]
            combat.current_turn_index, combat.round_number = 0, 1
            combat.turn_states = {row['character_id']: deepcopy(DEFAULT_TURN_STATE) for row in combat.turn_order}
            combat.grid_data = {}
            if kind in {'return', 'multiplayer', 'ai_parent'}:
                combat.grid_data = {'7_5': {'type': 'hazard', 'damage_dice': '1d6', 'damage_type': 'fire',
                    'save_dc': 20, 'save_ability': 'dex', 'half_on_save': True}}
                combat.turn_states[watcher.id]['ready_action'] = build_ready_attack_payload(
                    actor_id=watcher.id, actor_name=watcher.name, target_id=ally.id, target_name=ally.name)
            if kind == 'range':
                combat.grid_data = {'6_5': 'wall'}
                combat.entity_positions = {**combat.entity_positions,
                    'guard': {'x': 18, 'y': 5}, ally.id: {'x': 4, 'y': 7}}
            if kind in {'expiry', 'party_departure'}:
                enemies[0]['hp_current'] = enemies[0]['derived']['hp_max'] = 8
                for person in (ally, watcher):
                    set_character_control(session, person, user_id=None, policy='automatic')
            if kind == 'party_departure':
                ally.hp_current = 101
                ally.class_resources = {**ally.class_resources, 'native_plane': 'astral',
                    'indomitable_remaining': 0}
            if kind == 'ai_parent':
                enemies[0]['name'] = '突袭守卫'
                combat.entity_positions = {**combat.entity_positions, 'guard': {'x': 5, 'y': 5}}
                order = combat.turn_order
                combat.turn_order = [order[0], {**order[3], 'name': '突袭守卫'}, order[1], order[2], order[4]]
            if kind == 'fullgrid':
                from services.combat_banishment_service import begin_banishment
                hero.concentration = 'Banishment'
                hero.spell_slots = {**hero.spell_slots, '4th': hero.spell_slots['4th']-1}
                await db.flush()
                await begin_banishment(db, session=session, combat=combat, caster_id=hero.id,
                    target_ids=[ally.id], spell_level=4, cast_id='seed-fullgrid-prior-cast')
                combat.entity_positions = {hero.id: {'x': 4, 'y': 5}, watcher.id: {'x': 5, 'y': 5},
                    'guard': {'x': 6, 'y': 5}, 'visitor': {'x': 7, 'y': 5}}
                combat.grid_data = {**combat.grid_data, **{f'{x}_{y}': 'wall'
                    for x in range(20) for y in range(12) if (x,y) not in {(4,5),(5,5),(6,5),(7,5)}}}
                for person in (ally, watcher):
                    set_character_control(session, person, user_id=None, policy='automatic')
            # World metadata must use the same final enemies as the combat seed.
            session.game_state = {**session.game_state, 'enemies': enemies}
            combat.combat_log = ['本地验收场景：由服务器测试骰结算，所有行为通过真实接口。']
            world = read_gameplay_state(session)
            for enemy in enemies:
                npc_id = enemy['source_monster_id']
                world.world.entities[npc_id] = WorldEntity(id=npc_id, name=enemy['name'], kind='npc',
                    location_id='training-ground', state={'hp_current': enemy['hp_current'], 'present': True, 'life_state': 'alive', 'dead': False})
            write_gameplay_state(session, world)
            if kind == 'multiplayer':
                session.is_multiplayer, session.host_user_id, session.room_code = True, hero.user_id, 'BC1030'
                db.add_all([SessionMember(session_id=session.id, user_id=hero.user_id, character_id=hero.id,
                    role='host', last_seen_at=datetime.utcnow()), SessionMember(session_id=session.id,
                    user_id=guest.id, character_id=ally.id, role='player', last_seen_at=datetime.utcnow())])
            await db.commit()
            manifest['scenarios'].append({'kind': kind, 'session_id': session.id, 'combat_id': combat.id,
                'hero_id': hero.id, 'ally_id': ally.id, 'watcher_id': watcher.id,
                'url': 'http://127.0.0.1:3011/combat/'+session.id})
        manifest['login'] = {'host': 'banishment_host', 'guest': 'banishment_guest', 'password': 'acceptance-only-password'}
    await engine.dispose()
    (OUT/'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(manifest, ensure_ascii=False, indent=2))


def application():
    from types import SimpleNamespace
    from services import llm
    class LocalNarrator:
        async def ainvoke(self, messages):
            return SimpleNamespace(content='本地验收：行动已按服务器规则结算。')
    llm.get_llm = lambda *args, **kwargs: LocalNarrator()
    from services import dnd_dice
    def randint(low, high):
        plan_path = OUT/'dice-plan.json'
        plan = json.loads(plan_path.read_text()) if plan_path.exists() else {}
        kind = 'd20' if high == 20 else 'damage'
        values = plan.get(kind) or []
        value = values.pop(0) if values else (1 if high == 20 else min(3, high))
        assert low <= value <= high
        if plan_path.exists(): plan_path.write_text(json.dumps(plan), encoding='utf-8')
        record({'kind': 'server_test_die', 'die': high, 'value': value})
        return value
    dnd_dice.random.randint = randint
    from services import ai_combat_agent
    async def decide(**kwargs):
        actor = kwargs['actor']
        attack = actor.get('name') == '突袭守卫'
        manifest = json.loads((OUT/'manifest.json').read_text(encoding='utf-8'))
        target = next(row['hero_id'] for row in manifest['scenarios'] if row['kind'] == 'ai_parent') if attack else None
        action = 'attack' if attack else 'dodge'
        record({'kind': 'ai_intent', 'actor': actor.get('id'), 'actor_name': actor.get('name'), 'action': action, 'target': target})
        return {'action_type': action, 'target_id': target, 'reason': '本地验收：固定合法意图，执行器决定结果。'}
    ai_combat_agent.get_ai_decision = decide
    from services import combat_narrator
    combat_narrator.get_llm = llm.get_llm
    from services.langgraph_client import langgraph_client
    async def dm(**kwargs):
        plan_path = OUT/'dm-plan.json'
        plan = json.loads(plan_path.read_text(encoding='utf-8')) if plan_path.exists() else {}
        if plan:
            plan_path.write_text('{}', encoding='utf-8')
        record({'kind': 'dm_intent', 'session_id': kwargs.get('conversation_id'),
            'game_state': kwargs.get('game_state'), 'plan': plan})
        return {'success': True, 'result': json.dumps({'action_type': 'exploration',
            'narrative': '本地验收：在场队员继续观察训练场。', 'player_choices': [],
            'companion_reactions': '', 'state_delta': {}, 'needs_check': {'required': False},
            'combat_triggered': False, 'combat_ended': False, 'dice_display': [], **plan}, ensure_ascii=False)}
    langgraph_client.call_dm_agent = dm
    from services.graphs import dm_agent
    async def no_memory(): return None
    dm_agent.initialize_memory = no_memory
    # Fail closed if an unmocked caller tries any external provider.
    import httpx
    send = httpx.AsyncClient.send
    async def local_only(self, request, **kwargs):
        if request.url.host not in {'127.0.0.1', 'localhost'}:
            raise RuntimeError('Acceptance sandbox forbids external HTTP')
        return await send(self, request, **kwargs)
    httpx.AsyncClient.send = local_only
    from main import app
    return Recorder(app)


class Recorder:
    def __init__(self, app): self.app = app

    async def __call__(self, scope, receive, send):
        if scope['type'] == 'websocket':
            record({'kind': 'ws_open', 'path': scope.get('path')})
            try:
                return await self.app(scope, receive, send)
            finally:
                record({'kind': 'ws_close', 'path': scope.get('path')})
        if scope['type'] != 'http' or not scope.get('path', '').startswith('/game/'):
            return await self.app(scope, receive, send)
        fault_path = OUT/'fault-plan.json'
        fault = json.loads(fault_path.read_text(encoding='utf-8')) if fault_path.exists() else {}
        suppress = scope['method'] == 'POST' and fault.get('path') == scope['path']
        if suppress:
            fault_path.write_text('{}', encoding='utf-8')
            if fault.get('phase') == 'before_handler':
                request = bytearray()
                while True:
                    message = await receive()
                    request.extend(message.get('body', b''))
                    if not message.get('more_body', False):
                        break
                record({'kind': 'fault_before_handler', 'path': scope['path'],
                    'request': request.decode(errors='replace'), 'status': 503})
                await send({'type': 'http.response.start', 'status': 503,
                    'headers': [(b'content-type', b'application/json')]})
                await send({'type': 'http.response.body',
                    'body': b'{"detail":"Local acceptance gateway failed before submission"}'})
                return
            # Otherwise the real handler commits before its response is lost.
        request, response, status = bytearray(), bytearray(), 0
        async def observe_receive():
            message = await receive()
            request.extend(message.get('body', b''))
            return message
        async def observe_send(message):
            nonlocal status
            status = message.get('status', status)
            response.extend(message.get('body', b''))
            if not suppress:
                await send(message)
        try:
            result = await self.app(scope, observe_receive, observe_send)
            if suppress:
                record({'kind': 'fault_after_handler', 'path': scope['path'], 'committed_status': status})
                await send({'type': 'http.response.start', 'status': 503, 'headers': [(b'content-type', b'application/json')]})
                await send({'type': 'http.response.body', 'body': b'{"detail":"Local acceptance gateway lost the committed response"}'})
            return result
        finally:
            record({'kind': 'http', 'method': scope['method'], 'path': scope['path'], 'status': status,
                'request': request.decode(errors='replace'), 'response': response.decode(errors='replace')})


if __name__ == '__main__':
    if sys.argv[1:] == ['seed']:
        asyncio.run(seed())
    elif sys.argv[1:] == ['serve']:
        import uvicorn
        uvicorn.run(application(), host='127.0.0.1', port=8011, log_level='info')
    else:
        raise SystemExit('Use seed or serve; only the dedicated acceptance database is supported.')
