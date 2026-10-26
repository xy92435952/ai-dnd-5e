"""Protection before a player's two-step attack; never borrow the guard's authority."""
from copy import deepcopy

from fastapi import HTTPException
from sqlalchemy import select

from models import Character, CombatState, GameLog
from services.combat_command_service import combat_receipt, remember_combat_response, replay_for_current_operator
from services.combat_death_save_service import turn_token
from services.combat_protection_service import offer_protection
from services.combat_reaction_command_service import reaction_command_payload
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.state_revision_service import atomic_combat_batch, combat_revision_after_commit, commit_revisioned

FRAME = 'pending_attack_declaration'


class AttackProtectionPending(Exception):
    def __init__(self, frame, prompt):
        self.frame, self.prompt = frame, prompt
        super().__init__('Attack awaits Protection')


def save_declaration(combat, actor_id, frame):
    state = get_turn_state(combat, actor_id)
    if frame:
        state[FRAME] = deepcopy(frame)
    else:
        state.pop(FRAME, None)
    save_turn_state(combat, actor_id, state)


async def prepare_active_protection(db, session, combat, actor, target, req, payload, *, continuation=None):
    if target.is_enemy:
        return None
    character = await db.get(Character, target.id)
    frame = deepcopy(continuation) if continuation else {
        'combat_id': str(combat.id), 'turn_token': turn_token(combat), 'target_id': str(target.id),
        'request': req.model_dump(), 'payload': payload, 'receipts': [],
        'protection': {'parent_kind': 'active_attack', 'attack_index': 0}}
    prompt = await offer_protection(db, session, combat, actor, character, frame['protection'])
    save_declaration(combat, actor.id, frame if prompt else None)
    if prompt:
        raise AttackProtectionPending(frame, prompt)
    return frame['protection'].get('effect')


async def save_waiting_attack(db, session, combat, actor, req, payload, *, prompt=None, cancelled=None):
    from api.combat._shared import _broadcast_combat
    from schemas.ws_events import CombatUpdate
    narration = (f'{actor.name} 的原攻击已取消：{cancelled}；尚未掷骰。' if cancelled else
        f'{actor.name} 已声明攻击，等待护卫选择，尚未掷骰。')
    target = await db.get(Character, req.target_id)
    response = {'action': 'attack_roll', 'actor_id': str(actor.id), 'attacker_name': actor.name,
        'combat_id': str(combat.id), 'combat_revision': combat_revision_after_commit(db, session),
        'target_id': req.target_id, 'target_name': target.name if target else '原目标',
        'hit': False, 'pending_attack_id': None, 'awaiting_attack': not bool(cancelled),
        'pending_save': bool(prompt), 'reaction_prompt': prompt, 'narration': narration,
        'resolution': 'interrupted' if cancelled else 'before_attack',
        'turn_state': {k: v for k, v in get_turn_state(combat, actor.id).items() if k != FRAME},
        'dice_result': {'type': 'attack_declaration', 'actor_id': str(actor.id), 'target_id': req.target_id,
            'attack': {}, 'attack_rolled': False, 'awaiting_attack': not bool(cancelled)}}
    remember_combat_response(session, key=f'attack:{req.request_id}', combat_id=str(combat.id),
        actor_id=str(actor.id), payload=payload, response=response)
    db.add(GameLog(session_id=session.id, role='player', log_type='combat', content=narration,
        dice_result=response['dice_result']))
    await commit_revisioned(db, session, session_changed=False, combat_changed=True)
    await _broadcast_combat(session, combat, CombatUpdate(action='attack_roll', actor_id=str(actor.id),
        actor_name=actor.name, target_id=req.target_id, narration=narration,
        dice_result=response['dice_result'], reaction_prompt=prompt), db=db)
    return response


async def finish_active_protection(db, *, session_id, req, user_id, resolve_reaction):
    from api.deps import get_session_or_404, assert_session_access
    from api.combat._shared import _broadcast_combat, _project_combat_event_for_user
    from api.combat.attack_rolls import _execute_attack_roll
    from api.combat.schemas import AttackRollRequest
    from schemas.ws_events import CombatUpdate
    from services.combat_legendary_continuation_service import finish_legendary_reaction

    session = await get_session_or_404(session_id, db)
    await assert_session_access(session, user_id, db)
    combat = await db.scalar(select(CombatState).where(CombatState.session_id == session_id))
    frames = [(actor_id, state[FRAME]) for actor_id, state in (combat.turn_states or {}).items()
        if state.get(FRAME)] if combat else []
    if not frames:
        return await finish_legendary_reaction(db, session_id=session_id, req=req,
            user_id=user_id, resolve_reaction=resolve_reaction)
    payload, key = reaction_command_payload(req), f'reaction:{req.pending_reaction_id}'
    replay = await replay_for_current_operator(db, session, user_id, key, payload)
    if replay is not None:
        return await _project_combat_event_for_user(db, session, user_id, replay)
    actor_id, frame = frames[0]
    if (req.combat_id != frame['combat_id'] or frame['turn_token'] != turn_token(combat)
            or req.pending_reaction_id != frame['protection'].get('pending_id')):
        raise HTTPException(409, '请先完成原攻击的护卫选择。')
    original = AttackRollRequest(**frame['request'])
    with atomic_combat_batch(db):
        response = await resolve_reaction(session_id, req, db, user_id)
        frame = deepcopy(get_turn_state(combat, actor_id)[FRAME])
        frame['receipts'].append({'key': key, 'actor_id': req.character_id, 'payload': payload})
        resolved = bool(frame['protection'].get('resolved'))
        if resolved:
            # The saved declaration already authorizes this exact attack. The guard
            # may never choose its target, weapon, resource options or damage.
            if frame['protection'].get('cancelled') == 'participant_absent':
                actor = await db.get(Character, actor_id)
                save_declaration(combat, actor_id, None)
                root = await save_waiting_attack(db, session, combat, actor, original, frame['payload'],
                    cancelled='攻击者或目标已离场')
            else:
                root = await _execute_attack_roll(session_id, original, db, user_id, continuation=frame)
        else:
            save_declaration(combat, actor_id, frame)
            root = deepcopy(combat_receipt(session, f'attack:{original.request_id}').response)
            root.update(reaction_prompt=response.get('reaction_prompt'),
                combat_revision=combat_revision_after_commit(db, session))
            remember_combat_response(session, key=f'attack:{original.request_id}', combat_id=str(combat.id),
                actor_id=actor_id, payload=frame['payload'], response=root)
        # Completion hands control back to the original two-step attack. Snapshot
        # recovery owns any later maneuver/damage prompt, not a guard's old receipt.
        for origin in frame['receipts']:
            record = combat_receipt(session, origin['key'])
            child = deepcopy(record.response)
            child.update(combat_revision=combat_revision_after_commit(db, session),
                awaiting_attack=not resolved, pending_save=not resolved,
                attack_roll_resumed=resolved, reaction_prompt=None if resolved else response.get('reaction_prompt'))
            child['turn_state'] = {k: v for k, v in get_turn_state(combat, origin['actor_id']).items() if k != FRAME}
            if resolved and origin['key'] == key:
                child['narration'] = f'{child.get("narration", "")} {root.get("narration", "")}'.strip()
                attack = (root.get('dice_result') or {}).get('attack')
                if attack and attack.get('d20') is not None:
                    child['dice_result'] = {**(child.get('dice_result') or {}), 'attack': deepcopy(attack)}
                    rolls = attack.get('d20_rolls') or [attack['d20']]
                    child['dice_roll'] = {'faces': 20, 'result': attack['d20'], 'rolls': rolls,
                        'count': len(rolls), 'label': '原攻击的命中检定'}
            remember_combat_response(session, key=origin['key'], combat_id=str(combat.id),
                actor_id=origin['actor_id'], payload=origin['payload'], response=child)
            if origin['key'] == key:
                response = child
    await commit_revisioned(db, session, session_changed=False, combat_changed=True)
    await _broadcast_combat(session, combat, CombatUpdate(action='reaction', actor_id=req.character_id,
        narration=response.get('narration'), reaction_type=req.reaction_type,
        reaction_prompt=response.get('reaction_prompt'), reaction_effect=response.get('reaction_effect'),
        dice_result=response.get('dice_result')), db=db)
    return await _project_combat_event_for_user(db, session, user_id, response)
