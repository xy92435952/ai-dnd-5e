"""AI's last weapon attack can hand its paid push to the shared aftermath."""
from copy import deepcopy
from types import SimpleNamespace

from fastapi import HTTPException

from services.combat_command_service import combat_command_fingerprint
from services.combat_death_save_service import turn_token


def _push_hit_stamp(combat, pending, weapon_dice):
    return combat_command_fingerprint({
        'combat_id': str(combat.id), 'turn_token': turn_token(combat),
        **{key: pending.get(key) for key in ('pending_attack_id', 'target_id', 'attack_origin',
            'attack_roll', 'maneuver', 'maneuver_damage')}, 'weapon_dice': weapon_dice,
    })


def capture_paid_push(combat, pending, result):
    # The AI damage handler calls this after applying the original weapon hit.
    pending['target_is_enemy'] = True
    weapon_dice = deepcopy(result.damage_roll)
    pending['_ai_pushing_hit'] = {'weapon_dice': weapon_dice, 'stamp': _push_hit_stamp(combat, pending, weapon_dice)}


def require_paid_push(combat, pending, owner, attack_id, target_id):
    origin, maneuver = pending.get('_ai_pushing_hit') or {}, pending.get('maneuver') or {}
    stamp = origin.get('stamp')
    if (not stamp or not pending.get('hit') or pending.get('pending_attack_id') != attack_id
            or str(pending.get('target_id')) != target_id or (pending.get('attack_origin') or {}).get('kind') != 'ai_attack'
            or turn_token(combat).rsplit(':', 1)[-1] != owner
            or str(maneuver.get('source_id')) != owner or maneuver.get('name') != 'pushing'
            or (maneuver.get('save_result') or {}).get('success') is not False
            or stamp != _push_hit_stamp(combat, pending, origin.get('weapon_dice'))):
        raise HTTPException(409, '原托管推离的攻击、伤害或豁免已改变，请刷新。')
    return stamp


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
    captured_fall = pending.get('_ai_pushing_fall') is True
    if captured_fall and pending.get('pushing_progress'):
        # The first public projection must already see the paid AI attack.
        save_ai_followup(session, combat, actor, pending, effect, None, summary,
            decision=decision, reason=reason, completed=completed, total=total)
    prompt = await stage_active_aftermath(db, combat, actor, pending, session=session,
        damage=summary['damage'], retaliation=None, hp_before={})
    from services.combat_banishment_return_push_service import active_push_return_due, begin_ai_push_return
    returning = active_push_return_due(combat, pending)
    if not prompt and not returning and not captured_fall:
        return None
    root = save_ai_followup(session, combat, actor, pending, effect, prompt, summary,
        decision=decision, reason=reason, completed=completed, total=total, pending_movement=bool(prompt or returning))
    if captured_fall:
        from services.combat_ai_maneuver_turn_service import sync_pushing_turn
        from services.pushing_feather_fall_counterspell_service import bind_enemy_pushing_fall_damage

        sync_pushing_turn(session, combat, pending, root)
        bind_enemy_pushing_fall_damage(session, combat, prompt)
    if returning and not prompt:
        from services.combat_active_aftermath_service import FRAME
        from services.combat_turn_state_service import get_turn_state
        return await begin_ai_push_return(db, session, combat, actor, get_turn_state(combat, actor.id)[FRAME], root)
    return root
