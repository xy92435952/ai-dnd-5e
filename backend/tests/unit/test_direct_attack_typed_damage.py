"""Readied Character attacks defend the complete hit, preserving raw typed dice."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from tests.absorb_elements_helpers import prime_absorb_rider
from tests.sustained_damage_helpers import track_mark
from services.combat_direct_attack_service import prepare_direct_attack
from services.combat_resistance_service import apply_typed_damage_resistance, resolve_incoming_damage
from tests.unit.test_combat_direct_attack_service import (
    FakeCombat, FakeCombatService, FakeFighter, javelin_fighter, save_turn_state,
)


@pytest.mark.parametrize('target_kind', ['character', 'enemy'])
@pytest.mark.parametrize('effect,defenses,expected,types', [
    ("Hunter's Mark", {'resistances': ['piercing']}, 4, ['piercing', 'piercing']),
    ('Hex', {'immunities': ['piercing'], 'vulnerabilities': ['necrotic']}, 6, ['piercing', 'necrotic']),
    ('Divine Favor', {'resistances': ['piercing'], 'immunities': ['radiant']}, 2, ['piercing', 'radiant']),
    ('Absorb Elements', {'resistances': ['cold']}, 6, ['piercing', 'cold']),
])
async def test_complete_direct_hit_preserves_raw_components_and_defends_once(monkeypatch, target_kind, effect, defenses, expected, types):
    from services import combat_damage_bonus_service as bonuses
    monkeypatch.setattr(bonuses, 'roll_dice', lambda expr: {'formula': expr, 'rolls': [3], 'total': 3})
    actor = javelin_fighter()
    actor.concentration = effect if effect != 'Absorb Elements' else None
    actor.class_resources = {}
    combat = FakeCombat()
    if effect == 'Absorb Elements': prime_absorb_rider(actor, combat, 'cold')
    defender = FakeFighter()
    defender.id = 'goblin-1'
    defender.conditions = ['hunters_marked', 'hexed']
    defender.derived = {**deepcopy(FakeFighter.derived), **defenses, 'ac': 15}
    enemy = {'id': defender.id, 'name': 'Target', 'hp_current': 18,
        'derived': {'ac': 15}, 'conditions': defender.conditions, **defenses}
    defender.class_resources = {}
    if effect in {'Hex', "Hunter's Mark"}:
        track_mark(defender, actor.id, effect)
        track_mark(enemy, actor.id, effect)

    class TargetDb:
        async def get(self, _model, key):
            return defender if target_kind == 'character' and key == defender.id else None

    prepared = await prepare_direct_attack(TargetDb(), combat=combat, player=actor,
        player_id=actor.id, target_id=defender.id, enemies=[enemy] if target_kind == 'enemy' else [],
        is_ranged=False, combat_service=FakeCombatService(), save_turn_state_func=save_turn_state)
    assert prepared.raw_damage == 8
    assert prepared.damage == expected
    assert [part['damage_type'] for part in prepared.damage_components] == types
    assert [part['damage'] for part in prepared.damage_components] == [5, 3]
    assert defender.hp_current == 18 and enemy['hp_current'] == 18  # Preparation never applies HP.
    assert 'absorb_elements' not in actor.class_resources


async def test_direct_hit_character_rage_and_condition_resistance_do_not_stack():
    actor = javelin_fighter()
    defender = FakeFighter()
    defender.id, defender.char_class = 'goblin-1', 'Barbarian'
    defender.conditions = ['piercing_resistance']
    defender.class_resources = {'raging': True}

    class TargetDb:
        async def get(self, _model, key):
            return defender if key == defender.id else None

    prepared = await prepare_direct_attack(TargetDb(), combat=FakeCombat(), player=actor,
        player_id=actor.id, target_id=defender.id, enemies=[], is_ranged=False,
        combat_service=FakeCombatService(), save_turn_state_func=save_turn_state)
    assert prepared.raw_damage == 5 and prepared.damage == 2


@pytest.mark.parametrize('reaction,prevention,expected', [(None, 0, 3), ('parry', 1, 2), ('uncanny_dodge', 0, 1)])
def test_canonical_damage_types_share_one_rounding_and_reduction_window(reaction, prevention, expected):
    components = [{'damage': 3, 'damage_type': '穿刺'}, {'damage': 3, 'damage_type': 'PIERCING'}]
    defender = SimpleNamespace(derived={'resistances': ['piercing']}, conditions=[], class_resources={})
    before = deepcopy(components)
    assert apply_typed_damage_resistance(defender, components) == 3
    pending = {'damage_basis': 'raw_v1', 'events': [{'damage': 6, 'damage_type': 'piercing', 'damage_components': components}]}
    assert resolve_incoming_damage(defender, pending, reaction_type=reaction, damage_prevented=prevention) == expected
    assert components == before


@pytest.mark.parametrize('origin,expected', [(None, 8), (False, 5), (True, 8)])
async def test_direct_evidence_excludes_known_spell_rider(monkeypatch, origin, expected):
    monkeypatch.setattr('services.combat_damage_bonus_service.roll_dice',
        lambda expr: {'formula': expr, 'rolls': [3], 'total': 3})
    actor = javelin_fighter()
    actor.equipment = {'weapons': [{'name': 'Javelin', 'equipped': True, 'magical': origin}]}
    actor.concentration = "Hunter's Mark"
    enemy = {'id': 'goblin-1', 'name': 'Target', 'hp_current': 18, 'derived': {'ac': 15},
        'conditions': ['hunters_marked'], 'resistances': ['nonmagical_piercing']}
    track_mark(enemy, actor.id, "Hunter's Mark")
    class Db:
        async def get(self, *_): return None
    prepared = await prepare_direct_attack(Db(), combat=FakeCombat(), player=actor,
        player_id=actor.id, target_id=enemy['id'], enemies=[enemy], is_ranged=False,
        combat_service=FakeCombatService(), save_turn_state_func=save_turn_state)
    assert prepared.damage == expected
    assert bool(prepared.damage_evidence) is (origin is None)
    if origin is None:
        component = prepared.damage_evidence['damage_resolution_components'][0]
        assert component['unverified_origin_damage'] == 5
        assert component['damage_before_resistance'] == 8
