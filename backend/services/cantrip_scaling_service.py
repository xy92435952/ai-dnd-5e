"""Character-level damage growth, separate from spell slots and ray counts."""


def spell_damage_level(caster) -> int:
    # Monster caster level must be explicit; challenge rating is not a level.
    value = (caster.get('spellcaster_level', caster.get('level', 1)) if isinstance(caster, dict)
             else getattr(caster, 'level', 1))
    try:
        return max(1, int(value or 1))
    except (TypeError, ValueError):
        return 1


def cantrip_damage_dice(spell: dict, character_level: int = 1) -> str | None:
    if spell.get('level') != 0 or spell.get('type') != 'damage' or spell.get('cantrip_scaling') == 'beams':
        return None
    scale = spell.get('cantrip_scale') or {}
    choices = [(int(level), notation) for level, notation in scale.items()
               if str(level).isdigit() and int(level) <= character_level]
    return max(choices, key=lambda item: item[0])[1] if choices else None
