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


def _unrestricted_cast_error(cls, level, resources, known, cantrips, index, spell_name):
    capacity = third_caster_unrestricted_count(level)
    if 'third_caster_unrestricted_spells' in resources:
        grants = resources['third_caster_unrestricted_spells']
        if not isinstance(grants, list):
            return '已保存的不限学派名额格式无效，请先核实存档。'
        from services.spell_reference_service import validate_saved_spell_identity
        try:
            validate_saved_spell_identity(resources, known, cantrips)
        except ValueError as exc:
            return str(exc)
        if len(grants) <= capacity and spell_name in index.choices(grants):
            return None
        return '该法术需要此角色的不限学派名额；当前记录未授权本次施法。'

    # Old sheets can infer the required exceptions when they fit their level.
    # An overfilled sheet cannot tell which of those spells was really learned.
    required = set()
    for name in index.choices(known):
        detail = index.catalog.get(name)
        if detail and detail.get('level', 0) > 0 and 'Wizard' in detail.get('classes', []) and not school_is_allowed(cls, detail):
            required.add(name)
    if spell_name in required and len(required) <= capacity:
        return None
    return '旧存档的不限学派法术无法与当前名额匹配，请先核实。'


def third_caster_spell_access_error(character, spell_name, spell, slot_level, *, allow_magic_initiate=True):
    """Apply learned-spell restrictions at execution, including legacy aliases."""
    from services.dnd_rules import _normalize_class
    from services.third_caster_service import is_third_caster
    from services.magic_initiate_spell_service import magic_initiate_spell_resource
    read = character.get if isinstance(character, dict) else lambda key, default=None: getattr(character, key, default)
    cls = _normalize_class(read('char_class', ''))
    level = read('level', 1)
    if not is_third_caster(cls, read('subclass'), level):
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
    cantrips = read('cantrips', []) or []
    known = read('known_spells', []) or []
    is_cantrip = spell.get('level') == 0
    learned = cantrips if is_cantrip else known
    error = '尚未学习此法术；请从角色已知法术中选择。未消耗动作或法术位。'
    if names.intersection(index.canonical(name).casefold() for name in learned):
        if is_cantrip:
            return None
        canonical = index.canonical(spell_name)
        detail = index.catalog.get(canonical) or spell
        if 'Wizard' not in detail.get('classes', []):
            error = '该法术不在法师法术表，不能从此子职业施放。'
        elif school_is_allowed(cls, detail):
            return None
        else:
            error = _unrestricted_cast_error(cls, level, read('class_resources', {}) or {}, known, cantrips, index, canonical)
            if error is None:
                return None
    if allow_magic_initiate:
        resource = magic_initiate_spell_resource(character, spell_name=spell_name, spell=spell, spell_level=slot_level)
        if resource and resource['uses_remaining'] > 0:
            return None
    return error
