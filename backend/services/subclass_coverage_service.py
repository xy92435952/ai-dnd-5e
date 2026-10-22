"""Scope and audit status, deliberately separate from executable feature flags."""
from services.dnd_subclass_progression import SUBCLASS_OPTIONS, SUBCLASS_UNLOCK_LEVELS

PHB_SUBCLASSES = {
    'Barbarian': ['Berserker', 'Totem Warrior'],
    'Bard': ['Lore', 'Valor'],
    'Cleric': ['Life', 'Light', 'War', 'Knowledge', 'Trickery', 'Nature', 'Tempest'],
    'Druid': ['Land', 'Moon'],
    'Fighter': ['Champion', 'Battle Master', 'Eldritch Knight'],
    'Monk': ['Open Hand', 'Shadow', 'Four Elements'],
    'Paladin': ['Devotion', 'Ancients', 'Vengeance'],
    'Ranger': ['Hunter', 'Beast Master'],
    'Rogue': ['Thief', 'Assassin', 'Arcane Trickster'],
    'Sorcerer': ['Draconic', 'Wild Magic'],
    'Warlock': ['Fiend', 'Archfey', 'Great Old One'],
    'Wizard': ['Evocation', 'Abjuration', 'Illusion', 'Necromancy',
               'Conjuration', 'Divination', 'Enchantment', 'Transmutation'],
}

# These are feature acquisition checkpoints, not a claim that every feature
# at those levels is implemented. Detailed feature evidence is added per Goal.
SUBCLASS_LEVELS = {
    'Barbarian': [3, 6, 10, 14], 'Bard': [3, 6, 14],
    'Cleric': [1, 2, 6, 8, 17], 'Druid': [2, 6, 10, 14],
    'Fighter': [3, 7, 10, 15, 18], 'Monk': [3, 6, 11, 17],
    'Paladin': [3, 7, 15, 20], 'Ranger': [3, 7, 11, 15],
    'Rogue': [3, 9, 13, 17], 'Sorcerer': [1, 6, 14, 18],
    'Warlock': [1, 6, 10, 14], 'Wizard': [2, 6, 10, 14],
}


def subclass_coverage_catalog():
    return {cls: {name: {
        'source': 'PHB 2014' if name in PHB_SUBCLASSES[cls] else '扩展规则',
        'unlock_level': SUBCLASS_UNLOCK_LEVELS[cls],
        'feature_levels': list(SUBCLASS_LEVELS[cls]),
        'audit_status': 'in_progress' if name in PHB_SUBCLASSES[cls] else 'deferred',
        'complete': False,
        'summary': ('本轮逐项补齐：已有部分效果，全部等级能力尚未验收完成。'
                    if name in PHB_SUBCLASSES[cls] else
                    '已纳入Xanathar/Tasha后续专项；已有部分效果，完整能力待逐项验收。'),
    } for name in names} for cls, names in SUBCLASS_OPTIONS.items()}
