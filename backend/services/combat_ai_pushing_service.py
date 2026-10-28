"""AI's last weapon attack can hand its paid push to the shared aftermath."""
from types import SimpleNamespace


def pushing_plans(actor, target, *, positions, origin, grid_data):
    from services.combat_ai_maneuver_service import available_maneuvers
    from services.combat_grapple_rules_service import entity_size
    from services.combat_pushing_service import plan_push
    if 'pushing' not in available_maneuvers(actor) or entity_size(target) > 3:
        return []
    combat = SimpleNamespace(entity_positions={**positions, str(actor['id']): origin}, grid_data=grid_data or {})
    plan = plan_push(combat, source_id=actor['id'], target_id=target['id'], distance_ft=15)
    if not plan['distance_ft']:
        return []
    return [{'attack_maneuver': 'pushing', 'maneuver_distance_ft': 15, 'bonus': 4,
        'reason': f"推离攻击：最后一次武器攻击命中时使用1枚优势骰，力量豁免失败后至多推离{plan['distance_ft']}尺"}]


def can_prepare_push(actor, combat, decision, target_id):
    from fastapi import HTTPException
    from services.combat_pushing_service import plan_push
    if not decision.get('_last_attack'):
        return False
    try:
        plan = plan_push(combat, source_id=actor.id, target_id=target_id,
            distance_ft=decision.get('maneuver_distance_ft'))
    except HTTPException:
        return False
    return bool(plan['distance_ft'])


async def pause_ai_push(db, *, session, combat, actor, pending, effect, summary,
        decision, reason, completed, total):
    from services.combat_active_aftermath_service import stage_active_aftermath
    from services.combat_ai_aftermath_service import save_ai_followup
    pending['target_is_enemy'] = True
    prompt = await stage_active_aftermath(db, combat, actor, pending, session=session,
        damage=summary['damage'], retaliation=None, hp_before={})
    from services.combat_banishment_return_push_service import active_push_return_due, begin_ai_push_return
    returning = active_push_return_due(combat, pending)
    if not prompt and not returning:
        return None
    root = save_ai_followup(session, combat, actor, pending, effect, prompt, summary,
        decision=decision, reason=reason, completed=completed, total=total)
    if returning and not prompt:
        from services.combat_active_aftermath_service import FRAME
        from services.combat_turn_state_service import get_turn_state
        return await begin_ai_push_return(db, session, combat, actor, get_turn_state(combat, actor.id)[FRAME], root)
    return root
