"""Contact Wake for a 2014 Sleep effect."""
from sqlalchemy.orm.attributes import flag_modified

from models import GameLog
from services.combat_core_spell_service import field, wake_magical_sleep
from services.combat_held_item_service import can_reach_adjacent
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.weapon_bond_service import plane_of


def has_magical_sleep(entity):
    return bool((field(entity, 'condition_durations', {}) or {}).get('magical_sleep'))


def can_touch_sleeper(actor, target, positions, grid, *, session=None):
    from services.banishment_world_service import present_in_scene

    actor_id, target_id = str(field(actor, 'id')), str(field(target, 'id'))
    if actor_id == target_id or field(target, 'present', True) is False or not present_in_scene(target, session):
        return False
    if session is None:
        # An AI snapshot already carries its scene plane. Authored monsters
        # without a private plane inherit the scene, just as actual actors do.
        scene_plane = field(actor, 'scene_plane', 'material')
        actor_plane = field(actor, 'current_plane') or plane_of(actor)
        target_plane = ((field(target, 'class_resources', {}) or {}).get('current_plane')
            or field(target, 'current_plane') or scene_plane)
    else:
        actor_plane, target_plane = plane_of(actor, session), plane_of(target, session)
    return actor_plane == target_plane and can_reach_adjacent(grid, positions.get(actor_id), positions.get(target_id))


def apply_contact_wake(db, *, session, combat, actor, target, enemies, role):
    """Clear only the validated Sleep source and spend one action."""
    actor_id, target_id = str(field(actor, 'id')), str(field(target, 'id'))
    state = get_turn_state(combat, actor_id)
    content, conditions = wake_sleeper(actor, target)
    state['action_used'] = True
    save_turn_state(combat, actor_id, state)
    if isinstance(target, dict):
        session.game_state = {**(session.game_state or {}), 'enemies': enemies}
        flag_modified(session, 'game_state')
    log = GameLog(session_id=session.id, role=role, content=content, log_type='combat')
    db.add(log)
    return log, {'target_id': target_id, 'conditions': conditions,
        'condition_durations': field(target, 'condition_durations', {})}


def wake_sleeper(actor, target, *, target_name=None):
    wake_magical_sleep(target)
    name = field(actor, 'name')
    sleeper = target_name or field(target, 'name')
    conditions = field(target, 'conditions', []) or []
    if 'unconscious' in conditions:
        content = f'{name}用一个动作结束了{sleeper}的魔法睡眠，目标仍失去意识。'
    else:
        content = f'{name}用一个动作唤醒了{sleeper}。'
        if 'prone' in conditions:
            content += '目标仍处于倒地姿态。'
    return content, conditions
