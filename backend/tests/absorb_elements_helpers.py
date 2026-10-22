"""Seed an earlier legal cast for tests focused on damage rather than casting."""
from types import SimpleNamespace

from services.combat_absorb_elements_service import apply_absorb_elements_state, advance_absorb_elements


def prime_absorb_rider(character, combat, damage_type='fire', slot_level=1):
    previous_turn = SimpleNamespace(id=combat.id, turn_order=combat.turn_order,
        current_turn_index=combat.current_turn_index, round_number=combat.round_number - 1)
    apply_absorb_elements_state(character, damage_type, slot_level, combat=previous_turn)
    advance_absorb_elements(character, combat, phase='start')


def actor_turn(actor_id='actor'):
    from models import CombatState
    return CombatState(id='battle', round_number=2, current_turn_index=0,
        turn_order=[{'character_id': actor_id}, {'character_id': 'other'}], turn_states={})
