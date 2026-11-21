"""One durable boom per released Thunderwave, independent of damage targets."""
from copy import deepcopy

from services.combat_core_spell_service import resolve_target, field
from services.combat_grid_service import chebyshev_distance
from services.dnd_rules import normalize_conditions
from services.weapon_bond_service import plane_of


async def apply_thunderwave_sound(db, *, session, combat, caster, pending):
    sequence = pending['area_sequence']
    if 'sound_effect' in sequence:
        return deepcopy(sequence['sound_effect'])
    origin = deepcopy(pending['area_plan']['center'])
    caster_id = str(field(caster, 'id'))
    enemies = list((session.game_state or {}).get('enemies', []))
    heard = []
    from services.combat_banishment_service import is_banished
    for identity, point in (combat.entity_positions or {}).items():
        if str(identity) == caster_id or chebyshev_distance(origin, point) * 5 > 300:
            continue
        listener = await resolve_target(db, enemies, str(identity))
        if (listener is None or field(listener, 'present', True) is False or is_banished(listener)
                or plane_of(listener, session) != plane_of(caster, session)
                or set(normalize_conditions(field(listener, 'conditions', []) or [])) & {'deafened', 'dead', 'silenced', 'unconscious', 'petrified'}):
            continue
        if not isinstance(listener, dict):
            from services.session_access_service import assert_character_in_session
            await assert_character_in_session(listener, session, db)
        heard.append(str(identity))
    # Existing hiding uses one global condition: at least one observer detecting
    # the actor ends that global hidden state. This is not per-observer sight.
    # Keep the precise hearing audience private, and never remove invisibility.
    revealed = False
    if heard:
        from services.combat_visibility_service import reveal_hidden_character, reveal_hidden_enemy
        if isinstance(caster, dict):
            revealed = reveal_hidden_enemy(enemy_id=caster_id, enemies=enemies, session=session)
            if revealed:
                current = next(row for row in enemies if str(row.get('id')) == caster_id)
                caster.update(conditions=deepcopy(current['conditions']),
                    condition_durations=deepcopy(current['condition_durations']))
        else:
            revealed = reveal_hidden_character(caster)
    sequence['sound_heard_by'] = heard
    sequence['sound_effect'] = {'effect': 'thunderous_boom', 'range_ft': 300,
        'origin': origin, 'hidden_revealed': revealed}
    return deepcopy(sequence['sound_effect'])
