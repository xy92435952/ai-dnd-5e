"""Fresh reaction casting; does not revalidate a paid spell continuation.

Shield and Hellish Rebuke are V/S; Counterspell and Absorb Elements are S.
All four audited 2014 spells have no material component.
Callers retain trigger authorization, payment, receipts and the transaction.
"""
from fastapi import HTTPException

from services.spell_component_service import component_definition, validate_spell_components, validate_component_parts

REACTION_COMPONENT_SPELLS = {
    'shield': {'name_en': 'Shield', 'level': 1},
    'absorb_elements': {'name_en': 'Absorb Elements', 'level': 1},
    'counterspell': {'name_en': 'Counterspell', 'level': 3},
    'hellish_rebuke': {'name_en': 'Hellish Rebuke', 'level': 1},
}


def reaction_component_error(character, reaction_type, *, others=()):
    spell = REACTION_COMPONENT_SPELLS.get(reaction_type)
    if spell is None:
        return None
    # This adapter must not silently waive components if its audited data is
    # missing or has moved to a different rules version.
    if reaction_type != 'hellish_rebuke' and component_definition(spell) is None:
        return '该反应法术的成分定义暂不可用。'
    try:
        from services.spell_casting_state_service import validate_spell_casting_state
        validate_spell_casting_state(character)
        if reaction_type == 'hellish_rebuke':
            # Outside the Wizard identity manifest. Audited separately at:
            # https://www.dndbeyond.com/sources/dnd/basic-rules-2014/spells#HellishRebuke
            validate_component_parts(character, ('V', 'S'), others=others)
        else:
            validate_spell_components(character, spell, others=others)
    except HTTPException as exc:
        return str(exc.detail)
    return None


def require_reaction_components(character, reaction_type, *, others=()):
    if error := reaction_component_error(character, reaction_type, others=others):
        raise HTTPException(409, f'{error} 本次未消耗反应或法术位，可放弃或选择其他可用反应。')
