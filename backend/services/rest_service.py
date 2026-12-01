"""Party rest agreement and atomic benefits on the shared campaign clock."""
from uuid import uuid4

from fastapi import HTTPException

from models import GameLog
from schemas.gameplay import RestPlan, HitDiceWindow
from schemas.game_requests import RestRequest
from services.adjudication_service import assert_no_pending_adjudication
from services.character_roster import CharacterRoster
from services.gameplay_domain import controller_for, read_gameplay_state, write_gameplay_state
from services.state_revision_service import commit_revisioned
from services.exploration_interval_service import advance_exploration_minutes
from services.world_state_service import effective_rest_conditions
from services.character_rest_service import spend_hit_dice
from services.combat_ai_control_service import ai_combat_driver_user_id
from services.rest_receipt_service import (
    check_command, check_new_revision, command_identity, remember_command,
    remember_rest_result, remember_hit_die_result, receipt_expired,
)


async def rest_controllers(db, session, party) -> dict[str, str]:
    owners = {}
    ai_operator = await ai_combat_driver_user_id(db, session)
    for character in party:
        control = controller_for(session, character)
        owners[character.id] = (
            control.user_id if control.kind == "human"
            else ai_operator
        )
    return owners


def _pending_response(plan):
    return {"rest_type": plan.rest_type, "status": "awaiting_consent", "rest_id": plan.id,
            "pending_rest": plan.model_dump(mode="json"), "characters": [], "interrupted": False}


def _remember_result(state, rest_id, response):
    remember_rest_result(state, rest_id, response)


def close_hit_dice_window(session, *, keep_preparation=False):
    state = read_gameplay_state(session)
    if state.rests.hit_dice_window or (state.rests.preparation_windows and not keep_preparation):
        state.rests.hit_dice_window = None
        if not keep_preparation:
            state.rests.preparation_windows.clear()
        write_gameplay_state(session, state)


async def _advance_rest_clock(db, session, party, plan, *, interrupted):
    """Resolve a scheduled one-hour bond at its own boundary during a longer rest.

    All resting party casts have already stopped. Rest benefits and both clock
    segments still share the outer rest transaction and original receipt.
    """
    from services.weapon_bond_service import PENDING_BOND, finish_weapon_bond, require_weapon_bond
    from services.pact_tome_lifecycle_service import PENDING, finish_rest_replacement, require_replacement, _place
    duration = 0 if interrupted else 480 if plan.rest_type == 'long' else 60
    segments = [60, duration - 60] if duration > 60 and any(
        any((character.class_resources or {}).get(key) for key in (PENDING_BOND, PENDING)) for character in party) else [duration]
    started = read_gameplay_state(session).world.clock.elapsed_minutes
    expired = {character.id: [] for character in party}
    bonds = {}
    tomes = {}
    for character in party:
        pending = (character.class_resources or {}).get(PENDING)
        if pending:
            try:
                require_replacement(session, character, pending['book_id'])
                # Scheduling is not the start of the ceremony. Bind its place
                # only after everyone accepts this particular rest.
                character.class_resources = {**character.class_resources,
                    PENDING:{**pending, 'place':_place(session, character)}}
            except HTTPException:
                result = await finish_rest_replacement(db, session, character, interrupted=True)
                tomes[character.id] = {**result, 'resolved_at_minute':started}
        if (character.class_resources or {}).get(PENDING_BOND):
            try:
                require_weapon_bond(character)
            except HTTPException:
                bonds[character.id] = {**finish_weapon_bond(character, interrupted=True), 'resolved_at_minute': started}
    elapsed, elapsed_seconds, event_ids = 0, 0, []
    for minutes in segments:
        timing, time_expired = await advance_exploration_minutes(db, session, minutes, source_action_id=plan.id,
            rest_id=plan.id, resting=True, requires_sleep=plan.rest_type == 'long')
        elapsed += timing['elapsed_minutes']
        elapsed_seconds += timing.get('elapsed_seconds', timing['elapsed_minutes'] * 60)
        event_ids.extend(timing['event_ids'])
        for character in party:
            expired[character.id].extend(condition for change in time_expired if change['target_id'] == str(character.id)
                                        for condition in change['removed_conditions'])
            bond = finish_weapon_bond(character, interrupted=interrupted or timing['interrupted'] or elapsed < 60)
            if bond:
                bonds[character.id] = {**bond, 'resolved_at_minute': timing['world_time_minutes']}
            tome = await finish_rest_replacement(db, session, character,
                interrupted=interrupted or timing['interrupted'] or elapsed < 60)
            if tome:
                tomes[character.id] = {**tome, 'resolved_at_minute':timing['world_time_minutes']}
        if timing['interrupted']:
            break
    if 'elapsed_seconds' in timing:
        timing['elapsed_seconds'] = elapsed_seconds
    return ({**timing, 'started_at_minute': started, 'elapsed_minutes': elapsed, 'event_ids': event_ids}, expired, bonds, tomes)


async def spend_rest_hit_die(*, db, session, user_id, rest_id, request):
    party = await CharacterRoster(db, session).party()
    if (await rest_controllers(db, session, party)).get(request.character_id) != user_id:
        raise HTTPException(403, "不能替其他玩家消耗生命骰")
    state = read_gameplay_state(session)
    identity = command_identity(request, kind="hit_die", user_id=user_id, rest_id=rest_id)
    previous = check_command(state, request.request_id, identity)
    cached = state.rests.hit_dice_results.get(request.request_id)
    if cached:
        if cached["character_id"] != request.character_id or cached["rest_id"] != rest_id:
            raise HTTPException(409, "生命骰请求编号已被其他操作使用")
        return cached
    if previous or request.request_id in state.rests.hit_die_history:
        receipt_expired()
    check_new_revision(session, request)
    window = state.rests.hit_dice_window
    if session.combat_active or not window or window.rest_id != rest_id or request.character_id not in window.character_ids or window.world_time_minutes != state.world.clock.elapsed_minutes:
        raise HTTPException(409, "本次短休已结束，不能继续消耗生命骰")
    assert_no_pending_adjudication(session)
    character = next(c for c in party if c.id == request.character_id)
    from services.banishment_world_service import present_in_scene
    if not present_in_scene(character, session):
        raise HTTPException(409, '该角色不在当前营地，不能参与这次队伍休息。')
    result = spend_hit_dice(character, 1)
    if not result["hit_dice_spent"]:
        raise HTTPException(409, "当前角色不能消耗生命骰：生命值已满、骰子不足或无法接受治疗")
    result.update(rest_id=rest_id, world_time_minutes=window.world_time_minutes)
    remember_command(state, request.request_id, identity, rest_id)
    remember_hit_die_result(state, request.request_id, result)
    write_gameplay_state(session, state)
    db.add(GameLog(session_id=session.id, role="system", log_type="dice", dice_result=result,
                   content=f"{character.name} 消耗一颗生命骰，恢复 {result['hp_recovered']} HP。"))
    await commit_revisioned(db, session, session_changed=True, combat_changed=False)
    return result


async def take_party_rest(*, db, session, user_id: str, rest_type: str, request: RestRequest,
                          interrupted: bool = False, interruption_reason: str | None = None):
    from api.game_routes.campaign import _apply_rest_to_character, _interrupted_rest_result

    state = read_gameplay_state(session)
    # Current control is checked before either full or archived receipt lookup.
    all_party = await CharacterRoster(db, session).party()
    if user_id not in (await rest_controllers(db, session, all_party)).values():
        raise HTTPException(403, "只有队伍角色的当前控制者可以决定休息或恢复结果")
    identity = command_identity(request, kind="rest", user_id=user_id, rest_type=rest_type,
                                interrupted=interrupted, interruption_reason=interruption_reason)
    previous = check_command(state, request.request_id, identity)
    replay_id = request.proposal_id or request.request_id
    if previous:
        replay_id = previous["rest_id"]
    if replay_id and replay_id in state.rests.results:
        cached = state.rests.results[replay_id]
        if cached["rest_type"] != rest_type:
            raise HTTPException(409, "休息编号已用于另一种休息")
        return cached
    if previous:
        if state.rests.pending and state.rests.pending.id == replay_id:
            return _pending_response(state.rests.pending)
        receipt_expired()
    if replay_id in state.rests.rest_history:
        receipt_expired()
    check_new_revision(session, request)
    party = await CharacterRoster(db, session).present_party()
    if not party:
        raise HTTPException(409, '当前场景没有在场队员，无法发起队伍休息。')
    owners = await rest_controllers(db, session, party)
    required_users = sorted(set(owners.values()) - {None})
    if user_id not in required_users:
        raise HTTPException(403, "只有队伍角色的控制者可以决定休息")
    plan = state.rests.pending
    if request.decision == "cancel":
        if not plan or request.proposal_id != plan.id:
            raise HTTPException(409, "休息提议已失效，请刷新")
        response = {"rest_type": plan.rest_type, "rest_id": plan.id, "status": "cancelled", "characters": [], "interrupted": False}
        remember_command(state, request.request_id, identity, plan.id)
        _remember_result(state, plan.id, response)
        write_gameplay_state(session, state)
        await commit_revisioned(db, session, session_changed=True, combat_changed=False)
        return response
    if session.combat_active:
        raise HTTPException(409, "战斗中无法休息")
    assert_no_pending_adjudication(session, allow_rest=True)
    conditions = effective_rest_conditions(session, state)
    if not conditions.rest_allowed:
        raise HTTPException(409, "当前环境不允许完成休息")
    if rest_type == "long" and not conditions.can_sleep:
        raise HTTPException(409, "当前环境无法完成所需睡眠，不能获得长休收益")
    if plan:
        if request.proposal_id != plan.id and request.request_id != plan.id:
            raise HTTPException(409, "队伍已有休息提议，请先确认或取消")
        if plan.rest_type != rest_type or sorted(plan.character_ids) != sorted(owners) or plan.required_user_ids != required_users or plan.started_at_minute != state.world.clock.elapsed_minutes:
            raise HTTPException(409, "队伍或世界状态已改变，请取消旧休息提议")
    else:
        if request.proposal_id:
            raise HTTPException(409, "休息提议不存在或已过期")
        plan = RestPlan(id=request.request_id or str(uuid4()), rest_type=rest_type,
                        started_at_minute=state.world.clock.elapsed_minutes,
                        character_ids=list(owners), required_user_ids=required_users)
    for character_id, count in request.hit_dice.items():
        character = next((c for c in party if c.id == character_id), None)
        if character is None or owners.get(character_id) != user_id:
            raise HTTPException(403, "不能替其他玩家选择生命骰")
        available = character.level if character.hit_dice_remaining is None else character.hit_dice_remaining
        if rest_type != "short" or isinstance(count, bool) or count < 0 or count > available:
            raise HTTPException(400, "生命骰数量无效或不足")
    # Repeated agreements cannot silently change someone else's resource choice.
    plan.hit_dice.update(request.hit_dice)
    if user_id not in plan.accepted_user_ids:
        plan.accepted_user_ids.append(user_id)
    remember_command(state, request.request_id, identity, plan.id)
    if set(plan.required_user_ids) != set(plan.accepted_user_ids):
        state.rests.hit_dice_window = None
        state.rests.pending = plan
        write_gameplay_state(session, state)
        await commit_revisioned(db, session, session_changed=True, combat_changed=False)
        return _pending_response(plan)

    ineligible = {}
    if rest_type == "long":
        for character in party:
            previous = state.world.clock.last_long_rest_started.get(character.id)
            if character.hp_current < 1:
                ineligible[character.id] = "开始长休时至少需要 1 点生命值"
            elif previous is not None and plan.started_at_minute - previous < 1440:
                ineligible[character.id] = "24 小时内不能再次获得长休收益"
        if len(ineligible) == len(party) and not interrupted:
            raise HTTPException(409, next(iter(ineligible.values())))
    state.rests.pending = plan
    write_gameplay_state(session, state)
    from services.long_casting_action_service import stop_casting_for_activity
    for character in party:
        await stop_casting_for_activity(db, session, character, activity='rest')
    timing, expired_by_character, bonds, tomes = await _advance_rest_clock(db, session, party, plan, interrupted=interrupted)
    interrupted = interrupted or timing["interrupted"]
    # End every eligible caster before resetting any recipient's resources.
    # Source cleanup may also update gameplay state; read the final state below.
    if rest_type == 'long' and not interrupted:
        from services.combat_concentration_end_service import end_concentration_for_character
        for character in party:
            if character.id not in ineligible and character.concentration:
                ended = await end_concentration_for_character(db, session, character, reason='long_rest')
                for update in ended.concentration_effect_updates:
                    if update['target_id'] in expired_by_character:
                        expired_by_character[update['target_id']].extend(update.get('removed_conditions', []))
    state = read_gameplay_state(session)
    results = []
    conditions = effective_rest_conditions(session, state)
    for character in party:
        expired = expired_by_character[character.id]
        if interrupted or character.id in ineligible:
            result = _interrupted_rest_result(character, rest_type)
            result["ineligible_reason"] = ineligible.get(character.id)
        else:
            result = _apply_rest_to_character(
                character, rest_type, hit_dice_to_spend=plan.hit_dice.get(character.id, 0),
                reduce_exhaustion=conditions.food_available and conditions.water_available,
            )
            if rest_type == "long":
                state.world.clock.last_long_rest_started[character.id] = plan.started_at_minute
                from services.character_preparation_service import grant_preparation
                grant_preparation(state, character, f"long_rest:{plan.id}")
        result["conditions_removed"] = list(dict.fromkeys(expired + result.get("conditions_removed", [])))
        bond = bonds.get(character.id)
        if bond:
            result['weapon_bond'] = bond
            from services.concentration_identity_service import public_class_resources
            result['class_resources'] = public_class_resources(character)
        if tome := tomes.get(character.id):
            from services.concentration_identity_service import public_class_resources
            result['pact_tome_replacement'] = tome
            result['class_resources'] = public_class_resources(character)
        results.append({"character_id": character.id, **result})
    response = {"rest_type": rest_type, "rest_id": plan.id, "status": "interrupted" if interrupted else "completed",
                "interrupted": interrupted, "interruption_reason": interruption_reason or ("世界事件阻止休息完成" if interrupted else None),
                "characters": results, **{key: value for key, value in timing.items() if key not in {"event_ids", "interrupted"}}}
    _remember_result(state, plan.id, response)
    state.rests.hit_dice_window = HitDiceWindow(rest_id=plan.id, character_ids=plan.character_ids, world_time_minutes=timing["world_time_minutes"]) if rest_type == "short" and not interrupted else None
    write_gameplay_state(session, state)
    seconds = timing.get('elapsed_seconds', timing['elapsed_minutes'] * 60)
    duration = f'{seconds} 秒' if seconds % 60 else f'{timing["elapsed_minutes"]} 分钟'
    db.add(GameLog(session_id=session.id, role="system", log_type="system", content=(
        f"队伍{'休息被打断' if interrupted else '完成长休' if rest_type == 'long' else '完成短休'}，经过 {duration}。"
    )))
    from services.progression_service import evaluate_milestones
    evaluate_milestones(session, party)
    await commit_revisioned(db, session, session_changed=True, combat_changed=False)
    return response
