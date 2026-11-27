"""AI return checkpoints retain paid subattacks and the original turn receipt."""
from copy import deepcopy

from fastapi import HTTPException

from services.combat_banishment_return_hazard_service import has_unfinished_returns
from services.combat_command_service import combat_receipt, remember_combat_response
from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state, save_turn_state

AI_FIELDS = ('ai_return', 'ai_return_complete', 'ai_turn_resumable', 'next_turn_index', 'round_number')
INCOMING = '_ai_incoming_return'


async def defer_ai_incoming_returns(db, session, combat, character, pending, damage, *, check=None, receipts=()):
    """Keep an enemy AI hit's retaliation behind its newly queued arrivals."""
    origin = pending.get('ai_weapon_origin') or {}
    if not origin or origin.get('turn_token') != turn_token(combat):
        return False
    state = get_turn_state(combat, pending['attacker_id'])
    summary = (state.get('ai_attack_continuation') or {}).get('return_summary')
    if summary:
        if not summary.get('paid_hit', True):
            summary['damage'] += damage
            summary['narrations'].append(f"{summary['actor_name']}的已付攻击造成{damage}点伤害。")
            summary['paid_hit'] = True
        if check and check not in summary['concentration_checks']:
            summary['concentration_checks'].append(deepcopy(check))
        save_turn_state(combat, pending['attacker_id'], state)
    if not has_unfinished_returns(combat):
        return False
    state[INCOMING] = {'target_id': str(character.id), 'pending_hit': deepcopy(pending),
        'damage': damage, 'concentration_check': deepcopy(check),
        'receipts': [deepcopy(item) for item in receipts if item]}
    save_turn_state(combat, pending['attacker_id'], state)
    return True


def incoming_return_summary(combat, actor_id, continuation):
    waiting = get_turn_state(combat, actor_id).get(INCOMING)
    summary = deepcopy((continuation or {}).get('incoming_summary'))
    if not waiting or not summary:
        return None
    if not summary.pop('paid_hit', False):
        summary['damage'] += waiting['damage']
        summary['narrations'].append(f"{summary['actor_name']}的已付攻击造成{waiting['damage']}点伤害。")
    check = waiting.get('concentration_check')
    if check and check not in summary['concentration_checks']:
        summary['concentration_checks'].append(deepcopy(check))
    return summary


async def tag_ai_return_reaction(db, session, combat, pending, response):
    key = pending.get('ai_return_key') if pending else None
    record = combat_receipt(session, key) if key else None
    if record and (record.response or {}).get('ai_return'):
        if response.get('combat_over'):
            from services.combat_turn_start_hazard_service import turn_start_wait_fields
            root = {**deepcopy(record.response), **turn_start_wait_fields(None),
                'combat_over': True, 'outcome': response.get('outcome'), 'combat': None}
            await update_ai_return_receipt(db, session=session, combat=combat,
                actor_id=str(record.actor_character_id), token=key.removeprefix(f'ai-return:{combat.id}:'), result=root)
        response.update(ai_return=True, ai_return_complete=bool(response.get('combat_over')),
            ai_turn_resumable=not bool(response.get('reaction_prompt') or response.get('combat_over')),
            banishment_return=deepcopy(record.response['banishment_return']))


async def link_incoming_receipts(db, session, combat, actor_id, response):
    """Earlier defense/concentration choices follow the same completed AI root."""
    waiting = get_turn_state(combat, actor_id).get(INCOMING) or {}
    from services.combat_banishment_return_attack_service import return_attack_fields
    from services.combat_banishment_return_command_service import refresh_return_command_receipts
    for item in waiting.get('receipts', []):
        record = combat_receipt(session, item['key'])
        if record and record.response:
            remember_combat_response(session, key=item['key'], combat_id=str(combat.id),
                actor_id=str(record.actor_character_id), payload=item['payload'],
                response={**deepcopy(record.response), **return_attack_fields(response)})
    await refresh_return_command_receipts(db, session, combat, response['banishment_return']['command_id'], response)


def ai_return_fields(response):
    if not response.get('ai_return'):
        return {}
    from services.combat_banishment_return_push_service import pushing_return_fields
    return {**{key: deepcopy(response.get(key)) for key in AI_FIELDS}, **pushing_return_fields(response),
        'pending_counterspell': bool(response.get('pending_counterspell')),
        'pending_after_damage': bool(response.get('pending_after_damage'))}


def identity(combat_id, token):
    return f'ai-return:{combat_id}:{token}'


async def replay_ai_return(db, session, combat, req):
    """A pending/final receipt is readable before mutation guards, after auth."""
    combat_id = req.combat_id or (str(combat.id) if combat else None)
    valid_turn = combat and 0 <= (combat.current_turn_index or 0) < len(combat.turn_order or [])
    token = req.expected_turn_token or (turn_token(combat) if valid_turn else None)
    key = identity(combat_id, token) if combat_id and token else None
    record = combat_receipt(session, key) if key else None
    result = deepcopy(record.response) if record and record.response else None
    prompt_id = ((result or {}).get('reaction_prompt') or {}).get('pending_reaction_id')
    prompt_still_pending = bool(prompt_id and combat and any(
        isinstance(value, dict) and key.startswith('pending_') and value.get('pending_reaction_id') == prompt_id
        for state in (combat.turn_states or {}).values() if isinstance(state, dict) for key, value in state.items()))
    if result and (result.get('ai_return_complete') or prompt_still_pending or
            (result.get('banishment_return') or {}).get('pending_reaction_id')):
        from services.enemy_return_feather_fall_service import require_waiting_ally_return

        await require_waiting_ally_return(db, session, key, result)
        return result
    if req.combat_id and (not combat or req.combat_id != str(combat.id)):
        raise HTTPException(409, 'AI原战斗已改变，请刷新。')
    return None


async def begin_ai_return(db, *, session, combat, actor_id, token, response,
        continuation=None, completed_turn=False, push_aftermath=None):
    if not has_unfinished_returns(combat):
        return None
    from services.combat_banishment_return_command_service import (
        start_return_command, save_command_frame, finish_return_command,
    )
    key = identity(str(combat.id), token)
    old = combat_receipt(session, key)
    if continuation is not None:
        state = get_turn_state(combat, actor_id)
        state['ai_attack_continuation'] = deepcopy(continuation)
        save_turn_state(combat, actor_id, state)
    frame = start_return_command(combat, kind='ai_attack', actor_id=actor_id, key=key,
        payload={'combat_id': str(combat.id), 'expected_turn_token': token},
        response={**deepcopy(response), 'ai_return': True, 'ai_return_complete': False,
            'ai_turn_resumable': False, 'next_turn_index': combat.current_turn_index,
            'round_number': combat.round_number})
    frame['completed_turn'] = completed_turn
    if push_aftermath:
        frame.update(ai_push=True, attack_aftermath=deepcopy(push_aftermath), attack_pending=deepcopy(push_aftermath['pending']))
        from services.combat_banishment_return_nested_push_service import capture_push_nested_return
        await capture_push_nested_return(db, session, combat, frame)
    frame['previous_returns'] = deepcopy((old.response or {}).get('banishment_return') or {}) if old else {}
    save_command_frame(combat, frame)
    result = await finish_return_command(db, session=session, combat=combat)
    await link_incoming_receipts(db, session, combat, actor_id, result)
    return result


async def check_ai_outcome(db, session, combat):
    from services.character_roster import CharacterRoster
    from services.combat_outcome_service import check_and_cleanup_combat_outcome
    from services.combat_service import CombatService
    party = await CharacterRoster(db, session).party()
    hp = max((character.hp_current for character in party), default=0)
    return await check_and_cleanup_combat_outcome(db, session=session,
        session_id=str(session.id), enemies=list((session.game_state or {}).get('enemies') or []),
        check_combat_over=lambda enemies, _: CombatService().check_combat_over(enemies, hp))


async def finish_ai_return(db, *, session, combat, frame):
    from services.combat_turn_start_hazard_service import _begin_return_consequences
    if frame.get('ai_push'):
        from services.combat_banishment_return_push_service import finish_ai_push_return
        return await finish_ai_push_return(db, session, combat, frame)
    over, outcome = False, None
    if frame.get('completed_turn'):
        while True:
            over, outcome = await check_ai_outcome(db, session, combat)
            if not has_unfinished_returns(combat):
                break
            prompt = await _begin_return_consequences(db, session=session, combat=combat,
                owner_id=frame['turn']['actor_id'], after={'kind': 'banishment_command', 'command_id': frame['id']})
            if prompt:
                return {}, prompt, False
    return {'ai_turn_resumable': not frame.get('completed_turn'),
        'ai_return_complete': bool(frame.get('completed_turn')),
        'combat_over': over, 'outcome': outcome}, None, False


async def update_ai_return_receipt(db, *, session, combat, actor_id, token, result, cancelled=False):
    key = identity(str(combat.id), token)
    old = combat_receipt(session, key)
    if not old or not old.response:
        return result
    from api.combat._shared import _build_combat_snapshot
    from services.state_revision_service import combat_revision_after_commit
    from services.combat_banishment_return_command_service import refresh_return_command_receipts
    complete = bool((cancelled or result.get('combat_over') or token != turn_token(combat))
        and not (result.get('banishment_return') or {}).get('pending_reaction_id'))
    response = {'pending_save': False, 'pending_movement': False, 'awaiting_attack': False,
        'pending_counterspell': False, 'pending_after_damage': False,
        'player_can_react': False, 'pending_return_placement': False, 'reaction_prompt': None,
        **deepcopy(result), 'ai_return': True,
        'banishment_return': deepcopy(result.get('banishment_return') or old.response['banishment_return']),
        'ai_return_complete': complete, 'ai_turn_resumable': not complete and not result.get('reaction_prompt'),
        'combat_revision': combat_revision_after_commit(db, session),
        'combat': None if result.get('combat_over') else await _build_combat_snapshot(
            db, session, combat, viewer_character_id=actor_id)}
    if response['banishment_return'].get('pending_reaction_id'):
        response['ai_turn_resumable'] = False
    from services.combat_banishment_return_push_service import pushing_return_fields
    response.update(pushing_return_fields(response))
    from services.combat_banishment_return_attack_service import refresh_attack_return_state
    await refresh_attack_return_state(db, session, combat, response, actor_id)
    from services.combat_banishment_return_command_service import command_frame, save_command_frame
    frame = command_frame(combat)
    if frame and frame['kind'] in {'ai_attack', 'ai_spell'} and frame['key'] == key:
        frame['response'] = deepcopy(response)
        save_command_frame(combat, frame)
    remember_combat_response(session, key=key, combat_id=str(combat.id), actor_id=actor_id,
        payload={'combat_id': str(combat.id), 'expected_turn_token': token}, response=response)
    await refresh_return_command_receipts(db, session, combat, key, response)
    return response
