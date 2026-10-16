import asyncio
import io
import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from PIL import Image
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlalchemy.orm.attributes import flag_modified

from api.auth import create_token
from config import settings
from models import Module, ModuleArtJob, ModuleArtAsset, User, SessionMember
from schemas.gameplay import WorldEntity, WorldFact
from services.gameplay_domain import initialize_gameplay, write_gameplay_state
from services.module_art_worker import worker_step, recover_interrupted
from services.module_art_plan import plan_assets, source_hash
from services.module_image_provider import ImageProviderError

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def isolated_rag_upload(monkeypatch):
    # Artwork upload tests exercise the queue, not Chroma's embedding download.
    monkeypatch.setattr('api.modules.rag_uploader.upload_module_chunks', AsyncMock(return_value=0))
    monkeypatch.setattr('api.modules.rag_uploader.delete_module_chunks', AsyncMock(return_value=None))


@pytest.fixture
def art_enabled(monkeypatch, sample_user):
    for key, value in {'image_generation_enabled': True, 'image_generation_unlimited': False, 'image_api_key': 'fake-image-key',
                       'image_base_url': 'https://provider.invalid/v1',
                       'image_allowed_usernames': sample_user.username,
                       'image_daily_attempt_limit': 24, 'image_max_per_module': 6}.items():
        monkeypatch.setattr(settings, key, value)
    return {'Authorization': 'Bearer ' + create_token(sample_user.id, sample_user.username)}


def image_result():
    stream = io.BytesIO()
    Image.new('RGB', (128, 128), 'navy').save(stream, format='WEBP')
    return stream.getvalue(), 128, 128, 42


async def test_empty_legacy_parse_is_failed_without_image_charge(client, engine, db_session, sample_module, sample_user, art_enabled):
    sample_module.user_id, sample_module.parse_status = sample_user.id, 'done'
    sample_module.parsed_content = {}
    await db_session.commit()
    url = '/module-art/modules/' + sample_module.id
    assert (await client.post(url, headers=art_enabled, json={'max_images': 6})).status_code == 200
    generate = AsyncMock(return_value=image_result())
    assert not await worker_step(async_sessionmaker(engine, expire_on_commit=False), generate)
    result = (await client.get(url, headers=art_enabled)).json()
    assert result['status'] == 'failed' and '未识别' in result['error']
    assert result['assets'] == []
    generate.assert_not_awaited()
    assert (await client.get('/module-art/capabilities', headers=art_enabled)).json()['attempts_today'] == 0


async def test_document_parse_failure_is_persisted_and_art_queue_stops(engine, db_session, sample_module, sample_user, monkeypatch, art_enabled):
    from api.modules import _parse_module_bg
    sample_module.user_id, sample_module.parse_status = sample_user.id, 'processing'
    sample_module.parsed_content = None
    db_session.add(ModuleArtJob(module_id=sample_module.id, user_id=sample_user.id, max_images=6))
    await db_session.commit()
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr('database.AsyncSessionLocal', factory)
    monkeypatch.setattr('api.modules.extract_text', AsyncMock(return_value='A submitted module'))
    monkeypatch.setattr('api.modules.dify_client.parse_module', AsyncMock(side_effect=ValueError('模组解析失败，未能取得有效内容')))
    await _parse_module_bg(sample_module.id, 'unused.docx', 'docx')
    await db_session.refresh(sample_module)
    assert sample_module.parse_status == 'failed'
    assert '模组解析失败' in sample_module.parse_error
    generate = AsyncMock(return_value=image_result())
    assert not await worker_step(factory, generate)
    job = await db_session.get(ModuleArtJob, sample_module.id)
    assert job.status == 'failed'
    generate.assert_not_awaited()


async def test_upload_opt_in_is_persisted_and_generates_once(client, engine, db_session, sample_user, art_enabled):
    package = json.loads((Path(__file__).parents[3] / 'examples/modules/the-last-beacon.json').read_text(encoding='utf-8'))
    package['content']['scenes'][0].pop('visual', None)
    response = await client.post('/modules/upload', headers=art_enabled,
        data={'generate_art': 'true'}, files={'file': ('beacon.json', json.dumps(package).encode(), 'application/json')})
    assert response.status_code == 200, response.text
    module_id = response.json()['id']
    before = await client.get('/module-art/modules/' + module_id, headers=art_enabled)
    assert before.json()['status'] == 'waiting'
    factory = async_sessionmaker(engine, expire_on_commit=False)
    generate = AsyncMock(return_value=image_result())
    assert await worker_step(factory, generate)
    assert not await worker_step(factory, generate)
    generate.assert_awaited_once()
    result = (await client.get('/module-art/modules/' + module_id, headers=art_enabled)).json()
    assert result['status'] == 'complete'
    ready = [a for a in result['assets'] if a['status'] == 'ready']
    assert len(ready) == 1
    assert 'prompt' not in str(result) and 'fake-image-key' not in str(result)
    assert (await client.get('/module-art/assets/' + ready[0]['id'], headers=art_enabled)).headers['content-type'] == 'image/webp'
    repeat = await client.post('/module-art/modules/' + module_id, headers=art_enabled, json={'max_images': 6})
    assert repeat.json()['status'] == 'complete'
    assert not await worker_step(factory, generate)


async def test_opt_out_and_unauthorized_do_not_queue(client, db_session, sample_user, art_enabled, monkeypatch):
    monkeypatch.setattr('api.modules._parse_module_bg', AsyncMock())
    denied = await client.post('/modules/upload', headers=art_enabled, data={'generate_art':'false'},
        files={'file':('plain.txt', b'A quiet room.', 'text/plain')})
    assert denied.status_code == 200
    assert not (await db_session.scalars(select(ModuleArtJob))).all()
    other = User(username='unapproved', password_hash='x')
    db_session.add(other)
    await db_session.commit()
    headers = {'Authorization':'Bearer ' + create_token(other.id, other.username)}
    assert not (await client.get('/module-art/capabilities', headers=headers)).json()['enabled']
    denied = await client.post('/modules/upload', headers=headers, data={'generate_art':'true'},
        files={'file':('plain.txt', b'A quiet room.', 'text/plain')})
    assert denied.status_code == 403


async def test_budget_failure_retry_and_recovery(client, engine, db_session, sample_module, sample_user, art_enabled, monkeypatch):
    sample_module.user_id = sample_user.id
    sample_module.parse_status = 'done'
    sample_module.parsed_content = {'scenes':[{'name':'A','description':'Stone hall'},{'name':'B','description':'Forest'}]}
    await db_session.commit()
    url = '/module-art/modules/' + sample_module.id
    assert (await client.post(url, headers=art_enabled, json={'max_images':1})).status_code == 200
    factory = async_sessionmaker(engine, expire_on_commit=False)
    generate = AsyncMock(side_effect=ImageProviderError('temporary failure'))
    assert await worker_step(factory, generate)
    assert not await worker_step(factory, generate)
    result = (await client.get(url, headers=art_enabled)).json()
    assert sorted(a['status'] for a in result['assets']) == ['deferred','failed']
    failed = next(a for a in result['assets'] if a['status'] == 'failed')
    monkeypatch.setattr(settings,'image_daily_attempt_limit',1)
    assert (await client.post('/module-art/assets/'+failed['id']+'/retry',headers=art_enabled)).status_code == 429
    monkeypatch.setattr(settings,'image_daily_attempt_limit',24)
    assert (await client.post('/module-art/assets/'+failed['id']+'/retry',headers=art_enabled)).status_code == 200
    assert await worker_step(factory, generate)
    assert (await client.post('/module-art/assets/'+failed['id']+'/retry',headers=art_enabled)).status_code == 409
    asset = await db_session.get(ModuleArtAsset, failed['id'])
    asset.status = 'generating'
    await db_session.commit()
    await recover_interrupted(factory)
    await db_session.refresh(asset)
    assert asset.status == 'failed' and '服务曾中断' in asset.error
    assert not await worker_step(factory, generate)
    assert generate.await_count == 2


async def test_cancel_during_generation_keeps_only_inflight_result(client, engine, db_session, sample_module, sample_user, art_enabled):
    sample_module.user_id, sample_module.parse_status = sample_user.id, 'done'
    sample_module.parsed_content = {'scenes':[{'name':'A'},{'name':'B'}]}
    await db_session.commit()
    url = '/module-art/modules/'+sample_module.id
    await client.post(url,headers=art_enabled,json={'max_images':2})
    entered, release = asyncio.Event(), asyncio.Event()
    async def generate(*_):
        entered.set()
        await release.wait()
        return image_result()
    factory = async_sessionmaker(engine,expire_on_commit=False)
    task = asyncio.create_task(worker_step(factory,generate))
    await entered.wait()
    await client.post(url+'/cancel',headers=art_enabled)
    release.set()
    await task
    assert not await worker_step(factory,generate)
    result = (await client.get(url,headers=art_enabled)).json()
    assert result['status'] == 'cancelled'
    assert sorted(a['status'] for a in result['assets']) == ['cancelled','ready']


async def test_art_projection_and_bytes_hide_future_npcs_and_other_modules(client, db_session, sample_session,
        sample_character, sample_module, sample_user, art_enabled):
    sample_module.user_id = sample_user.id
    parsed = {'scenes':[{'id':'harbor','name':'Harbor'},{'id':'secret','name':'Hidden Cave'}],
              'npcs':[{'entity_id':'guard','name':'Guard'},{'entity_id':'spy','name':'Secret Spy'}]}
    sample_module.parsed_content = parsed
    sample_session.game_state = {}
    state = initialize_gameplay(sample_session,[sample_character])
    state.world.entities['guard'] = WorldEntity(id='guard',kind='npc',name='Guard')
    state.world.entities['spy'] = WorldEntity(id='spy',kind='npc',name='Secret Spy',visibility={'scope':'dm'})
    write_gameplay_state(sample_session,state)
    assets=[]
    for plan in plan_assets(parsed,6):
        asset = ModuleArtAsset(module_id=sample_module.id,user_id=sample_user.id,**{**plan,'status':'ready'},image=image_result()[0])
        db_session.add(asset); assets.append(asset)
    await db_session.commit()
    base='/module-art/sessions/'+sample_session.id
    projection=(await client.get(base,headers=art_enabled)).json()
    assert projection['scene']['location_id'] == 'harbor'
    assert set(projection['portraits']) == {'guard'}
    assert 'Secret Spy' not in str(projection) and 'Hidden Cave' not in str(projection)
    for asset in assets:
        response=await client.get('/module-art/assets/'+asset.id,params={'session_id':sample_session.id},headers=art_enabled)
        assert response.status_code == (200 if asset.target_key in ('harbor','guard') else 404)
    other=User(username='outsider',password_hash='x');db_session.add(other);await db_session.commit()
    other_headers={'Authorization':'Bearer '+create_token(other.id,other.username)}
    assert (await client.get(base,headers=other_headers)).status_code == 403
    assert (await client.get('/module-art/assets/'+assets[0].id,headers=other_headers)).status_code == 404
    parsed['scenes'][0]['description']='Changed scene, stale art must disappear'
    flag_modified(sample_module,'parsed_content');await db_session.commit()
    assert (await client.get(base,headers=art_enabled)).json()['scene'] is None


async def test_guest_access_uses_revealed_character_facts(client, db_session, sample_session, sample_character,
        sample_module, sample_user, art_enabled):
    from models import Character
    sample_module.user_id=sample_user.id
    monster={'id':'mimic','name':'Mimic','visual':{'asset_id':'monster-mimic-v1','requires_fact':'true-form'}}
    sample_module.parsed_content={'monsters':[monster]}
    guest=User(username='guest_art',password_hash='x');db_session.add(guest);await db_session.flush()
    guest_char=Character(name='Guest',session_id=sample_session.id,user_id=guest.id,race='Human',char_class='Fighter',ability_scores={},hp_current=10)
    db_session.add(guest_char);await db_session.flush()
    sample_session.is_multiplayer=True
    db_session.add_all([SessionMember(session_id=sample_session.id,user_id=sample_user.id,character_id=sample_character.id),
                       SessionMember(session_id=sample_session.id,user_id=guest.id,character_id=guest_char.id)])
    sample_session.combat_active=True
    sample_session.game_state={'enemies':[{'id':'enemy-1','source_monster_id':'mimic','visual':monster['visual']}]}
    state=initialize_gameplay(sample_session,[sample_character,guest_char])
    state.world.facts['true-form']=WorldFact(id='true-form',subject_id='enemy-1',text='Revealed',
        visibility={'scope':'characters','character_ids':[sample_character.id]})
    write_gameplay_state(sample_session,state)
    asset=ModuleArtAsset(module_id=sample_module.id,user_id=sample_user.id,kind='monster',target_key='mimic',
        name='Mimic',source_hash=source_hash(monster),status='ready',image=image_result()[0])
    db_session.add(asset);await db_session.commit()
    url='/module-art/sessions/'+sample_session.id
    assert 'enemy-1' in (await client.get(url,headers=art_enabled)).json()['portraits']
    guest_headers={'Authorization':'Bearer '+create_token(guest.id,guest.username)}
    assert not (await client.get(url,headers=guest_headers)).json()['portraits']
    assert (await client.get('/module-art/assets/'+asset.id,params={'session_id':sample_session.id},headers=guest_headers)).status_code == 404


async def test_plan_limits_reuses_and_does_not_include_secret_fields():
    parsed={'scenes':[{'name':'A','description':'Harbor','visual':{'asset_id':'harbor-v1'}},
                      {'name':'B'},{'name':'C'},{'name':'D','visual':{'asset_id':'none'}}],
            'npcs':[{'name':'Mage','appearance':'Blue cloak','secret':'SECRET-NPC'}],
            'monsters':[{'id':'m','name':'Beast','hp':999,'secret':'SECRET-MONSTER'}],
            'plot_summary':'SECRET-PLOT'}
    rows=plan_assets(parsed,3)
    assert len([a for a in rows if a['status']=='reused'])==1
    assert {a['kind'] for a in rows if a['status']=='queued'}=={'scene','npc','monster'}
    assert 'SECRET-' not in str([a['prompt'] for a in rows])


async def test_deleting_inflight_module_discards_result_but_keeps_quota(client, engine, db_session,
        sample_module, sample_user, art_enabled, monkeypatch, tmp_path):
    from models import ModuleArtAttempt
    from services.module_art_worker import daily_attempts
    sample_module.user_id, sample_module.parse_status = sample_user.id, 'done'
    sample_module.parsed_content = {'scenes': [{'name': 'Harbor'}]}
    await db_session.commit()
    module_id = sample_module.id
    await client.post('/module-art/modules/' + module_id, headers=art_enabled, json={'max_images': 1})
    entered, release = asyncio.Event(), asyncio.Event()
    async def generate(*_):
        entered.set()
        await release.wait()
        return image_result()
    factory = async_sessionmaker(engine, expire_on_commit=False)
    task = asyncio.create_task(worker_step(factory, generate))
    await entered.wait()
    assert (await client.delete('/modules/' + module_id, headers=art_enabled)).status_code == 200
    release.set()
    assert await task
    assert not (await db_session.scalars(select(ModuleArtAsset))).all()
    assert not (await db_session.scalars(select(ModuleArtJob))).all()
    assert len((await db_session.scalars(select(ModuleArtAttempt))).all()) == 1
    assert await daily_attempts(db_session, sample_user.id) == 1
    monkeypatch.setattr(settings, 'image_daily_attempt_limit', 1)
    monkeypatch.setattr(settings, 'upload_dir', str(tmp_path))
    rejected = await client.post('/modules/upload', headers=art_enabled, data={'generate_art': 'true'},
        files={'file': ('over-budget.txt', b'A quiet room.', 'text/plain')})
    assert rejected.status_code == 429
    assert not list(tmp_path.iterdir())
    assert not (await db_session.scalars(select(Module))).all()


async def test_unlimited_ignores_module_daily_and_manual_retry_caps(client, engine, db_session,
        sample_module, sample_user, art_enabled, monkeypatch):
    monkeypatch.setattr(settings, 'image_generation_unlimited', True)
    monkeypatch.setattr(settings, 'image_daily_attempt_limit', 1)
    sample_module.user_id, sample_module.parse_status = sample_user.id, 'done'
    sample_module.parsed_content = {'scenes': [{'name': f'Room {i}'} for i in range(14)]}
    await db_session.commit()
    url = '/module-art/modules/' + sample_module.id
    assert (await client.post(url, headers=art_enabled, json={})).status_code == 200
    factory = async_sessionmaker(engine, expire_on_commit=False)
    generate = AsyncMock(return_value=image_result())
    for _ in range(14):
        assert await worker_step(factory, generate)
    assert not await worker_step(factory, generate)
    result = (await client.get(url, headers=art_enabled)).json()
    assert len(result['assets']) == 14 and all(a['status'] == 'ready' for a in result['assets'])
    caps = (await client.get('/module-art/capabilities', headers=art_enabled)).json()
    assert caps['unlimited'] and caps['daily_limit'] is None and caps['max_images'] is None
    assert caps['attempts_today'] == 14
    asset = await db_session.get(ModuleArtAsset, result['assets'][0]['id'])
    asset.status, asset.attempts = 'failed', 5
    await db_session.commit()
    assert (await client.post('/module-art/assets/' + asset.id + '/retry', headers=art_enabled)).status_code == 200
    assert await worker_step(factory, generate)


async def test_resume_preserves_ready_and_inflight_images_and_requeues_only_missing(client, engine, db_session,
        sample_module, sample_user, art_enabled, monkeypatch):
    monkeypatch.setattr(settings, 'image_generation_unlimited', True)
    sample_module.user_id, sample_module.parse_status = sample_user.id, 'done'
    sample_module.parsed_content = {'scenes': [{'name': f'Room {i}'} for i in range(5)]}
    job = ModuleArtJob(module_id=sample_module.id, user_id=sample_user.id, max_images=1, status='complete')
    db_session.add(job)
    assets = []
    for index, item in enumerate(plan_assets(sample_module.parsed_content, 1)):
        item['status'] = ['ready', 'generating', 'deferred', 'cancelled', 'failed'][index]
        row = ModuleArtAsset(module_id=sample_module.id, user_id=sample_user.id, **item,
                             attempts=3 if index == 4 else 1, image=image_result()[0] if index == 0 else None)
        db_session.add(row); assets.append(row)
    await db_session.commit()
    url = '/module-art/modules/' + sample_module.id + '/resume'
    for _ in range(2):
        assert (await client.post(url, headers=art_enabled)).status_code == 200
    for row in assets:
        await db_session.refresh(row)
    assert [a.status for a in assets] == ['ready', 'generating', 'queued', 'queued', 'queued']
    assert await db_session.scalar(select(ModuleArtAsset.image).where(ModuleArtAsset.id == assets[0].id)) == image_result()[0]
    assert len((await db_session.scalars(select(ModuleArtAsset))).all()) == 5
    assert assets[-1].attempts == 3
    outsider = User(username='unlimited-outsider', password_hash='x'); db_session.add(outsider); await db_session.commit()
    headers = {'Authorization': 'Bearer ' + create_token(outsider.id, outsider.username)}
    assert (await client.post(url, headers=headers)).status_code == 403
    assert (await client.post(url)).status_code in (401, 403)


async def test_same_person_shares_successful_portrait_without_another_request(engine, db_session,
        sample_module, sample_user, art_enabled, monkeypatch):
    from services.module_visual_identity import prepare_visual_entities
    monkeypatch.setattr(settings, 'image_generation_unlimited', True)
    sample_module.user_id, sample_module.parse_status = sample_user.id, 'done'
    sample_module.parsed_content = prepare_visual_entities({'npcs': [{'name': 'Oren', 'appearance': 'Silver hair'}],
        'monsters': [{'name': 'Oren（贵族数据块）', 'appearance': 'Silver hair'},
                     {'name': 'Bandit', 'hp': 11}, {'name': 'Bandit', 'hp': 12}]})
    db_session.add(ModuleArtJob(module_id=sample_module.id, user_id=sample_user.id, max_images=0))
    await db_session.commit()
    generate = AsyncMock(return_value=image_result())
    factory = async_sessionmaker(engine, expire_on_commit=False)
    assert await worker_step(factory, generate)
    assert await worker_step(factory, generate)
    assert not await worker_step(factory, generate)
    rows = (await db_session.scalars(select(ModuleArtAsset))).all()
    assert len(rows) == 4 and all(row.status == 'ready' for row in rows)
    assert sorted(row.attempts for row in rows) == [0, 0, 1, 1]
    assert generate.await_count == 2


async def test_edit_failed_brief_is_private_optimistic_and_never_starts_generation(client, db_session, sample_module, sample_user, art_enabled):
    import hashlib
    sample_module.user_id = sample_user.id
    asset = ModuleArtAsset(id='brief-test', module_id=sample_module.id, user_id=sample_user.id,
        kind='scene', target_key='scene_0', name='灯塔', source_hash='unchanged', status='failed',
        prompt='SUBJECT_DATA={"visible_environment":"石塔"}')
    db_session.add(asset)
    await db_session.commit()
    revision = hashlib.sha256(asset.prompt.encode()).hexdigest()
    url = '/module-art/assets/brief-test/brief'
    payload = {'description':'风雨中的石塔', 'expected_revision':revision}
    other = User(id='brief-other', username='brief-other', password_hash='unused')
    db_session.add(other)
    await db_session.commit()
    other_auth = {'Authorization': 'Bearer ' + create_token(other.id, other.username)}
    assert (await client.patch(url, headers=other_auth, json=payload)).status_code == 404
    assert (await client.patch(url, headers=art_enabled, json=payload)).status_code == 200
    await db_session.refresh(asset)
    assert asset.status == 'failed' and asset.source_hash == 'unchanged'
    assert '风雨中的石塔' in asset.prompt
    assert (await client.patch(url, headers=art_enabled, json=payload)).status_code == 409
    result = (await client.get('/module-art/modules/' + sample_module.id, headers=art_enabled)).json()
    assert result['assets'][0]['art_brief'] == '风雨中的石塔'
    assert 'prompt' not in str(result)
    assert 'preflight' in result
    payload['expected_revision'] = result['assets'][0]['brief_revision']
    for status in ['queued', 'generating', 'ready', 'reused']:
        asset.status = status
        await db_session.commit()
        assert (await client.patch(url, headers=art_enabled, json=payload)).status_code == 409


async def test_preflight_distinguishes_playability_from_missing_art(client, db_session, sample_module, sample_user, art_enabled):
    sample_module.user_id = sample_user.id
    sample_module.parse_status = 'done'
    sample_module.parsed_content = {'scenes':[{'name':'开场','description':'港口'}]}
    await db_session.commit()
    result = (await client.get('/module-art/modules/' + sample_module.id, headers=art_enabled)).json()['preflight']
    assert result['playable'] and result['art_ready'] == 0
    assert any('剧透' in i['text'] for i in result['issues'])
