"""Track the spells learned in unrestricted slots, including replacements.

A school-restricted spell can occupy an unrestricted slot. It must retain that
identity so the player can later replace it with a spell from another school.
"""
from services.third_caster_service import THIRD_CASTER_SCHOOLS, third_caster_unrestricted_count

SCHOOL_ALIASES = {'abjuration': '防护', 'evocation': '塑能', 'enchantment': '惑控', 'illusion': '幻术'}


def school_is_allowed(cls, spell):
    school = str((spell or {}).get('school', '')).strip()
    school = SCHOOL_ALIASES.get(school.lower(), school)
    return school in THIRD_CASTER_SCHOOLS[cls]


def assign_unrestricted_spells(cls, level, known, details, *, requested=None, locked=None, new_names=None):
    """Validate a selection without moving an existing restricted slot."""
    catalog = {spell['name']: spell for spell in details if isinstance(spell, dict) and spell.get('name')}
    selected = list(requested or [])
    fixed = list(locked or [])
    candidates = list(known if new_names is None else new_names)
    if len(set(selected)) != len(selected) or any(name not in candidates for name in selected):
        raise ValueError('不限学派名额必须指定本次学习的不同法术，不能改写已有法术的学习名额。')
    if any(name not in known for name in fixed):
        raise ValueError('已保存的不限学派名额与已知法术不一致。')
    capacity = third_caster_unrestricted_count(level)
    required = [name for name in known if not school_is_allowed(cls, catalog.get(name))]
    free = list(dict.fromkeys([*fixed, *selected, *required]))
    if any(name not in candidates and name not in fixed for name in required) or len(free) > capacity:
        raise ValueError(f"此等级最多有 {capacity} 个不限学派名额；其余法术须来自 {' / '.join(THIRD_CASTER_SCHOOLS[cls])} 学派。")
    # Omitted selections use a visible deterministic preset, also upgrading old
    # saves with no slot metadata. Fill only new slots, never respec old ones.
    free.extend(name for name in candidates if name not in free)
    return free[:capacity]


def require_mage_hand(cls, cantrips, details):
    if cls != 'Rogue':
        return
    hand_names = {spell['name'] for spell in details if spell.get('name_en') == 'Mage Hand' or spell.get('name') in {'Mage Hand', '法师之手'}}
    if not hand_names.intersection(cantrips):
        raise ValueError('诡术师的戏法必须包含法师之手。')


def third_caster_spell_access_error(character, spell_name, spell, slot_level):
    """Apply learned-spell restrictions at execution, including legacy aliases."""
    from services.dnd_rules import _normalize_class
    from services.third_caster_service import is_third_caster
    from services.magic_initiate_spell_service import magic_initiate_spell_resource
    read = character.get if isinstance(character, dict) else lambda key, default=None: getattr(character, key, default)
    if not is_third_caster(_normalize_class(read('char_class', '')), read('subclass'), read('level', 1)):
        return None
    from services.spell_reference_service import character_spell_index
    try:
        index = character_spell_index(character)
    except ValueError as exc:
        return str(exc)
    names = {index.canonical(name).casefold() for name in (spell_name, spell.get('name'), spell.get('name_en')) if name}
    if spell.get('level') == 0:
        from services.cantrip_source_service import source_options
        from fastapi import HTTPException
        try:
            if source_options(character, spell_name):
                return None
        except (HTTPException, ValueError, TypeError) as exc:
            return str(getattr(exc, 'detail', exc))
    learned = read('cantrips', []) if spell.get('level') == 0 else read('known_spells', [])
    if names.intersection(index.canonical(name).casefold() for name in learned or []):
        return None
    resource = magic_initiate_spell_resource(character, spell_name=spell_name, spell=spell, spell_level=slot_level)
    if resource and resource['uses_remaining'] > 0:
        return None
    return '尚未学习此法术；请从角色已知法术中选择。未消耗动作或法术位。'
