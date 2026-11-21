"""Presence recovery for saved, paid spell-hit defenses before HP is applied."""
from copy import deepcopy

from fastapi import HTTPException


def saved_spell_defense_kind(pending, combat=None):
    from services.combat_ray_absence_service import ray_defense
    if ray_defense(pending, combat):
        return 'ray_spell'
    if (pending.get('resolution_stage') == 'before_hit_confirmation'
            and any(pending.get(k) for k in ('spell_hit_owner_id', 'ai_spell_hit_owner_id', 'ready_spell_hit_owner_id'))):
        return 'spell_hit'
    if pending.get('resolution_stage') == 'before_damage' and pending.get('ready_spell_hit_owner_id'):
        from services.combat_turn_state_service import get_turn_state
        state = get_turn_state(combat, pending['ready_spell_hit_owner_id']) if combat else {}
        context = (state.get('pending_ready_spell_hit') or {}).get('context') or {}
        saved = context.get('pending') or context
        # Acid has already fixed every save and its one shared damage roll.
        # A later absence does not turn this paid save spell into a cancelled hit.
        from services.combat_blight_cast_service import formed_blight_damage
        if (saved.get('area_sequence') or saved.get('acid_sequence') or formed_blight_damage(saved)
                or (saved.get('toll_target_facts') and (saved.get('single_damage') or {}).get('rolled'))
                or (saved.get('missile_sequence') or {}).get('shared_damage')):
            return None
        return 'spell_hit'
    return None


async def cancelled_saved_spell_defense(db, session, combat, character, incoming, req):
    from services.combat_incoming_attack_service import incoming_attack_absent
    kind = saved_spell_defense_kind(incoming, combat)
    if not kind or not await incoming_attack_absent(db, session, character, incoming, combat=combat):
        return None
    allowed = ({'shield', 'decline'} if incoming.get('resolution_stage') == 'before_hit_confirmation'
        else {'decline', 'absorb_elements', 'uncanny_dodge', 'cutting_words_damage', 'parry'})
    if req.reaction_type not in allowed:
        raise HTTPException(409, '所选反应不属于原法术的伤害阶段。')
    return {'hit_blocked': False, 'cancelled': True, 'cancellation_reason': 'participant_absent',
        'cancelled_action': kind, 'damage_dealt': 0}


def cancelled_spell_hit_dice(attack_roll):
    return {'cancelled': True, 'cancellation_reason': 'participant_absent', 'damage_applied': False,
        'attack_roll': deepcopy(attack_roll), 'damage': 0}


async def cancelled_ai_spell_hit(db, *, session, caster, saved, enemies):
    """A saved hit has already paid its cast costs; return its zero-HP result."""
    from services.combat_banishment_service import is_banished
    from services.combat_incoming_attack_service import incoming_damage_source
    target = await incoming_damage_source(db, session, saved['spell_target'])
    if not is_banished(caster) and not is_banished(target):
        return None
    from services.combat_ai_spell_models import AiSpellResolution
    from services.combat_ai_ray_service import target_snapshot
    state = await target_snapshot(db, session, saved['spell_target'], enemies)
    message = '法术参与者已离场，本次法术不再造成伤害；保留原骰及已付施法资源，不消耗护盾术。'
    return AiSpellResolution(spell_name=saved['spell_name'], spell_level=saved['spell_level'],
        spell_target=saved['spell_target'], spell_data=deepcopy(saved['spell_data']),
        is_cantrip=saved['spell_data'].get('level', 0) == 0,
        attack_roll=deepcopy(saved.get('attack_roll')), spell_attack_required=bool(saved.get('attack_roll')),
        target_state=state, target_new_hp=state['new_hp'], target_name=state['target_name'],
        dice_detail={**deepcopy((saved.get('ready_damage') or {}).get('dice_detail') or {}),
            **cancelled_spell_hit_dice(saved.get('attack_roll'))},
        narration_parts=[message], mechanical_narration=message)
