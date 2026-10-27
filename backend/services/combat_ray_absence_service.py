"""Cancel only unapplied rays; saved hits and paid casts keep their identity."""
from copy import deepcopy

from services.combat_banishment_service import is_banished


def ray_defense(pending, combat=None):
    owners = ('spell_hit_owner_id', 'ai_spell_hit_owner_id', 'ready_spell_hit_owner_id')
    if pending.get('ray_progress') and any(pending.get(key) for key in owners):
        return True
    # Old Shield prompts omitted public ray progress. The saved cast is the
    # authority; don't turn every single-hit spell into a ray cancellation.
    from services.combat_turn_state_service import get_turn_state
    for owner in owners:
        if combat is None or not pending.get(owner):
            continue
        state = get_turn_state(combat, pending[owner])
        if owner == 'spell_hit_owner_id':
            context = state.get('pending_spell') or {}
        elif owner == 'ai_spell_hit_owner_id':
            context = (state.get('ai_spell_continuation') or {}).get('hit_resolution') or {}
        else:
            context = (state.get('pending_ready_spell_hit') or {}).get('context') or {}
            context = context.get('pending') or context
        if context.get('ray_sequence'):
            return True
    return False


async def cancelled_ray_defense(db, session, combat, character, incoming, req):
    from services.combat_incoming_attack_service import incoming_attack_absent
    if ray_defense(incoming, combat) and await incoming_attack_absent(db, session, character, incoming, combat=combat):
        from fastapi import HTTPException
        allowed = ({'shield', 'decline'} if incoming.get('resolution_stage') == 'before_hit_confirmation'
            else {'decline', 'absorb_elements', 'uncanny_dodge', 'cutting_words_damage', 'parry'})
        if req.reaction_type not in allowed:
            raise HTTPException(409, '所选反应不属于原射线的伤害阶段。')
        return {'hit_blocked': False, 'cancelled': True, 'cancellation_reason': 'participant_absent',
            'cancelled_action': 'ray_spell', 'damage_dealt': 0}
    return None


async def absent_ray_application(db, *, session, caster, target_id, checkpoint, enemies):
    # Once HP was applied, concentration and after-damage reactions must finish.
    if checkpoint.get('application'):
        return None
    from services.combat_incoming_attack_service import incoming_damage_source
    target = await incoming_damage_source(db, session, target_id)
    if not is_banished(caster) and not is_banished(target):
        return None
    from services.combat_ai_ray_service import target_snapshot
    from services.combat_spell_application_service import SpellApplicationResult
    snapshot = {**await target_snapshot(db, session, target_id, enemies), 'damage': 0}
    return SpellApplicationResult(result_damage=0, target_state=snapshot, target_new_hp=snapshot['new_hp'],
        dice_detail={**deepcopy(checkpoint.get('dice_detail') or {}), 'cancelled': True,
            'cancellation_reason': 'participant_absent', 'damage_applied': False})


def ray_summary(ray):
    target = (ray.get('target_state') or {}).get('target_name', ray['target_id'])
    outcome = ('参与者离场，未造成伤害' if ray['dice_detail'].get('cancelled') else
        '未命中' if not ray['attack_roll'].get('hit') else f"{ray['damage']}点火焰伤害")
    return f"第{ray['index']}束 → {target}：{outcome}"
