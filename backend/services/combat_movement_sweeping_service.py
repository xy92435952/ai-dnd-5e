"""Resolve a second hit under the same movement transaction and original dice."""
from copy import deepcopy

from models import Character
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.combat_movement_frame_service import movement_frame, save_movement_frame

FRAME = 'movement_attack_aftermath'


def _store(combat, actor_id, frame):
    state = get_turn_state(combat, actor_id)
    if frame is None:
        state.pop(FRAME, None)
    else:
        state[FRAME] = deepcopy(frame)
    save_turn_state(combat, actor_id, state)


async def start_movement_sweep(db, *, session, combat, actor, pending, waiting_primary=False):
    if ((pending or {}).get('maneuver') or {}).get('name') != 'sweeping':
        return None, None
    origin = pending['attack_origin']
    frame = {'pending': deepcopy(pending), 'owner_id': origin['movement_owner_id'],
        'depth': origin['movement_depth'], 'phase': 'primary', 'summary': None}
    _store(combat, actor.id, frame)
    if waiting_primary:
        return None, None
    return await _advance(db, session, combat, actor, frame)


async def _advance(db, session, combat, actor, frame):
    from services.combat_hit_maneuver_service import prepare_sweeping_damage, apply_sweeping_damage
    from services.combat_move_continuation_service import resolve_movement_hit
    from services.combat_attack_service import AttackResult
    enemies = list((session.game_state or {}).get('enemies', []))
    pending = frame['pending']
    from services.combat_movement_followup_absence_service import followup_absent, cancelled_effect
    target_id = pending['maneuver']['target_id']
    if await followup_absent(db, session, combat, pending, actor.id, actor.id, target_id):
        summary = {**cancelled_effect('sweeping'), 'target_id': target_id,
            'target_name': pending['maneuver']['target_name'],
            'target_is_enemy': any(str(e.get('id')) == str(target_id) for e in enemies),
            'hit': False, 'total_damage': 0, 'awaiting_damage': False,
            'attack_total': pending['attack_roll']['attack_total'],
            'damage_roll': deepcopy(pending.get('sweeping_damage_roll')), 'target_state': None}
        _store(combat, actor.id, None)
        return summary, None
    summary = await prepare_sweeping_damage(db, session=session, combat=combat, character=actor,
        pending=pending, enemies=enemies)
    prompt = None
    if summary['target_is_enemy']:
        from services.enemy_movement_sweep_absorb_service import stage_sweep_defense
        defense = await stage_sweep_defense(db, session, combat, actor, frame, summary)
        if defense:
            return defense
        summary = await apply_sweeping_damage(db, session=session, combat=combat, character=actor,
            pending=pending, enemies=enemies, prepared=summary)
        frame['phase'] = 'effects'
    elif not summary['hit']:
        frame['phase'] = 'effects'
        summary.update(target_state=None, narration=f"横扫未能命中{summary['target_name']}。")
    else:
        target = await db.get(Character, summary['target_id'])
        original = pending['attack_roll']
        roll = {**deepcopy(original), 'target_ac': summary['target_ac'], 'hit': True,
            'is_crit': bool(original.get('is_crit') and not original.get('forced_crit')), 'forced_crit': None}
        result = AttackResult(roll, summary['damage_before_resistance'], summary['damage_roll'], '', summary['damage_type'])
        entry = await resolve_movement_hit(db, session, combat, target,
            attacker={'id': str(actor.id), 'name': actor.name}, result=result,
            damage_components=[{'damage': result.damage, 'damage_type': result.damage_type, 'magical': summary.get('magical')}],
            is_ranged=False, source='sweeping', movement_owner_id=frame['owner_id'],
            pending_metadata={'movement_sweep_actor_id': str(actor.id), 'movement_sweep_id': pending['pending_attack_id']})
        prompt = entry['reaction_prompt']
        db.add(entry['log'])
        settled = entry['result'].get('incoming_attack')
        frame['phase'] = 'effects' if settled else 'secondary'
        summary.update(total_damage=settled['damage'] if settled else 0,
            awaiting_damage=settled is None, target_state=deepcopy(settled['target_state']) if settled else None,
            narration=entry['result']['narration'])
    frame['summary'] = summary
    _store(combat, actor.id, frame if prompt else None)
    return summary, prompt


def primary_sweep_entries(parent, actor_id, pending):
    entries = (parent.get('ready_actions', []) if parent.get('phase') == 'ready'
        else [item['result'] for item in parent.get('opportunities', [])])
    return [entry for entry in entries if str(entry.get('actor_id')) == str(actor_id)
        and str(entry.get('target_id')) == str(pending['target_id'])
        and (entry.get('attack_result') or {}).get('d20') == pending['attack_roll']['d20']]


def _attach_summary(combat, actor_id, frame):
    parent = movement_frame(combat, frame['owner_id'], frame['depth'])
    if parent is None or frame.get('summary') is None:
        return
    for entry in primary_sweep_entries(parent, actor_id, frame['pending']):
        entry['sweeping_attack'] = deepcopy(frame['summary'])
    save_movement_frame(combat, frame['owner_id'], parent)


async def resume_movement_sweeps(db, *, session, combat, owner_id, settled=None):
    from services.combat_move_continuation_service import movement_waiting_prompt
    from services.combat_reaction_command_service import project_pending_reactions
    from services.combat_temporary_hp_service import build_character_target_state
    parent = movement_frame(combat, owner_id)
    if parent is None:
        return
    for actor_id in list(combat.turn_states or {}):
        frame = deepcopy(get_turn_state(combat, actor_id).get(FRAME) or {})
        if not frame or frame['owner_id'] != owner_id or frame['depth'] != parent.get('depth', 0):
            continue
        if settled and settled.get('movement_sweep_id') == frame['pending']['pending_attack_id']:
            frame['phase'] = 'effects'
            frame['summary'].update(total_damage=settled['damage'], awaiting_damage=False,
                hit=not settled.get('hit_blocked'), target_state=deepcopy(settled['target_state']),
                narration=f"横扫攻击结算：承受{settled['damage']}点伤害。")
            if settled.get('cancelled'):
                from services.combat_movement_followup_absence_service import cancelled_effect
                frame['summary'].update(cancelled_effect('sweeping'))
            _store(combat, actor_id, frame)
        waiting = movement_waiting_prompt(await project_pending_reactions(db, combat), owner_id)
        if not waiting and frame['phase'] == 'primary':
            actor = await db.get(Character, actor_id)
            summary, waiting = await _advance(db, session, combat, actor, frame)
            frame['summary'] = summary
        elif not waiting and frame['phase'] == 'effects':
            if not frame['summary']['target_is_enemy'] and frame['summary']['hit']:
                target = await db.get(Character, frame['summary']['target_id'])
                frame['summary']['target_state'] = build_character_target_state(target)
            _store(combat, actor_id, None)
        _attach_summary(combat, actor_id, frame)
