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
from services.state_revision_service import combat_revision_after_commit, commit_revisioned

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
    if cancelled == 'participant_absent':
        from services.combat_reaction_attack_absence_service import cancelled_reaction_effect
        effect.update(cancelled_reaction_effect(frame))
        narration = f'{actor.name}的反击参与者已离场，结束原攻击，保留原骰点和已付成本。'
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
    from services.state_revision_service import COMBAT_BATCH_KEY, atomic_combat_batch
    combat = await db.scalar(select(CombatState).where(CombatState.session_id == session_id))
    if combat:
        from api.deps import get_session_or_404, assert_session_access
        from services.riposte_defense_counterspell_service import owns_defense_request
        session = await get_session_or_404(session_id, db)
        await assert_session_access(session, user_id, db)
        if await owns_defense_request(db, session, combat, get_turn_state(combat, req.character_id), req):
            return await resolve_reaction(session_id, req, db, user_id)
    own_batch = bool(combat and any(state.get(FRAME, {}).get('weapon_dice')
        for state in (combat.turn_states or {}).values()) and not db.sync_session.info.get(COMBAT_BATCH_KEY))
    if not own_batch:
        return await _finish_riposte_protection(session_id, req, db, user_id, resolve_reaction=resolve_reaction)
    from api.deps import get_session_or_404, assert_session_access
    from api.combat._shared import _project_combat_event_for_user
    from services.combat_outcome_service import check_and_cleanup_combat_outcome
    from services.combat_service import CombatService
    session = await get_session_or_404(session_id, db)
    await assert_session_access(session, user_id, db)
    replay = await replay_for_current_operator(db, session, user_id,
        f'reaction:{req.pending_reaction_id}', reaction_command_payload(req))
    if replay is not None:
        return await _project_combat_event_for_user(db, session, user_id, replay)
    receipts = []
    for actor_id, state in combat.turn_states.items():
        frame = state.get(FRAME)
        if frame:
            receipts.extend([{'key': f'reaction:{frame["request"]["pending_reaction_id"]}',
                'actor_id': actor_id, 'payload': frame['payload']}, *frame['receipts']])
    with atomic_combat_batch(db):
        result = await _finish_riposte_protection(session_id, req, db, user_id, resolve_reaction=resolve_reaction)
        over, outcome = await check_and_cleanup_combat_outcome(db, session=session, session_id=session.id,
            enemies=list((session.game_state or {}).get('enemies', [])), check_combat_over=CombatService().check_combat_over)
        if over:
            result.update(combat_over=True, outcome=outcome)
            for receipt in receipts:
                record = combat_receipt(session, receipt['key'])
                if record and record.response:
                    final = {**deepcopy(record.response), 'combat_over': True, 'outcome': outcome}
                    remember_combat_response(session, key=receipt['key'], combat_id=str(combat.id),
                        actor_id=receipt['actor_id'], payload=receipt['payload'], response=final)
        remember_combat_response(session, key=f'reaction:{req.pending_reaction_id}', combat_id=str(combat.id),
            actor_id=str(req.character_id), payload=reaction_command_payload(req), response=result)
    await commit_revisioned(db, session, session_changed=over, combat_changed=True)
    from api.combat._shared import _broadcast_combat
    from schemas.ws_events import CombatUpdate
    await _broadcast_combat(session, None if over else combat, CombatUpdate(action='reaction', actor_id=req.character_id,
        reaction_type=req.reaction_type, **{key: result[key] for key in ('narration', 'reaction_prompt', 'pending_save',
            'reaction_effect', 'dice_result', 'target_state', 'actor_state', 'combat_over', 'outcome') if key in result}), db=db)
    return await _project_combat_event_for_user(db, session, user_id, result)


async def _finish_riposte_protection(session_id, req, db, user_id, *, resolve_reaction, saved_defense=False):
    """Runs inside the existing movement/Commander batch, before that parent resumes."""
    from api.deps import get_session_or_404, assert_session_access
    from api.combat._shared import _project_combat_event_for_user
    from api.combat.schemas import ReactionRequest
    from services.combat_riposte_service import resolve_riposte, refresh_riposte_receipt
    from services.combat_move_continuation_service import public_move_state
    from services.enemy_riposte_weapon_absorb_service import FLAG, KINDS, SHIELD_FLAG
    session = await get_session_or_404(session_id, db)
    await assert_session_access(session, user_id, db)
    combat = await db.scalar(select(CombatState).where(CombatState.session_id == session_id))
    frames = [(actor_id, state[FRAME]) for actor_id, state in (combat.turn_states or {}).items()
        if state.get(FRAME)] if combat else []
    if not frames:
        return await resolve_reaction(session_id, req, db, user_id)
    payload, key = reaction_command_payload(req), f'reaction:{req.pending_reaction_id}'
    replay = None if saved_defense else await replay_for_current_operator(db, session, user_id, key, payload)
    if replay is not None:
        return await _project_combat_event_for_user(db, session, user_id, replay)
    actor_id, frame = frames[0]
    if req.combat_id != frame['combat_id'] or frame['turn_token'] != turn_token(combat):
        raise HTTPException(409, '反击所属战斗或回合已改变，请刷新。')
    check = get_turn_state(combat, req.character_id).get('pending_indomitable') or {}
    rebuke_check = ((check.get('continuation') or {}).get('pending_hit') or {}).get('reaction_spell_origin')
    response = await resolve_reaction(session_id, req, db, user_id)
    frame = deepcopy(get_turn_state(combat, actor_id)[FRAME])
    frame['receipts'].append({'key': key, 'actor_id': req.character_id, 'payload': payload})
    save_frame(combat, actor_id, frame)
    if frame['phase'] == 'weapon_dice_resolved' or (frame['phase'] == 'before_attack' and frame['protection'].get('resolved')):
        actor = await db.get(Character, actor_id)
        if not actor or str(actor.session_id) != str(session.id):
            raise HTTPException(409, '原反击者已不属于当前战役。')
        resumed = await resolve_riposte(db, session=session, combat=combat, character=actor,
            req=ReactionRequest(**frame['request']), continuation=frame)
        frame = deepcopy(get_turn_state(combat, actor_id)[FRAME])
        response['narration'] = f'{response.get("narration", "")} {resumed["narration"]}'.strip()
        response.update({key: deepcopy(resumed[key]) for key in ('reaction_effect', 'target_state', 'dice_result') if key in resumed})
        if resumed.get('dice_roll'):
            response.update(dice_roll=deepcopy(resumed['dice_roll']), target_state=deepcopy(resumed.get('target_state')))
            response['dice_result'] = {**(response.get('dice_result') or {}),
                'attack': deepcopy(resumed['reaction_effect']['attack'])}
    origin = {'key': f'reaction:{frame["request"]["pending_reaction_id"]}', 'actor_id': actor_id,
        'target_id': frame['target_id'], 'payload': frame['payload']}
    projected = await project_pending_reactions(db, combat)
    prompts = []
    for state in projected.values():
        for name in ('pending_weapon_dice', 'pending_protection', 'pending_attack_reaction', 'pending_spell_reaction', 'pending_indomitable', 'pending_reaction_save'):
            pending = state.get(name) or {}
            saved_origin = (pending.get('riposte_origin') or (pending.get('continuation') or {}).get('riposte_origin')
                or ((pending.get('continuation') or {}).get('pending_hit') or {}).get('riposte_origin')
                or (((pending.get('continuation') or {}).get('pending_hit') or {}).get('reaction_spell_origin') or {}).get('riposte_origin') or {})
            if pending.get('instant_spell_id'):
                from services.instant_counterspell_service import windows
                window = windows(session).get(pending['instant_spell_id'])
                if window and window.cast_state.get('parent_kind') in {'riposte_hit', 'riposte_rebuke'}:
                    saved_origin = window.pending_snapshot.get('riposte_origin') or {}
                if window and window.cast_state.get('parent_kind') in KINDS:
                    saved_origin = {'key': window.cast_state['reaction_key']}
            if (name == 'pending_protection' and pending.get('parent_kind') == 'riposte'
                    and pending.get('attacker_id') == actor_id) or saved_origin.get('key') == origin['key'] or (
                    name == 'pending_weapon_dice' and pending.get('weapon_dice_parent') == 'riposte'
                    and pending.get('weapon_dice_owner_id') == actor_id):
                prompts.append(pending)
    prompt = next((item for item in prompts if item.get('reactor_character_id') == req.character_id), None)
    prompt = prompt or next(iter(prompts), None)
    save_frame(combat, actor_id, frame if prompts else None)
    if frame['phase'] == 'effects':
        target = await db.get(Character, frame['target_id'])
        if target and str(target.session_id) == str(session.id):
            await refresh_riposte_receipt(db, session, combat, origin, reactor_id=req.character_id,
                concentration_check=None if rebuke_check else response.get('concentration_check'))
    waiting = {'pending_save': bool(prompts), 'reaction_prompt': prompt,
        'pending_counterspell': bool(prompt and prompt.get('instant_spell_id')),
        'awaiting_attack': frame['phase'] in {'before_attack', 'weapon_dice'}, 'combat_revision': combat_revision_after_commit(db, session)}
    if prompt and (prompt.get(FLAG) or prompt.get(SHIELD_FLAG)):
        waiting.update(pending_defense=True, pending_damage=bool(prompt.get(FLAG)), ai_turn_resumable=False)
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
