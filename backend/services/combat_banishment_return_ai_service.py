"""AI return checkpoints retain paid subattacks and the original turn receipt."""
from copy import deepcopy

from fastapi import HTTPException

from services.combat_banishment_return_hazard_service import has_unfinished_returns
from services.combat_command_service import combat_receipt, remember_combat_response
from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state, save_turn_state

AI_FIELDS = ('ai_return', 'ai_return_complete', 'ai_turn_resumable', 'next_turn_index', 'round_number')


def ai_return_fields(response):
    return {key: deepcopy(response.get(key)) for key in AI_FIELDS} if response.get('ai_return') else {}


def identity(combat_id, token):
    return f'ai-return:{combat_id}:{token}'


async def replay_ai_return(db, session, combat, req):
    """A pending/final receipt is readable before mutation guards, after auth."""
    combat_id = req.combat_id or (str(combat.id) if combat else None)
    valid_turn = combat and 0 <= (combat.current_turn_index or 0) < len(combat.turn_order or [])
    token = req.expected_turn_token or (turn_token(combat) if valid_turn else None)
    record = combat_receipt(session, identity(combat_id, token)) if combat_id and token else None
    result = deepcopy(record.response) if record and record.response else None
    if result and (result.get('ai_return_complete') or
            (result.get('banishment_return') or {}).get('pending_reaction_id')):
        return result
    if req.combat_id and (not combat or req.combat_id != str(combat.id)):
        raise HTTPException(409, 'AI原战斗已改变，请刷新。')
    return None


async def begin_ai_return(db, *, session, combat, actor_id, token, response,
        continuation=None, completed_turn=False):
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
    frame['previous_returns'] = deepcopy((old.response or {}).get('banishment_return') or {}) if old else {}
    save_command_frame(combat, frame)
    return await finish_return_command(db, session=session, combat=combat)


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
    over, outcome = False, None
    if frame.get('completed_turn'):
        while True:
            over, outcome = await check_ai_outcome(db, session, combat)
            if not has_unfinished_returns(combat):
                break
            prompt = await _begin_return_consequences(db, session=session, combat=combat,
                owner_id=frame['turn']['actor_id'], after={'kind': 'banishment_command', 'command_id': frame['id']})
            if prompt:
                return {}, prompt
    return {'ai_turn_resumable': not frame.get('completed_turn'),
        'ai_return_complete': bool(frame.get('completed_turn')),
        'combat_over': over, 'outcome': outcome}, None


async def update_ai_return_receipt(db, *, session, combat, actor_id, token, result):
    key = identity(str(combat.id), token)
    old = combat_receipt(session, key)
    if not old or not old.response:
        return result
    from api.combat._shared import _build_combat_snapshot
    from services.state_revision_service import combat_revision_after_commit
    from services.combat_banishment_return_command_service import refresh_return_command_receipts
    complete = bool((result.get('combat_over') or token != turn_token(combat))
        and not (result.get('banishment_return') or {}).get('pending_reaction_id'))
    response = {'pending_save': False, 'pending_movement': False, 'awaiting_attack': False,
        'player_can_react': False, 'pending_return_placement': False, 'reaction_prompt': None,
        **deepcopy(result), 'ai_return': True,
        'banishment_return': deepcopy(result.get('banishment_return') or old.response['banishment_return']),
        'ai_return_complete': complete, 'ai_turn_resumable': not complete and not result.get('reaction_prompt'),
        'combat_revision': combat_revision_after_commit(db, session),
        'combat': None if result.get('combat_over') else await _build_combat_snapshot(
            db, session, combat, viewer_character_id=actor_id)}
    if response['banishment_return'].get('pending_reaction_id'):
        response['ai_turn_resumable'] = False
    from services.combat_banishment_return_attack_service import refresh_attack_return_state
    await refresh_attack_return_state(db, session, combat, response, actor_id)
    from services.combat_banishment_return_command_service import command_frame, save_command_frame
    frame = command_frame(combat)
    if frame and frame['kind'] == 'ai_attack' and frame['key'] == key:
        frame['response'] = deepcopy(response)
        save_command_frame(combat, frame)
    remember_combat_response(session, key=key, combat_id=str(combat.id), actor_id=actor_id,
        payload={'combat_id': str(combat.id), 'expected_turn_token': token}, response=response)
    await refresh_return_command_receipts(db, session, combat, key, response)
    return response
