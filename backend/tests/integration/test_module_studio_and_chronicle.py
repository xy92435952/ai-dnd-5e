import json
from datetime import datetime, timedelta
from itertools import count
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.orm.attributes import flag_modified
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from api.auth import create_token
from config import settings
from database import _ensure_compat_schema, _table_columns
from models import Character, GameLog, Module, Session, SessionMember, User
from schemas.gameplay import MilestoneAward, MilestoneDefinition, WorldEntity, WorldFact
from services.authored_module_service import parse_authored_module
from services.character_control_service import set_character_control
from services.game_combat_setup_service import init_combat
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.langgraph_client import langgraph_client
from services.local_rag_uploader import rag_uploader

pytestmark = pytest.mark.integration

MARKDOWN = """# 灰灯矿井
## 矿工的证词
NPC：矿工雷曼
公开线索：出口附近有崭新的脚印。
DM  暗线：矿工从未见过这些守卫。
被动低语：察觉DC13：墙后还有脚步。
## 封印台
危险正在逼近。
战斗：骷髅守卫
物件：吊灯与警钟
危机时钟：15 分钟后，出口封闭。
奖励：矿工公会的谢礼
"""
FREEFORM = '村庄的马队一夜之间失踪，守夜人请旅人沿脚印进入森林调查。'


def auth(user):
    return {'Authorization': f'Bearer {create_token(user.id, user.username)}'}


@pytest.mark.parametrize('outline', [MARKDOWN, FREEFORM], ids=['markdown', 'freeform'])
async def test_compile_publish_and_start_without_model(client, db_session, sample_user, sample_character,
                                                      tmp_path, monkeypatch, outline):
    monkeypatch.setattr(settings, 'upload_dir', str(tmp_path))
    parse_model = AsyncMock(side_effect=AssertionError('Studio must never call the document LLM'))
    monkeypatch.setattr(langgraph_client, 'parse_module', parse_model)
    monkeypatch.setattr(rag_uploader, 'upload_module_chunks', AsyncMock(return_value=1))

    def offline(*args, **kwargs):
        raise RuntimeError('No configured model')

    monkeypatch.setattr('services.llm.get_llm', offline)
    headers = auth(sample_user)
    payload = {'name': '灰灯矿井', 'outline_text': outline, 'battlefield_theme': 'mine'}
    assert (await client.post('/modules/studio/compile', json=payload)).status_code == 401
    compiled = await client.post('/modules/studio/compile', headers=headers, json=payload)
    assert compiled.status_code == 200, compiled.text
    again = await client.post('/modules/studio/compile', headers=headers, json=payload)
    assert compiled.json() == again.json()
    package = compiled.json()['module_package']
    authored = parse_authored_module(json.dumps(package, ensure_ascii=False).encode())
    scenes = authored.content.scenes
    assert 2 <= len(scenes) <= 8
    assert all(scene.passive_whispers and scene.visual for scene in scenes)
    finale = scenes[-1]
    assert finale.battlefield.theme == 'mine' and finale.battlefield.props and finale.combat_start.enemies
    assert {'drop', 'half_cover'} <= {cell.terrain for cell in finale.battlefield.cells}
    assert finale.objective.reward_ids and authored.content.gameplay_milestones
    world = authored.content.gameplay_world
    assert {fact.visibility.scope for fact in world.facts.values()} == {'party', 'dm'}
    assert len(compiled.json()['topology']['edges']) == len(scenes) - 1
    assert all(event.due_minute > 0 and not event.fired for event in world.events.values())
    if outline == MARKDOWN:
        assert scenes[0].passive_whispers[0].dc == 13
        assert scenes[0].passive_whispers[0].skill == 'perception'
        assert '矿工从未见过这些守卫' not in scenes[0].description
        assert any('矿工从未见过这些守卫' in fact.text and fact.visibility.scope == 'dm'
                   for fact in world.facts.values())
        assert next(iter(world.events.values())).due_minute == 15

    invalid = await client.post('/modules/studio/publish', headers=headers, json={
        'module_package': {**package, 'schema_version': '1'},
    })
    assert invalid.status_code == 422 and not list(tmp_path.iterdir())
    published = await client.post('/modules/studio/publish', headers=headers, json={'module_package': package})
    assert published.status_code == 200, published.text
    title = published.json()
    assert title['status'] == 'done'
    stored = await db_session.get(Module, title['id'])
    assert stored.user_id == sample_user.id and stored.file_type == 'json'
    assert parse_authored_module(Path(stored.file_path).read_bytes()) == authored
    parse_model.assert_not_called()
    rag_uploader.upload_module_chunks.assert_awaited_once()
    data = rag_uploader.upload_module_chunks.await_args.args[1]
    assert '矿工从未见过这些守卫' not in json.dumps(data, ensure_ascii=False)
    new_session = await client.post('/game/sessions', headers=headers, json={
        'module_id': stored.id, 'player_character_id': sample_character.id, 'companion_ids': [],
    })
    assert new_session.status_code == 200, new_session.text
    saved = await db_session.get(Session, new_session.json()['session_id'])
    assert read_gameplay_state(saved).world.events.keys() == world.events.keys()
    templates = saved.game_state['location_graph']['encounter_templates']
    final_template = next(row for row in templates if row['location_id'] == finale.id)
    assert final_template['authored_formation'] is True
    assert final_template['initial_enemies'] == [
        {'name': monster['name'], 'monster_id': monster['id']}
        for monster in authored.content.monsters for _ in finale.combat_start.enemies.get(monster['id'], [])
    ]

    # Enter the compiled finale without asking the player to supply a layout.
    saved.game_state = {**saved.game_state, 'location_graph': {
        **saved.game_state['location_graph'], 'current_location_id': finale.id,
    }}
    flag_modified(saved, 'game_state')
    await init_combat(session=saved, characters=[sample_character], module=stored, db=db_session,
                      initial_enemies=[])
    await db_session.commit()
    battle = await client.get(f'/game/combat/{saved.id}', headers=headers)
    assert battle.status_code == 200, battle.text
    assert battle.json()['grid_data']['_battlefield_theme'] == 'mine'
    assert [(p['kind'], p['x'], p['y']) for p in battle.json()['interactive_props']] == [
        (p.kind, p.x, p.y) for p in finale.battlefield.props
    ]


@pytest.mark.parametrize('file_type', ['txt', 'pdf', 'md'])
async def test_unconfigured_upload_gets_playable_battlefield(
        file_type, client, engine, db_session, sample_character, sample_user, tmp_path, monkeypatch):
    # Exercise the real upload, text extractor and background task. Only the
    # external document model is stubbed, with no tactical layout in its output.
    text_line = 'Goblins emerge from the dark.'
    data = text_line.encode()
    if file_type == 'pdf':
        import fitz
        with fitz.open() as doc:
            doc.new_page().insert_text((72, 72), text_line)
            data = doc.tobytes()
    elif file_type == 'md':
        data = b'## The tunnel\n\n' + data
    parse = AsyncMock(return_value=({
        'scenes': [{'id': 'tunnel', 'name': 'Tunnel', 'description': text_line}],
        'monsters': [], 'npcs': [],
    }, []))
    monkeypatch.setattr(settings, 'upload_dir', str(tmp_path))
    monkeypatch.setattr('database.AsyncSessionLocal', async_sessionmaker(engine, expire_on_commit=False))
    monkeypatch.setattr(langgraph_client, 'parse_module', parse)
    headers = auth(sample_user)
    upload = await client.post('/modules/upload', files={'file': (f'tunnel.{file_type}', data)}, headers=headers)
    assert upload.status_code == 200, upload.text
    parse.assert_awaited_once()
    assert text_line in parse.await_args.args[0]
    module = await db_session.get(Module, upload.json()['id'])
    assert module.parse_status == 'done'
    assert 'battlefield' not in module.parsed_content['scenes'][0]
    start = await client.post('/game/sessions', headers=headers, json={
        'module_id': module.id, 'player_character_id': sample_character.id, 'companion_ids': [],
    })
    assert start.status_code == 200, start.text
    session = await db_session.get(Session, start.json()['session_id'])
    await init_combat(session=session, characters=[sample_character], module=module,
                      db=db_session, initial_enemies=[{'name': 'Goblin'}])
    await db_session.commit()
    response = await client.get(f'/game/combat/{session.id}', headers=headers)
    assert response.status_code == 200, response.text
    battle = response.json()
    assert battle['grid_data'].get('_battlefield_theme', 'dungeon') == 'dungeon'
    assert [p['kind'] for p in battle['interactive_props']] == ['brazier', 'chandelier']
    spawns = {(p['x'], p['y']) for p in battle['entity_positions'].values()}
    assert all((p['x'], p['y']) not in spawns for p in battle['interactive_props'])


async def test_sqlite_compatibility_patch_preserves_an_existing_character():
    engine = create_async_engine('sqlite+aiosqlite:///:memory:')
    try:
        async with engine.begin() as conn:
            for table in ('characters', 'game_logs', 'sessions'):
                await conn.execute(text(f'CREATE TABLE {table} (id TEXT PRIMARY KEY)'))
            await conn.execute(text("INSERT INTO characters (id) VALUES ('existing')"))
            await _ensure_compat_schema(conn)
            await _ensure_compat_schema(conn)
            assert 'chronicle_legacy' in await conn.run_sync(_table_columns, 'characters')
            result = await conn.execute(text('SELECT id, chronicle_legacy FROM characters'))
            assert result.all() == [('existing', None)]
    finally:
        await engine.dispose()


def character_payload(module_id, veteran_id):
    return {
        'module_id': module_id, 'name': '下一章的游侠', 'race': 'Human', 'char_class': 'Fighter',
        'level': 1, 'ability_scores': {'str': 15, 'dex': 13, 'con': 14, 'int': 10, 'wis': 12, 'cha': 8},
        'background': 'Soldier', 'proficient_skills': ['察觉', '求生'],
        'inherit_from_character_id': veteran_id,
    }


async def test_chronicle_projection_commemoration_and_owner_only_inheritance(
    client, db_session, sample_session, sample_user, sample_character, sample_module,
):
    session, owner, hero = sample_session, sample_user, sample_character
    guest = User(id=str(uuid4()), username='chronicle-guest', password_hash='unused')
    stranger = User(id=str(uuid4()), username='chronicle-stranger', password_hash='unused')
    db_session.add_all([guest, stranger])
    await db_session.flush()
    other = Character(session_id=session.id, user_id=guest.id, is_player=True, name='另一名队员',
        race='Human', char_class='Fighter', level=1, ability_scores=hero.ability_scores,
        hp_current=10, derived={'hp_max': 10})
    db_session.add(other)
    await db_session.flush()
    session.is_multiplayer = True
    session.host_user_id = owner.id
    session.room_code = 'CHRON'
    db_session.add_all([
        SessionMember(session_id=session.id, user_id=owner.id, character_id=hero.id, role='host'),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=other.id, role='player'),
    ])
    set_character_control(session, hero, user_id=owner.id)
    set_character_control(session, other, user_id=guest.id)
    session.game_state = {**session.game_state, 'chronicle_encounters': {
        'c1': {'outcome': 'victory'}, 'c2': {'outcome': 'objective_success'}, 'c3': {'outcome': 'defeat'},
    }, 'last_encounter_result': {'combat_id': 'c1', 'outcome': 'victory', 'surrendered_names': ['盗匪', '斥候']}}
    state = read_gameplay_state(session)
    state.world.clock.elapsed_minutes = 18
    state.world.entities['room'] = WorldEntity(id='room', kind='location', name='会客厅')
    state.world.facts['secret'] = WorldFact(id='secret', subject_id='room', text='DM-ONLY-FACT',
                                           visibility={'scope': 'dm'})
    for key, scope in [('public-milestone', 'party'), ('DM-MILESTONE', 'dm')]:
        state.progression.milestones[key] = MilestoneDefinition(
            id=key, title=key, target_level=2, visibility={'scope': scope},
            requirements=[{'kind': 'fact', 'subject_id': 'secret'}],
        )
        state.progression.awards[key] = MilestoneAward(
            milestone_id=key, target_level=2, awarded_at_minute=4, character_ids=[hero.id],
            awarded_at=datetime(2026, 12, 8, 0, 0, 2, 500000).isoformat(),
        )
    write_gameplay_state(session, state)

    order = count()

    def log(content, dice, *, role='system', visibility=None):
        timestamp = datetime(2026, 12, 8) + timedelta(seconds=next(order))
        db_session.add(GameLog(session_id=session.id, role=role, content=content, created_at=timestamp,
                               log_type='skill_whisper' if role == 'whisper' else 'dice',
                               dice_result=dice, visibility=visibility))

    log('天然 20 的闪光', {'attack': {'d20': 20}, 'actor_id': hero.id})
    log('同一次攻击结算伤害', {'attack': {'d20': 20}, 'attack_already_logged': True})
    log('天然 1 的失手', {'d20': 1, 'rolls': [1, 20], 'character_id': hero.id})
    log('倒下的火盆', {'kind': 'prop', 'check': {'d20': 12, 'success': True}, 'prop_activated': True,
                     'actor_character_id': hero.id})
    log('未能操作物件', {'kind': 'prop', 'check': {'d20': 6, 'success': False}, 'prop_activated': False})
    log('两名敌人投降', {'kind': 'parley', 'success': True, 'd20': 15, 'combat_id': 'c1',
                          'surrendered_ids': ['enemy-1', 'enemy-2'], 'actor_character_id': hero.id})
    log('活捉了守卫', {'non_lethal_capture': True, 'combat_id': 'c1', 'target_id': 'enemy-3'})
    whisper = {'kind': 'passive_whisper', 'skill': 'perception', 'skill_label': '察觉',
               'passive_score': 14, 'character_id': hero.id, 'character_name': hero.name}
    log('队伍公开的低语', {**whisper, 'shared': True}, role='whisper', visibility={'scope': 'party'})
    log('OWNER-SECRET-WHISPER', {**whisper, 'shared': False}, role='whisper',
        visibility={'scope': 'private', 'visible_to_user_ids': [owner.id]})
    log('EMPTY-PRIVATE-WHISPER', {**whisper, 'shared': False, 'd20': 20}, role='whisper',
        visibility={'scope': 'private', 'visible_to_user_ids': []})
    log('DM-ONLY-LOG', {'d20': 20}, visibility={'scope': 'dm'})
    await db_session.commit()
    path = f'/game/sessions/{session.id}/chronicle'
    assert (await client.get(path, headers=auth(stranger))).status_code == 403
    owner_chronicle = await client.get(path, headers=auth(owner))
    guest_chronicle = await client.get(path, headers=auth(guest))
    assert owner_chronicle.status_code == guest_chronicle.status_code == 200
    assert 'OWNER-SECRET-WHISPER' in owner_chronicle.text and 'OWNER-SECRET-WHISPER' not in guest_chronicle.text
    for response in (owner_chronicle, guest_chronicle):
        assert all(secret not in response.text for secret in ('EMPTY-PRIVATE-WHISPER', 'DM-ONLY-LOG', 'DM-ONLY-FACT', 'DM-MILESTONE'))
        assert response.json()['stats'] == {'nat20_count': 1, 'nat1_count': 1, 'whispers_revealed': 1,
                                            'props_triggered': 1, 'enemies_subdued': 3}
        assert response.json()['header']['elapsed_minutes'] == 18
        assert response.json()['header']['combat_victories'] == 2
    assert owner_chronicle.json()['header']['total_logs'] == 9
    assert guest_chronicle.json()['header']['total_logs'] == 8
    assert [item['kind'] for item in owner_chronicle.json()['highlights']] == [
        'nat20', 'nat1', 'milestone', 'prop', 'parley', 'capture', 'whisper', 'whisper',
    ]
    by_id = {row['character_id']: row for row in owner_chronicle.json()['party_honors']}
    assert by_id[hero.id]['can_commemorate'] is True and by_id[other.id]['can_commemorate'] is False

    url = path + '/commemorate'
    denied = await client.post(url, headers=auth(guest), json={'character_id': hero.id})
    assert denied.status_code == 403
    revision = session.session_revision
    award = await client.post(url, headers=auth(owner))
    assert award.status_code == 200, award.text
    replay = await client.post(url, headers=auth(owner), json={'character_id': hero.id})
    assert replay.json() == award.json()
    await db_session.refresh(session)
    await db_session.refresh(hero)
    await db_session.refresh(other)
    assert session.session_revision == revision + 1
    entry, = hero.chronicle_legacy
    assert entry['title'] == '兵不血刃的调停官' and entry['scar'] == '逆命裂痕'
    assert 'OWNER-SECRET-WHISPER' not in json.dumps(entry)
    assert other.chronicle_legacy == []
    veterans = await client.get('/characters/veterans', headers=auth(owner))
    guest_veterans = await client.get('/characters/veterans', headers=auth(guest))
    assert [row['id'] for row in veterans.json()] == [hero.id]
    assert [row['id'] for row in guest_veterans.json()] == [other.id]
    next_module = Module(name='下一场冒险', file_path='', file_type='json', parse_status='done',
                         parsed_content=sample_module.parsed_content)
    db_session.add(next_module)
    await db_session.commit()
    assert next_module.id != session.module_id
    assert (await client.post('/characters/create', headers=auth(guest),
                              json=character_payload(next_module.id, hero.id))).status_code == 403
    inherited = await client.post('/characters/create', headers=auth(owner),
                                  json=character_payload(next_module.id, hero.id))
    assert inherited.status_code == 200, inherited.text
    assert inherited.json()['id'] != hero.id and inherited.json()['chronicle_legacy'] == [entry]

    snapshot = await client.get(f'/game/sessions/{session.id}', headers=auth(owner))
    assert snapshot.status_code == 200
    assert snapshot.json()['player']['chronicle_legacy'] == [entry]
    assert 'chronicle_commemorations' not in snapshot.json()['game_state']
    assert 'chronicle_encounters' not in snapshot.json()['game_state']
    # Simulate this entry aging out after twenty later adventures.
    recent = [{**entry, 'id': f'newer-{i}', 'session_id': f'newer-session-{i}'} for i in range(20)]
    hero.chronicle_legacy = recent
    await db_session.commit()
    await db_session.refresh(session)
    revision_before_replay = session.session_revision
    after_pruning = await client.post(url, headers=auth(owner), json={'character_id': hero.id})
    assert after_pruning.status_code == 200 and after_pruning.json() == award.json()
    await db_session.refresh(hero)
    assert hero.chronicle_legacy == recent
    await db_session.refresh(session)
    assert session.session_revision == revision_before_replay
