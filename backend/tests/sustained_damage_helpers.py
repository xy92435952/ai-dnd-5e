"""Build actual tracked mark sources for damage and continuation fixtures."""
from types import SimpleNamespace

from services.combat_concentration_effect_service import track_concentration_condition
from services.combat_sustained_source_service import capture_sustained_damage_context_from_target


def track_mark(target, caster_id, spell_name):
    condition = {'Hex': 'hexed', "Hunter's Mark": 'hunters_marked'}[spell_name]
    conditions = target.get('conditions', []) if isinstance(target, dict) else target.conditions or []
    track_concentration_condition(target, condition, caster_id=caster_id, spell_name=spell_name,
        condition_preexisting=condition in conditions, duration_value=600)


def owned_mark_context(*, attacker_id='hero-1', target_id='enemy-1', spell_name='Hex'):
    condition = {'Hex': 'hexed', "Hunter's Mark": 'hunters_marked'}[spell_name]
    target = {'id': target_id, 'conditions': [condition]}
    track_mark(target, attacker_id, spell_name)
    actor = SimpleNamespace(id=attacker_id, concentration=spell_name, class_resources={})
    return capture_sustained_damage_context_from_target(
        attacker=actor, attacker_id=attacker_id, target=target, target_id=target_id)
