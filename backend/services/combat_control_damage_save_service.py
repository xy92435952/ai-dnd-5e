"""Resolve repeat saves on actual, paid damage events."""
from copy import deepcopy

from services.combat_control_rules_service import active_control_effects, end_control_concentration_after_saves
from services.combat_core_spell_service import field
from services.combat_pipeline.post_damage_hooks import POST_DAMAGE_HOOK_REGISTRY, PostDamageHook
from services.spell_effect_identity_service import effect_spell_name


def _capture_active_control_damage_save(actor, damage):
    """Built-in post-damage hook for control effects with damage-triggered saves."""
    from services.condition_save_source_service import REFERENCE_KEY, bind_condition_save
    from services.dnd_character_rules import is_dead

    if damage <= 0 or is_dead(actor) or (isinstance(actor, dict) and int(actor.get('hp_current') or 0) <= 0):
        return None
    damage_rules = ((rule, metadata) for rule, metadata in active_control_effects(
        field(actor, 'conditions'), field(actor, 'condition_durations')) if rule.damage_save)
    selection = next(damage_rules, None)
    if selection is None:
        return None
    rule, metadata = selection
    ability = metadata.get('save_ability')
    if ability not in {'str', 'dex', 'con', 'int', 'wis', 'cha'}:
        return None
    dc = metadata.get('save_dc')
    if type(dc) is not int:
        return None
    reference = bind_condition_save(actor, rule.condition, metadata)
    if reference['kind'] != 'tracked':
        return None
    return {'condition': rule.condition, 'spell_name': metadata['spell_name'], 'label': rule.label,
        'target_state': {}, REFERENCE_KEY: reference, 'damage': damage, 'metadata': deepcopy(metadata),
        'advantage': rule.damage_save == 'advantage'}


POST_DAMAGE_HOOK_REGISTRY.register(
    PostDamageHook(name='control_effect_damage_save', priority=100, capture=_capture_active_control_damage_save)
)


def capture_control_damage_save(actor, damage):
    """Bind this damage to the highest-priority post-damage save hook active when it landed."""
    return POST_DAMAGE_HOOK_REGISTRY.capture_first(actor, damage)


async def roll_control_damage_save(db, session, actor, damage, *, combat=None, enemies=None, captured=None):
    from services.combat_repeat_save_service import _saving_throw_actor
    from services.condition_save_source_service import condition_save_still_current
    from services.dnd_character_rules import is_dead
    from services.dnd_rules import roll_saving_throw
    from services.eldritch_knight_service import consume_repeat_save_strike, load_spell_sources
    from services.indomitable_service import maybe_auto_reroll_save

    if session is None or is_dead(actor):
        return None
    captured = captured if captured is not None else capture_control_damage_save(actor, damage)
    if not captured or not condition_save_still_current(actor, captured):
        return None

    metadata = captured['metadata']
    actor_id = str(field(actor, 'id'))
    current_enemies = (session.game_state or {}).get('enemies', []) if enemies is None else enemies
    sources = await load_spell_sources(db, session, actor, current_enemies) if combat is not None else {}
    strike = consume_repeat_save_strike(sources, metadata, combat, actor_id)
    save = roll_saving_throw(_saving_throw_actor(actor), metadata['save_ability'], metadata['save_dc'],
        advantage=captured['advantage'], disadvantage=strike)
    if strike:
        save['eldritch_strike'] = True
    is_enemy = isinstance(actor, dict)
    save = maybe_auto_reroll_save(actor, save, session=session, is_enemy=is_enemy)
    if is_enemy:
        from services.combat_legendary_resistance_service import maybe_use_legendary_resistance
        save = maybe_use_legendary_resistance(actor, save, reason=effect_spell_name(metadata).lower().replace(' ', '_'))

    return {**{key: value for key, value in captured.items() if key not in {'metadata', 'advantage'}}, 'save': save}


async def finish_control_damage_save(db, session, actor, rolled, *, enemies=None):
    from models import GameLog
    from services.combat_repeat_save_service import apply_end_save_result
    from services.combat_visibility_service import is_hidden_target

    result = apply_end_save_result(actor, rolled)
    await end_control_concentration_after_saves(db, session, [result], enemies=enemies)
    if isinstance(actor, dict) and is_hidden_target(field(actor, 'conditions')):
        return None
    save = result['save']
    actor_name = field(actor, 'name') or '目标'
    event = {'type': 'condition_damage_save', 'condition': result['condition'], 'actor_id': str(field(actor, 'id')),
        'actor_name': actor_name, 'spell_name': result['spell_name'], 'save': save,
        'ended': result['ended'], 'damage': result['damage']}
    if result.get('source_status') == 'unavailable':
        event['source_status'] = 'unavailable'
        narration = f"{actor_name}的原【{result['spell_name']}】效果已离场，保留本次伤害。"
    else:
        outcome = '结束' if event['ended'] else '维持'
        ability = save['ability']
        narration = (f"{actor_name} 受伤后进行{('感知' if ability == 'wis' else ability.upper())}豁免"
            f"（{save['total']} vs DC{save['dc']}），{outcome}{result['label']}效果。")
    db.add(GameLog(session_id=str(session.id), role='system', log_type='dice', content=narration, dice_result=event))
    return event


async def settle_control_damage_save(db, session, actor, damage, *, combat=None, enemies=None,
        choice_checkpoint=None, defer_automatic=False):
    """Resolve an injury now or bind it to the caller's saved sequence."""
    if choice_checkpoint is not None:
        if defer_automatic:
            captured = capture_control_damage_save(actor, damage)
        else:
            from services.combat_control_damage_choice_service import capture_control_damage_choice
            captured = capture_control_damage_choice(session, actor, damage)
        if captured:
            choice_checkpoint['control_save_pending'] = captured
        if captured or defer_automatic:
            return None
    rolled = await roll_control_damage_save(db, session, actor, damage, combat=combat, enemies=enemies)
    if rolled:
        return await finish_control_damage_save(db, session, actor, rolled, enemies=enemies)
    return None
