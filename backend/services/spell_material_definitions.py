"""Reviewed ordinary 2014 components; names below are inventory aliases.

Each item_set is a complete alternative; every member of that set is required.
The source text remains in spell_components_2014.json, separate from execution.
This does not grant a class permission to learn or cast the spell.
"""


def item(*names, quantity=1):
    return {'names': list(names), 'quantity': quantity}


ORDINARY_MATERIALS = {
    'Sleep': {
        'label': '少许细沙、玫瑰花瓣或一只蟋蟀',
        'material_text': 'a pinch of fine sand, rose petals, or a cricket',
        'focus_classes': ['Bard', 'Sorcerer', 'Wizard'],
        'item_sets': [[item('Fine Sand', 'Rose Petals', 'Cricket', '细沙', '玫瑰花瓣', '蟋蟀')]],
    },
    'Shatter': {
        'label': '一片云母', 'material_text': 'a chip of mica',
        'focus_classes': ['Bard', 'Sorcerer', 'Warlock', 'Wizard'],
        'item_sets': [[item('Mica', '云母')]],
    },
    'Fear': {
        'label': '一根白色羽毛或母鸡心脏',
        'material_text': 'a white feather or the heart of a hen',
        'focus_classes': ['Bard', 'Sorcerer', 'Warlock', 'Wizard'],
        'item_sets': [[item('White Feather', 'Hen Heart', '白色羽毛', '母鸡心脏')]],
    },
    'Fireball': {
        'label': '蝙蝠粪与硫磺制成的小球',
        'material_text': 'a tiny ball of bat guano and sulfur',
        'focus_classes': ['Sorcerer', 'Wizard'],
        'item_sets': [[item('Bat Guano and Sulfur', '蝙蝠粪硫磺球')]],
    },
    'Lightning Bolt': {
        'label': '少许毛皮，以及琥珀、晶体或玻璃制成的棒',
        'material_text': 'a bit of fur and a rod of amber, crystal, or glass',
        'focus_classes': ['Sorcerer', 'Wizard'],
        'item_sets': [[item('Fur', '毛皮'),
                       item('Amber Rod', 'Crystal Rod', 'Glass Rod', '琥珀棒', '晶体棒', '玻璃棒')]],
    },
    'Invisibility': {
        'label': '包在阿拉伯胶中的睫毛',
        'material_text': 'an eyelash encased in gum arabic',
        'focus_classes': ['Bard', 'Sorcerer', 'Warlock', 'Wizard'],
        'item_sets': [[item('Eyelash in Gum Arabic', '包在阿拉伯胶中的睫毛')]],
    },
    'Web': {
        'label': '少许蜘蛛网', 'material_text': 'a bit of spiderweb',
        'focus_classes': ['Sorcerer', 'Wizard'],
        'item_sets': [[item('Spiderweb', '蜘蛛网')]],
    },
    'Fly': {
        'label': '鸟类的一根飞羽', 'material_text': 'a wing feather from any bird',
        'focus_classes': ['Sorcerer', 'Warlock', 'Wizard'],
        'item_sets': [[item('Bird Wing Feather', '鸟类飞羽')]],
    },
    'Slow': {
        'label': '一滴糖蜜', 'material_text': 'a drop of molasses',
        'focus_classes': ['Sorcerer', 'Wizard'],
        'item_sets': [[item('Molasses', '糖蜜')]],
    },
}

# Only class/spell combinations listed above may use these generic focuses.
# Specialized weapons, worn/embedded symbols and multiclass provenance need
# their own rules adapters, not an inference from an item's descriptive prose.
FOCUS_ITEMS = {
    'Wizard': ['Arcane Focus', '奥术法器'],
    'Sorcerer': ['Arcane Focus', '奥术法器'],
    'Warlock': ['Arcane Focus', '奥术法器'],
    'Bard': ['Musical Instrument', '乐器'],
}
