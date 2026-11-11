"""Fire Bolt saves total-level growth before any paid interruption."""
from copy import deepcopy

import pytest
from fastapi import HTTPException

from services import combat_single_spell_service as single


SPELL = {'name': '火焰射线', 'name_en': 'Fire Bolt', 'type': 'damage', 'level': 0,
         'damage_dice': '1d10', 'range': 24,
         'cantrip_scale': {'1': '1d10', '5': '2d10', '11': '3d10', '17': '4d10'}}


@pytest.mark.parametrize('level,count', [(1, 1), (4, 1), (5, 2), (10, 2), (11, 3), (16, 3), (17, 4), (20, 4)])
def test_saved_growth_and_critical_do_not_read_live_level_or_catalog(monkeypatch, level, count):
    from services import dnd_rules
    from services.combat_spell_resolution_service import apply_spell_critical_damage
    from services.combat_spell_damage_component_service import resolve_spell_damage_components
    catalog = deepcopy(SPELL)
    saved = single.bind_fire_bolt_damage(catalog, level)
    assert catalog == SPELL
    catalog.update(damage_dice='99d20', cantrip_scale={'1': '99d20'})
    calls = []
    def roll(notation):
        calls.append(notation)
        assert notation == f'{count}d10'
        return {'notation': notation, 'rolls': [3] * count, 'bonus': 0, 'total': count * 3}
    monkeypatch.setattr(dnd_rules, 'roll_dice', roll)
    damage, detail = single.resolve_single_damage({'spell_level': 0, 'character_level': 99}, saved)
    damage, detail = apply_spell_critical_damage(damage, detail, is_crit=True, roll_dice=roll)
    assert damage == count * 6 and calls == [f'{count}d10'] * 2
    components = resolve_spell_damage_components('火焰射线', saved, dice_detail=detail, total_damage=damage)
    assert components == [{'damage': count * 6, 'damage_type': 'fire', 'magical': True}]
    assert single.require_fire_bolt_damage(saved)['character_level'] == level


@pytest.mark.parametrize('change', ['missing', 'level', 'dice', 'type'])
def test_new_paid_missing_or_conflicting_growth_is_rejected_without_roll(monkeypatch, change):
    from services import dnd_rules
    saved = single.bind_fire_bolt_damage(deepcopy(SPELL), 5)
    if change == 'missing':
        saved.pop('fire_bolt_damage_snapshot')
    elif change == 'level':
        saved['fire_bolt_damage_snapshot']['character_level'] = True
    elif change == 'dice':
        saved['damage_dice'] = '3d10'
    else:
        saved['damage_type'] = 'cold'
    monkeypatch.setattr(dnd_rules, 'roll_dice', lambda *_: pytest.fail('invalid paid facts rolled dice'))
    with pytest.raises(HTTPException) as error:
        single.resolve_single_damage({'spell_level': 0, 'character_level': 5}, saved)
    assert error.value.status_code == 409


@pytest.mark.parametrize('boundary', ['within_120ft', 'outside_120ft', 'other_plane', 'banished', 'charmer'])
def test_ai_fire_bolt_candidates_respect_creature_range_and_presence(boundary):
    from services.combat_ai_options import build_decision_options
    actor = {'id': 'mage', 'hp_current': 50, 'level': 5, 'speed': 30,
        'cantrips': ['火焰射线'], 'spell_slots': {}, 'conditions': []}
    target = {'id': 'hero', 'hp_current': 100, 'conditions': []}
    if boundary == 'other_plane':
        target['class_resources'] = {'current_plane': 'ethereal'}
    elif boundary == 'banished':
        target['class_resources'] = {'banishment': {'combat_id': 'combat', 'cast_id': 'cast', 'status': 'active'}}
    elif boundary == 'charmer':
        actor.update(conditions=['charmed'], condition_durations={'charmed_source_id': 'hero'})
    options = build_decision_options(actor=actor, actor_is_enemy=True, all_characters=[target],
        all_enemies=[actor], positions={'mage': {'x': 1, 'y': 1},
            'hero': {'x': 26 if boundary == 'outside_120ft' else 25, 'y': 1}})
    bolts = [item for item in options if item.get('action_name') == '火焰射线']
    assert bool(bolts) is (boundary == 'within_120ft')
    assert all(item['spell_level'] == 0 and item['target_id'] == 'hero' for item in bolts)
