"""Armor restrictions are independent of components and monster class names."""
from copy import deepcopy
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from services.armor_proficiency_service import armor_casting_block_reason
from services.combat_reaction_component_service import reaction_component_error
from services.game_combat_setup_service import build_enemy_from_module, _fallback_enemy_from_dm
from services.spell_material_service import plan_spell_material, plan_session_spell_material


@pytest.mark.parametrize('spell', [
    {'name_en': 'Magic Missile', 'level': 1},
    {'name_en': 'Mending', 'level': 0},
    {'name_en': 'Unknown legacy spell', 'level': 1},
])
@pytest.mark.parametrize('subtle', [False, True])
async def test_every_new_cast_checks_armor_before_unknown_or_waived_components(spell, subtle):
    actor = SimpleNamespace(char_class='Wizard', level=5,
        equipment={'armor': [{'name': 'Plate'}]}, feats=['War Caster'],
        class_resources={}, spell_slots={'1st': 2})
    before = deepcopy(vars(actor))
    for invoke in ('ordinary', 'session'):
        with pytest.raises(HTTPException) as exc:
            if invoke == 'session':
                await plan_session_spell_material(None, None, actor, spell, omit_verbal_somatic=subtle)
            else:
                plan_spell_material(actor, spell, omit_verbal_somatic=subtle)
        assert exc.value.status_code == 400 and '没有重甲熟练' in exc.value.detail
    assert vars(actor) == before


@pytest.mark.parametrize('kind', ['shield', 'absorb_elements', 'counterspell', 'hellish_rebuke'])
@pytest.mark.parametrize('proficient', [False, True])
def test_reaction_spell_and_war_caster_do_not_waive_armor(kind, proficient):
    actor = {'char_class': 'Fighter' if proficient else 'Wizard', 'level': 13,
        'equipment': {'armor': [{'name': 'Plate'}], 'shield': {'name': 'Shield'}},
        'feats': ['War Caster']}
    before = deepcopy(actor)
    reason = reaction_component_error(actor, kind)
    assert (reason is None) is proficient
    if reason:
        assert '没有重甲熟练' in reason
    assert actor == before


@pytest.mark.parametrize('builder', [build_enemy_from_module, lambda item: _fallback_enemy_from_dm(item, 'Mage')])
@pytest.mark.parametrize('armor', [{'name': 'Chain Mail'}, {'name': 'Custom shell', 'type': 'medium'},
    {'name': 'Unclassified authored armor'}])
def test_monster_original_armor_is_bound_to_spawn_and_never_expands_on_read(builder, armor):
    source = {'name': 'Mage', 'equipment': {'armor': [armor]},
        'stat_block_armor': {'version': 1, 'items': [{'name': 'Plate', 'category': 'heavy'}]}}
    enemy = builder(source)
    original = deepcopy(enemy)
    assert armor_casting_block_reason(enemy) is None
    assert enemy == original and enemy['stat_block_armor']['actor_id'] == enemy['id']
    enemy['equipment']['armor'] = [{'name': 'Plate'}]
    before = deepcopy(enemy)
    assert '护甲熟练尚未裁定' in armor_casting_block_reason(enemy)
    assert enemy == before
    enemy['equipment']['armor'] = [armor]
    assert armor_casting_block_reason(enemy) is None
    assert armor_casting_block_reason(SimpleNamespace(**enemy))
    enemy['id'] = 'different-encounter'
    assert armor_casting_block_reason(enemy)


def test_monster_aliases_original_shield_natural_armor_and_legacy_fail_closed():
    enemy = build_enemy_from_module({'equipment': {'armor': [{'name': 'Chain Mail'}], 'shield': {'name': 'Shield'}}})
    enemy['equipment']['armor'][0]['name'] = '锁甲'
    assert armor_casting_block_reason(enemy) is None
    assert reaction_component_error(enemy, 'counterspell') is None
    # AC/natural armor are not wearable equipment and give no armor training.
    natural = build_enemy_from_module({'ac': 19, 'ac_source': 'natural armor'})
    assert armor_casting_block_reason(natural) is None
    natural['equipment']['armor'] = [{'name': 'Leather'}]
    assert armor_casting_block_reason(natural)
    legacy = {'id': 'old-enemy', 'is_player': False, 'equipment': {'armor': [{'name': 'Leather'}]}}
    before = deepcopy(legacy)
    assert armor_casting_block_reason(legacy)
    assert legacy == before  # Never infer an original stat block from changed equipment.


@pytest.mark.parametrize('record', [None, {}, {'version': 1, 'actor_id': 'a', 'items': None},
    {'version': 2, 'actor_id': 'a', 'items': []}])
def test_malformed_or_future_monster_ledger_does_not_bypass(record):
    assert armor_casting_block_reason({'id': 'a', 'is_player': False, 'stat_block_armor': record,
        'equipment': {'armor': [{'name': 'Plate'}]}})


def test_original_monster_armor_record_is_private_in_campaign_projection():
    from services.campaign_visibility_service import public_game_state
    enemy = build_enemy_from_module({'equipment': {'armor': [{'name': 'Plate'}]}})
    state = {'enemies': [enemy]}
    before = deepcopy(state)
    public = public_game_state(state, {})
    assert 'stat_block_armor' not in public['enemies'][0]
    assert state == before


def test_original_stowed_armor_remains_proficient_when_later_donned():
    equipment = {'armor': [{'name': 'Leather', 'equipped': False}],
        'shield': {'name': 'Shield', 'equipped': False}}
    enemy = build_enemy_from_module({'equipment': equipment})
    assert not enemy['equipment']['armor'][0]['equipped']
    assert not enemy['equipment']['shield']['equipped']
    enemy['equipment']['armor'][0]['equipped'] = True
    enemy['equipment']['shield']['equipped'] = True
    assert armor_casting_block_reason(enemy) is None
    assert equipment['armor'][0]['equipped'] is False


def test_archdruid_component_exemption_does_not_grant_plate_proficiency():
    actor = {'char_class': 'Druid', 'level': 20, 'class_resources': {},
        'equipment': {'armor': [{'name': 'Plate'}]}}
    with pytest.raises(HTTPException, match='没有重甲熟练'):
        plan_spell_material(actor, {'name_en': 'Mending', 'level': 0})
