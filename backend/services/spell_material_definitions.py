"""Reviewed ordinary 2014 components; names below are inventory aliases.

Each item_set is a complete alternative; every member of that set is required.
The source text remains in spell_components_2014.json, separate from execution.
This does not grant a class permission to learn or cast the spell.
"""


def item(*names, quantity=1):
    return {'names': list(names), 'quantity': quantity}


ORDINARY_MATERIALS = {
    'Resistance': {
        'label': '一件微型斗篷', 'material_text': 'a miniature cloak',
        'focus_classes': ['Cleric', 'Druid'],
        'item_sets': [[item('Miniature Cloak', '微型斗篷')]],
    },
    'Mending': {
        'label': '两块磁石', 'material_text': 'two lodestones',
        'focus_classes': ['Bard', 'Cleric', 'Druid', 'Sorcerer', 'Wizard'],
        'item_sets': [[item('Lodestone', '磁石', quantity=2)]],
    },
    'Animate Dead': {
        'label': '一滴血、一片血肉与少许骨粉',
        'material_text': 'a drop of blood, a piece of flesh, and a pinch of bone dust',
        'focus_classes': ['Wizard'],
        'item_sets': [[item('Blood', '血液'), item('Flesh', '血肉'), item('Bone Dust', '骨粉')]],
    },
    'Banishment': {
        'label': '使所选目标厌恶的物品', 'material_text': 'an item distasteful to the target',
        'focus_classes': ['Sorcerer', 'Warlock', 'Wizard'], 'targeted_material': True,
        'item_sets': [],
    },
    'Confusion': {
        'label': '三个坚果壳', 'material_text': 'three nut shells',
        'focus_classes': ['Bard', 'Sorcerer', 'Wizard'],
        'item_sets': [[item('Nut Shell', '坚果壳', quantity=3)]],
    },
    'Dancing Lights': {
        'label': '少许磷、榆木或一只萤火虫',
        'material_text': 'a bit of phosphorus or wychwood, or a glowworm',
        'focus_classes': ['Bard', 'Sorcerer', 'Wizard'],
        'item_sets': [[item('Phosphorus', 'Wychwood', 'Glowworm', '磷', '榆木', '萤火虫')]],
    },
    'Feather Fall': {
        'label': '一根小羽毛或一片绒羽', 'material_text': 'a small feather or piece of down',
        'focus_classes': ['Bard', 'Sorcerer', 'Wizard'],
        'item_sets': [[item('Small Feather', 'Down', '小羽毛', '绒羽')]],
    },
    'Ice Storm': {
        'label': '少许尘土与几滴水', 'material_text': 'a pinch of dust and a few drops of water',
        'focus_classes': ['Sorcerer', 'Wizard'],
        'item_sets': [[item('Dust', '尘土'), item('Water', '水')]],
    },
    'Light': {
        'label': '一只萤火虫或发光苔藓', 'material_text': 'a firefly or phosphorescent moss',
        'focus_classes': ['Bard', 'Sorcerer', 'Wizard'],
        'item_sets': [[item('Firefly', 'Phosphorescent Moss', '萤火虫', '发光苔藓')]],
    },
    'Minor Illusion': {
        'label': '少许羊毛', 'material_text': 'a bit of fleece',
        'focus_classes': ['Bard', 'Sorcerer', 'Warlock', 'Wizard'],
        'item_sets': [[item('Fleece', '羊毛')]],
    },
    'Polymorph': {
        'label': '一只毛虫茧', 'material_text': 'a caterpillar cocoon',
        'focus_classes': ['Bard', 'Sorcerer', 'Wizard'],
        'item_sets': [[item('Caterpillar Cocoon', '毛虫茧')]],
    },
    'Spider Climb': {
        'label': '一滴沥青与一只蜘蛛', 'material_text': 'a drop of bitumen and a spider',
        'focus_classes': ['Sorcerer', 'Warlock', 'Wizard'],
        'item_sets': [[item('Bitumen', '沥青'), item('Spider', '蜘蛛')]],
    },
    'Hideous Laughter': {
        'label': '小馅饼和一根羽毛',
        'material_text': 'tiny tarts and a feather that is waved in the air',
        'focus_classes': ['Bard', 'Wizard', 'Warlock'],
        'item_sets': [[item('Tiny Tarts', '小馅饼'), item('Feather', '羽毛')]],
    },
    'Color Spray': {
        'label': '少许红黄蓝三色粉末或沙',
        'material_text': 'a pinch of powder or sand that is colored red, yellow, and blue',
        'focus_classes': ['Sorcerer', 'Wizard'],
        'item_sets': [[item('Tricolor Powder', 'Tricolor Sand', '三色粉末', '三色沙')]],
    },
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
    'Bard': ['Musical Instrument', '乐器', 'Lute', '鲁特琴'],
    'Cleric': ['Holy Symbol', '圣徽'],
    'Druid': ['Druidic Focus', '德鲁伊法器', 'Yew Wand', '紫杉魔杖'],
}
