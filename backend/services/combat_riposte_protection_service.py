"""A paid Riposte waits before rolling; its enclosing move/command owns the transaction."""
from copy import deepcopy

from fastapi import HTTPException
from sqlalchemy import select

from models import Character, CombatState, GameLog
from services.combat_command_service import combat_receipt, remember_combat_response, replay_for_current_operator
from services.combat_death_save_service import turn_token
from services.combat_protection_service import offer_protection
from services.combat_reaction_command_service import reaction_command_payload, project_pending_reactions
from services.combat_temporary_hp_service import build_character_target_state
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.state_revision_service import combat_revision_after_commit

FRAME = 'pending_riposte_resolution'


class RiposteProtectionPending(Exception):
    def __init__(self, frame, prompt):
        self.frame, self.prompt = frame, prompt
        super().__init__('Riposte awaits Protection')


def save_frame(combat, actor_id, frame):
    state = get_turn_state(combat, actor_id)
    if frame:
        state[FRAME] = deepcopy(frame)
    else:
        state.pop(FRAME, None)
    save_turn_state(combat, actor_id, state)


async def before_riposte(db, session, combat, actor, target, pending, req, maneuver, continuation):
    if target.is_enemy:
        return None
    character = await db.get(Character, target.id)
    frame = deepcopy(continuation) if continuation else {
        'combat_id': str(combat.id), 'turn_token': turn_token(combat), 'target_id': str(target.id),
        'request': req.model_dump(), 'payload': reaction_command_payload(req),
        'pending': deepcopy(pending), 'maneuver': deepcopy(maneuver), 'phase': 'before_attack', 'receipts': [],
        'protection': {'parent_kind': 'riposte', 'attack_index': 0,
            **{key: pending[key] for key in ('movement_owner_id', 'commanders_owner_id') if pending.get(key)}}}
    prompt = await offer_protection(db, session, combat, actor, character, frame['protection'])
    if prompt:
        save_frame(combat, actor.id, frame)
        raise RiposteProtectionPending(frame, prompt)
    if continuation:
        frame['phase'] = 'effects'
        save_frame(combat, actor.id, frame)
    return frame['protection'].get('effect')


def waiting_response(db, session, combat, actor, req, frame, *, prompt=None, cancelled=None):
    from services.combat_move_continuation_service import public_move_state
    if cancelled:
        frame['phase'] = 'effects'
        save_frame(combat, actor.id, frame)
    narration = (f'{actor.name}的反击无法继续：{cancelled}；尚未掷骰。' if cancelled else
        f'{actor.name}已支付反应与优势骰，等待护卫选择，尚未掷反击攻击骰。')
    effect = {'type': 'reaction', 'reaction_type': 'riposte', 'target_id': frame['target_id'],
        'trigger_attack': frame['pending']['attack'], 'attack_rolled': False, 'awaiting_attack': bool(prompt),
        'resolution': 'interrupted' if cancelled else 'before_attack', 'damage': 0 if cancelled else None,
        'maneuver': frame['maneuver'], 'superiority_dice_remaining': actor.class_resources['superiority_dice_remaining']}
    response = {'action': 'reaction', 'actor_id': str(actor.id), 'combat_id': str(combat.id),
        'combat_revision': combat_revision_after_commit(db, session), 'reaction_type': req.reaction_type,
        'pending_reaction_id': req.pending_reaction_id, 'reaction_resolved': True, 'reaction_prompt': prompt,
        'pending_save': bool(prompt), 'awaiting_attack': bool(prompt), 'narration': narration,
        'reaction_effect': effect, 'dice_result': deepcopy(effect),
        'turn_state': public_move_state(get_turn_state(combat, actor.id)),
        'actor_state': build_character_target_state(actor), 'class_resources': dict(actor.class_resources or {}),
        'combat_over': False, 'outcome': None}
    remember_combat_response(session, key=f'reaction:{req.pending_reaction_id}', combat_id=str(combat.id),
        actor_id=str(actor.id), payload=frame['payload'], response=response)
    db.add(GameLog(session_id=session.id, role='player', content=narration, log_type='combat', dice_result=effect))
    return response


async def finish_riposte_protection(session_id, req, db, user_id, *, resolve_reaction):
    """Runs inside the existing movement/Commander batch, before that parent resumes."""
    from api.deps import get_session_or_404, assert_session_access
    from api.combat._shared import _project_combat_event_for_user
    from api.combat.schemas import ReactionRequest
    from services.combat_riposte_service import resolve_riposte, refresh_riposte_receipt
    from services.combat_move_continuation_service import public_move_state
    session = await get_session_or_404(session_id, db)
    await assert_session_access(session, user_id, db)
    combat = await db.scalar(select(CombatState).where(CombatState.session_id == session_id))
    frames = [(actor_id, state[FRAME]) for actor_id, state in (combat.turn_states or {}).items()
        if state.get(FRAME)] if combat else []
    if not frames:
        return await resolve_reaction(session_id, req, db, user_id)
    payload, key = reaction_command_payload(req), f'reaction:{req.pending_reaction_id}'
    replay = await replay_for_current_operator(db, session, user_id, key, payload)
    if replay is not None:
        return await _project_combat_event_for_user(db, session, user_id, replay)
    actor_id, frame = frames[0]
    if req.combat_id != frame['combat_id'] or frame['turn_token'] != turn_token(combat):
        raise HTTPException(409, '反击所属战斗或回合已改变，请刷新。')
    response = await resolve_reaction(session_id, req, db, user_id)
    frame = deepcopy(get_turn_state(combat, actor_id)[FRAME])
    frame['receipts'].append({'key': key, 'actor_id': req.character_id, 'payload': payload})
    save_frame(combat, actor_id, frame)
    if frame['phase'] == 'before_attack' and frame['protection'].get('resolved'):
        actor = await db.get(Character, actor_id)
        if not actor or str(actor.session_id) != str(session.id):
            raise HTTPException(409, '原反击者已不属于当前战役。')
        resumed = await resolve_riposte(db, session=session, combat=combat, character=actor,
            req=ReactionRequest(**frame['request']), continuation=frame)
        frame = deepcopy(get_turn_state(combat, actor_id)[FRAME])
        response['narration'] = f'{response.get("narration", "")} {resumed["narration"]}'.strip()
        if resumed.get('dice_roll'):
            response.update(dice_roll=deepcopy(resumed['dice_roll']), target_state=deepcopy(resumed.get('target_state')))
            response['dice_result'] = {**(response.get('dice_result') or {}),
                'attack': deepcopy(resumed['reaction_effect']['attack'])}
    origin = {'key': f'reaction:{frame["request"]["pending_reaction_id"]}', 'actor_id': actor_id,
        'target_id': frame['target_id'], 'payload': frame['payload']}
    projected = await project_pending_reactions(db, combat)
    prompts = []
    for state in projected.values():
        for name in ('pending_protection', 'pending_indomitable'):
            pending = state.get(name) or {}
            saved_origin = ((pending.get('continuation') or {}).get('pending_hit') or {}).get('riposte_origin') or {}
            if (name == 'pending_protection' and pending.get('parent_kind') == 'riposte'
                    and pending.get('attacker_id') == actor_id) or saved_origin.get('key') == origin['key']:
                prompts.append(pending)
    prompt = next((item for item in prompts if item.get('reactor_character_id') == req.character_id), None)
    prompt = prompt or next(iter(prompts), None)
    save_frame(combat, actor_id, frame if prompts else None)
    if frame['phase'] != 'before_attack':
        target = await db.get(Character, frame['target_id'])
        if target and str(target.session_id) == str(session.id):
            await refresh_riposte_receipt(db, session, combat, origin, reactor_id=req.character_id,
                concentration_check=response.get('concentration_check'))
    waiting = {'pending_save': bool(prompts), 'reaction_prompt': prompt,
        'awaiting_attack': frame['phase'] == 'before_attack', 'combat_revision': combat_revision_after_commit(db, session)}
    for receipt in [origin, *frame['receipts']]:
        record = combat_receipt(session, receipt['key'])
        child = deepcopy(response if receipt['key'] == key else record.response)
        actor = await db.get(Character, receipt['actor_id'])
        child.update(waiting, turn_state=public_move_state(get_turn_state(combat, receipt['actor_id'])))
        if actor and str(actor.session_id) == str(session.id):
            child.update(actor_state=build_character_target_state(actor), class_resources=dict(actor.class_resources or {}))
        remember_combat_response(session, key=receipt['key'], combat_id=str(combat.id),
            actor_id=receipt['actor_id'], payload=receipt['payload'], response=child)
        if receipt['key'] == key:
            response = child
    return response
