"""Live target selection for a paid, unresolved AI spell delayed by Slow."""
from copy import deepcopy

from fastapi import HTTPException

from services.combat_charmed_service import charmed_harmful_spell_target_id
from services.combat_core_spell_service import core_spell_kind, field
from services.combat_spell_target_service import validate_creature_spell_targets


def retargets_hostiles(name, spell):
    kind = core_spell_kind(name, spell)
    return (not spell.get('aoe') and (kind == 'banishment'
        or kind is None and spell.get('type') in {'damage', 'control'}))


def live_hostile_ids(hostiles):
    return [str(actor['id']) for actor in hostiles
        if actor.get('hp_current', 0) > 0 and actor.get('present', True) is not False]


async def choose_ai_creature_aim(db, session, combat, caster, context, enemies, hostiles):
    """Keep legal allocations and redirect only the darts or rays whose aim became illegal."""
    spell, name = context['spell_data'], context['spell_name']
    if not retargets_hostiles(name, spell):
        return context
    from services.combat_acid_splash_service import is_acid_splash, validate_first_cantrip_targets
    from services.combat_banishment_cast_service import validate_banishment_targets
    from services.combat_magic_missile_service import is_magic_missile, prepare_magic_missile_plan
    from services.combat_ray_spell_service import validate_ray_targets

    missiles = context.get('magic_missile_plan')
    rays = context.get('ray_sequence')
    original = ((missiles or {}).get('dart_target_ids') or (rays or {}).get('targets')
        or context.get('target_ids') or ([context['spell_target']] if context.get('spell_target') else []))
    scope = dict(session=session, caster=caster, caster_id=str(field(caster, 'id')), enemies=enemies)
    grid = dict(combat.grid_data or {})
    positions = dict(combat.entity_positions or {})
    level = context['spell_level']
    banishment = core_spell_kind(name, spell) == 'banishment'
    missile_spell = is_magic_missile(name, spell)
    require_visible = missile_spell or spell.get('name_en') in {'Chromatic Orb', 'Poison Spray', 'Toll the Dead', 'Blight'}
    available = live_hostile_ids(hostiles)
    legal = []

    for target in dict.fromkeys([*original, *available]):
        if legal and target not in original:
            break
        if target not in available or charmed_harmful_spell_target_id(field(caster, 'conditions'), field(caster, 'condition_durations'),
                spell_name=name, spell=spell, target_ids=[target]):
            continue
        try:
            if rays:
                await validate_ray_targets(db, **scope, combat=combat, targets=[target], check_casting=False)
            elif banishment:
                await validate_banishment_targets(db, **scope, target_ids=[target], spell_level=level,
                    positions=positions, grid=grid)
            else:
                await validate_creature_spell_targets(db, **scope, target_ids=[target], positions=positions,
                    grid=grid, spell_range=24 if missile_spell else spell.get('range'),
                    require_visible=require_visible)
        except HTTPException as exc:
            if exc.status_code != 400:
                raise
        else:
            legal.append(target)
    if not legal:
        return None
    focus = legal[0]
    if missiles or rays:
        targets = [target if target in legal else focus for target in original] or [focus]
    else:
        targets = [target for target in original if target in legal] or [focus]
        if is_acid_splash(spell):
            try:
                await validate_first_cantrip_targets(db, **scope, spell=spell, target_ids=targets,
                    positions=positions, grid=grid)
            except HTTPException as exc:
                if exc.status_code != 400:
                    raise
                targets = [focus]

    aimed = deepcopy(context)
    aimed.update(spell_target=targets[0], target_ids=list(dict.fromkeys(targets)))
    if missiles:
        aimed['magic_missile_plan'] = await prepare_magic_missile_plan(db, **scope, spell_level=level,
            target_ids=targets, positions=positions, grid=grid)
    if rays:
        aimed['ray_sequence']['targets'] = targets
    if aimed.get('single_attack'):
        aimed['single_attack']['target_id'] = targets[0]
    return aimed


async def choose_player_cast_aim_for_ai(db, session, combat, caster, frame, hostiles):
    """Select a valid aim through the original player command after a controller handoff."""
    from services.combat_slow_spell_delay_service import rebuild_delayed_spell_aim

    stored = frame['pending']
    allow_alternatives = retargets_hostiles(stored['spell_name'], frame['cast']['spell'])
    options = [None, *([target] for target in live_hostile_ids(hostiles))] if allow_alternatives else [None]
    for targets in options:
        try:
            await rebuild_delayed_spell_aim(db, session, combat, caster, frame, targets=targets,
                center=None, destination=None)
        except HTTPException as exc:
            if exc.status_code != 400:
                raise
        else:
            return {'completion_target_ids': targets} if targets else {}
    return None
