"""Honor an existing casting intent through the normal, authorized AI turn.

No model chooses targets or starts a new long spell. The registered executor
still owns validation, one action credit, counterspells and final effects.
"""
from copy import deepcopy
from hashlib import sha256

from fastapi import HTTPException

from api.deps import assert_can_act
from models import Character, GameLog
from schemas.long_casting_command import LongCastingStep
from services.combat_command_service import combat_receipt, remember_combat_response
from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state
from services.gameplay_domain import read_gameplay_state
from services.long_casting_action_service import combat_casting_interval, resolve_long_casting_step
from services.long_casting_service import ACTIVE, cancel_long_casting, reconcile_long_casting


MARKER = '_ai_long_casting_id'


def identity(combat_id, token):
    return f'ai-long-casting:{combat_id}:{token}'


def _record(session, casting_id):
    return read_gameplay_state(session).adjudication.long_castings.get(casting_id)


def _summary(record):
    return {'spell_name': record.spell_name, 'casting_id': record.id, 'phase': record.phase,
        'credited_rounds': record.credited_rounds, 'required_rounds': record.required_rounds,
        'interruption_reason': record.interruption_reason, 'awaiting_reaction': bool(record.counter_window)}


async def _waiting_result(db, session, combat, record, result):
    from services.long_casting_counterspell_service import project_long_counterspell
    window = record.counter_window
    reactor = await db.get(Character, window.reactor_id)
    pending = get_turn_state(combat, window.reactor_id).get('pending_spell_reaction') or {}
    if reactor is None or pending.get('pending_reaction_id') != window.reaction_id:
        raise HTTPException(409, '待选反制与原施法不一致，请刷新；不会再次消耗动作。')
    prompt = await project_long_counterspell(db, session, combat, reactor, pending)
    return {**result, 'spell_result': _summary(record), 'reaction_prompt': prompt,
        'player_can_react': True, 'ai_turn_resumable': False,
        'next_turn_index': combat.current_turn_index, 'round_number': combat.round_number}


async def replay_ai_long_casting(db, session, combat, req, user_id):
    """Read a completed turn or a still-pending choice before mutation guards."""
    combat_id = req.combat_id or (str(combat.id) if combat else None)
    token = req.expected_turn_token or (turn_token(combat) if combat and combat.turn_order else None)
    old = combat_receipt(session, identity(combat_id, token)) if combat_id and token else None
    if old is None:
        return None
    await assert_can_act(session, user_id, old.actor_character_id, db,
        require_current_turn=False, allow_incapacitated=True)
    if old.response is None:
        raise HTTPException(409, '该AI施法回合已处理，详细回执已过期；请刷新战斗状态。')
    saved = old.response
    if saved['complete']:
        return deepcopy(saved['result'])
    if not combat or str(combat.id) != combat_id or turn_token(combat) != token:
        raise HTTPException(409, '原AI施法回合已改变，请刷新战斗状态。')
    record = _record(session, saved['casting_id'])
    if record and record.counter_window:
        return await _waiting_result(db, session, combat, record, deepcopy(saved['result']))
    # A human settled the reaction. The same paid step will only end this turn.
    return None


def remember_ai_long_casting(session, combat, actor_id, token, result, *, casting_id=None):
    key = identity(str(combat.id), token)
    old = combat_receipt(session, key)
    if casting_id is None and old and old.response:
        casting_id = old.response['casting_id']
    if casting_id is None:
        return
    from services.state_revision_service import mark_session_revision_changed
    mark_session_revision_changed(session)
    remember_combat_response(session, key=key, combat_id=str(combat.id), actor_id=actor_id,
        payload={'combat_id': str(combat.id), 'expected_turn_token': token},
        response={'casting_id': casting_id,
            'complete': bool(result.get('combat_over') or turn_token(combat) != token),
            'result': deepcopy(result)})


async def continue_ai_long_casting(db, session, combat, character, user_id):
    """Return None for ordinary turns; keep a saved long spell ahead of new plans."""
    if character is None:
        return None
    token = turn_token(combat)
    old = combat_receipt(session, identity(str(combat.id), token))
    ledger = read_gameplay_state(session).adjudication.long_castings
    record = ledger.get(old.response['casting_id']) if old and old.response else next(
        (row for row in ledger.values() if row.caster_id == str(character.id) and row.phase in ACTIVE), None)
    if record is None or record.execution is None:
        return None
    await assert_can_act(session, user_id, character.id, db, allow_incapacitated=True)
    from services.state_revision_service import mark_session_revision_changed
    mark_session_revision_changed(session)
    record = reconcile_long_casting(session, character, record.id)
    interval = combat_casting_interval(combat, character.id)
    paid = False
    if record.phase in ACTIVE and interval not in record.action_credits:
        state = get_turn_state(combat, character.id)
        from services.combat_action_rules_service import slow_action_error
        if (state.get('action_used') or state.get('attacks_made', 0) or state.get('bonus_spell_cast')
                or slow_action_error(character, state, 'action')):
            record = cancel_long_casting(session, character, record.id, reason='missed_casting_turn')
        else:
            request_id = 'ai-cast-' + sha256(f'{combat.id}:{token}:{record.id}'.encode()).hexdigest()
            step = LongCastingStep(request_id=request_id, casting_id=record.id, character_id=str(character.id),
                mode='combat', combat_id=str(combat.id), expected_turn_token=token)
            before = record.credited_rounds
            await resolve_long_casting_step(db, session, step, user_id=user_id)
            record = _record(session, record.id)
            paid = record.credited_rounds > before
    label = f'{character.name}继续【{record.spell_name}】的施法（{record.credited_rounds}/{record.required_rounds}轮）。'
    if record.phase == 'completed':
        label = f'{character.name}完成了【{record.spell_name}】的施法。'
    elif record.phase == 'interrupted':
        label = f'{character.name}的【{record.spell_name}】施法已中断，保留已耗时间与资源。'
    if paid:
        db.add(GameLog(session_id=session.id, role='system', log_type='combat', content=label,
            dice_result={'type': 'ai_long_casting', **_summary(record)},
            visibility={'scope':'characters', 'character_ids':[str(character.id)]}))
    base = {'actor_id': str(character.id), 'actor_name': character.name, 'narration': label,
        'combat_over': False, 'outcome': None, 'damage': 0, 'spell_result': _summary(record)}
    if record.counter_window:
        return {**await _waiting_result(db, session, combat, record, base), MARKER: record.id}
    from api.combat.ai_turn_actions import handle_ai_simple_action
    # Conservatively preserve the casting intent: no movement, new spell or
    # optional action in this turn. Extra actions cannot buy another six seconds.
    result = await handle_ai_simple_action(combat, session, db, combat.turn_order,
        (combat.current_turn_index + 1) % len(combat.turn_order), str(character.id), character.name,
        'end_turn', None, label, dict(combat.entity_positions or {}), False,
        character=character, enemies=list((session.game_state or {}).get('enemies') or []),
        session_id=str(session.id), user_id=user_id)
    return {**result, 'spell_result': _summary(record), MARKER: record.id}
