"""User ruling: two-handed somatic gesture, with bounded physical exceptions."""
from copy import deepcopy
import pytest
from fastapi import HTTPException
from services.spell_material_service import plan_spell_material

SPELL = {'name_en': 'Burning Hands', 'level': 1}


@pytest.mark.parametrize('equipment,war,rescue,grapple,allowed', [
    ({}, False, False, False, True),
    ({'weapons': [{'name': 'Sword', 'equipped': True}]}, False, False, False, False),
    ({'gear': [{'name': 'Torch', 'held': True}]}, False, False, False, False),
    ({'weapons': [{'name': 'Sword', 'equipped': True}], 'shield': {'name': 'Shield'}}, True, False, False, True),
    ({'weapons': [{'name': 'Sword', 'equipped': True}], 'gear': [{'name': 'Focus', 'held': True}]}, True, False, False, False),
    ({'weapons': [{'name': 'Sword', 'equipped': True}]}, True, False, True, False),
    ({}, False, True, False, False),
    ({'gear': [{'name': 'Torch', 'held': False}]}, False, False, False, True),
])
def test_two_hands_and_war_caster_only_waives_weapon_shield(equipment, war, rescue, grapple, allowed):
    caster = {'id': 'caster', 'char_class': 'Fighter', 'level': 5,
        'equipment': equipment, 'feats': ['War Caster'] if war else [],
        'class_resources': {'rescue_target': 'rescued'} if rescue else {}}
    others = [{'id': 'grappled', 'conditions': ['grappled'], 'condition_durations': {'grappled': {'source_id': 'caster'}}}] if grapple else []
    before = deepcopy(caster)
    if allowed:
        assert plan_spell_material(caster, SPELL, others=others) is None
    else:
        with pytest.raises(HTTPException) as error:
            plan_spell_material(caster, SPELL, others=others)
        assert error.value.status_code == 400
    assert caster == before


def test_trusted_omit_verbal_somatic_skips_gesture_without_client_metadata_bypass():
    caster = {'id': 'caster', 'equipment': {'gear': [{'name': 'Torch', 'held': True}]}, 'conditions': ['silenced']}
    assert plan_spell_material(caster, SPELL, omit_verbal_somatic=True) is None
    with pytest.raises(HTTPException):
        plan_spell_material(caster, {**SPELL, 'components': [], 'omit_verbal_somatic': True})
