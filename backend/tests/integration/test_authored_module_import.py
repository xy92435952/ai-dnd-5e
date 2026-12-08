"""Exercise author import through the same authenticated routes as the UI."""
import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from api.auth import create_token
from config import settings
from models import Module, Session, User, Character
from services.gameplay_domain import read_gameplay_state
from services.langgraph_client import langgraph_client
from services.local_rag_uploader import rag_uploader

pytestmark = pytest.mark.integration
PACKAGE = Path(__file__).resolve().parents[3] / "examples/modules/the-last-beacon.json"


def auth(user):
    return {"Authorization": f"Bearer {create_token(user.id, user.username)}"}


@pytest.fixture
def upload_env(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))
    monkeypatch.setattr(rag_uploader, "upload_module_chunks", AsyncMock(return_value=1))
    parser = AsyncMock(side_effect=AssertionError("authored packages must not call the LLM parser"))
    monkeypatch.setattr(langgraph_client, "parse_module", parser)
    return tmp_path, parser


async def upload(client, user, content=None):
    return await client.post("/modules/upload", headers=auth(user), files={
        "file": ("adventure.json", content if content is not None else PACKAGE.read_bytes(), "application/json"),
    })


@pytest.mark.parametrize('invalid', [None, 'bad_level', 'used_budget', 'duplicate_origin'])
async def test_authored_monster_spell_grants_are_checked_before_import(
        client, db_session, sample_user, upload_env, invalid):
    from services.game_combat_setup_service import build_enemy_from_module

    package = json.loads(PACKAGE.read_bytes())
    monster = package['content']['monsters'][0]
    grant = {'id':'innate-disguise','spell':'Disguise Self','source':'innate','uses_per_day':1}
    monster['spellcasting_grants'] = [grant]
    if invalid == 'bad_level':
        grant['level'] = 0
    elif invalid == 'used_budget':
        grant['uses_per_day'] = 0
    elif invalid == 'duplicate_origin':
        monster['spellcasting_grants'].append(dict(grant))
    result = await upload(client,sample_user,json.dumps(package).encode())
    upload_env[1].assert_not_called()
    if invalid:
        assert result.status_code == 422
        assert list(upload_env[0].iterdir()) == []
    else:
        assert result.status_code == 200, result.text
        saved = await db_session.get(Module,result.json()['id'])
        runtime = build_enemy_from_module(saved.parsed_content['monsters'][0],authored_physical=True)
        cast, = runtime['spellcasting_grants']
        assert (cast['spell'],cast['level'],cast['uses_per_day']) == ('Disguise Self',1,1)


@pytest.mark.parametrize('invalid', [None, 'early', 'other_npc', 'missing_finish', 'duplicate_finish'])
async def test_authored_npc_rest_milestones_are_checked_at_upload(
        client, db_session, sample_user, upload_env, invalid):
    package = json.loads(PACKAGE.read_bytes())
    world = package['content']['gameplay_world']
    events = world['events']
    events['rest-start'] = {'id':'rest-start','due_minute':0,'description':'洛伊开始长休',
        'npc_long_rest':{'npc_id':'loy','phase':'start'}}
    finish = {'id':'rest-finish','due_minute':480,'description':'洛伊结束长休',
        'npc_long_rest':{'npc_id':'loy','phase':'finish','start_event_id':'rest-start'}}
    events['rest-finish'] = finish
    if invalid == 'early':
        finish['due_minute'] = 479
    elif invalid == 'other_npc':
        finish['npc_long_rest']['npc_id'] = next(
            identity for identity, row in world['entities'].items() if identity != 'loy' and row['kind'] == 'npc')
    elif invalid == 'missing_finish':
        del events['rest-finish']
    elif invalid == 'duplicate_finish':
        events['rest-duplicate'] = {**finish, 'id':'rest-duplicate'}
    result = await upload(client, sample_user, json.dumps(package).encode())
    upload_env[1].assert_not_called()
    if invalid:
        assert result.status_code == 422 and list(upload_env[0].iterdir()) == []
    else:
        assert result.status_code == 200, result.text
        imported = await db_session.get(Module, result.json()['id'])
        pair = imported.parsed_content['gameplay_world']['events']
        assert pair['rest-finish']['npc_long_rest'] == finish['npc_long_rest']


async def test_import_create_rest_and_earned_progression(client, db_session, sample_user, sample_character, upload_env, monkeypatch):
    package = json.loads(PACKAGE.read_text(encoding="utf-8"))
    package["content"]["scenes"][0]["visual"] = {"asset_id": "harbor-v1"}
    package["content"]["scenes"][1]["visual"] = {"asset_id": "cave-v1"}
    hidden_clue = {"id": "seal", "skill": "arcana", "dc": 14, "content": "A hidden glyph on the seal."}
    package["content"]["scenes"][0]["passive_whispers"] = [hidden_clue]
    imported = await upload(client, sample_user, json.dumps(package).encode())
    assert imported.status_code == 200, imported.text
    assert imported.json()["status"] == "done"
    module_id = imported.json()["id"]
    module = await db_session.get(Module, module_id)
    assert module.name == "雾港最后的灯火"
    assert module.parsed_content["gameplay_world"]["events"]["fog-arrives"]["due_minute"] == 30
    upload_env[1].assert_not_called()
    rag_uploader.upload_module_chunks.assert_awaited_once()
    assert module.parsed_content["scenes"][0]["passive_whispers"] == [hidden_clue]
    assert hidden_clue["content"] not in json.dumps(rag_uploader.upload_module_chunks.await_args.args[1])
    detail = await client.get(f"/modules/{module_id}", headers=auth(sample_user))
    assert detail.json()["level_max"] == 2
    created = await client.post("/game/sessions", headers=auth(sample_user), json={
        "module_id": module_id, "player_character_id": sample_character.id, "companion_ids": [],
    })
    assert created.status_code == 200, created.text
    sid = created.json()["session_id"]
    session = await db_session.get(Session, sid)
    state = read_gameplay_state(session)
    assert state.world.entities["beacon"].state["lit"] is False
    assert "light-the-beacon" in state.progression.milestones
    assert not state.progression.awards
    snapshot = await client.get(f"/game/sessions/{sid}", headers=auth(sample_user))
    assert "loy-intent" not in snapshot.text
    assert snapshot.json()["game_state"]["gameplay"]["world"]["events"] == {}
    assert snapshot.json()["game_state"]["location_graph"]["nodes"][0]["visual"] == {"asset_id": "harbor-v1"}
    assert "cave-v1" not in snapshot.text
    rested = await client.post(f"/game/sessions/{sid}/rest", headers=auth(sample_user), json={"request_id": "fog-rest"})
    assert rested.status_code == 200, rested.text
    assert rested.json()["interrupted"] is True
    assert rested.json()["world_time_minutes"] == 30
    again = await client.post(f"/game/sessions/{sid}/rest", headers=auth(sample_user), json={"request_id": "fog-rest"})
    assert again.json() == rested.json()
    denied = await client.post(f"/characters/{sample_character.id}/level-up", headers=auth(sample_user), json={"use_average_hp": True})
    assert denied.status_code == 409
    # This is deterministic workflow evidence, not live model acceptance.
    dm = AsyncMock(return_value={"success": True, "result": json.dumps({
        "narrative": "灯火终于亮起，船钟回应。", "needs_check": {"required": False},
        "state_delta": {"time_cost_minutes": 5, "world_changes": {"entities": [{
            "id": "beacon", "kind": "object", "name": "灯塔灯火", "location_id": "tower", "state": {"lit": True},
        }]}},
    })})
    monkeypatch.setattr(langgraph_client, "call_dm_agent", dm)
    action = await client.post("/game/action", headers=auth(sample_user), json={"session_id": sid, "action_text": "固定灯芯并点火"})
    assert action.status_code == 200, action.text
    await db_session.refresh(session)
    state = read_gameplay_state(session)
    assert state.world.clock.elapsed_minutes == 35
    assert list(state.progression.awards) == ["light-the-beacon"]
    assert state.progression.level_caps[sample_character.id] == 2


async def test_imported_world_is_used_by_room_start_and_rules_visible_before_consent(client, db_session, sample_user, sample_character, upload_env):
    package = json.loads(PACKAGE.read_text(encoding="utf-8"))
    package["content"]["scenes"][0]["visual"] = {"environment": "harbor"}
    package["content"]["scenes"][1]["visual"] = {"asset_id": "cave-v1"}
    imported = await upload(client, sample_user, json.dumps(package).encode())
    created = await client.post("/game/rooms/create", headers=auth(sample_user), json={
        "module_id": imported.json()["id"], "max_players": 2,
        "rules": {"house_rules": {"ability_check_critical_outcomes": True}},
    })
    assert created.status_code == 200, created.text
    sid = created.json()["session_id"]
    guest = User(id="beacon-guest", username="beacon-guest", password_hash="unused")
    guest_char = Character(id="beacon-guest-char", user_id=guest.id, is_player=True,
                           name="Guest", race="Human", char_class="Fighter", level=1,
                           hp_current=12, derived=sample_character.derived,
                           ability_scores=sample_character.ability_scores)
    db_session.add_all([guest, guest_char])
    await db_session.commit()
    joined = await client.post("/game/rooms/join", headers=auth(guest), json={"room_code": created.json()["room_code"]})
    assert joined.status_code == 200, joined.text
    info = await client.get(f"/game/rooms/{sid}", headers=auth(guest))
    assert info.status_code == 200, info.text
    assert info.json()["rules"]["house_rules"]["ability_check_critical_outcomes"] is True
    for user, character in ((sample_user, sample_character), (guest, guest_char)):
        for endpoint, payload in (("claim-character", {"character_id": character.id}), ("start-ready", {"ready": True})):
            response = await client.post(f"/game/rooms/{sid}/{endpoint}", headers=auth(user), json=payload)
            assert response.status_code == 200, response.text
    started = await client.post(f"/game/rooms/{sid}/start", headers=auth(sample_user))
    assert started.status_code == 200, started.text
    session = await db_session.get(Session, sid)
    await db_session.refresh(session)
    state = read_gameplay_state(session)
    assert "fog-arrives" in state.world.events
    assert "light-the-beacon" in state.progression.milestones
    assert state.rules.house_rules.ability_check_critical_outcomes
    for viewer in (sample_user, guest):
        snapshot = await client.get(f"/game/sessions/{sid}", headers=auth(viewer))
        assert snapshot.status_code == 200
        assert snapshot.json()["game_state"]["location_graph"]["nodes"][0]["visual"] == {"environment": "harbor"}
        assert "cave-v1" not in snapshot.text


@pytest.mark.parametrize('route,status', [('shore-bell','berthed'),('sheltered-cove','sheltered')])
async def test_alternative_rescue_unlocks_growth_and_single_reward_without_repairing_tower(
    client, db_session, sample_user, sample_character, upload_env, monkeypatch, route, status,
):
    imported = await upload(client, sample_user)
    assert imported.status_code == 200
    created = await client.post('/game/sessions', headers=auth(sample_user), json={
        'module_id':imported.json()['id'],'player_character_id':sample_character.id,'companion_ids':[]})
    assert created.status_code == 200
    sid = created.json()['session_id']
    assert (await client.get(f'/game/sessions/{sid}/loot',headers=auth(sample_user))).json()['items'] == []

    async def act(identity, delta):
        mock = AsyncMock(return_value={'success':True,'result':json.dumps({
            'narrative':'固定数据：执行救援阶段。','needs_check':{'required':False},'state_delta':delta})})
        monkeypatch.setattr(langgraph_client,'call_dm_agent',mock)
        payload={'session_id':sid,'action_text':identity,'idempotency_key':identity}
        response=await client.post('/game/action',headers=auth(sample_user),json=payload)
        assert response.status_code == 200,response.text
        retry=await client.post('/game/action',headers=auth(sample_user),json=payload)
        assert retry.json()==response.json()
        assert mock.await_count==1

    ferry={'id':'ferry','kind':'object','name':'返乡船','location_id':'harbor',
           'state':{'safe':False,'status':'signalling','route':route}}
    await act('signal-start',{'time_cost_minutes':2,'world_changes':{'entities':[ferry]}})
    session=await db_session.get(Session,sid)
    await db_session.refresh(session)
    assert not read_gameplay_state(session).progression.awards
    ferry['state']={**ferry['state'],'safe':True,'status':status}
    await act('rescue-confirmed',{'time_cost_minutes':5,'world_changes':{'entities':[ferry]}})
    await db_session.refresh(session)
    state=read_gameplay_state(session)
    assert state.world.entities['beacon'].state['lit'] is False
    assert list(state.progression.awards)==['bring-them-home']
    assert state.progression.level_caps[sample_character.id]==2
    assert (await client.get(f'/game/sessions/{sid}/loot',headers=auth(sample_user))).json()['items'] == []

    await act('collect-promised-pay',{'loot_discoveries':[{'loot_id':'loot_gold_0','reason':'艾拉兑现救援报酬'}]})
    await db_session.refresh(sample_character)
    before=(sample_character.equipment or {}).get('gold',0)
    claim={'character_id':sample_character.id,'loot_id':'loot_gold_0','claim_mode':'claim'}
    response=await client.post(f'/game/sessions/{sid}/loot/claim',headers=auth(sample_user),json=claim)
    assert response.status_code==200,response.text
    assert (await client.post(f'/game/sessions/{sid}/loot/claim',headers=auth(sample_user),json=claim)).status_code==409
    await db_session.refresh(sample_character)
    assert sample_character.equipment['gold']==before+20
    assert (await client.get(f'/game/sessions/{sid}/loot',headers=auth(sample_user))).json()['items'][0]['status']=='claimed'


@pytest.mark.parametrize("invalid", ["malformed", "duplicate_key", "nonfinite", "edition", "version", "extra", "key_mismatch", "duplicate_milestone", "missing_field", "spent_clock", "fired_event", "location", "private_character", "coerced_level", "visual_environment", "visual_asset", "scene_id_collision"])
async def test_invalid_package_leaves_no_file_or_record(client, db_session, sample_user, upload_env, invalid):
    raw = json.loads(PACKAGE.read_text(encoding="utf-8"))
    content = raw["content"]
    world = content["gameplay_world"]
    if invalid == "edition": raw["ruleset_id"] = "dnd5e-2024"
    if invalid == "version": raw["schema_version"] = 2
    if invalid == "extra": content["gameplay_milstone"] = []
    if invalid == "key_mismatch": world["entities"]["beacon"]["id"] = "other"
    if invalid == "duplicate_milestone": content["gameplay_milestones"] *= 2
    if invalid == "missing_field": del content["gameplay_milestones"][0]["requirements"][0]["field"]
    if invalid == "spent_clock": world["clock"] = {"elapsed_minutes": 4}
    if invalid == "fired_event": world["events"]["fog-arrives"]["fired"] = True
    if invalid == "location": world["entities"]["beacon"]["location_id"] = "missing"
    if invalid == "private_character": world["facts"]["arrival"]["visibility"] = {"scope": "characters", "character_ids": ["old-save"]}
    if invalid == "coerced_level": content["level_min"] = "1"
    if invalid == "visual_environment": content["scenes"][0]["visual"] = {"environment": "misspelled"}
    if invalid == "visual_asset": content["scenes"][0]["visual"] = {"asset_id": "https://example.invalid/art.png"}
    if invalid == "scene_id_collision":
        content["scenes"][0].pop("id", None)
        content["scenes"][1]["id"] = "scene_0"
    data = json.dumps(raw).encode()
    if invalid == "malformed": data = b"not json"
    if invalid == "duplicate_key": data = b'{"format": "a", "format": "b"}'
    if invalid == "nonfinite": data = b'{"invalid": NaN}'
    before = list((await db_session.scalars(select(Module.id))).all())
    response = await upload(client, sample_user, data)
    assert response.status_code == 422, response.text
    assert list(upload_env[0].iterdir()) == []
    assert list((await db_session.scalars(select(Module.id))).all()) == before
    upload_env[1].assert_not_called()
