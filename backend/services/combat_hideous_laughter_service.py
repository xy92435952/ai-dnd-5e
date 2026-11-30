"""2014 Hideous Laughter eligibility and source-bound condition behavior."""
from fastapi import HTTPException

from services.combat_core_spell_service import field
from services.spell_effect_identity_service import same_effect_spell

NAME = 'Hideous Laughter'
CONDITION = 'incapacitated'
DURATION_ROUNDS = 10


def is_hideous_laughter(spell):
    return (isinstance(spell, dict) and spell.get('name_en') == NAME
        and spell.get('rules_version', '5e_2014') == '5e_2014')


def laughter_spell_name(name):
    return same_effect_spell({'spell_name': name}, {'spell_name': NAME})


def laughter_unaffected(target):
    scores = field(target, 'ability_scores', {}) or {}
    derived = field(target, 'derived', {}) or {}
    intelligence = scores.get('int', (derived.get('ability_scores') or {}).get('int'))
    return type(intelligence) is int and intelligence <= 4


def laughter_prevents_standing(conditions, durations):
    from services.dnd_character_rules import normalize_condition
    if not any(normalize_condition(value) == CONDITION for value in conditions or ()):
        return False
    value = (durations or {}).get(CONDITION)
    return isinstance(value, dict) and same_effect_spell(value, {'spell_name': NAME})


def laughter_allows_movement(actor):
    from services.combat_action_rules_service import action_blocking_reasons
    return (laughter_prevents_standing(field(actor,'conditions'), field(actor,'condition_durations'))
        and set(action_blocking_reasons(actor)) <= {'incapacitated'})


async def validate_laughter_target(db, *, caster, caster_id, session, combat, targets, enemies):
    from services.combat_spell_target_service import validate_creature_spell_targets
    from services.combat_area_target_service import sphere_board_position
    if combat is None:
        raise HTTPException(400, '塔莎狂笑术需要当前战场及明确的生物目标。')
    positions, grid = combat.entity_positions or {}, combat.grid_data or {}
    ids = await validate_creature_spell_targets(db, session=session, caster=caster,
        caster_id=caster_id, target_ids=targets, enemies=enemies, positions=positions, grid=grid,
        spell_range=6, require_visible=True)
    origin, target = positions[str(caster_id)], positions[ids[0]]
    if (not sphere_board_position(origin) or not sphere_board_position(target)
            or abs(target.get('z', 0) - origin.get('z', 0)) > 30):
        raise HTTPException(400, '塔莎狂笑术的目标须在30尺内。')
    return ids


async def end_laughter_concentration_if_applied_save(db, session, results, *, enemies=None):
    """A successful repeat save ends its one-target spell, including concentration."""
    if session is None or not any(row.get('ended') and laughter_spell_name(row.get('spell_name')) for row in results):
        return
    from services.character_roster import CharacterRoster
    from services.combat_concentration_effect_service import _source_map
    from services.concentration_identity_service import end_concentration_identity
    from services.stoneskin_presence_service import retained_entities

    live = list((session.game_state or {}).get('enemies', [])) if enemies is None else enemies
    actors = [*await CharacterRoster(db, session).party(), *live, *retained_entities(session, live)]
    holding_target = {str(source['caster_id']) for target in actors
        for source in _source_map(target).get(CONDITION, ())
        if source.get('source_type') == 'concentration' and source.get('caster_id')
        and same_effect_spell(source, {'spell_name': NAME})}
    for actor in actors:
        if (laughter_spell_name(field(actor, 'concentration'))
                and str(field(actor, 'id')) not in holding_target):
            end_concentration_identity(actor)
    session.game_state = {**(session.game_state or {}), 'enemies': live}
