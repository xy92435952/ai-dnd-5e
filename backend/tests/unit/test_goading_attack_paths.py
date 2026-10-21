"""Real dice selection in weapon/spell paths, including advantage cancellation."""
import pytest

from models import CombatState
from services.combat_source_maneuver_service import apply_goading
from services.combat_spell_prepare_service import prepare_spell_roll
from services.combat_ai_spell_service import _roll_ai_spell_attack
from services.combat_attack_service import resolve_melee_attack
from services.combat_turn_state_service import DEFAULT_TURN_STATE
from tests.unit.test_combat_spell_prepare_service import FakeCaster, FakeDb


def marked_caster(*, invisible=False):
    caster = FakeCaster()
    caster.id = 'caster'
    caster.conditions = ['invisible'] if invisible else []
    caster.condition_durations = {}
    combat = CombatState(id='battle', current_turn_index=0,
        turn_order=[{'character_id': 'source'}], turn_states={})
    apply_goading(caster, source_id='source', combat=combat)
    return caster


@pytest.mark.parametrize('target,invisible,expected', [('source', False, 16), ('other', False, 3), ('other', True, 16)])
@pytest.mark.parametrize('path', ['player_spell', 'ai_spell', 'weapon'])
async def test_goading_uses_target_identity_for_all_attack_kinds(monkeypatch, target, invisible, expected, path):
    caster = marked_caster(invisible=invisible)
    d20s = iter([16, 3])
    monkeypatch.setattr('services.dnd_dice.random.randint', lambda low, high: next(d20s) if high == 20 else 2)
    spell = {'level': 0, 'type': 'damage', 'damage_dice': '1d10', 'aoe': False, 'range': 0}
    enemies = [{'id': target, 'name': 'Target', 'hp_current': 50, 'derived': {'ac': 12}}]
    if path == 'player_spell':
        prepared = await prepare_spell_roll(FakeDb(), combat_obj=None, session=None,
            caster=caster, caster_id=caster.id, spell_name='Fire Bolt', spell_level=0,
            spell=spell, target_id=target, target_ids=None, enemies=enemies,
            default_turn_state=DEFAULT_TURN_STATE, get_turn_state=lambda *_: {},
            consume_slot=lambda *_: pytest.fail('cantrip used a slot'), calc_upcast_dice=lambda *_: None)
        attack = prepared.attack_roll_result
    elif path == 'ai_spell':
        attack, _ = await _roll_ai_spell_attack(FakeDb(), caster=caster, actor_derived=caster.derived,
            spell_name='Fire Bolt', spell_data=spell, spell_target=target, enemies=enemies,
            all_characters=[], positions=None, grid_data=None, turn_states={},
            roll_dice_func=lambda _: {'rolls': [value := next(d20s)], 'total': value})
    else:
        attack = resolve_melee_attack(caster.derived, enemies[0]['derived'],
            attacker_entity=caster, target_id=target, advantage=invisible).attack_roll
    assert attack['d20'] == expected
    assert attack.get('d20_selection') == ('disadvantage' if target == 'other' and not invisible else 'advantage' if invisible and target == 'source' else None)


def test_elapsed_time_clears_goading_without_removing_other_conditions():
    from services.combat_condition_duration_service import tick_character_conditions
    caster = marked_caster()
    caster.class_resources = {}
    caster.hp_current = 10
    tick_character_conditions(caster, elapsed_rounds=10)
    assert 'goaded' not in caster.conditions
    assert not caster.condition_durations
