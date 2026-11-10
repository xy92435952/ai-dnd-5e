"""Reviewed 2014 costs; fixed aliases are compatibility labels, not shop prices.

Value is stored in copper pieces per inventory unit. Powder/ink can be measured;
an individual pearl or specific focus cannot be assembled from cheaper objects.
Compound costs and physical prerequisites are defined separately.
"""


MATERIAL_KINDS = {
    'diamond': 'Diamond',
    'diamond_dust': 'Diamond Dust',
    'gold_dust': 'Gold Dust',
    'ruby_dust': 'Ruby Dust',
    'lead_ink': 'Lead-based Ink',
    'pearl': 'Pearl',
    'owl_feather': 'Owl Feather',
    'jeweled_horn': 'Jeweled Horn',
    'glass_eye': 'Glass Eye',
    'charcoal': 'Charcoal', 'incense': 'Incense', 'herbs': 'Herbs',
    'brass_brazier': 'Brass Brazier', 'holy_water': 'Holy Water',
    'silver_dust': 'Silver Dust', 'iron_dust': 'Iron Dust',
    'honeycomb': 'Honeycomb', 'jade_dust': 'Jade Dust',
    'exquisite_chest': 'Exquisite Chest', 'chest_replica': 'Tiny Chest Replica',
}

# No free-form "(N gp)" parsing: only these reviewed old labels infer a value.
MATERIAL_ALIASES = {
    'Diamond (50 gp)': ('diamond', 5000),
    'Diamond Dust (100 gp)': ('diamond_dust', 10000),
    'Diamond Dust (25 gp)': ('diamond_dust', 2500),
    'Gold Dust (25 gp)': ('gold_dust', 2500),
    'Ruby Dust (50 gp)': ('ruby_dust', 5000),
    'Lead-based Ink (10 gp)': ('lead_ink', 1000),
    'Pearl (100 gp)': ('pearl', 10000),
    'Jeweled Horn (100 gp)': ('jeweled_horn', 10000),
    'Glass Eye (100 gp)': ('glass_eye', 10000),
    **{name: (kind, 0) for kind, name in MATERIAL_KINDS.items()},
    '钻石': ('diamond', 0), '钻石粉': ('diamond_dust', 0), '金粉': ('gold_dust', 0),
    '红宝石粉': ('ruby_dust', 0), '铅基墨水': ('lead_ink', 0),
    '珍珠': ('pearl', 0), '猫头鹰羽毛': ('owl_feather', 0),
    '镶宝石的号角': ('jeweled_horn', 0), '玻璃眼珠': ('glass_eye', 0),
}


def group(kind, gp, *, consumed=False, divisible=False, replaceable=False):
    return {'kind': kind, 'min_value_cp': gp * 100, 'consumed': consumed,
            'divisible': divisible, 'replaceable': replaceable}


PRICED_MATERIALS = {
    # User-provided PHB2014 Chinese translation, printed p174. A single
    # diamond is reusable; neither powder nor several cheaper gems substitute.
    'Chromatic Orb': {
        'label': '单颗价值至少50金币的钻石',
        'material_text': 'a diamond worth at least 50 gp',
        'cost_gp': 50, 'consumed': False,
        'priced_groups': [group('diamond', 50)],
    },
    'Arcane Lock': {
        'label': '价值至少25金币的金粉',
        'material_text': 'gold dust worth at least 25 gp, which the spell consumes',
        'cost_gp': 25, 'consumed': True,
        'priced_groups': [group('gold_dust', 25, consumed=True, divisible=True)],
    },
    'Continual Flame': {
        'label': '价值50金币的红宝石粉',
        'material_text': 'ruby dust worth 50 gp, which the spell consumes',
        'cost_gp': 50, 'consumed': True,
        'priced_groups': [group('ruby_dust', 50, consumed=True, divisible=True)],
    },
    'Illusory Script': {
        'label': '价值至少10金币的铅基墨水',
        'material_text': 'a lead-based ink worth at least 10 gp, which the spell consumes',
        'cost_gp': 10, 'consumed': True,
        'priced_groups': [group('lead_ink', 10, consumed=True, divisible=True)],
    },
    'Nondetection': {
        'label': '价值25金币的钻石粉',
        'material_text': 'a pinch of diamond dust worth 25 gp sprinkled over the target, which the spell consumes',
        'cost_gp': 25, 'consumed': True,
        'priced_groups': [group('diamond_dust', 25, consumed=True, divisible=True)],
    },
    'Stoneskin': {
        'label': '价值100金币的钻石粉',
        'material_text': 'diamond dust worth 100 gp, which the spell consumes',
        'cost_gp': 100, 'consumed': True,
        'priced_groups': [group('diamond_dust', 100, consumed=True, divisible=True)],
    },
    'Identify': {
        'label': '单颗价值至少100金币的珍珠，以及一根猫头鹰羽毛',
        'material_text': 'a pearl worth at least 100 gp and an owl feather',
        'cost_gp': 100, 'consumed': False, 'focus_classes': ['Bard', 'Wizard'],
        'priced_groups': [group('pearl', 100), group('owl_feather', 0, replaceable=True)],
    },
    'Clairvoyance': {
        'label': '价值至少100金币的专用法器：聆听用镶宝石号角，观察用玻璃眼珠',
        'material_text': 'a focus worth at least 100 gp, either a jeweled horn for hearing or a glass eye for seeing',
        'cost_gp': 100, 'consumed': False,
        'material_modes': {
            'hearing': [group('jeweled_horn', 100)],
            'seeing': [group('glass_eye', 100)],
        },
    },
}
