"""Use a granted Bardic Inspiration die on an already rolled Counterspell check."""

from copy import deepcopy

from fastapi import HTTPException

from services.bardic_inspiration_service import (
    BARDIC_RESOURCE_KEY,
    apply_bardic_inspiration_to_skill_check,
    get_bardic_inspiration_die,
    spend_bardic_inspiration,
)
from services.character_control_service import is_ai_controlled


CHOICE = 'bardic_counterspell_check'


def _inspiration(actor):
    return (actor.class_resources or {}).get(BARDIC_RESOURCE_KEY)


def freeze_bardic_counterspell_check(session, actor, result):
    if (result.get('automatic') or actor is None or isinstance(actor, dict)
            or is_ai_controlled(session, actor)
            or get_bardic_inspiration_die(actor) not in {'d6', 'd8', 'd10', 'd12'}):
        return None
    return {'result': deepcopy(result), 'inspiration': deepcopy(_inspiration(actor))}


def bardic_counterspell_check_prompt(actor, check, *, reaction_id, target_id, target_name=None):
    result = check['result']
    die = get_bardic_inspiration_die(actor) if _inspiration(actor) == check['inspiration'] else None
    options = [{'type': CHOICE, 'label': f'使用诗人激励 {die}', 'cost': f'消耗一个 {die} 激励骰',
                'inspiration_die': die}] if die else []
    return {
        'type': CHOICE, 'trigger': CHOICE, 'pending_reaction_id': reaction_id,
        'reactor_id': str(actor.id), 'reactor_character_id': str(actor.id),
        'caster_id': str(target_id), 'caster_name': target_name,
        'target_id': str(target_id), 'can_decline': True, 'can_react': True,
        'context': '反制检定已掷骰。你可以使用诗人激励，或保留原检定。',
        'check_roll': {key: result[key] for key in ('d20', 'rolls', 'modifier', 'feature_bonus', 'total')
                       if key in result},
        'options': options, 'available_reactions': deepcopy(options),
    }


def resolve_bardic_counterspell_check(actor, check, *, use, roll_dice_func):
    result = deepcopy(check['result'])
    if not use:
        return result
    die = get_bardic_inspiration_die(actor)
    if (_inspiration(actor) != check['inspiration'] or die not in {'d6', 'd8', 'd10', 'd12'}):
        raise HTTPException(409, '原诗人激励已变化，可保留原反制检定。')
    roll = roll_dice_func(f'1{die}')['total']
    inspiration = spend_bardic_inspiration(actor, bardic_roll=roll, context='counterspell_check')
    return apply_bardic_inspiration_to_skill_check(result, bardic_inspiration=inspiration, dc=result['dc'])
