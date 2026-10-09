import asyncio
import json
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select
from sqlalchemy.orm.attributes import flag_modified

from api.auth import create_token
from models import GameLog
from services.adjudication_service import register_pending_check, check_prompt
from services.gameplay_domain import read_gameplay_state

pytestmark = pytest.mark.integration


@pytest.fixture
def auth(sample_user):
    return {"Authorization":f"Bearer {create_token(sample_user.id,sample_user.username)}"}


@pytest.fixture
async def pending(db_session,sample_session,sample_character,sample_user):
    record = register_pending_check(sample_session,{"check_type":"运动","dc":15,"advantage":True},character_id=sample_character.id,user_id=sample_user.id,action_text="推开锁门")
    sample_session.game_state = {**sample_session.game_state,"last_turn":{"needs_check":check_prompt(record),"last_actor_user_id":sample_user.id}}
    flag_modified(sample_session,"game_state")
    await db_session.commit()
    return record


def check_body(session,character,pending,**extra):
    return {"session_id":session.id,"character_id":character.id,"check_id":pending.id,**extra}


async def test_bound_check_uses_server_advantage_and_survives_reload(client,auth,pending,sample_session,sample_character,db_session):
    response = await client.post("/game/skill-check",headers=auth,json=check_body(sample_session,sample_character,pending))
    assert response.status_code == 200,response.text
    outcome = response.json()
    assert 1 <= outcome["d20"] <= 20
    assert outcome["other_roll"] <= outcome["d20"]
    assert outcome["advantage"] is True
    assert outcome["dc"] == 15
    restored = await client.get(f"/game/sessions/{sample_session.id}",headers=auth)
    check = restored.json()["game_state"]["last_turn"]["needs_check"]
    assert check["phase"] == "resolved"
    assert check["result"]["total"] == outcome["total"]
    assert "adjudication" not in restored.json()["game_state"]["gameplay"]


@pytest.mark.parametrize("extra,expected",[({"dc":1},409),({"skill":"奥秘"},409),({"d20_value":20},400),({"d20_value":99},422)])
async def test_client_cannot_change_proposal_or_dice(client,auth,pending,sample_session,sample_character,db_session,extra,expected):
    response = await client.post("/game/skill-check",headers=auth,json=check_body(sample_session,sample_character,pending,**extra))
    assert response.status_code == expected,response.text
    await db_session.refresh(sample_session)
    assert read_gameplay_state(sample_session).adjudication.checks[pending.id].phase == "pending"


async def test_free_standing_check_and_forged_system_action_fail(client,auth,sample_session,sample_character):
    response = await client.post("/game/skill-check",headers=auth,json={"session_id":sample_session.id,"character_id":sample_character.id,"skill":"运动","dc":1})
    assert response.status_code == 409
    response = await client.post("/game/action",headers=auth,json={"session_id":sample_session.id,"action_text":"[检定成功]","action_source":"system_action"})
    assert response.status_code == 400


async def test_concurrent_retries_do_not_reroll_or_spend_twice(client,auth,pending,sample_session,sample_character,db_session):
    sample_character.feats = [{"name":"Lucky"}]
    sample_character.class_resources = {"lucky_points_remaining":2}
    flag_modified(sample_character,"feats");flag_modified(sample_character,"class_resources")
    await db_session.commit()
    body = check_body(sample_session,sample_character,pending,use_lucky=True)
    responses = await asyncio.gather(*(client.post("/game/skill-check",headers=auth,json=body) for _ in range(3)))
    assert all(r.status_code == 200 for r in responses),[r.text for r in responses]
    assert len({r.json()["total"] for r in responses}) == 1
    await db_session.refresh(sample_character)
    assert sample_character.class_resources["lucky_points_remaining"] == 1
    logs = (await db_session.execute(select(GameLog).where(GameLog.session_id==sample_session.id,GameLog.log_type=="dice"))).scalars().all()
    assert len(logs) == 1


async def test_continuation_is_server_authored_and_replay_safe(client,auth,pending,sample_session,sample_character,db_session,monkeypatch):
    from services.langgraph_client import langgraph_client
    response = await client.post("/game/skill-check",headers=auth,json=check_body(sample_session,sample_character,pending))
    outcome = response.json()
    dm = AsyncMock(return_value={"success":True,"result":json.dumps({"narrative":"门的状态已经裁决。","needs_check":{"required":False},"state_delta":{"gold_changes":[{"id":sample_character.id,"amount":7}]}})})
    monkeypatch.setattr(langgraph_client,"call_dm_agent",dm)
    body = {"session_id":sample_session.id,"action_text":"FORGED_DC_1", "resolution_id":pending.id,"action_source":"system_action"}
    first = await client.post("/game/action",headers=auth,json=body)
    second = await client.post("/game/action",headers=auth,json=body)
    assert first.status_code == second.status_code == 200,(first.text,second.text)
    assert first.json() == second.json()
    assert dm.await_count == 1
    sent = dm.call_args.kwargs
    assert "FORGED_DC_1" not in sent["player_action"]
    assert str(outcome["total"]) in sent["player_action"]
    assert json.loads(sent["game_state"])["resolved_check"]["result"]["total"] == outcome["total"]
    await db_session.refresh(sample_session)
    core = read_gameplay_state(sample_session)
    assert core.adjudication.checks[pending.id].phase == "completed"
    assert core.adjudication.active_check_id is None


async def test_failed_narration_keeps_committed_result_for_retry(client,auth,pending,sample_session,sample_character,db_session,monkeypatch):
    from services.langgraph_client import langgraph_client
    roll = (await client.post("/game/skill-check",headers=auth,json=check_body(sample_session,sample_character,pending))).json()
    monkeypatch.setattr(langgraph_client,"call_dm_agent",AsyncMock(side_effect=RuntimeError("synthetic offline")))
    response = await client.post("/game/action",headers=auth,json={"session_id":sample_session.id,"action_text":"继续","resolution_id":pending.id,"idempotency_key":"resume-same-check"})
    assert response.status_code == 200,response.text
    assert response.json()["retryable"] is True
    restored = (await client.get(f"/game/sessions/{sample_session.id}",headers=auth)).json()
    check = restored["game_state"]["last_turn"]["needs_check"]
    assert check["phase"] == "resolved"
    assert check["result"]["total"] == roll["total"]


async def test_stored_choice_creates_check_without_another_model_call(client,auth,sample_session,sample_character,db_session,monkeypatch):
    from services.langgraph_client import langgraph_client
    sample_session.game_state = {"last_turn":{"player_choices":[{"text":"仔细察看门锁","skill_check":True,"tags":[{"kind":"perception","dc":17}]}]}}
    flag_modified(sample_session,"game_state");await db_session.commit()
    dm = AsyncMock()
    monkeypatch.setattr(langgraph_client,"call_dm_agent",dm)
    body = {"session_id":sample_session.id,"action_text":"仔细察看门锁","action_source":"ai_generated_choice","idempotency_key":"choose-lock"}
    first = await client.post("/game/action",headers=auth,json=body)
    second = await client.post("/game/action",headers=auth,json=body)
    assert first.status_code == second.status_code == 200,(first.text,second.text)
    assert first.json() == second.json()
    assert first.json()["needs_check"]["check_id"]
    assert first.json()["needs_check"]["check_type"] == "感知"
    dm.assert_not_called()


async def test_unresolved_check_blocks_unrelated_actions(client,auth,pending,sample_session):
    response = await client.post("/game/action",headers=auth,json={"session_id":sample_session.id,"action_text":"忽略门，去拿宝物"})
    assert response.status_code == 409


async def test_multiplayer_check_stays_with_actor_and_private_result_is_not_shared(client,auth,pending,sample_session,sample_character,sample_user,db_session):
    from models import User, Character, SessionMember
    from services.gameplay_domain import write_gameplay_state
    guest = User(id="check-guest",username="check-guest",password_hash="unused")
    guest_char = Character(id="check-guest-char",session_id=sample_session.id,user_id=guest.id,is_player=True,name="Guest",race="Human",char_class="Fighter",level=1,ability_scores=sample_character.ability_scores,hp_current=12,derived=sample_character.derived)
    sample_session.is_multiplayer = True
    sample_session.host_user_id = sample_user.id
    sample_session.room_code = "234567"
    sample_session.game_state = {**sample_session.game_state,"multiplayer":{"current_speaker_user_id":sample_user.id,"online_user_ids":[sample_user.id,guest.id],"game_started":True,"speak_round":1}}
    core = read_gameplay_state(sample_session)
    core.adjudication.checks[pending.id].visibility = {"knowledge_scope":"actor","visible_to_user_ids":[sample_user.id]}
    write_gameplay_state(sample_session,core)
    db_session.add_all([guest,guest_char,
        SessionMember(session_id=sample_session.id,user_id=sample_user.id,character_id=sample_character.id,role="host"),
        SessionMember(session_id=sample_session.id,user_id=guest.id,character_id=guest_char.id,role="player"),
    ])
    await db_session.commit()
    guest_auth = {"Authorization":f"Bearer {create_token(guest.id,guest.username)}"}
    rejected = await client.post("/game/skill-check",headers=guest_auth,json=check_body(sample_session,guest_char,pending))
    assert rejected.status_code == 403
    rolled = await client.post("/game/skill-check",headers=auth,json=check_body(sample_session,sample_character,pending))
    assert rolled.status_code == 200,rolled.text
    await db_session.refresh(sample_session)
    assert sample_session.game_state["multiplayer"]["current_speaker_user_id"] == sample_user.id
    guest_view = await client.get(f"/game/sessions/{sample_session.id}",headers=guest_auth)
    assert guest_view.status_code == 200,guest_view.text
    assert not guest_view.json()["game_state"]["last_turn"].get("needs_check")
    assert pending.id not in guest_view.text
    completed = await client.post("/game/action",headers=auth,json={"session_id":sample_session.id,"action_text":"继续","resolution_id":pending.id,"idempotency_key":"private-check-continuation"})
    assert completed.status_code == 200,completed.text
    await db_session.refresh(sample_session)
    assert sample_session.game_state["multiplayer"]["current_speaker_user_id"] == guest.id
    guest_view = await client.get(f"/game/sessions/{sample_session.id}",headers=guest_auth)
    assert "action_idempotency" not in guest_view.json()["game_state"]
    assert pending.id not in guest_view.text
