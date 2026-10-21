import pytest

from schemas.rule_support import RuleSupportCatalog
from services.subclass_coverage_service import subclass_coverage_catalog
from services.dnd_subclass_effects import apply_subclass_effects
from services.spell_service import spell_service
from services.rule_support_service import spell_admission_error


def effects(cls, subclass, level):
    return apply_subclass_effects(cls_key=cls, subclass=subclass, level=level,
        ability_modifiers={'dex': 2, 'cha': 3}, proficiency_bonus=2,
        base_ac=12, hp_max=10)


def test_catalog_distinguishes_phb_from_extensions_without_claiming_completion():
    catalog = subclass_coverage_catalog()
    validated = RuleSupportCatalog(subclasses=catalog)
    entries = [value for names in validated.subclasses.values() for value in names.values()]
    assert len(entries) == 54
    assert sum(entry.source == 'PHB 2014' for entry in entries) == 40
    assert all(not entry.complete for entry in entries)
    assert all(entry.unlock_level == entry.feature_levels[0] for entry in entries)


@pytest.mark.parametrize('cls,subclass', [('Fighter', 'Champion'), ('Wizard', 'Evocation'),
    ('Ranger', 'Hunter'), ('Paladin', 'Vengeance'), ('Druid', 'Moon')])
def test_preselected_subclass_cannot_grant_effects_before_unlock(cls, subclass):
    assert effects(cls, subclass, 1)['subclass_effects'] == {}


@pytest.mark.parametrize('cls,subclass,flag,unlock', [
    ('Paladin', 'Devotion', 'aura_of_devotion', 7),
    ('Paladin', 'Ancients', 'aura_of_warding', 7),
    ('Monk', 'Shadow', 'shadow_step', 6),
    ('Cleric', 'Tempest', 'destructive_wrath', 2),
    ('Wizard', 'Transmutation', 'transmuters_stone', 6),
    ('Warlock', 'Archfey', 'misty_escape', 6),
    ('Warlock', 'Great Old One', 'thought_shield', 10),
])
def test_later_features_unlock_at_their_actual_class_level(cls, subclass, flag, unlock):
    assert not effects(cls, subclass, unlock - 1)['subclass_effects'].get(flag)
    assert effects(cls, subclass, unlock)['subclass_effects'].get(flag)


def test_high_spell_metadata_and_scaling_match_2014_boundaries():
    assert spell_service.get('总治愈')['level'] == 9
    assert spell_service.get('瓦解术')['half_on_save'] is False
    assert spell_service.calc_upcast_dice('连锁闪电', 9) == '10d8'
    assert spell_service.calc_upcast_dice('瓦解术', 9) == '10d6+40|+3d6×3'
    assert spell_service.get('陨石群')['range'] == 1056
    assert spell_service.get('再生术')['casting_time'] == '1 minute'
    assert spell_service.get('复生')['casting_time'] == '1 hour'


@pytest.mark.parametrize('name', ['总治愈', '奥术火球', '再生术', '复生'])
def test_unfinished_high_spell_lifecycle_cannot_use_incorrect_generic_executor(name):
    assert '未消耗' in spell_admission_error(name, spell_service.get(name))
