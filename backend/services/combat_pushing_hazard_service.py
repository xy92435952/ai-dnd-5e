"""A pushing maneuver resumes after its destination's saved hazard choice."""
from contextlib import nullcontext
from copy import deepcopy

from fastapi import HTTPException

from models import Character, GameLog
from services.combat_active_aftermath_service import FRAME, refresh_aftermath
from services.combat_command_service import combat_receipt
from services.combat_death_save_service import turn_token
from services.combat_hazard_decision_service import hazard_choice_response
from services.combat_hazard_service import hazard_result_to_log_text
from services.combat_pushing_service import advance_pushing
from services.combat_turn_state_service import get_turn_state
from services.state_revision_service import atomic_combat_batch, COMBAT_BATCH_KEY, commit_revisioned


async def refresh_pushing_states(db, session, combat, source, target, root):
    from services.combat_active_aftermath_service import live_target_state
    from services.combat_pushing_service import _entity
    updates = {str(state['target_id']): deepcopy(state) for state in root.get('target_results', [])
        if state.get('target_id')}
    for actor, field in ((source, 'actor_state'), (target, 'target_state')):
        identity = str(actor['id'] if isinstance(actor, dict) else actor.id)
        current = {**live_target_state(actor), 'position': deepcopy(combat.entity_positions.get(identity))}
        root[field] = {**root.get(field, {}), **current}
        updates[identity] = {**updates.get(identity, {}), **current}
    for identity, state in updates.items():
        if identity not in (combat.entity_positions or {}):
            continue
        actor = await _entity(db, session, (session.game_state or {}).get('enemies', []), identity)
        state.update(**live_target_state(actor), position=deepcopy(combat.entity_positions[identity]))
    target_id = str(target['id'] if isinstance(target, dict) else target.id)
    root['target_state'].update(updates[target_id])
    root.update(target_new_hp=root['target_state']['hp_current'], target_results=list(updates.values()),
        entity_positions=deepcopy(combat.entity_positions))
    root['maneuver_effect']['target_results'] = deepcopy(root['target_results'])


async def advance_saved_push(db, *, session, combat, frame, root):
    effect = await advance_pushing(db, session=session, combat=combat, pending=frame['pending'],
        enemies=list((session.game_state or {}).get('enemies', [])), target_state=root['target_state'],
        progress=frame['pushing'])
    update_push_result(combat, root, effect)
    if not effect.get('pending_movement'):
        frame.pop('pushing', None)


def update_push_result(combat, root, effect):
    previous = root.get('maneuver_effect') or {}
    root['narration'] = root['narration'].removesuffix(' ' + previous.get('narration', '')) + ' ' + effect['narration']
    root.update(maneuver_effect=deepcopy(effect), target_new_hp=root['target_state'].get('hp_current'),
        target_results=deepcopy([*root.get('target_results', []), *effect['target_results']]),
        entity_positions=deepcopy(combat.entity_positions),
        pending_movement=bool(effect.get('pending_movement')))


async def resume_pushing_hazard(db, *, session, combat, character, req, continuation, save):
    from services.combat_hazard_absence_service import hazard_position_matches
    from api.combat._shared import _broadcast_combat
    from schemas.ws_events import CombatUpdate
    owner = continuation.get('owner_id')
    frame = deepcopy(get_turn_state(combat, owner).get(FRAME) or {})
    pending, progress = frame.get('pending') or {}, frame.get('pushing') or {}
    if (frame.get('combat_id') != str(combat.id) or frame.get('turn_token') != turn_token(combat)
            or pending.get('pending_attack_id') != continuation.get('pending_attack_id')
            or str(pending.get('target_id')) != str(character.id) or progress.get('phase') != 'hazard'
            or progress.get('cursor') != continuation.get('cursor')
            or req.target_id not in {None, str(character.id)} or req.pending_spell_id
            or not hazard_position_matches(combat, character, continuation)
            or progress.get('position') != continuation['position']):
        raise HTTPException(409, '推离危险豁免所属攻击、进度或位置已经改变，请刷新。')
    source = await db.get(Character, owner)
    record = combat_receipt(session, f"damage:{pending['pending_attack_id']}")
    if (not source or not record or record.response is None
            or str(source.session_id) != str(session.id) or str(character.session_id) != str(session.id)):
        raise HTTPException(409, '推离攻击的参与角色或伤害回执已经改变，请刷新。')
    root = deepcopy(record.response)
    with nullcontext() if db.sync_session.info.get(COMBAT_BATCH_KEY) else atomic_combat_batch(db):
        from services.combat_hazard_concentration_service import apply_hazard_with_concentration
        hazard, prompt = await apply_hazard_with_concentration(db, session=session, combat=combat,
            character=character, continuation=continuation, save=save, req=req)
        if not prompt:
            progress['result']['hazards'].append(hazard)
            progress['phase'] = 'ready'
        narration = hazard_result_to_log_text(hazard)
        response = {**hazard_choice_response(character, req, hazard, save, narration, prompt=prompt,
            concentration=bool(continuation.get('completed_hazard'))),
            'actor_id': str(character.id), 'attack_roll_resumed': True, 'combat_id': str(combat.id)}
        response = await refresh_aftermath(db, session=session, combat=combat, character=character,
            req=req, source=source, target=character, frame=frame, root=root, response=response)
        from services.combat_hazard_concentration_service import refresh_hazard_receipts
        refresh_hazard_receipts(session, combat, continuation, response)
        if not prompt:
            db.add(GameLog(session_id=session.id, role='system', log_type='combat', content=response['narration'],
                dice_result=response['dice_result']))
        # refresh_aftermath owns both the root damage receipt and all child receipts.
    await commit_revisioned(db, session, session_changed=bool(root.get('combat_over')), combat_changed=True)
    await _broadcast_combat(session, None if root.get('combat_over') else combat,
        CombatUpdate(action='saving_throw', actor_id=str(character.id), actor_name=character.name,
            target_id=str(character.id), target_state=response['target_state'], actor_state=response['actor_state'],
            narration=response['narration'], dice_result=response['dice_result'], maneuver_effect=root['maneuver_effect'],
            target_results=root.get('target_results', []), reaction_prompt=response.get('reaction_prompt'),
            pending_save=response['pending_save'], pending_pushing=response['pending_pushing'],
            pending_movement=response['pending_movement'], combat_over=root.get('combat_over', False),
            outcome=root.get('outcome')), db=db)
    return response
