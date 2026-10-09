import pytest
from sqlalchemy.orm.attributes import flag_modified

from api.auth import create_token
from api.combat._shared import _build_combat_snapshot
from models import CombatState
from models import GameLog
from datetime import datetime
from unittest.mock import AsyncMock
from models import User, Character, SessionMember
from schemas.gameplay import WorldEntity, WorldFact
from services.game_combat_setup_service import build_enemy_from_module, _build_enemies_from_initial_items
from services.gameplay_domain import initialize_gameplay, write_gameplay_state

pytestmark = pytest.mark.asyncio


async def test_saved_npc_and_combat_art_respects_viewer_on_refresh(client, db_session, sample_session, sample_module, sample_character, sample_user):
    state = initialize_gameplay(sample_session, [sample_character])
    state.world.entities["guard"] = WorldEntity(id="guard", kind="npc", name="守卫")
    state.world.facts["true-form"] = WorldFact(id="true-form", subject_id="m", text="揭露真身",
        visibility={"scope": "characters", "character_ids": [sample_character.id]})
    write_gameplay_state(sample_session, state)
    sample_module.parsed_content = {**sample_module.parsed_content, "npcs": [
        {"entity_id": "guard", "name": "守卫", "visual": {"asset_id": "npc-guard-v1"},
         "secret": "绝不能出现在人物卡"}]}
    flag_modified(sample_module, "parsed_content")
    enemy = build_enemy_from_module({"id": "mimic", "name": "宝箱", "visual": {
        "asset_id": "monster-mimic-v1", "requires_fact": "true-form"}})
    sample_session.game_state = {**sample_session.game_state, "enemies": [enemy]}
    flag_modified(sample_session, "game_state")
    combat = CombatState(session_id=sample_session.id, turn_order=[], turn_states={},
                         entity_positions={}, current_turn_index=0, round_number=1)
    db_session.add(combat)
    await db_session.commit()
    headers = {"Authorization": f"Bearer {create_token(sample_user.id, sample_user.username)}"}
    for _ in range(2):
        response = await client.get(f"/game/sessions/{sample_session.id}", headers=headers)
        assert response.status_code == 200, response.text
        assert response.json()["game_state"]["npcs"][0]["portrait"]["asset_id"] == "npc-guard-v1"
        assert "绝不能出现在人物卡" not in response.text
    mine = await _build_combat_snapshot(db_session, sample_session, combat, viewer_character_id={sample_character.id})
    other = await _build_combat_snapshot(db_session, sample_session, combat, viewer_character_id={"other-character"})
    assert mine["entities"][enemy["id"]]["portrait"]["asset_id"] == "monster-mimic-v1"
    assert "portrait" not in other["entities"][enemy["id"]]
    assert "visual" not in mine["entities"][enemy["id"]]


async def test_model_cannot_inject_external_art_and_explicit_monster_id_selects_author_source(sample_module):
    sample_module.parsed_content = {**sample_module.parsed_content, "monsters": [
        {"id": "wolf", "name": "林地猎手", "visual": {"asset_id": "monster-wolf-v1"}}]}
    enemies = _build_enemies_from_initial_items([
        {"name": "模型另一个名称", "monster_id": "wolf", "visual": {"asset_id": "monster-mimic-v1"}},
        {"name": "未知", "visual": {"asset_id": "monster-mimic-v1"}},
    ], sample_module)
    assert enemies[0]["visual"]["asset_id"] == "monster-wolf-v1"
    assert "visual" not in enemies[1]


async def test_player_can_choose_npc_or_creature_without_wrong_gender_constraint(client, sample_user, sample_character):
    headers = {"Authorization": f"Bearer {create_token(sample_user.id, sample_user.username)}"}
    url = f"/characters/{sample_character.id}/appearance"
    value = {"gender": "female", "portrait": {"source": "builtin", "asset_id": "monster-wolf-v1"},
             "expected_appearance_revision": 0}
    response = await client.patch(url, headers=headers, json=value)
    assert response.status_code == 200, response.text
    assert response.json()["gender"] == "female"
    value.update(expected_appearance_revision=response.json()["appearance_revision"])
    value["portrait"]["asset_id"] = "npc-innkeeper-v1"
    assert (await client.patch(url, headers=headers, json=value)).status_code == 422


async def test_legacy_equal_timestamp_logs_stay_in_insertion_order_after_refresh(client, db_session, sample_session, sample_user):
    timestamp = datetime(2026, 3, 1, 12, 0, 0)
    for identity, role, content in [("z-player", "player", "我开门"), ("a-dm", "dm", "门缓缓打开")]:
        db_session.add(GameLog(id=identity, session_id=sample_session.id, role=role, content=content, created_at=timestamp))
        await db_session.flush()
    await db_session.commit()
    headers = {"Authorization": f"Bearer {create_token(sample_user.id, sample_user.username)}"}
    for _ in range(2):
        response = await client.get(f"/game/sessions/{sample_session.id}", headers=headers)
        assert response.status_code == 200
        rows = [row for row in response.json()["logs"] if row["id"] in ["z-player", "a-dm"]]
        assert [row["role"] for row in rows] == ["player", "dm"]


async def test_multiplayer_http_and_broadcast_keep_private_reveal_private(client, db_session, sample_session, sample_user, sample_character, monkeypatch):
    from api.combat._shared import _broadcast_combat
    from schemas.ws_events import CombatUpdate
    from services.ws_manager import ws_manager
    guest = User(id='world-guest', username='world-guest', password_hash='unused')
    scout = Character(id='world-scout', user_id=guest.id, session_id=sample_session.id, name='访客', race='Human', char_class='Wizard', is_player=True, hp_current=10, ability_scores={})
    sample_session.is_multiplayer = True
    sample_session.host_user_id = sample_user.id
    sample_session.combat_active = True
    db_session.add_all([guest, scout, SessionMember(session_id=sample_session.id,user_id=sample_user.id,character_id=sample_character.id,role='host'),SessionMember(session_id=sample_session.id,user_id=guest.id,character_id=scout.id,role='player')])
    state = initialize_gameplay(sample_session, [sample_character, scout])
    state.world.facts['reveal'] = WorldFact(id='reveal',subject_id='chest',text='真身',visibility={'scope':'characters','character_ids':[sample_character.id]})
    write_gameplay_state(sample_session,state)
    enemy = build_enemy_from_module({'id':'chest','name':'宝箱','visual':{'asset_id':'monster-mimic-v1','requires_fact':'reveal'}})
    sample_session.game_state={**sample_session.game_state,'enemies':[enemy]}
    flag_modified(sample_session,'game_state')
    combat=CombatState(session_id=sample_session.id,turn_order=[],turn_states={},entity_positions={},current_turn_index=0,round_number=1)
    db_session.add(combat)
    await db_session.commit()
    for user, visible in [(sample_user,True),(guest,False)]:
        auth={'Authorization':f'Bearer {create_token(user.id,user.username)}'}
        for path in [f'/game/combat/{sample_session.id}',f'/game/sessions/{sample_session.id}']:
            response=await client.get(path,headers=auth)
            assert response.status_code==200,response.text
            assert ('monster-mimic-v1' in response.text) is visible
            assert 'requires_fact' not in response.text
            assert 'source_monster_id' not in response.text
    send=AsyncMock()
    monkeypatch.setattr(ws_manager,'online_users',AsyncMock(return_value=[sample_user.id,guest.id]))
    monkeypatch.setattr(ws_manager,'send_to_user',send)
    await _broadcast_combat(sample_session,combat,CombatUpdate(combat_over=False),db_session)
    assert send.await_count==2
    for call in send.call_args_list:
        entity=call.args[2]['combat']['entities'][enemy['id']]
        assert ('portrait' in entity) is (call.args[1]==sample_user.id)
        assert 'visual' not in entity
