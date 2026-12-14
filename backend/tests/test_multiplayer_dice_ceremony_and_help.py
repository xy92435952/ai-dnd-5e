import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select
from sqlalchemy.orm.attributes import flag_modified

from api.auth import create_token
from models import GameLog, SessionMember, User
from services.adjudication_service import check_prompt, continuation_text, register_pending_check
from services.gameplay_domain import read_gameplay_state
from services.langgraph_client import langgraph_client
from services.multiplayer_dice_ceremony_service import can_user_observe_check
from services.room_group_service import ensure_multiplayer_state
from services.ws_manager import ws_manager
from tests.integration.test_passive_whispers_api import room  # noqa: F401

pytestmark = pytest.mark.integration
REASON = "我用肩膀抵住门轴"


def auth(user):
    return {"Authorization": f"Bearer {create_token(user.id, user.username)}"}


@pytest.fixture
def messages(monkeypatch):
    send, broadcast = AsyncMock(), AsyncMock()
    monkeypatch.setattr(ws_manager, "send_to_user", send)
    monkeypatch.setattr(ws_manager, "broadcast", broadcast)
    return send, broadcast


async def prepare(db, room, visibility=None, *, disadvantage=False, split=False):
    session, host, actor, guest, _ = room
    await ensure_multiplayer_state(db, session.id)
    groups = [{"id": "dock", "name": "码头", "member_user_ids": [host.id] if split else [host.id, guest.id]}]
    if split:
        groups.append({"id": "yard", "name": "广场", "member_user_ids": [guest.id]})
    record = register_pending_check(
        session, {"check_type": "运动", "dc": 14, "disadvantage": disadvantage},
        character_id=actor.id, user_id=host.id, action_text="推开石门", visibility=visibility,
    )
    session.game_state = {
        **session.game_state,
        "multiplayer": {**session.game_state["multiplayer"], "party_groups": groups, "active_group_id": "dock"},
        "last_turn": {"needs_check": check_prompt(record), "last_actor_user_id": host.id},
    }
    flag_modified(session, "game_state")
    await db.commit()
    return f"/game/sessions/{session.id}/checks/{record.id}", record.id


async def roll(client, room, check_id):
    session, host, actor, *_ = room
    response = await client.post("/game/skill-check", headers=auth(host), json={
        "session_id": session.id, "character_id": actor.id, "check_id": check_id,
    })
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize("scope,disadvantage", [("party", False), ("group", True)])
async def test_help_and_celebration(client, db_session, room, messages, scope, disadvantage):
    session, host, actor, guest, helper = room
    send, _ = messages
    visibility = {"scope": scope, "group_id": "dock"} if scope == "group" else {"scope": scope}
    path, check_id = await prepare(db_session, room, visibility, disadvantage=disadvantage)
    revision, combat = session.session_revision, session.combat_revision
    response = await client.post(path + "/help", headers=auth(guest), json={"reason": "  " + REASON + "  "})
    assert response.status_code == 200, response.text
    snapshot = response.json()
    assert snapshot["advantage"] is not disadvantage and not snapshot["disadvantage"]
    assert snapshot["help_assist"] == {
        "helper_user_id": guest.id, "helper_character_id": helper.id, "helper_character_name": helper.name,
        "reason": REASON, "applied_effect": "canceled_disadvantage" if disadvantage else "granted_advantage",
    }
    await db_session.refresh(session)
    assert session.session_revision == revision + 1 and session.combat_revision == combat
    assert {c.args[1] for c in send.await_args_list if c.args[2].type == "check_pending_ceremony"} == {host.id, guest.id}
    for user in (host, guest):
        data = (await client.get(f"/game/sessions/{session.id}", headers=auth(user))).json()
        turn = data["game_state"]["last_turn"]
        assert bool(turn.get("needs_check")) is (user == host)
        if user == host:
            assert turn["needs_check"]["help_assist"]["reason"] == REASON
        assert data["game_state"]["table_check_ceremony"] == snapshot
    assert (await client.post(path + "/help", headers=auth(guest), json={"reason": REASON})).status_code == 409
    result = await roll(client, room, check_id)
    assert (result["other_roll"] is None) is disadvantage
    assert result["help_assist"] == snapshot["help_assist"]
    await db_session.refresh(session)
    record = read_gameplay_state(session).adjudication.checks[check_id]
    assert REASON in continuation_text(record) and helper.name in continuation_text(record)
    assert (await roll(client, room, check_id))["replayed"]
    events = [c.args[2] for c in send.await_args_list if c.args[2].type == "dice_roll_ceremony"]
    assert len(events) == 2
    assert all((e.check_id, e.d20, e.other_roll, e.total, e.success) == (
        check_id, result["d20"], result["other_roll"], result["total"], result["success"]) for e in events)
    assert (await client.post(path + "/help", headers=auth(guest), json={"reason": REASON})).status_code == 409
    before = session.session_revision
    for user, emote in [(host, "gasp"), (guest, "skull"), (guest, "nat_fire")]:
        reaction = await client.post(path + "/react", headers=auth(user), json={"emote": emote})
        assert reaction.status_code == 200, reaction.text
    await db_session.refresh(session)
    assert before == session.session_revision and combat == session.combat_revision
    assert len([c for c in send.await_args_list if c.args[2].type == "dice_reaction_updated"]) == 6
    data = (await client.get(f"/game/sessions/{session.id}", headers=auth(guest))).json()
    saved = data["game_state"]["table_check_ceremony"]
    assert saved["result"]["d20"] == result["d20"] and saved["phase"] == "resolved"
    assert [r["emote"] for r in saved["reactions"]] == ["gasp", "nat_fire"]
    assert any(entry["log_type"] == "dice" and entry["dice_result"]["check_id"] == check_id for entry in data["logs"])
    assert any(REASON in entry["content"] for entry in data["logs"])


@pytest.mark.parametrize("group_key", ["group_id", "actor_group_id", "focus_group_id"])
async def test_subgroup_excludes_third_member_across_channels(client, db_session, room, messages, group_key):
    session, host, _, guest, _ = room
    watcher = User(id="outside", username="outside", password_hash="unused")
    db_session.add(watcher)
    await db_session.flush()
    db_session.add(SessionMember(session_id=session.id, user_id=watcher.id, role="player"))
    await db_session.commit()
    path, check_id = await prepare(db_session, room, {
        "scope": "group", group_key: "dock", "visible_to_user_ids": [host.id, guest.id, watcher.id],
    })
    send, broadcast = messages
    assert (await client.post(path + "/help", headers=auth(guest), json={"reason": REASON})).status_code == 200
    hidden = await client.get(f"/game/sessions/{session.id}", headers=auth(watcher))
    assert hidden.status_code == 200 and check_id not in hidden.text and REASON not in hidden.text
    await roll(client, room, check_id)
    for user, status in ((guest, 200), (watcher, 404)):
        assert (await client.post(path + "/react", headers=auth(user), json={"emote": "gasp"})).status_code == status
    hidden = await client.get(f"/game/sessions/{session.id}", headers=auth(watcher))
    assert hidden.status_code == 200 and check_id not in hidden.text and REASON not in hidden.text
    for event in ["check_pending_ceremony", "dice_roll_ceremony", "dice_reaction_updated"]:
        assert {c.args[1] for c in send.await_args_list if c.args[2].type == event} == {host.id, guest.id}
    assert not any(check_id in str(c.args) for c in broadcast.await_args_list)


@pytest.mark.parametrize("visibility", [
    {"knowledge_scope": "actor"}, {"scope": "dm"}, {"scope": "private"},
    {"scope": "party", "visible_to_user_ids": []}, {"scope": "group", "focus_group_id": "dock"},
])
async def test_hidden_check_is_indistinguishable(client, db_session, room, messages, visibility):
    session, host, _, guest, _ = room
    send, broadcast = messages
    path, check_id = await prepare(db_session, room, visibility, split=True)
    for endpoint, payload in [("/help", {"reason": REASON}), ("/react", {"emote": "gasp"})]:
        for url in (path, path.replace(check_id, "missing")):
            assert (await client.post(url + endpoint, headers=auth(guest), json=payload)).status_code == 404
    await roll(client, room, check_id)
    data = await client.get(f"/game/sessions/{session.id}", headers=auth(guest))
    assert check_id not in data.text and "推开石门" not in data.text
    assert (await client.post(path + "/react", headers=auth(host), json={"emote": "applause"})).status_code == 200
    assert all(c.args[1] == host.id for c in send.await_args_list)
    assert all(check_id not in str(c.args) for c in broadcast.await_args_list)
    log = (await db_session.scalars(select(GameLog).where(GameLog.log_type == "dice"))).one()
    assert log.visibility["visible_to_user_ids"] == [host.id]


@pytest.mark.parametrize("condition", ["unconscious", "失能", "paralyzed", "震慑", "石化", "dead", "0hp",
                                       "banished", "elsewhere", "plane", "split"])
async def test_ineligible_helper(client, db_session, room, condition):
    _, _, _, guest, helper = room
    if condition == "0hp":
        helper.hp_current = 0
    elif condition == "banished":
        helper.class_resources = {"banishment": {"status": "active"}}
    elif condition == "elsewhere":
        helper.class_resources = {"current_location_id": "other-room"}
    elif condition == "plane":
        helper.class_resources = {"current_plane": "astral"}
    else:
        helper.conditions = [] if condition == "split" else [condition]
    path, _ = await prepare(db_session, room, split=condition == "split")
    res = await client.post(path + "/help", headers=auth(guest), json={"reason": REASON, "helper_character_id": helper.id})
    assert res.status_code == 409, res.text


async def test_simultaneous_help_only_claims_one_slot(client, db_session, room):
    session, _, _, guest, _ = room
    path, _ = await prepare(db_session, room)
    before = session.session_revision
    responses = await asyncio.gather(*(
        client.post(path + "/help", headers=auth(guest), json={"reason": text})
        for text in [REASON, "我递上一根撬棍"]
    ))
    assert sorted(r.status_code for r in responses) == [200, 409]
    await db_session.refresh(session)
    assert session.session_revision == before + 1
    logs = await db_session.scalars(select(GameLog).where(GameLog.session_id == session.id))
    assert sum("上前协助" in entry.content for entry in logs) == 1


async def test_no_help_in_combat_or_solo(client, db_session, room):
    session, host, _, guest, _ = room
    path, _ = await prepare(db_session, room)
    session.combat_active = True
    await db_session.commit()
    assert (await client.post(path + "/help", headers=auth(guest), json={"reason": REASON})).status_code == 409
    session.combat_active = False
    session.is_multiplayer = False
    await db_session.commit()
    assert (await client.post(path + "/help", headers=auth(host), json={"reason": REASON})).status_code == 409
    view = await client.get(f"/game/sessions/{session.id}", headers=auth(host))
    assert view.status_code == 200 and "table_check_ceremony" not in view.json()["game_state"]


async def test_reject_self_forgery_and_late_help(client, db_session, room):
    session, host, actor, guest, _ = room
    path, check_id = await prepare(db_session, room)
    for user, fields, status in [
        (host, {}, 409), (guest, {"helper_character_id": actor.id}, 403),
        (guest, {"reason": "  "}, 422), (guest, {"advantage": True}, 422),
    ]:
        res = await client.post(path + "/help", headers=auth(user), json={"reason": REASON, **fields})
        assert res.status_code == status
    assert (await client.post(path + "/react", headers=auth(guest), json={"emote": "gasp"})).status_code == 409
    await roll(client, room, check_id)
    assert (await client.post(path + "/help", headers=auth(guest), json={"reason": REASON})).status_code == 409
    assert not read_gameplay_state(session).adjudication.checks[check_id].help_assist


@pytest.mark.parametrize("url", ["/game/action", "/game/action/stream"])
async def test_new_shared_check_notifies_once(client, db_session, room, messages, monkeypatch, url):
    session, host, actor, guest, _ = room
    send, _ = messages
    await ensure_multiplayer_state(db_session, session.id)
    response = {"action_type": "skill_check", "narrative": "门闩锈住了。",
                "needs_check": {"required": True, "check_type": "运动", "dc": 15}, "state_delta": {}}
    monkeypatch.setattr(langgraph_client, "call_dm_agent",
                        AsyncMock(return_value={"success": True, "result": json.dumps(response)}))
    body = {"session_id": session.id, "character_id": actor.id, "action_text": "推门", "idempotency_key": "table-test"}
    for _ in range(2):
        res = await client.post(url, headers=auth(host), json=body)
        assert res.status_code == 200, res.text
    events = [c.args for c in send.await_args_list if c.args[2].type == "check_pending_ceremony"]
    assert sorted(uid for _, uid, _ in events) == sorted([host.id, guest.id])
    assert all(e.actor_name == actor.name and e.check_type == "运动" and e.dc == 15 for _, _, e in events)


@pytest.mark.parametrize("url,fail", [("/game/action", False), ("/game/action/stream", False), ("/game/action/stream", True)])
async def test_react_during_narration_is_durable_and_not_queued(client, db_session, room, messages, monkeypatch, url, fail):
    session, host, _, guest, _ = room
    path, check_id = await prepare(db_session, room)
    await roll(client, room, check_id)
    started, finish = asyncio.Event(), asyncio.Event()

    async def agent(**kwargs):
        started.set()
        await finish.wait()
        if fail:
            return {"success": False, "error": "test"}
        return {"success": True, "result": json.dumps({"action_type": "exploration", "narrative": "门边响起一声闷响。",
                "needs_check": {"required": False}, "state_delta": {}})}

    monkeypatch.setattr(langgraph_client, "call_dm_agent", agent)
    cmd = {"session_id": session.id, "action_text": "继续", "resolution_id": check_id, "idempotency_key": "after-roll"}
    task = asyncio.create_task(client.post(url, headers=auth(host), json=cmd))
    try:
        await asyncio.wait_for(started.wait(), 5)
        for emote in ("gasp", "applause"):
            res = await asyncio.wait_for(client.post(path + "/react", headers=auth(guest), json={"emote": emote}), 3)
            assert res.status_code == 200, res.text
        assert not task.done()
        data = (await client.get(f"/game/sessions/{session.id}", headers=auth(guest))).json()
        assert data["game_state"]["table_check_ceremony"]["reactions"][0]["emote"] == "applause"
    finally:
        finish.set()
        response = await task
    assert response.status_code == 200, response.text
    await db_session.refresh(session)
    record = read_gameplay_state(session).adjudication.checks[check_id]
    assert record.phase == ("resolved" if fail else "completed")
    assert record.reaction_version == 2
    assert [r.emote for r in record.reactions] == ["applause"]


@pytest.mark.parametrize("url", ["/game/action", "/game/action/stream"])
async def test_private_check_does_not_leak_into_thinking_or_continuation(client, db_session, room, messages, monkeypatch, url):
    session, host, _, guest, _ = room
    _, check_id = await prepare(db_session, room, {"knowledge_scope": "actor"})
    await roll(client, room, check_id)
    send, broadcast = messages
    async def agent(**kwargs):
        return {"success": True, "result": json.dumps({"action_type": "exploration", "narrative": "私密门闩回响",
                "player_choices": ["寻找秘密铜钥匙"],
                "needs_check": {"required": False}, "state_delta": {}})}
    monkeypatch.setattr(langgraph_client, "call_dm_agent", agent)
    response = await client.post(url, headers=auth(host), json={
        "session_id": session.id, "action_text": "继续", "resolution_id": check_id, "idempotency_key": "private-roll",
    })
    assert response.status_code == 200, response.text
    assert "私密门闩回响" in response.text
    other = await client.get(f"/game/sessions/{session.id}", headers=auth(guest))
    outputs = [other.text, *[str(c.args) for c in send.await_args_list if c.args[1] == guest.id],
               *[str(c.args) for c in broadcast.await_args_list]]
    for secret in (check_id, "推开石门", "私密门闩回响", "寻找秘密铜钥匙", "已结算检定"):
        assert not any(secret in output for output in outputs)


async def test_both_connected_clients_receive_same_wire_roll(client, db_session, room, monkeypatch):
    from tests.integration.test_multiplayer_ws_realtime import QueueWebSocket

    session, host, actor, guest, _ = room
    await ensure_multiplayer_state(db_session, session.id)
    proposal = {"action_type": "skill_check", "narrative": "门闩锈住了。",
                "needs_check": {"required": True, "check_type": "运动", "dc": 15}, "state_delta": {}}
    monkeypatch.setattr(langgraph_client, "call_dm_agent",
                        AsyncMock(return_value={"success": True, "result": json.dumps(proposal)}))
    sockets = [QueueWebSocket(), QueueWebSocket()]
    try:
        for user, socket in zip((host, guest), sockets):
            await ws_manager.connect(session.id, user.id, socket)
        res = await client.post("/game/action", headers=auth(host), json={
            "session_id": session.id, "character_id": actor.id, "action_text": "推门", "idempotency_key": "wire",
        })
        check_id = res.json()["needs_check"]["check_id"]
        path = f"/game/sessions/{session.id}/checks/{check_id}"
        assert (await client.post(path + "/help", headers=auth(guest), json={"reason": REASON})).status_code == 200
        result = await roll(client, room, check_id)
        assert (await client.post(path + "/react", headers=auth(guest), json={"emote": "gasp"})).status_code == 200
        for socket in sockets:
            received = [e for e in socket.sent if e.get("check_id") == check_id]
            assert [e["type"] for e in received] == [
                "check_pending_ceremony", "check_pending_ceremony", "dice_roll_ceremony", "dice_reaction_updated",
            ]
            first, helped, dice, reaction = received
            assert first["session_revision"] + 1 == helped["session_revision"] == dice["session_revision"] - 1
            assert dice["help_assist"]["reason"] == REASON
            assert [dice[k] for k in ("d20", "other_roll", "total")] == [result["d20"], result["other_roll"], result["total"]]
            assert reaction.get("session_revision") is None and reaction["reactions"][0]["emote"] == "gasp"
    finally:
        for socket in sockets:
            await ws_manager.disconnect(socket)


def test_audience_intersects_group_and_recipient_lists():
    session = SimpleNamespace(is_multiplayer=True, user_id="a", game_state={"multiplayer": {
        "party_groups": [{"id": "team", "member_user_ids": ["a", "b"]}]}})
    record = SimpleNamespace(actor_user_id="a", visibility={"scope": "group", "actor_group_id": "team",
                                                           "visible_to_user_ids": ["a", "c"]})
    assert not any(can_user_observe_check(session, record, u) for u in ("b", "c"))
    record.visibility = {"scope": "private", "visible_to_user_ids": ["a", "b"]}
    assert can_user_observe_check(session, record, "a") and not can_user_observe_check(session, record, "b")
    for visibility in ({}, {"scope": "public"}, {"scope": "party"}):
        record.visibility = visibility
        assert can_user_observe_check(session, record, "b")
    session.is_multiplayer = False
    assert not can_user_observe_check(session, record, "b")
