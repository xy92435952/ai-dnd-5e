from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock
import pytest

from schemas.rule_support import RuleSupport, SpellCatalogEntry
from services.rule_support_service import spell_admission_error, spell_support, class_support_catalog
from services.spell_service import spell_service


def test_every_catalog_entry_has_explicit_scope_and_does_not_mutate_registry():
    original = deepcopy(spell_service.get('睡眠'))
    catalog = spell_service.get_all()
    assert catalog
    for spell in catalog:
        SpellCatalogEntry.model_validate(spell)
        assert spell['support']['summary'] and spell['support']['scope']
    assert spell_service.get('睡眠') == original
    assert len(class_support_catalog()) == 13
    assert 'Artificer' in class_support_catalog()
    for support in class_support_catalog().values():
        RuleSupport.model_validate(support)


@pytest.mark.parametrize('name', ['Mage Hand', 'mage hand', '法师之手', 'Lesser Restoration'])
def test_unimplemented_mechanics_cannot_be_enabled_by_a_forged_annotation(name):
    spell = {'type': 'utility', 'support': {'status': 'complete', 'combat_mode': 'action'}}
    assert spell_admission_error(name, spell)


def test_reactions_and_narrative_magic_are_distinguished():
    assert spell_support('shield', {'type': 'utility'})['combat_mode'] == 'reaction'
    support = spell_support('Mage Hand', {'type': 'utility'})
    assert support['status'] == 'narrative' and support['combat_mode'] == 'unavailable'
    assert not spell_admission_error('Bless', {'type': 'utility'})


def test_banishment_catalog_opens_only_its_disclosed_battle_implementation():
    spell = spell_service.get('驱逐术')
    support = spell_support('驱逐术', spell)
    assert support['status'] == 'simplified' and support['combat_mode'] == 'action'
    assert not spell_admission_error('驱逐术', spell)
    limits = ' '.join(support['limitations'])
    for boundary in ['十个六秒游戏时段', '未知原生位面', '结束战斗后仍保持原专注', '原场地',
                     '准备动作', '成分', '跨位面寻回', '主持者可复核', '重试不重抽']:
        assert boundary in limits
    assert '提前返场' not in limits


@pytest.mark.asyncio
async def test_spell_prepare_rejects_no_effect_before_dice_turn_or_resources():
    from services.combat_spell_prepare_service import prepare_spell_roll
    from services.combat_spell_roll_service import CombatSpellRollError
    untouched = Mock(side_effect=AssertionError('must reject before mutation'))
    caster = SimpleNamespace(spell_slots={'2nd': 1})
    with pytest.raises(CombatSpellRollError, match='未消耗'):
        await prepare_spell_roll(None, combat_obj=None, session=None, caster=caster,
            caster_id='caster', spell_name='Lesser Restoration', spell_level=2,
            spell={'type': 'utility', 'level': 2}, target_id=None, target_ids=None,
            enemies=[], default_turn_state={}, get_turn_state=untouched,
            consume_slot=untouched, calc_upcast_dice=untouched)
    assert caster.spell_slots == {'2nd': 1}
    untouched.assert_not_called()


@pytest.mark.asyncio
async def test_unknown_utility_ai_cast_preserves_existing_concentration_and_slot():
    from services.combat_ai_spell_service import resolve_ai_spell_action
    caster = {'id': 'mage', 'concentration': 'Bless', 'spell_slots': {'1st': 1}}
    original = deepcopy(caster)
    result = await resolve_ai_spell_action(None, session=None, actor_name='Mage',
        is_enemy=True, caster=caster, actor_derived={}, decided_target_id=None, decided_reason='',
        decision={'action_type': 'spell', 'action_name': 'Unimplemented'}, state={},
        enemies=[], enemies_alive=[], all_characters=[],
        spell_service_obj=SimpleNamespace(get=lambda name: {'type': 'utility', 'level': 1, 'concentration': True}))
    assert result is None and caster == original
