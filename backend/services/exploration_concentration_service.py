"""Close concentration after an exploration consequence has actually applied."""
from services.combat_concentration_end_service import end_concentration_for_character
from services.dnd_rules import is_incapacitated


async def end_incapacitated_concentration(db, session, character, *, result=None):
    if not character.concentration or not is_incapacitated(character):
        return
    await end_concentration_for_character(db, session, character, reason='incapacitated')
    if result is not None:
        # Trap replies were assembled by the synchronous rules before cleanup.
        result['target_state'] = {
            **(result.get('target_state') or {}),
            'concentration': None,
            'conditions': list(character.conditions or []),
            'condition_durations': dict(character.condition_durations or {}),
        }
