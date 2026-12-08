from typing import Any

from schemas.chronicle import legacy_entries
from services.character_appearance_service import appearance_fields
from services.battle_master_service import effective_tool_proficiencies
from services.pact_tome_service import learning_view as tome_learning_view

from services.dnd_rules import get_effective_derived, get_effective_hp_base, get_life_state


def with_character_action_options(char, derived):
    from services.eldritch_invocation_service import learning_view as invocation_view
    from services.improved_minor_illusion_learning_service import learning_view as illusion_view
    from services.magical_secrets_learning_service import learning_view as secrets_view
    from services.weapon_grip_service import grip_options
    from services.combat_jump_service import jump_profile
    from fastapi import HTTPException
    from services.cantrip_source_service import casting_previews
    try:
        previews = casting_previews(char, derived)
    except (HTTPException, ValueError, TypeError):
        previews = {}
    illusion = illusion_view(char)
    invocations = invocation_view(char)
    return {**derived, 'weapon_grip_options': grip_options(char), 'jump': jump_profile(char, derived),
            'cantrip_casting': previews, 'pact_tome': tome_learning_view(char), 'magical_secrets':secrets_view(char),
            **({'eldritch_invocations': invocations} if invocations is not None else {}),
            **({'illusion_cantrip': illusion} if illusion is not None else {})}


def serialize_character(char: Any) -> dict:
    from services.spell_source_policy_service import effective_spell_sources
    from services.concentration_identity_service import public_class_resources
    from services.racial_cantrip_service import learning_view
    derived = with_character_action_options(char, get_effective_derived(char))
    from services.dnd_rules import SPELL_PREPARATION_TYPE, _normalize_class
    base_hp_max = get_effective_hp_base(char, char.derived or {})
    from services.subclass_spell_service import known_spell_fields, prepared_spell_fields
    return {
        **appearance_fields(char),
        "id": char.id,
        "session_id": getattr(char, "session_id", None),
        "is_player": char.is_player,
        "name": char.name,
        "race": char.race,
        "char_class": char.char_class,
        "subclass": char.subclass,
        "level": char.level,
        "background": char.background,
        "chronicle_legacy": legacy_entries(char),
        "alignment": char.alignment,
        "ability_scores": char.ability_scores,
        "derived": derived,
        "hp_current": char.hp_current,
        "hit_dice_remaining": char.hit_dice_remaining if getattr(char, "hit_dice_remaining", None) is not None else char.level,
        "hp_max": derived.get("hp_max", char.hp_current),
        "base_hp_max": base_hp_max,
        "ac": derived.get("ac", 10),
        "spell_slots": char.spell_slots or {},
        "spell_slots_max": derived.get("spell_slots_max", {}),
        **known_spell_fields(char),
        **prepared_spell_fields(char),
        "cantrips": char.cantrips or [],
        "racial_cantrip_learning": learning_view(char),
        "concentration": char.concentration,
        "caster_type": derived.get("caster_type"),
        "preparation_type": 'known' if derived.get('caster_type') == 'third' else SPELL_PREPARATION_TYPE.get(_normalize_class(char.char_class)),
        "cantrips_count": derived.get("cantrips_count", 0),
        "proficient_skills": char.proficient_skills or [],
        "proficient_saves": char.proficient_saves or [],
        "equipment": char.equipment or {},
        "fighting_style": char.fighting_style,
        "languages": char.languages or [],
        "tool_proficiencies": effective_tool_proficiencies(char),
        "feats": char.feats or [],
        "conditions": char.conditions or [],
        "death_saves": char.death_saves,
        "life_state": get_life_state(char),
        "personality": char.personality,
        "speech_style": char.speech_style,
        "combat_preference": char.combat_preference,
        "backstory": char.backstory,
        "catchphrase": char.catchphrase,
        "multiclass_info": char.multiclass_info,
        "subclass_effects": derived.get("subclass_effects", {}),
        "condition_durations": char.condition_durations or {},
        "class_resources": public_class_resources(char),
        "spell_source_policy": effective_spell_sources(character=char).model_dump(),
    }
