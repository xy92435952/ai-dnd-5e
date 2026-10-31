"""2014 compound components; these definitions do not admit spell executors.

Inventory quantity counts authored portions, not inferred flask volumes. The
unpriced protection spell has no invented minimum gold cost. Find Familiar's
fire and Secret Chest's corresponding objects must be evidenced in saved gear.
"""
from services.spell_priced_material_definitions import group


def pool(kinds, gp):
    return {'kinds': kinds, 'min_value_cp': gp * 100, 'consumed': True,
            'divisible': True, 'replaceable': False}


COMPOUND_MATERIALS = {
    'Find Familiar': {
        'label': '共值10金币的木炭、熏香和草药，在黄铜火盆中以火消耗',
        'material_text': '10 gp worth of charcoal, incense, and herbs that must be consumed by fire in a brass brazier',
        'cost_gp': 10, 'consumed': True,
        'recipes': [[pool(['charcoal', 'incense', 'herbs'], 10),
                     {**group('brass_brazier', 0), 'properties': {'burning': True}}]],
        'procedure': 'burn_in_brass_brazier',
    },
    'Glyph of Warding': {
        'label': '熏香，以及价值至少200金币的钻石粉；两者均消耗',
        'material_text': 'incense and powdered diamond worth at least 200 gp, which the spell consumes',
        'cost_gp': 200, 'consumed': True,
        'recipes': [[group('incense', 0, consumed=True),
                     group('diamond_dust', 200, consumed=True, divisible=True)]],
    },
    'Magic Circle': {
        'label': '价值至少100金币的圣水，或共值至少100金币的银粉与铁粉；施法消耗',
        'material_text': 'holy water or powdered silver and iron worth at least 100 gp, which the spell consumes',
        'cost_gp': 100, 'consumed': True,
        'recipes': [[group('holy_water', 100, consumed=True, divisible=True)],
                    [pool(['silver_dust', 'iron_dust'], 100)]],
    },
    'Magic Mouth': {
        'label': '一小块蜂巢，以及价值至少10金币的玉石粉；两者均消耗',
        'material_text': 'a small bit of honeycomb and jade dust worth at least 10 gp, which the spell consumes',
        'cost_gp': 10, 'consumed': True,
        'recipes': [[group('honeycomb', 0, consumed=True),
                     group('jade_dust', 10, consumed=True, divisible=True)]],
    },
    'Protection from Evil and Good': {
        'label': '一份圣水，或一份银粉和一份铁粉；无最低金币价值，施法消耗',
        'material_text': 'holy water or powdered silver and iron, which the spell consumes',
        'cost_gp': 0, 'consumed': True,
        'recipes': [[group('holy_water', 0, consumed=True)],
                    [group('silver_dust', 0, consumed=True), group('iron_dust', 0, consumed=True)]],
    },
    'Secret Chest': {
        'label': '3×2×2尺的精制珍贵材料箱（至少5000金币），与相同材料制作的微型复制品（至少50金币）',
        'material_text': 'an exquisite chest, 3 feet by 2 feet by 2 feet, constructed from rare materials worth at least 5,000 gp, and a Tiny replica made from the same materials worth at least 50 gp',
        'cost_gp': 5050, 'consumed': False,
        'recipes': [[group('exquisite_chest', 5000), group('chest_replica', 50)]],
        'paired_chest': True,
    },
}
