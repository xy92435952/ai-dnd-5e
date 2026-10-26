"""Close an uncompleted weapon attack without refunding its paid action."""
from models import Character, GameLog
from services.combat_banishment_service import is_banished
from services.combat_command_service import remember_combat_response
from services.combat_turn_state_service import get_turn_state, save_turn_state


async def attack_entities_available(db, session, actor, pending):
    enemies = (session.game_state or {}).get('enemies') or []
    target = (next((e for e in enemies if str(e.get('id')) == str(pending['target_id'])), None)
        if pending['target_is_enemy'] else await db.get(Character, pending['target_id']))
    return target is not None and not is_banished(target) and not is_banished(actor)


def cancel_unavailable_attack(db, session, combat, actor, pending, *, damage_rolled=None):
    from services.state_revision_service import combat_revision_after_commit
    state = get_turn_state(combat, actor.id)
    state.pop('pending_attack', None)
    state.pop('pending_weapon_dice', None)
    save_turn_state(combat, actor.id, state)
    rolled = bool(pending.get('gwf_weapon_roll')) if damage_rolled is None else damage_rolled
    narration = '原攻击者或目标已离场或不存在，本次伤害取消；已支付的攻击次数保留，不再掷伤害骰。'
    result = {'action': 'attack', 'resolution': 'interrupted', 'narration': narration,
        'combat_id': str(combat.id), 'combat_revision': combat_revision_after_commit(db, session),
        'actor_id': str(actor.id), 'target_id': pending['target_id'], 'target_name': pending['target_name'],
        'total_damage': 0, 'damage_total': 0, 'damage_rolls': [], 'turn_state': state,
        'class_resources': dict(actor.class_resources or {}), 'combat_over': False, 'can_smite': False,
        'pending_damage': False, 'pending_weapon_dice': False, 'pending_save': False, 'reaction_prompt': None,
        'dice_result': {'type': 'attack_cancelled', 'damage_rolled': rolled, 'target_id': pending['target_id']}}
    remember_combat_response(session, key=f"damage:{pending['pending_attack_id']}", combat_id=str(combat.id),
        actor_id=str(actor.id), payload={'pending_attack_id': pending['pending_attack_id']}, response=result)
    db.add(GameLog(session_id=str(session.id), role='system', log_type='combat', content=narration,
        dice_result=result['dice_result']))
    return result
