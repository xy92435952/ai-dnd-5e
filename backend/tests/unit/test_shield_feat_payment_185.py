from copy import deepcopy
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from services.combat_reaction_service import apply_shield_spell, available_shield_feat, pay_shield_spell
from services.magic_initiate_spell_service import MAGIC_INITIATE_RESOURCE_KEY as USES


def actor(*, source='Wizard', spell='Shield', uses=1, known=True):
    return SimpleNamespace(id='hero', char_class='Sorcerer' if known else 'Fighter',
        known_spells=['Shield'] if known else [], prepared_spells=[], spell_slots={'1st': 2} if known else {},
        conditions=[], condition_durations={}, equipment={},
        feats=[{'name': 'Magic Initiate', 'spellcasting_class': source, 'spell': spell}],
        class_resources={USES: uses, 'preserve': {'unique': 4}})


@pytest.mark.parametrize('source,spell', [('Wizard', 'Shield'), ('Sorcerer', '5e_2014:spell:shield')])
def test_paid_feat_use_sets_first_level_effect_without_slot(source, spell):
    caster = actor(source=source, spell=spell, known=False)
    assert available_shield_feat(caster) == {
        'resource_source': 'magic_initiate', 'resource_key': USES, 'uses_remaining': 1}
    combat = SimpleNamespace(id='combat', round_number=2, current_turn_index=0, turn_order=[{'character_id': 'enemy'}])
    paid = apply_shield_spell(caster, combat, shield_source='magic_initiate')
    assert paid == {'slot_used': None, 'slot_level': 1, 'resource_source': 'magic_initiate',
        'resource_key': USES, 'uses_remaining': 0}
    assert caster.class_resources == {USES: 0, 'preserve': {'unique': 4}}
    assert caster.spell_slots == {}
    assert caster.condition_durations['shield_spell'] == {
        'rounds': 1, 'expires_on': 'turn_start', 'applied_turn_token': '2:0:enemy', 'spell_level': 1}


@pytest.mark.parametrize('case', ['depleted', 'wrong-class', 'wrong-spell', 'silenced', 'occupied', 'wrong-level', 'wrong-source'])
def test_invalid_feat_choice_keeps_even_a_legal_ordinary_slot(case):
    caster = actor(source='Bard' if case == 'wrong-class' else 'Wizard',
        spell='Mage Armor' if case == 'wrong-spell' else 'Shield', uses=0 if case == 'depleted' else 1)
    if case == 'silenced':
        caster.conditions = ['silenced']
    if case == 'occupied':
        caster.equipment = {'weapons': [{'name': 'Dagger', 'equipped': True}], 'shield': {'name': 'Shield'}}
    before = deepcopy(caster.__dict__)
    with pytest.raises(HTTPException) as rejected:
        pay_shield_spell(caster, shield_source='other' if case == 'wrong-source' else 'magic_initiate',
            slot_level=1 if case == 'wrong-level' else None)
    assert rejected.value.status_code == 409
    assert caster.__dict__ == before


def test_legacy_omission_only_uses_slot():
    caster = actor()
    paid = pay_shield_spell(caster)
    assert paid == {'slot_used': '1st', 'slot_level': 1}
    assert caster.spell_slots == {'1st': 1}
    assert caster.class_resources[USES] == 1
    feat_only = actor(known=False)
    with pytest.raises(HTTPException) as rejected:
        pay_shield_spell(feat_only)
    assert rejected.value.status_code == 409 and feat_only.class_resources[USES] == 1


def test_archdruid_uses_the_feat_only_in_normal_form():
    from services.combat_reaction_prompt_service import build_reaction_prompt

    caster = actor(known=False)
    caster.char_class, caster.level = 'Druid', 20
    caster.hp_current, caster.derived = 30, {'ac': 15}
    hit = SimpleNamespace(attack_roll={'hit': True, 'attack_total': 17, 'target_ac': 15})
    caster.class_resources['wild_shape_active'] = 'Brown Bear'
    before = deepcopy(caster.__dict__)
    assert available_shield_feat(caster) is None
    assert build_reaction_prompt(caster, {}, caster.id, 'Enemy', 'enemy', 5, hit)[2] is None
    with pytest.raises(HTTPException) as rejected:
        pay_shield_spell(caster, shield_source='magic_initiate')
    assert rejected.value.status_code == 409 and caster.__dict__ == before
    caster.class_resources.pop('wild_shape_active')
    assert available_shield_feat(caster)['uses_remaining'] == 1
    _, _, prompt = build_reaction_prompt(caster, {}, caster.id, 'Enemy', 'enemy', 5, hit)
    assert any(option.get('shield_source') == 'magic_initiate' for option in prompt['options'])
    assert pay_shield_spell(caster, shield_source='magic_initiate')['uses_remaining'] == 0
