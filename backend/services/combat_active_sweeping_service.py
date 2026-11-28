"""A Sweeping Attack's second target belongs to the original damage receipt."""
from copy import deepcopy

from models import Character
from sqlalchemy.orm.attributes import flag_modified


def record_sweep_damage(frame, settled):
    if not settled or not frame.get('sweeping'):
        return
    summary = frame['sweeping']
    attack_id = frame['pending']['pending_attack_id']
    if settled.get('active_sweep_id') == attack_id:
        summary.update(total_damage=settled['damage'], awaiting_damage=False,
            hit=not settled.get('hit_blocked'), target_state=deepcopy(settled['target_state']),
            concentration_check=deepcopy(settled['concentration_check']),
            narration=f"横扫攻击结算：{summary['target_name']}承受{settled['damage']}点伤害。")
    elif settled.get('active_sweep_retaliation') == attack_id:
        returned = (summary.get('target_state') or {}).get('retaliation')
        if returned:
            returned.update(damage=settled['damage'], pending_damage=False,
                target_state=deepcopy(settled['target_state']),
                target_new_hp=settled['target_state']['hp_current'],
                concentration_check=deepcopy(settled['concentration_check']))


def record_sweep_concentration(frame, context, check):
    summary = frame.get('sweeping')
    if not summary or not check:
        return
    attack_id = frame['pending']['pending_attack_id']
    if context.get('active_sweep_id') == attack_id:
        summary['concentration_check'] = deepcopy(check)
    elif context.get('active_sweep_retaliation') == attack_id:
        returned = (summary.get('target_state') or {}).get('retaliation')
        if returned:
            returned['concentration_check'] = deepcopy(check)


async def advance_active_sweep(db, session, combat, actor, frame):
    from services.combat_hit_maneuver_service import prepare_sweeping_damage, apply_sweeping_damage
    from services.combat_incoming_attack_service import capture_incoming_hit, offer_incoming_reaction, settle_incoming_hit
    from services.combat_active_after_damage_service import OWNER
    pending = frame['pending']
    if (pending.get('maneuver') or {}).get('name') != 'sweeping' or frame.get('sweeping') is not None:
        return None
    enemies = deepcopy((session.game_state or {}).get('enemies', []))
    summary = await prepare_sweeping_damage(db, session=session, combat=combat, character=actor,
        pending=pending, enemies=enemies)
    frame['sweeping'] = summary
    if summary['target_is_enemy']:
        from services.enemy_active_sweep_absorb_service import stage_sweep_defense

        defense = await stage_sweep_defense(db, session=session, combat=combat, actor=actor, frame=frame)
        if defense is not None:
            return defense['reaction_prompt']
        frame['sweeping'] = await apply_sweeping_damage(db, session=session, combat=combat, character=actor,
            pending=pending, enemies=enemies, prepared=summary)
        session.game_state = {**(session.game_state or {}), 'enemies': enemies}
        flag_modified(session, 'game_state')
        return None
    if not summary['hit']:
        summary.update(target_state=None, narration=f"横扫未能命中{summary['target_name']}。")
        return None
    target = await db.get(Character, summary['target_id'])
    original = pending['attack_roll']
    roll = {**deepcopy(original), 'target_ac': summary['target_ac'], 'hit': True,
        'is_crit': bool(original.get('is_crit') and not original.get('forced_crit')), 'forced_crit': None}
    incoming = capture_incoming_hit(target, attacker_id=str(actor.id), attacker_name=actor.name,
        attack_roll=roll, damage=summary['damage_before_resistance'], damage_type=summary['damage_type'],
        damage_components=[{'damage': summary['damage_before_resistance'], 'damage_type': summary['damage_type'],
            'magical': summary.get('magical')}], is_ranged=False)
    incoming.update({OWNER: str(actor.id), 'pending_attack_id': pending['pending_attack_id'],
        'active_sweep_id': pending['pending_attack_id']})
    prompt = await offer_incoming_reaction(db, session, combat, target, incoming)
    summary.update(total_damage=0, awaiting_damage=True, target_state=None,
        narration=f"横扫攻击等待{target.name}选择防御。")
    if prompt:
        from services.combat_reaction_command_service import project_pending_reactions
        return (await project_pending_reactions(db, combat))[str(target.id)]['pending_attack_reaction']
    settled = await settle_incoming_hit(db, session, combat, target, incoming)
    record_sweep_damage(frame, settled)
    if settled['reaction_prompt']:
        from services.combat_active_after_damage_service import active_after_prompts
        prompts = await active_after_prompts(db, combat, actor.id, pending['pending_attack_id'])
        return next(iter(prompts), None)
    return None


async def sweep_result(db, session, frame):
    from services.combat_active_aftermath_service import live_target_state
    summary = frame.get('sweeping')
    if summary is None:
        return None
    summary = deepcopy(summary)
    if summary.get('target_state'):
        target = next((enemy for enemy in (session.game_state or {}).get('enemies', [])
            if str(enemy.get('id')) == str(summary['target_id'])), None) if summary['target_is_enemy'] else await db.get(Character, summary['target_id'])
        if target is not None:
            summary['target_state'].update(live_target_state(target))
        returned = summary['target_state'].get('retaliation')
        if returned:
            actor = await db.get(Character, returned['target_id'])
            if actor is not None:
                returned.update(target_new_hp=actor.hp_current,
                    target_state={**returned.get('target_state', {}), **live_target_state(actor)})
    return summary


def attach_sweep(response, summary):
    if summary is None:
        return
    old = (response.get('sweeping_attack') or {}).get('narration')
    narration = response.get('narration') or ''
    if old and old in narration:
        response['narration'] = narration.replace(old, summary['narration'])
    elif summary['narration'] not in narration:
        response['narration'] = f"{narration} {summary['narration']}".strip()
    response['sweeping_attack'] = deepcopy(summary)
    response['target_results'] = [deepcopy(summary['target_state'])] if summary.get('target_state') else []
