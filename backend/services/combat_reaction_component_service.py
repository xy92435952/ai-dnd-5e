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
HELLISH_REBUKE_COMPONENTS = ('V', 'S')  # PHB 2014, outside the Wizard component manifest.


def subtle_reaction_error(session, character, reaction_type):
    spell = REACTION_COMPONENT_SPELLS.get(reaction_type)
    if reaction_type not in REACTION_COMPONENT_SPELLS:
        return '该反应尚不能使用精妙超魔。'
    from services.character_control_service import is_ai_controlled
    from services.metamagic_service import tune_spell, require_metamagic_choice
    from services.spell_casting_state_service import validate_spell_casting_state
    from services.spell_component_service import subtle_spell_components

    if isinstance(character, dict):
        return '精妙反应需要角色当前操作者选择。'
    try:
        if reaction_type == 'hellish_rebuke':
            require_metamagic_choice(character, 'subtle')
        else:
            tune_spell(character, spell, 'subtle')
        player_controlled = (not is_ai_controlled(session, character) if session is not None
            else getattr(character, 'is_player', False))
        if not player_controlled:
            return '精妙反应需要角色当前操作者选择。'
        validate_spell_casting_state(character)
        remaining = ([part for part in HELLISH_REBUKE_COMPONENTS if part not in {'V', 'S'}]
            if reaction_type == 'hellish_rebuke' else subtle_spell_components(spell))
        if remaining:
            return '该反应法术仍有需要处理的材料成分。'
    except HTTPException as exc:
        return str(exc.detail)
    return None


def subtle_reaction_option(option):
    title = 'name' if 'name' in option else 'label'
    return {**option, title: '精妙' + option[title], 'metamagic': 'subtle',
        'cost': option['cost'] + ' + 1术法点'}


def absorb_elements_component_options(session, character, options, *, others=()):
    if not options:
        return []
    ordinary = [] if reaction_component_error(character, 'absorb_elements', others=others) else options
    if not subtle_reaction_error(session, character, 'absorb_elements'):
        return [*ordinary, *(subtle_reaction_option(option) for option in options)]
    return ordinary


def reaction_component_error(character, reaction_type, *, others=(), metamagic=None, session=None):
    if metamagic == 'subtle':
        return subtle_reaction_error(session, character, reaction_type)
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
            validate_component_parts(character, HELLISH_REBUKE_COMPONENTS, others=others)
        else:
            validate_spell_components(character, spell, others=others)
    except HTTPException as exc:
        return str(exc.detail)
    return None


def require_reaction_components(character, reaction_type, *, others=(), metamagic=None, session=None):
    if error := reaction_component_error(character, reaction_type, others=others, metamagic=metamagic, session=session):
        raise HTTPException(409, f'{error} 本次未消耗反应或法术位，可放弃或选择其他可用反应。')


def spend_absorb_elements_slot(character, slot, metamagic=None):
    """Spend the slot and selected metamagic after the caller validates its injury and payment."""
    from services.combat_ai_spell_service import consume_named_spell_slot
    from services.metamagic_service import spend_metamagic

    if not consume_named_spell_slot(character, slot):
        raise HTTPException(409, '所选吸收元素法术位已不可用。')
    spend_metamagic(character, metamagic)
    return {'metamagic': 'subtle', 'sorcery_points_paid': 1} if metamagic == 'subtle' else {}
