"""2014 Hideous Laughter eligibility and source-bound condition behavior."""
from fastapi import HTTPException
from sqlalchemy.orm.attributes import flag_modified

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
    enemy_concentration_changed = False
    for actor in actors:
        if (laughter_spell_name(field(actor, 'concentration'))
                and str(field(actor, 'id')) not in holding_target):
            end_concentration_identity(actor)
            enemy_concentration_changed |= isinstance(actor, dict)
    session.game_state = {**(session.game_state or {}), 'enemies': live}
    if enemy_concentration_changed and hasattr(session, '_sa_instance_state'):
        flag_modified(session, 'game_state')


async def settle_laughter_damage_save(db, session, actor, damage, *, combat=None, enemies=None):
    """Settle one paid damage event against the currently effective Laughter source."""
    if session is None or damage <= 0:
        return None

    from models import GameLog
    from services.combat_repeat_save_service import _saving_throw_actor, apply_end_save_result
    from services.condition_save_source_service import REFERENCE_KEY, bind_condition_save
    from services.dnd_character_rules import is_dead
    from services.dnd_rules import roll_saving_throw
    from services.eldritch_knight_service import consume_repeat_save_strike, load_spell_sources
    from services.indomitable_service import maybe_auto_reroll_save

    durations = field(actor, 'condition_durations') or {}
    if not laughter_prevents_standing(field(actor, 'conditions'), durations):
        return None
    if is_dead(actor) or (isinstance(actor, dict) and int(actor.get('hp_current') or 0) <= 0):
        return None
    metadata = durations[CONDITION]
    dc = metadata.get('save_dc')
    if type(dc) is not int:
        return None
    reference = bind_condition_save(actor, CONDITION, metadata)
    if reference['kind'] != 'tracked':
        return None

    actor_id = str(field(actor, 'id'))
    actor_name = field(actor, 'name') or '目标'
    current_enemies = (session.game_state or {}).get('enemies', []) if enemies is None else enemies
    sources = await load_spell_sources(db, session, actor, current_enemies) if combat is not None else {}
    strike = consume_repeat_save_strike(sources, metadata, combat, actor_id)
    save = roll_saving_throw(_saving_throw_actor(actor), 'wis', dc, advantage=True, disadvantage=strike)
    if strike:
        save['eldritch_strike'] = True
    is_enemy = isinstance(actor, dict)
    save = maybe_auto_reroll_save(actor, save, session=session, is_enemy=is_enemy)
    if is_enemy:
        from services.combat_legendary_resistance_service import maybe_use_legendary_resistance
        save = maybe_use_legendary_resistance(actor, save, reason='hideous_laughter')

    result = apply_end_save_result(actor, {'condition': CONDITION, 'spell_name': metadata['spell_name'],
        'save': save, 'target_state': {}, REFERENCE_KEY: reference})
    await end_laughter_concentration_if_applied_save(db, session, [result], enemies=enemies)
    from services.combat_visibility_service import is_hidden_target
    if is_enemy and is_hidden_target(field(actor, 'conditions')):
        return None
    event = {'type': 'condition_damage_save', 'condition': CONDITION, 'actor_id': actor_id,
        'actor_name': actor_name, 'spell_name': metadata['spell_name'], 'save': save,
        'ended': result['ended'], 'damage': damage}
    outcome = '结束' if event['ended'] else '维持'
    db.add(GameLog(session_id=str(session.id), role='system', log_type='dice',
        content=f"{actor_name} 受伤后进行感知豁免（{save['total']} vs DC{dc}），{outcome}塔莎狂笑术效果。",
        dice_result=event))
    return event
