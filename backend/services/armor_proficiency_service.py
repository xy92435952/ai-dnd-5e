"""Verified 2014 armor sources, casting eligibility and STR/DEX roll penalties.

See docs/mending-armor-acceptance.md for source gates. Cached derived stats,
unvalidated multiclass records and arbitrary feat effects grant no proficiency.
Fresh spell and reaction adapters enforce this before payment. Paid spell
continuations retain their declaration; armor does not end an existing spell.
"""
from fastapi import HTTPException

from services.dnd_data import ARMOR, CLASS_ARMOR_PROFICIENCY


def _field(character, name, default=None):
    return character.get(name, default) if isinstance(character, dict) else getattr(character, name, default)


def _identity(character):
    from services.dnd_character_rules import _normalize_class
    raw = _normalize_class(str(_field(character, 'char_class', '') or '').strip())
    cls = next((key for key in CLASS_ARMOR_PROFICIENCY if key.casefold() == raw.casefold()), '')
    subclass = str(_field(character, 'subclass', '') or '').strip().casefold()
    try:
        level = int(_field(character, 'level', 0) or 0)
    except (ValueError, TypeError):
        level = 0
    return cls, subclass, level


def armor_proficiencies(character):
    cls, subclass, level = _identity(character)
    categories = set(CLASS_ARMOR_PROFICIENCY.get(cls, [])) if level >= 1 else set()
    # 2014 War Domain: Essentials Kit Rulebook, p. 16, Bonus Proficiencies.
    # Nature/Tempest: user-provided PHB Chinese translation, PDF pp. 46–47 (batch 140).
    if cls == 'Cleric' and level >= 1 and subclass in {
            'life', 'life domain', '生命', '生命领域', 'war', 'war domain', '战争', '战争领域',
            'nature', 'nature domain', '自然', '自然领域',
            'tempest', 'tempest domain', '风暴', '风暴领域'}:
        categories.add('heavy')
    if cls == 'Bard' and level >= 3 and subclass in {'valor', 'college of valor', '英勇', '英勇学院'}:
        categories.update(('medium', 'shield'))
    if cls == 'Warlock' and level >= 1 and subclass in {'hexblade', 'the hexblade', '咒剑'}:
        categories.update(('medium', 'shield'))
    # Generic Dwarf has no armor training; only the explicit 2014 subrace does.
    if str(_field(character, 'race', '') or '').strip().casefold() in {'mountain dwarf', '山地矮人'}:
        categories.update(('light', 'medium'))
    return [category for category in ('light', 'medium', 'heavy', 'shield') if category in categories]


def _pending_source(character, category):
    cls, subclass, level = _identity(character)
    # Catalog entries exist, but their additional armor grants still need the
    # official 2014 feature text gate. Never label these characters unproficient.
    pending = {
        'Bard': {'swords', 'college of swords', '剑术', '剑术学院'},
    }
    if (level >= (3 if cls == 'Bard' else 1) and subclass in pending.get(cls, set())
            and category == ('medium' if cls == 'Bard' else 'heavy')):
        return '该子职业的额外护甲熟练尚待规则核验'
    if _field(character, 'multiclass_info'):
        return '兼职业的护甲熟练来源尚未完成校验'
    feat_names = {'lightly armored', 'moderately armored', 'heavily armored', '轻甲熟练', '中甲熟练', '重甲熟练'}
    if any(str(feat.get('name', '') if isinstance(feat, dict) else feat).strip().casefold() in feat_names
           for feat in (_field(character, 'feats', []) or [])):
        return '该护甲专长的学习来源尚未接入'
    if _is_monster_context(character):
        record = character.get('stat_block_armor')
        if (isinstance(record, dict) and record.get('version') == 1
                and record.get('actor_id') == character.get('id')):
            return '该怪物新装备的护甲熟练尚未裁定'
        return '该怪物原始装备的护甲熟练依据尚未记录'
    return None


def worn_armor_categories(equipment):
    """Inspect every worn entry; canonical names override conflicting metadata."""
    equipment = equipment or {}
    if not isinstance(equipment, dict):
        yield '无法识别的装备记录', None
        return
    armor = equipment.get('armor') or []
    index = {alias.casefold(): data['type'] for name, data in ARMOR.items()
             for alias in (name, data['zh'])}
    for item in armor if isinstance(armor, list) else [armor]:
        if not item or isinstance(item, dict) and item.get('equipped') is False:
            continue
        name = str(item.get('name', '') if isinstance(item, dict) else item).strip()
        category = index.get(name.casefold())
        if category is None and isinstance(item, dict) and item.get('type') in {'light', 'medium', 'heavy', 'shield'}:
            category = item['type']  # Explicit saved custom-item category, never inferred from AC.
        yield name or '未命名护甲', category
    shield = equipment.get('shield')
    # Match occupied_hands: a legacy shield without an equipped flag is held.
    # Explicitly stowed shields never restrict casting.
    if shield and (not isinstance(shield, dict) or shield.get('equipped') is not False):
        yield str(shield.get('name', '盾牌') if isinstance(shield, dict) else shield), 'shield'


def armor_casting_block_reason(character):
    proficient = armor_proficiencies(character)
    labels = {'light': '轻甲', 'medium': '中甲', 'heavy': '重甲', 'shield': '盾牌'}
    for name, category in worn_armor_categories(_field(character, 'equipment')):
        if _stat_block_armor_matches(character, name, category):
            continue
        if category is None:
            return f'无法确认已穿戴「{name}」的护甲类别；请先卸下或补齐物品类别，再施法。'
        if category not in proficient:
            if pending := _pending_source(character, category):
                return f'{pending}，暂不能确认「{name}」的施法资格；请先卸下这件装备。'
            return f'当前穿戴「{name}」，但没有{labels[category]}熟练，不能施法；请先卸下这件装备。'
    return None


ARMOR_ROLL_REASON = 'nonproficient armor'


def armor_roll_context(character):
    """Private, current source facts for rule-only dice snapshots, never a grant.

    Do not add this to public entity projections: equipment can be private.
    Cached derived proficiencies are intentionally excluded.
    """
    from copy import deepcopy
    context = {key: deepcopy(_field(character, key)) for key in (
        'id', 'is_player', 'char_class', 'subclass', 'level', 'race',
        'equipment', 'multiclass_info', 'feats', 'stat_block_armor')}
    # AI-controlled ORM companions still use their character class, not the
    # monster equipment ruling. Keep this distinction through private adapters.
    if character is not None and (not isinstance(character, dict)
            or character.get('_armor_character_context')):
        context['_armor_character_context'] = True
    return context


def _is_monster_context(character):
    return (isinstance(character, dict) and character.get('is_player') is False
            and not character.get('_armor_character_context'))


def armor_roll_disadvantage(character, ability):
    """2014 nonproficiency affects STR/DEX rolls, not every roll by the wearer.

    An unknown category or unverified extra grant is not proof of lacking
    proficiency. Keep the existing source gate without inventing a penalty.
    """
    if ability not in {'str', 'dex'}:
        return False
    proficient = armor_proficiencies(character)
    return any(category is not None and category not in proficient
        and not _stat_block_armor_matches(character, name, category)
        and not _pending_source(character, category)
        for name, category in worn_armor_categories(_field(character, 'equipment')))


def _armor_key(name, category):
    # Canonical aliases match the same armor, not every armor in its category.
    for canonical, data in ARMOR.items():
        if name.casefold() in {canonical.casefold(), data['zh'].casefold()}:
            return canonical, category
    return name.casefold(), category


def initialize_stat_block_armor(enemy):
    """Only call when constructing a NEW server encounter from its stat block.

    2014 monsters are proficient with their own armor. Never lazily capture
    runtime equipment on a read/cast, nor copy a supplied proficiency ledger.
    New equipment requires a separate DM ruling; a category is not that ruling.
    """
    from copy import deepcopy
    equipment = deepcopy(enemy.get('equipment') or {})
    if isinstance(equipment, dict):
        armor = equipment.get('armor') or []
        # The monster's supplied armor includes a stowed original suit/shield.
        # This local inspection must not actually equip any item in the save.
        for item in armor if isinstance(armor, list) else [armor]:
            if isinstance(item, dict):
                item['equipped'] = True
        if isinstance(equipment.get('shield'), dict):
            equipment['shield']['equipped'] = True
    enemy['stat_block_armor'] = {'version': 1, 'actor_id': enemy['id'], 'items': [
        {'name': name, 'category': category}
        for name, category in worn_armor_categories(equipment)]}


def _stat_block_armor_matches(character, name, category):
    # ORM player/companion Characters never acquire monster privileges, even
    # from a similarly named saved field. The builder binds each encounter ID.
    if not _is_monster_context(character):
        return False
    record = character.get('stat_block_armor')
    if (not isinstance(record, dict) or record.get('version') != 1
            or not character.get('id') or record.get('actor_id') != character['id']):
        return False
    items = record.get('items')
    if not isinstance(items, list):
        return False
    return any(isinstance(item, dict) and isinstance(item.get('name'), str)
        and _armor_key(item['name'], item.get('category')) == _armor_key(name, category)
        for item in items)


def validate_armor_casting(character):
    if not isinstance(_field(character, 'equipment', {}) or {}, dict):
        raise HTTPException(409, '装备记录无法识别，请先检查角色装备；未消耗本次施法资源。')
    if reason := armor_casting_block_reason(character):
        raise HTTPException(400, reason)
