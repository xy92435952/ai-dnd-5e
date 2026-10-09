"""
状态恢复 / 持久化测试 —— 验证刷新页面、WS 断线重连后玩家不丢上下文。

主要保护点：
  - player_action 后 session.game_state.last_turn 必须写库
  - GET /sessions/{id} 把 last_turn 原样回传
  - 多人模式：last_actor_user_id 字段精确反映"是谁触发的"
  - ws_manager: 同一 user 的旧连接在新连接到来时被踢
"""
import pytest

pytestmark = pytest.mark.integration


async def _auth_headers(client, sample_user):
    r = await client.post("/auth/login", json={
        "username": sample_user.username, "password": "password",
    })
    return {"Authorization": f"Bearer {r.json()['token']}"}


# ─── last_turn 持久化 ───────────────────────────────────

async def test_action_writes_last_turn_to_game_state(
    client, db_session, sample_session, sample_user,
):
    """
    一次 player_action 后，session.game_state.last_turn 应包含：
      - last_actor_user_id（触发的 user）
      - action_type
      - ts（时间戳）
      - player_choices / needs_check（可空，但 key 必在）
    """
    headers = await _auth_headers(client, sample_user)

    r = await client.post("/game/action", headers=headers, json={
        "session_id": sample_session.id,
        "action_text": "我推开门",
    })
    assert r.status_code == 200, r.text

    # 重新拉 session，验证 last_turn 被写入
    await db_session.refresh(sample_session)
    gs = sample_session.game_state or {}
    lt = gs.get("last_turn")
    assert lt is not None, "last_turn 未写入"
    assert lt["last_actor_user_id"] == sample_user.id
    assert lt["action_type"]   # 不空
    assert "ts" in lt
    # mock 的 DM 返回 player_choices=[] / needs_check={"required": False}
    # → 写入时 needs_check 应被 normalize 为 None（仅当 required=True 才保留）
    assert lt["player_choices"] == []
    assert lt["needs_check"] is None


async def test_get_session_returns_last_turn(
    client, db_session, sample_session, sample_user,
):
    """GET /sessions/{id} 应该带回 game_state.last_turn —— 这是前端刷新时唯一的恢复来源。"""
    headers = await _auth_headers(client, sample_user)

    # 先触发一次 action 把 last_turn 写库
    await client.post("/game/action", headers=headers, json={
        "session_id": sample_session.id, "action_text": "测试",
    })

    r = await client.get(f"/game/sessions/{sample_session.id}", headers=headers)
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["game_state"].get("last_turn") is not None
    assert data["game_state"]["last_turn"]["last_actor_user_id"] == sample_user.id


async def test_authoritative_snapshots_expose_revision_counters(
    client, db_session, sample_session, sample_user, sample_character,
):
    from models import CombatState, SessionMember

    sample_session.is_multiplayer = True
    sample_session.room_code = "REV001"
    sample_session.host_user_id = sample_user.id
    sample_session.combat_active = True
    db_session.add(SessionMember(
        session_id=sample_session.id,
        user_id=sample_user.id,
        character_id=sample_character.id,
        role="host",
    ))
    db_session.add(CombatState(
        session_id=sample_session.id,
        grid_data={},
        entity_positions={},
        turn_order=[],
        current_turn_index=0,
        round_number=1,
        combat_log=[],
        turn_states={},
    ))
    await db_session.commit()

    headers = await _auth_headers(client, sample_user)
    session_response = await client.get(
        f"/game/sessions/{sample_session.id}",
        headers=headers,
    )
    room_response = await client.get(
        f"/game/rooms/{sample_session.id}",
        headers=headers,
    )
    combat_response = await client.get(
        f"/game/combat/{sample_session.id}",
        headers=headers,
    )

    assert session_response.status_code == 200, session_response.text
    assert room_response.status_code == 200, room_response.text
    assert combat_response.status_code == 200, combat_response.text

    session_payload = session_response.json()
    room_payload = room_response.json()
    combat_payload = combat_response.json()
    await db_session.refresh(sample_session)
    assert session_payload["session_revision"] == sample_session.session_revision
    assert session_payload["combat_revision"] == sample_session.combat_revision
    assert room_payload["session_revision"] == sample_session.session_revision
    assert combat_payload["combat_revision"] == sample_session.combat_revision


# ─── needs_check 持久化（玩家刷新后该看到检定按钮） ──

async def test_needs_check_required_persisted_to_last_turn(
    client, db_session, sample_session, sample_user, monkeypatch,
):
    """
    DM 返回 needs_check.required=True 时，last_turn.needs_check 必须保留这个 dict
    （前端刷新后据此重新显示"投掷 d20"按钮）。
    """
    import json as _json
    import services.langgraph_client as lc

    # 临时让 mock 返回带 needs_check 的响应
    async def fake_call_dm_agent_with_check(**kwargs):
        payload = {
            "action_type": "exploration",
            "narrative":   "你需要做个隐匿检定",
            "player_choices": [],
            "companion_reactions": "",
            "state_delta": {},
            "needs_check": {"required": True, "check_type": "隐匿", "dc": 13, "context": "悄悄过去"},
            "combat_triggered": False, "combat_ended": False,
            "dice_display": [], "scene_vibe": "", "clues": [],
        }
        return {
            "result":      _json.dumps(payload, ensure_ascii=False),
            "success":     True,
            "action_type": "exploration",
            "combat_triggered": False,
        }

    monkeypatch.setattr(lc.langgraph_client, "call_dm_agent", fake_call_dm_agent_with_check)

    headers = await _auth_headers(client, sample_user)
    r = await client.post("/game/action", headers=headers, json={
        "session_id": sample_session.id, "action_text": "悄悄过去",
    })
    assert r.status_code == 200, r.text

    await db_session.refresh(sample_session)
    lt = sample_session.game_state["last_turn"]
    assert lt["needs_check"] is not None
    assert lt["needs_check"]["required"] is True
    assert lt["needs_check"]["check_type"] == "隐匿"
    assert lt["needs_check"]["dc"] == 13


# ─── flag_modified 约定 ─────────────────────────────────

async def test_action_idempotency_key_replays_cached_response_without_duplicate_mutation(
    client, db_session, sample_session, sample_user, monkeypatch,
):
    """Repeating an exploration action with the same key should not call DM or write logs twice."""
    import json as _json
    import services.langgraph_client as lc
    from models import GameLog
    from sqlalchemy import select

    call_count = 0

    async def fake_call_dm_agent_once(**kwargs):
        nonlocal call_count
        call_count += 1
        payload = {
            "action_type": "exploration",
            "narrative": "The gate opens only once.",
            "player_choices": [{"text": "Step inside"}],
            "companion_reactions": "",
            "state_delta": {},
            "needs_check": {"required": False},
            "combat_triggered": False,
            "combat_ended": False,
            "dice_display": [],
        }
        return {"result": _json.dumps(payload), "success": True}

    monkeypatch.setattr(lc.langgraph_client, "call_dm_agent", fake_call_dm_agent_once)

    headers = await _auth_headers(client, sample_user)
    payload = {
        "session_id": sample_session.id,
        "action_text": "Open the gate",
        "idempotency_key": "idem-open-gate",
    }
    before_session_revision = sample_session.session_revision
    before_combat_revision = sample_session.combat_revision

    first = await client.post("/game/action", headers=headers, json=payload)
    assert first.status_code == 200, first.text
    await db_session.refresh(sample_session)
    assert sample_session.session_revision == before_session_revision + 1
    assert sample_session.combat_revision == before_combat_revision
    committed_revisions = (
        sample_session.session_revision,
        sample_session.combat_revision,
    )

    second = await client.post("/game/action", headers=headers, json=payload)
    assert second.status_code == 200, second.text
    await db_session.refresh(sample_session)

    assert first.json() == second.json()
    assert call_count == 1
    assert (
        sample_session.session_revision,
        sample_session.combat_revision,
    ) == committed_revisions

    logs = (
        await db_session.execute(
            select(GameLog).where(
                GameLog.session_id == sample_session.id,
                GameLog.role == "player",
                GameLog.content == "Open the gate",
            )
        )
    ).scalars().all()
    assert len(logs) == 1

    await db_session.refresh(sample_session)
    records = sample_session.game_state["action_idempotency"]
    assert records["idem-open-gate"]["status"] == "completed"


async def test_action_idempotency_completion_is_written_by_exploration_commit(
    client, db_session, sample_session, sample_user, monkeypatch,
):
    """A mutating exploration action must not need a second completion commit."""
    import api.game_routes.actions as action_routes

    async def fail_late_completion(*args, **kwargs):
        raise AssertionError("exploration completion must share the business commit")

    monkeypatch.setattr(action_routes, "persist_completed_record", fail_late_completion)

    headers = await _auth_headers(client, sample_user)
    response = await client.post("/game/action", headers=headers, json={
        "session_id": sample_session.id,
        "action_text": "Open the transaction-safe gate",
        "idempotency_key": "idem-atomic-exploration",
    })

    assert response.status_code == 200, response.text
    await db_session.refresh(sample_session)
    record = sample_session.game_state["action_idempotency"]["idem-atomic-exploration"]
    assert record["status"] == "completed"
    assert record["response"] == response.json()


async def test_action_idempotency_business_commit_failure_rolls_back_completion_and_mutation(
    client, db_session, sample_session, sample_user, monkeypatch,
):
    """A failed shared commit must leave neither story state nor a completed response."""
    from models import GameLog
    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import AsyncSession

    headers = await _auth_headers(client, sample_user)
    before_revisions = (
        sample_session.session_revision,
        sample_session.combat_revision,
    )
    original_commit = AsyncSession.commit
    commit_calls = 0

    async def fail_business_commit_once(db):
        nonlocal commit_calls
        commit_calls += 1
        if commit_calls == 2:
            raise RuntimeError("simulated shared transaction failure")
        await original_commit(db)

    monkeypatch.setattr(AsyncSession, "commit", fail_business_commit_once)

    with pytest.raises(RuntimeError, match="simulated shared transaction failure"):
        await client.post("/game/action", headers=headers, json={
            "session_id": sample_session.id,
            "action_text": "Open the gate before the failed commit",
            "idempotency_key": "idem-failed-shared-commit",
        })

    await db_session.refresh(sample_session)
    assert (
        sample_session.session_revision,
        sample_session.combat_revision,
    ) == before_revisions
    records = sample_session.game_state.get("action_idempotency") or {}
    assert "idem-failed-shared-commit" not in records
    assert "last_turn" not in sample_session.game_state

    logs = (
        await db_session.execute(
            select(GameLog).where(
                GameLog.session_id == sample_session.id,
                GameLog.content == "Open the gate before the failed commit",
            )
        )
    ).scalars().all()
    assert logs == []


async def test_action_idempotency_key_rejects_different_payload(
    client, sample_session, sample_user,
):
    headers = await _auth_headers(client, sample_user)
    first = await client.post("/game/action", headers=headers, json={
        "session_id": sample_session.id,
        "action_text": "Open the gate",
        "idempotency_key": "idem-payload-mismatch",
    })
    assert first.status_code == 200, first.text

    second = await client.post("/game/action", headers=headers, json={
        "session_id": sample_session.id,
        "action_text": "Open the other gate",
        "idempotency_key": "idem-payload-mismatch",
    })
    assert second.status_code == 409
    assert "different action" in second.text


async def test_action_idempotency_key_queues_duplicate_and_replays_once(
    client, db_session, sample_session, sample_user, monkeypatch,
):
    import asyncio
    import json as _json
    import services.langgraph_client as lc

    call_started = asyncio.Event()
    release_call = asyncio.Event()
    calls = 0

    async def fake_slow_dm_agent(**kwargs):
        nonlocal calls
        calls += 1
        call_started.set()
        await asyncio.wait_for(release_call.wait(), timeout=2)
        payload = {
            "action_type": "exploration",
            "narrative": "Slow answer complete.",
            "player_choices": [],
            "companion_reactions": "",
            "state_delta": {},
            "needs_check": {"required": False},
            "combat_triggered": False,
            "combat_ended": False,
            "dice_display": [],
        }
        return {"result": _json.dumps(payload), "success": True}

    monkeypatch.setattr(lc.langgraph_client, "call_dm_agent", fake_slow_dm_agent)

    headers = await _auth_headers(client, sample_user)
    payload = {
        "session_id": sample_session.id,
        "action_text": "Wait for the slow answer",
        "idempotency_key": "idem-slow-answer",
    }
    first_task = asyncio.create_task(client.post("/game/action", headers=headers, json=payload))
    duplicate_task = None
    try:
        await asyncio.wait_for(call_started.wait(), timeout=2)
        duplicate_task = asyncio.create_task(client.post("/game/action", headers=headers, json=payload))
        done, _ = await asyncio.wait({duplicate_task}, timeout=0.05)
        assert not done, "The duplicate must wait for the first session mutation"
        assert calls == 1
        release_call.set()
        first, duplicate = await asyncio.wait_for(asyncio.gather(first_task, duplicate_task), timeout=3)
        assert first.status_code == duplicate.status_code == 200, (first.text, duplicate.text)
        assert first.json()["narrative"] == "Slow answer complete."
        assert duplicate.json() == first.json()

        replay = await client.post("/game/action", headers=headers, json=payload)
        assert replay.status_code == 200, replay.text
        assert replay.json() == first.json()
        assert calls == 1
        from sqlalchemy import select, func
        from models import GameLog
        for content in ("Slow answer complete.", payload["action_text"]):
            count = await db_session.scalar(select(func.count()).select_from(GameLog).where(
                GameLog.session_id == sample_session.id, GameLog.content == content))
            assert count == 1
    finally:
        release_call.set()
        await asyncio.gather(*[task for task in (first_task, duplicate_task) if task is not None], return_exceptions=True)


async def test_action_idempotency_key_blocks_stale_pending_with_unknown_outcome(
    client, db_session, sample_session, sample_user, monkeypatch,
):
    """Do not replay when a crashed worker may have committed before losing its response."""
    from datetime import datetime, timedelta, timezone
    import services.langgraph_client as lc
    from services.game_action_idempotency_service import (
        ACTION_IDEMPOTENCY_PENDING_TTL_SECONDS,
        action_payload_fingerprint,
    )

    action_text = "Resume the abandoned action"
    key = "idem-stale-worker"
    fingerprint = action_payload_fingerprint(
        session_id=sample_session.id,
        user_id=sample_user.id,
        action_text=action_text,
        action_source="human_input",
    )
    state = dict(sample_session.game_state or {})
    state["action_idempotency"] = {
        key: {
            "status": "pending",
            "fingerprint": fingerprint,
            "user_id": sample_user.id,
            "created_at": (
                datetime.now(timezone.utc)
                - timedelta(seconds=ACTION_IDEMPOTENCY_PENDING_TTL_SECONDS + 1)
            ).isoformat(),
        }
    }
    sample_session.game_state = state
    await db_session.commit()

    calls = 0

    async def fake_recovered_dm_agent(**kwargs):
        nonlocal calls
        calls += 1
        raise AssertionError("stale requests with unknown outcomes must not be replayed")

    monkeypatch.setattr(lc.langgraph_client, "call_dm_agent", fake_recovered_dm_agent)

    headers = await _auth_headers(client, sample_user)
    response = await client.post("/game/action", headers=headers, json={
        "session_id": sample_session.id,
        "action_text": action_text,
        "idempotency_key": key,
    })

    assert response.status_code == 409, response.text
    assert "unknown outcome" in response.text
    assert calls == 0

    await db_session.refresh(sample_session)
    record = sample_session.game_state["action_idempotency"][key]
    assert record["status"] == "pending"


async def test_llm_failure_returns_retryable_response_without_mutating_state(
    client, db_session, sample_session, sample_character, sample_user, monkeypatch,
):
    """A DM outage should leave persisted adventure state untouched and tell the UI to retry."""
    import services.langgraph_client as lc
    from models import GameLog
    from sqlalchemy import select

    async def fake_failing_dm_agent(**kwargs):
        raise RuntimeError("simulated outage")

    monkeypatch.setattr(lc.langgraph_client, "call_dm_agent", fake_failing_dm_agent)

    original_state = dict(sample_session.game_state or {})
    original_scene = sample_session.current_scene
    original_hp = sample_character.hp_current

    headers = await _auth_headers(client, sample_user)
    response = await client.post("/game/action", headers=headers, json={
        "session_id": sample_session.id,
        "action_text": "Open the unstable gate",
    })

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["type"] == "llm_error"
    assert body["retryable"] is True
    assert body["errors"][0]["code"] == "llm_unavailable"
    assert "simulated outage" in body["errors"][0]["detail"]

    await db_session.refresh(sample_session)
    await db_session.refresh(sample_character)
    assert sample_session.game_state == original_state
    assert sample_session.current_scene == original_scene
    assert sample_character.hp_current == original_hp

    logs = (
        await db_session.execute(
            select(GameLog).where(
                GameLog.session_id == sample_session.id,
                GameLog.content == "Open the unstable gate",
            )
        )
    ).scalars().all()
    assert logs == []


async def test_dm_agent_timeout_cancels_call_and_preserves_state(
    client, db_session, sample_session, sample_character, sample_user, monkeypatch,
):
    """Configured DM timeouts should cancel the stuck model task and leave state retryable."""
    import asyncio
    import services.langgraph_client as lc
    import services.game_exploration_service as exploration_service

    call_started = asyncio.Event()
    call_cancelled = asyncio.Event()

    async def fake_stuck_dm_agent(**kwargs):
        call_started.set()
        try:
            await asyncio.sleep(5)
        except asyncio.CancelledError:
            call_cancelled.set()
            raise

    monkeypatch.setattr(lc.langgraph_client, "call_dm_agent", fake_stuck_dm_agent)
    monkeypatch.setattr(exploration_service.settings, "dm_agent_timeout_seconds", 0.01)

    original_state = dict(sample_session.game_state or {})
    original_scene = sample_session.current_scene
    original_hp = sample_character.hp_current

    headers = await _auth_headers(client, sample_user)
    response = await client.post("/game/action", headers=headers, json={
        "session_id": sample_session.id,
        "action_text": "Wait too long at the gate",
    })

    assert call_started.is_set()
    assert call_cancelled.is_set()
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["type"] == "llm_error"
    assert body["retryable"] is True
    assert body["errors"][0]["code"] == "llm_timeout"

    await db_session.refresh(sample_session)
    await db_session.refresh(sample_character)
    assert sample_session.game_state == original_state
    assert sample_session.current_scene == original_scene
    assert sample_character.hp_current == original_hp


async def test_idempotency_key_does_not_cache_retryable_llm_failure(
    client, db_session, sample_session, sample_user, monkeypatch,
):
    """Retryable DM failures should clear the pending idempotency record so retry can run again."""
    import json as _json
    import services.langgraph_client as lc

    calls = 0

    async def fake_flaky_dm_agent(**kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("temporary outage")
        payload = {
            "action_type": "exploration",
            "narrative": "The gate opens on retry.",
            "player_choices": [],
            "companion_reactions": "",
            "state_delta": {},
            "needs_check": {"required": False},
            "combat_triggered": False,
            "combat_ended": False,
            "dice_display": [],
        }
        return {"result": _json.dumps(payload), "success": True}

    monkeypatch.setattr(lc.langgraph_client, "call_dm_agent", fake_flaky_dm_agent)

    headers = await _auth_headers(client, sample_user)
    payload = {
        "session_id": sample_session.id,
        "action_text": "Open the gate after a hiccup",
        "idempotency_key": "idem-flaky-dm",
    }

    first = await client.post("/game/action", headers=headers, json=payload)
    assert first.status_code == 200, first.text
    assert first.json()["type"] == "llm_error"

    await db_session.refresh(sample_session)
    assert "idem-flaky-dm" not in (sample_session.game_state.get("action_idempotency") or {})

    second = await client.post("/game/action", headers=headers, json=payload)
    assert second.status_code == 200, second.text
    assert second.json()["narrative"] == "The gate opens on retry."
    assert calls == 2

    await db_session.refresh(sample_session)
    records = sample_session.game_state["action_idempotency"]
    assert records["idem-flaky-dm"]["status"] == "completed"


async def test_subsequent_action_overwrites_last_turn(
    client, db_session, sample_session, sample_user,
):
    """连续两次 action，last_turn 应该被第二次覆盖（时间戳变化、actor 不变）。"""
    headers = await _auth_headers(client, sample_user)
    await client.post("/game/action", headers=headers, json={
        "session_id": sample_session.id, "action_text": "动作 1",
    })
    await db_session.refresh(sample_session)
    ts1 = sample_session.game_state["last_turn"]["ts"]

    # 等一下确保时间戳能不同
    import asyncio
    await asyncio.sleep(0.01)

    await client.post("/game/action", headers=headers, json={
        "session_id": sample_session.id, "action_text": "动作 2",
    })
    await db_session.refresh(sample_session)
    ts2 = sample_session.game_state["last_turn"]["ts"]

    assert ts2 != ts1


# ─── ws_manager 单连接保证 ──────────────────────────────

async def test_ws_manager_replaces_old_connection_for_same_user():
    """同一 user 在同一房间发起新连接，旧连接应被踢掉。"""
    from services.ws_manager import WSManager

    class FakeWS:
        def __init__(self, name):
            self.name = name
            self.closed_with = None
        async def send_json(self, payload): pass
        async def close(self, code=None, reason=None):
            self.closed_with = (code, reason)

    mgr = WSManager()
    sid, uid = "s1", "u1"
    ws_old = FakeWS("old")
    ws_new = FakeWS("new")

    await mgr.connect(sid, uid, ws_old)
    assert mgr.user_ws[(sid, uid)] is ws_old

    # 第二次连接同一 user → 老连接被踢
    await mgr.connect(sid, uid, ws_new)
    assert mgr.user_ws[(sid, uid)] is ws_new
    assert ws_old.closed_with is not None
    assert ws_old.closed_with[0] == 4000  # "Replaced by new connection"


async def test_ws_manager_disconnect_cleans_up():
    from services.ws_manager import WSManager

    class FakeWS:
        async def send_json(self, payload): pass
        async def close(self, code=None, reason=None): pass

    mgr = WSManager()
    sid, uid = "s2", "u2"
    ws = FakeWS()

    await mgr.connect(sid, uid, ws)
    assert sid in mgr.rooms
    assert (sid, uid) in mgr.user_ws

    meta = await mgr.disconnect(ws)
    assert meta == (sid, uid)
    # 房间该清空
    assert sid not in mgr.rooms or len(mgr.rooms.get(sid, set())) == 0
    assert (sid, uid) not in mgr.user_ws


async def test_ws_manager_broadcast_skips_excluded_user():
    """exclude_user_id 的连接不应收到广播。"""
    from services.ws_manager import WSManager
    from schemas.ws_events import MemberOnline

    class RecordingWS:
        def __init__(self): self.sent = []
        async def send_json(self, payload): self.sent.append(payload)
        async def close(self, code=None, reason=None): pass

    mgr = WSManager()
    ws_a = RecordingWS()
    ws_b = RecordingWS()
    await mgr.connect("s3", "ua", ws_a)
    await mgr.connect("s3", "ub", ws_b)

    # 广播事件，排除 ua
    await mgr.broadcast("s3", MemberOnline(user_id="ub"), exclude_user_id="ua")

    assert ws_a.sent == []
    assert len(ws_b.sent) == 1
    assert ws_b.sent[0]["type"] == "member_online"
