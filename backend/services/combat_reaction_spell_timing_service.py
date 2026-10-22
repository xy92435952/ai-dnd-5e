"""2014 bonus-action spell limits apply to a turn, not an initiative round."""
from fastapi import HTTPException

SPELL_REACTIONS = frozenset({'shield', 'absorb_elements', 'hellish_rebuke', 'counterspell', 'feather_fall'})
OWN_TURN_CAST = 'own_turn_reaction_spell_cast'
BONUS_CONFLICT = '本回合已施放附赠动作法术，不能再施放反应法术；可放弃或选择其他可用反应。'


def is_own_turn(combat, character_id):
    order = getattr(combat, 'turn_order', None) or []
    index = getattr(combat, 'current_turn_index', 0) or 0
    return (0 <= index < len(order)
        and str(order[index].get('character_id')) == str(character_id))


def reaction_spell_error(combat, character_id, state):
    return BONUS_CONFLICT if is_own_turn(combat, character_id) and state.get('bonus_spell_cast') else None


def require_reaction_spell_timing(combat, character_id, state):
    if error := reaction_spell_error(combat, character_id, state):
        raise HTTPException(409, error)


def record_reaction_spell(combat, character_id, state):
    """Mutate the caller's current state only after spell costs were accepted."""
    state['reaction_used'] = True
    if is_own_turn(combat, character_id):
        state[OWN_TURN_CAST] = True
