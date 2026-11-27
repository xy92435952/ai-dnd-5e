from copy import deepcopy
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from services.combat_reaction_component_service import reaction_component_error, require_reaction_components
from services.combat_reaction_service import apply_shield_spell


@pytest.mark.parametrize('kind', ['shield', 'absorb_elements', 'counterspell', 'hellish_rebuke'])
@pytest.mark.parametrize('mode,allowed', [('empty', True), ('weapon_shield', False),
    ('war_caster', True), ('two_gear_war_caster', False), ('overfull_war_caster', False)])
def test_reaction_components_share_real_hands_and_do_not_mutate(kind, mode, allowed):
    equipment = {} if mode == 'empty' else {'weapons': [{'name': 'Sword', 'equipped': True}], 'shield': {'name': 'Shield'}}
    feats = ['War Caster'] if 'war_caster' in mode else []
    if mode == 'two_gear_war_caster':
        equipment = {'gear': [{'name': 'Arcane Focus', 'held': True}, {'name': 'Torch', 'held': True}]}
    elif mode == 'overfull_war_caster':
        equipment['gear'] = [{'name': 'Arcane Focus', 'held': True}]
    actor = {'id': 'caster', 'char_class': 'Fighter', 'subclass': 'Eldritch Knight', 'level': 13,
        'equipment': equipment, 'feats': feats, 'spell_slots': {'1st': 2, '3rd': 1}}
    before = deepcopy(actor)
    assert (reaction_component_error(actor, kind) is None) is allowed
    assert actor == before


@pytest.mark.parametrize('kind,blocked', [('shield', True), ('absorb_elements', False), ('counterspell', False), ('hellish_rebuke', True)])
@pytest.mark.parametrize('condition', ['silenced', 'gagged'])
def test_somatic_reactions_remain_possible_when_verbal_components_are_blocked(kind, blocked, condition):
    error = reaction_component_error({'conditions': [condition], 'equipment': {}}, kind)
    assert bool(error) is blocked
    if blocked: assert '言语' in error


@pytest.mark.parametrize('rescue,same,blocked', [(False, False, False), (True, True, False), (True, False, True)])
def test_reaction_grapple_and_rescue_use_the_same_deduplicated_hands(rescue, same, blocked):
    actor = {'id': 'a', 'equipment': {}, 'class_resources': {'rescue_target': 'b' if same else 'c'} if rescue else {}}
    target = {'id': 'b', 'conditions': ['grappled'], 'condition_durations': {'grappled': {'source_id': 'a'}}}
    assert bool(reaction_component_error(actor, 'counterspell', others=[target, target])) is blocked


def test_missing_audited_reaction_definition_is_not_silently_waived(monkeypatch):
    monkeypatch.setattr('services.combat_reaction_component_service.component_definition', lambda _: None)
    with pytest.raises(HTTPException) as exc:
        require_reaction_components({}, 'shield')
    assert exc.value.status_code == 409 and '定义暂不可用' in exc.value.detail
    assert reaction_component_error({}, 'parry') is None


def test_shield_direct_cost_adapter_rejects_before_slot_or_effect():
    actor = SimpleNamespace(id='hero', known_spells=['Shield'], prepared_spells=[], spell_slots={'1st': 2},
        conditions=['gagged'], equipment={}, class_resources={}, condition_durations={})
    before = deepcopy(vars(actor))
    with pytest.raises(HTTPException) as exc:
        apply_shield_spell(actor, SimpleNamespace())
    assert exc.value.status_code == 409 and '言语' in exc.value.detail
    assert vars(actor) == before


@pytest.mark.parametrize('caster_class,feat_class,prepared,slots', [
    ('Sorcerer', 'Sorcerer', [], [1, 2]),
    ('Sorcerer', 'Wizard', [], []),
    ('Wizard', 'Wizard', [], []),
    ('Wizard', 'Wizard', ['Absorb Elements'], [1, 2]),
])
def test_absorb_spell_slots_and_magic_initiate_are_independent(caster_class, feat_class, prepared, slots):
    from services.combat_reaction_component_service import pay_absorb_elements
    from services.combat_reaction_service import absorb_elements_resources

    actor = SimpleNamespace(char_class=caster_class, known_spells=[], prepared_spells=prepared,
        feats=[{'name': 'Magic Initiate', 'spellcasting_class': feat_class, 'spell': 'Absorb Elements'}],
        class_resources={'magic_initiate_spell_uses_remaining': 1}, spell_slots={'1st': 1, '2nd': 1},
        equipment={}, conditions=[])
    eligible = absorb_elements_resources(actor)
    assert [option['spell_slot_level'] for option in eligible if option['slot_level']] == slots
    payment = pay_absorb_elements(actor, absorb_elements_source='magic_initiate')
    assert payment['slot_level'] == 1 and payment['slot_used'] is None
    assert actor.spell_slots == {'1st': 1, '2nd': 1}
    assert [option['spell_slot_level'] for option in absorb_elements_resources(actor)] == slots
