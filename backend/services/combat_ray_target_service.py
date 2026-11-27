"""Choose the next paid ray before rolling it, independently of reaction economy."""
from contextlib import nullcontext
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException

from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.state_revision_service import COMBAT_BATCH_KEY, atomic_combat_batch, commit_revisioned


async def project_ray_target_choice(db, session, combat, caster, prompt):
    from services.combat_core_spell_service import resolve_target, field
    from services.combat_ray_spell_service import validate_ray_targets
    from services.combat_action_rules_service import action_blocking_reasons
    result = {**deepcopy(prompt), 'options': [], 'can_react': True}
    if not caster or caster.hp_current <= 0 or action_blocking_reasons(caster):
        return result
    enemies = list((session.game_state or {}).get('enemies') or [])
    enemy_ids = {str(e['id']) for e in enemies}
    for target_id in (combat.entity_positions or {}):
        try:
            await validate_ray_targets(db, caster=caster, caster_id=str(caster.id), session=session,
                combat=combat, enemies=enemies, targets=[target_id], check_casting=False)
        except HTTPException:
            continue
        target = await resolve_target(db, enemies, target_id)
        result['options'].append({'type': 'ray_target', 'target_id': target_id,
            'character_id': str(caster.id), 'label': f"射向 {field(target, 'name', target_id)}"
                + ('（友方，会造成伤害）' if target_id not in enemy_ids else ''),
            'cost': '继续已支付的施法；不额外消耗动作、反应或法术位'})
    return result


async def stage_ray_target_choice(db, *, session, combat, caster, pending, spell):
    from services.character_control_service import is_ai_controlled
    seq = pending['ray_sequence']
    if (seq.get('targeting') != 'sequential' or seq['index'] <= seq.get('selected_index', 0)
            or is_ai_controlled(session, caster)):
        return
    from services.combat_spell_hit_reaction_service import stage_spell_hit
    prompt = {'trigger': 'ray_target_choice', 'resolution_stage': 'between_ray_attacks',
        'pending_reaction_id': f'ray_target_{uuid4().hex}', 'combat_id': str(combat.id),
        'reactor_character_id': str(caster.id), 'reactor_name': caster.name, 'can_react': True,
        'ray_progress': {'current': seq['index'] + 1, 'total': len(seq['targets'])},
        'ray_results': deepcopy(seq['results']), 'ray_wait_kind': 'target',
        'context': f"已结算{seq['index']}束射线。选择第{seq['index'] + 1}/{len(seq['targets'])}束的目标，再掷攻击骰；不额外消耗动作、反应或法术位。也可停止剩余射线，已付成本不退还。"}
    ready = pending['ray_cast_state']['origin'].get('ready_action')
    if ready:
        prompt['movement_owner_id'] = ready.get('_movement_owner_id') or ready['target_id']
    prompt = await project_ray_target_choice(db, session, combat, caster, prompt)
    state = get_turn_state(combat, caster.id)
    state['pending_attack_reaction'] = prompt
    save_turn_state(combat, caster.id, state)
    await stage_spell_hit(db, session=session, combat=combat, caster=caster, pending=pending,
        spell=spell, cast_state=pending['ray_cast_state'], after_prompt=prompt)


async def resolve_ray_target_choice(db, *, session, combat, character, req, user_id):
    from api.combat._shared import _broadcast_combat
    from schemas.ws_events import CombatUpdate
    from services.combat_command_service import combat_receipt, remember_combat_response
    from services.combat_reaction_command_service import reaction_command_payload
    from services.combat_ray_concentration_service import load_ray_frame, continue_ray_frame
    from services.combat_ray_spell_service import has_paid_ray_defense, validate_ray_targets
    state = get_turn_state(combat, character.id)
    prompt = state.get('pending_attack_reaction') or {}
    family = 'ready' if state.get('pending_ready_spell_hit') else 'character'
    origin = {'caster_id': str(character.id), 'family': family}
    frame, context, pending = load_ray_frame(combat, origin)
    seq = pending.get('ray_sequence') or {}
    if (req.pending_spell_id or req.combat_id != str(combat.id) or req.reaction_type not in {'ray_target', 'decline'}
            or prompt.get('pending_reaction_id') != req.pending_reaction_id
            or frame.get('pending_reaction_id') != req.pending_reaction_id
            or frame.get('turn_token') != turn_token(combat) or seq.get('targeting') != 'sequential'
            or seq.get('index', -1) + 1 != (prompt.get('ray_progress') or {}).get('current')):
        raise HTTPException(409, '待选择的射线已经变化，请刷新。')
    cast_origin = (context.get('cast_state') or {}).get('origin') or {}
    active_ray = family == 'character' and cast_origin.get('source') == 'spell_confirm'
    if active_ray:
        from services.enemy_spell_shield_counterspell_service import require_active_ray_parent_receipts
        require_active_ray_parent_receipts(session, str(combat.id), str(character.id), pending, cast_origin)
    projected = await project_ray_target_choice(db, session, combat, character, prompt)
    if req.reaction_type == 'ray_target':
        if req.target_id not in {o['target_id'] for o in projected['options']}:
            raise HTTPException(409, '该目标已不适用于下一束射线，请重新选择或停止剩余射线。')
        await validate_ray_targets(db, caster=character, caster_id=str(character.id), session=session,
            combat=combat, enemies=list((session.game_state or {}).get('enemies') or []),
            targets=[req.target_id], check_casting=False)
        seq['targets'][seq['index']] = req.target_id
        seq['selected_index'] = seq['index']
    else:
        if req.target_id is not None:
            raise HTTPException(409, '停止剩余射线不应包含新的目标。')
        seq['stopped'] = True
    effect = {'hit_blocked': False, 'ray_target_choice': True, 'target_id': req.target_id,
        'stopped': bool(seq.get('stopped'))}
    with (nullcontext() if db.sync_session.info.get(COMBAT_BATCH_KEY) else atomic_combat_batch(db)):
        state.pop('pending_attack_reaction', None)
        save_turn_state(combat, character.id, state)
        answer = await continue_ray_frame(db, session=session, combat=combat, character=character,
            req=req, origin=origin, frame=frame, context=context, pending=pending, effect=effect, user_id=user_id)
        answer.update(actor_id=str(character.id), reaction_type=req.reaction_type,
            pending_reaction_id=req.pending_reaction_id)
        remember_combat_response(session, key=f'reaction:{req.pending_reaction_id}', combat_id=str(combat.id),
            actor_id=str(character.id), payload=reaction_command_payload(req), response=answer)
        event_prompt = answer.get('reaction_prompt')
        shield_wait = active_ray and bool(answer.get('pending_counterspell'))
        shield_progress = shield_wait or (active_ray and has_paid_ray_defense(pending))
        if shield_wait or (shield_progress and answer.get('pending_save')):
            # A later choice may belong to someone other than the selector.
            # The saved confirmation supplies the raw prompt for WS projection.
            root = combat_receipt(session, cast_origin['receipt_key'])
            saved_prompt = (root.response or {}).get('reaction_prompt') if root else None
            if shield_wait and not saved_prompt:
                raise HTTPException(409, '原灼热射线的敌方防御等待已改变，请刷新。')
            event_prompt = saved_prompt or event_prompt
    shield_fields = {flag: bool(answer.get(flag)) for flag in ('pending_counterspell', 'pending_defense',
        'pending_concentration', 'pending_after_damage')} if shield_progress else {}
    await commit_revisioned(db, session, session_changed=bool(answer.get('combat_over')), combat_changed=True)
    await _broadcast_combat(session, combat, CombatUpdate(action='reaction', actor_id=str(character.id),
        reaction_type=req.reaction_type, narration=answer.get('narration'),
        reaction_prompt=event_prompt, target_results=answer.get('target_results', []),
        pending_save=answer.get('pending_save', False), combat_over=answer.get('combat_over', False),
        outcome=answer.get('outcome'), **shield_fields), db=db)
    return answer
