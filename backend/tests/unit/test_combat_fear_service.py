from copy import deepcopy

import pytest

from models import CombatState
from services.combat_fear_service import fear_in_sight
from services.combat_source_maneuver_service import apply_menacing
from services.combat_movement_rules_service import validate_frightened_movement, MovementRuleError
from services.combat_condition_service import get_attack_modifiers
from services.dnd_rules import roll_skill_check


@pytest.mark.parametrize('cell,terrain,senses,derived,visible', [
    ('0_0', 'fog', {}, {}, False),
    ('1_0', 'fog', {'truesight': 60}, {}, False),
    ('0_0', 'fog', {'blindsight': 30}, {}, True),
    ('0_0', 'darkness', {}, {}, True),
    ('1_0', 'darkness', {}, {}, True),
    ('3_0', 'darkness', {}, {}, False),
    ('3_0', 'darkness', {}, {'darkvision': 60}, True),
    ('3_0', 'darkness', 'blindsight 5 ft', {'darkvision': 60}, True),
    ('3_0', 'darkness', {'darkvision': 10}, {}, False),
    ('1_0', 'magical_darkness', {'darkvision': 60}, {}, False),
    ('1_0', 'magical_darkness', {'truesight': 60}, {}, True),
    ('1_0', 'wall', {'blindsight': 60, 'truesight': 60}, {}, False),
])
def test_explicit_light_and_obscuration_metadata(cell, terrain, senses, derived, visible):
    from services.combat_fear_service import can_see_fear_source
    actor = {'senses': senses, 'derived': derived}
    assert can_see_fear_source(actor, {}, {'x': 0, 'y': 0}, {'x': 3, 'y': 0}, {cell: terrain}) is visible


@pytest.mark.parametrize('kind,visible', [
    ('open', True), ('wall', False), ('half_cover', True), ('opaque', False),
    ('invisible', False), ('hidden', False), ('blinded', False),
    ('blindsight', True), ('truesight', True), ('out_of_sense_range', False),
])
async def test_current_source_visibility_controls_attacks_and_checks_not_approach(monkeypatch, kind, visible):
    actor = {'id': 'target', 'conditions': [], 'condition_durations': {}, 'derived': {}}
    source = {'id': 'fighter', 'conditions': []}
    battle = CombatState(id='battle', current_turn_index=0, turn_states={},
        turn_order=[{'character_id': 'fighter'}], grid_data={},
        entity_positions={'fighter': {'x': 0, 'y': 0}, 'target': {'x': 3, 'y': 0}})
    apply_menacing(actor, source_id='fighter', combat=battle)
    if kind in {'wall', 'half_cover', 'opaque'}: battle.grid_data = {'1_0': kind}
    if kind in {'invisible', 'hidden'}: source['conditions'] = [kind]
    if kind == 'blinded': actor['conditions'].append('blinded')
    if kind in {'blindsight', 'truesight', 'out_of_sense_range'}:
        source['conditions'] = ['invisible']
        actor['senses'] = 'blindsight 10 ft' if kind == 'out_of_sense_range' else f'{kind} 30 ft'
    class Db:
        async def get(self, *_): return source
    before = deepcopy(actor)
    actual = await fear_in_sight(Db(), actor, combat=battle)
    assert actual is visible and actor == before
    # Blindness supplies its own attack penalty, independently of fear.
    assert get_attack_modifiers(['frightened'], actor, fear_visible=actual)[1] is visible
    rolls = iter([15, 2])
    monkeypatch.setattr('services.dnd_dice.random.randint', lambda *_: next(rolls))
    check = roll_skill_check({**actor, '_fear_visible': actual}, 'Athletics', 12)
    assert check['d20'] == (2 if visible else 15)
    with pytest.raises(MovementRuleError, match='frightened_source'):
        validate_frightened_movement(actor['conditions'], actor['condition_durations'],
            {'x': 3, 'y': 0}, {'x': 2, 'y': 0}, battle.entity_positions)
    validate_frightened_movement(actor['conditions'], actor['condition_durations'],
        {'x': 3, 'y': 0}, {'x': 4, 'y': 0}, battle.entity_positions)


@pytest.mark.parametrize('ai', [False, True])
@pytest.mark.parametrize('hidden', [False, True])
async def test_spell_attack_paths_apply_fear_only_while_source_visible(monkeypatch, ai, hidden):
    from services.combat_spell_prepare_service import prepare_spell_roll
    from services.combat_ai_spell_service import _roll_ai_spell_attack
    from services.combat_turn_state_service import DEFAULT_TURN_STATE
    from tests.unit.test_combat_spell_prepare_service import FakeCaster, FakeDb
    caster = FakeCaster()
    caster.id, caster.conditions, caster.condition_durations = 'caster', [], {}
    source = {'id': 'source', 'conditions': ['invisible'] if hidden else []}
    battle = CombatState(id='battle', current_turn_index=0, turn_order=[{'character_id': 'source'}],
        turn_states={}, grid_data={}, entity_positions={'caster': {'x': 0, 'y': 0},
            'source': {'x': 4, 'y': 0}, 'target': {'x': 4, 'y': 4}})
    apply_menacing(caster, source_id='source', combat=battle)
    db = FakeDb({'source': source})
    target = {'id': 'target', 'name': 'Target', 'hp_current': 20, 'derived': {'ac': 12}}
    spell = {'level': 0, 'type': 'damage', 'damage_dice': '1d10', 'aoe': False, 'range': 0}
    dice = iter([16, 3])
    monkeypatch.setattr('services.dnd_dice.random.randint', lambda *_: next(dice))
    if ai:
        attack, _ = await _roll_ai_spell_attack(db, caster=caster, actor_derived=caster.derived,
            spell_name='Fire Bolt', spell_data=spell, spell_target='target', enemies=[target],
            all_characters=[], positions=battle.entity_positions, grid_data={}, turn_states={},
            roll_dice_func=lambda _: {'rolls': [value := next(dice)], 'total': value})
    else:
        prepared = await prepare_spell_roll(db, combat_obj=battle, session=None, caster=caster,
            caster_id=caster.id, spell_name='Fire Bolt', spell_level=0, spell=spell,
            target_id='target', target_ids=None, enemies=[target], default_turn_state=DEFAULT_TURN_STATE,
            get_turn_state=lambda *_: dict(DEFAULT_TURN_STATE), consume_slot=lambda *_: pytest.fail('cantrip used slot'),
            calc_upcast_dice=lambda *_: None)
        attack = prepared.attack_roll_result
    assert attack['d20'] == (16 if hidden else 3)
    assert attack.get('d20_selection') == (None if hidden else 'disadvantage')
