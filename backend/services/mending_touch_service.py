"""An explicit tactile inspection before casting, with its own paid receipt."""
from fastapi import HTTPException

from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.mending_contact_service import preparation_context
from services.mending_target_service import locate_mending_target


async def touch_block_reason(db, session, actor, combat, user_id):
    from api.deps import assert_can_act
    from services.combat_action_rules_service import action_blocking_reasons
    from services.combat_command_service import assert_no_pending_attack, assert_no_pending_spell, assert_no_pending_smite
    from services.combat_reaction_command_service import assert_no_pending_reaction
    from services.combat_boss_command_service import assert_no_pending_boss_window
    from services.combat_turn_state_service import get_turn_state
    try:
        await assert_can_act(session, user_id, actor.id, db, require_current_turn=bool(combat))
        if action_blocking_reasons(actor):
            raise HTTPException(409, '当前状态无法检查物件。')
        state = read_gameplay_state(session)
        if any(row.caster_id == str(actor.id) and row.phase in {'casting', 'ready'}
                for row in state.adjudication.long_castings.values()):
            raise HTTPException(409, '请先继续或停止当前施法，再检查另一处破损。')
        assert_no_pending_boss_window(session)
        if combat:
            assert_no_pending_attack(combat)
            assert_no_pending_spell(combat)
            assert_no_pending_smite(combat)
            await assert_no_pending_reaction(db, combat)
            turn = get_turn_state(combat, actor.id)
            if turn.get('action_used') or int(turn.get('attacks_made', 0)) > 0:
                raise HTTPException(409, '本回合的完整动作已使用。')
        else:
            from services.exploration_approach_service import _guard
            _guard(session)
            if state.rests.pending:
                raise HTTPException(409, '请先完成队伍的休息决定。')
    except HTTPException as exc:
        return str(exc.detail)
    return None


async def touch_mending_target(db, session, actor, combat, req, *, user_id):
    from api.deps import assert_can_act
    from models import GameLog
    from schemas.physical_damage import MendingContactPreparation
    from services.combat_command_service import combat_receipt, replay_combat_response, remember_combat_response
    from services.combat_death_save_service import turn_token
    from services.long_casting_clock_service import world_tick
    from services.database_savepoint_service import transactional_savepoint
    key, payload = f'mending-touch:{req.request_id}', req.model_dump()
    await assert_can_act(session, user_id, actor.id, db, require_current_turn=False, allow_incapacitated=True)
    old = combat_receipt(session, key)
    if old:
        await assert_can_act(session, user_id, old.actor_character_id, db, require_current_turn=False, allow_incapacitated=True)
        return replay_combat_response(old, payload)
    if ((req.mode == 'combat') != bool(combat) or combat and (
            req.combat_id != str(combat.id) or req.expected_turn_token != turn_token(combat))
            or not combat and req.expected_world_tick != world_tick(session)):
        raise HTTPException(409, '场景或时段已变化，请刷新后重新选择；本次未检查。')
    if reason := await touch_block_reason(db, session, actor, combat, user_id):
        raise HTTPException(409, reason)
    contacts = preparation_context(session, actor, req.target)
    contacts.captured = []
    before = await locate_mending_target(db, session, actor, req.target, contact_context=contacts)
    async with transactional_savepoint(db):
        # Keep the in-progress touch in the same authoritative ledger so an
        # intervening world move cannot disappear by returning to its origin.
        state = read_gameplay_state(session)
        state.adjudication.mending_contacts[str(actor.id)] = MendingContactPreparation(
            target=req.target, target_snapshot=before.fracture, contacts=contacts.captured)
        write_gameplay_state(session, state, contact_grant_actor=str(actor.id))
        elapsed, interrupted = 0, False
        if combat:
            from services.combat_turn_state_service import get_turn_state, save_turn_state
            turn = get_turn_state(combat, actor.id)
            save_turn_state(combat, actor.id, {**turn, 'action_used': True})
        else:
            from services.exploration_interval_service import advance_exploration_interval
            timing = await advance_exploration_interval(db, session, key)
            elapsed, interrupted = timing['elapsed_rounds'] * 6, timing['interrupted']
        from services.combat_action_rules_service import action_blocking_reasons
        from services.banishment_world_service import present_in_scene
        interrupted = interrupted or bool(action_blocking_reasons(actor)) or not present_in_scene(actor, session)
        after_contacts = preparation_context(session, actor, req.target)
        after_contacts.captured = []
        try:
            after = await locate_mending_target(db, session, actor, req.target, contact_context=after_contacts)
            interrupted = interrupted or after.fracture != before.fracture
        except HTTPException as exc:
            if exc.status_code not in (400, 409):
                raise
            interrupted = True
        state = read_gameplay_state(session)
        state.adjudication.mending_contacts.pop(str(actor.id), None)
        if not interrupted and after_contacts.captured:
            state.adjudication.mending_contacts[str(actor.id)] = MendingContactPreparation(
                target=req.target, target_snapshot=after.fracture, contacts=after_contacts.captured)
        write_gameplay_state(session, state, contact_grant_actor=str(actor.id))
        result = {'request_id': req.request_id, 'status': 'interrupted' if interrupted else 'touched',
            'elapsed_seconds': elapsed, 'narration': '检查时目标或场景已变化，未保留接触；已经经过的时间保留。'
                if interrupted else f'已触摸确认{before.name}的破损。位置和持有者不变时，看不见也可以开始修复。'}
        db.add(GameLog(session_id=session.id, role='system', log_type='system', content=result['narration'],
            visibility={'scope': 'characters', 'character_ids': [str(actor.id)]},
            dice_result={'type': 'mending_touch', 'request_id': req.request_id, 'actor_id': str(actor.id)}))
        remember_combat_response(session, key=key, combat_id=str(combat.id) if combat else 'exploration',
            actor_id=str(actor.id), payload=payload, response=result)
        return result
