"""Shape selection and target membership from the private exploration scene."""
from dataclasses import dataclass

from fastapi import HTTPException
from pydantic import ValidationError

from schemas.physical_damage import PhysicalScene
from schemas.physical_space import AuthoredPhysicalSpace
from services.banishment_continuation_service import scope
from services.banishment_world_service import present_in_scene
from services.character_roster import CharacterRoster
from services.combat_action_rules_service import action_blocking_reasons
from services.combat_area_target_service import spell_sphere_center, sphere_affects
from services.combat_burning_hands_target_service import burning_direction
from services.combat_color_spray_service import NAME as COLOR_SPRAY, color_spray_in_cone, sees_color_spray_flash
from services.combat_fear_service import can_see_fear_source
from services.dnd_rules import SPELL_PREPARATION_TYPE, _normalize_class
from services.gameplay_domain import read_gameplay_state
from services.long_casting_clock_service import world_tick
from services.magic_initiate_spell_service import magic_initiate_spell_resource
from services.spell_reference_service import character_spell_index
from services.spell_service import spell_service
from services.third_caster_learning_service import third_caster_spell_access_error
from services.third_caster_service import is_third_caster
from services.exploration_world_npc_service import (
    WorldSceneNpc, authored_world_npc, authored_world_profiles, npc_matches_scene, positioned_npc, world_npc_bindings,
)


SPELL_NAME = '睡眠'


@dataclass
class ExplorationAreaAim:
    origin: dict
    center: dict
    positions: dict[str, dict]
    creatures: dict[str, object]
    visible_names: dict[str, str]
    offboard_npcs: dict[str, tuple[str, WorldSceneNpc]]


def _geometry_error(spell_name):
    return HTTPException(409, f'缺少可核实的探索场景站位，无法瞄准{spell_label(spell_name)}。')


def spell_label(spell_name):
    return '睡眠术' if spell_name == SPELL_NAME else spell_name


async def _layout(db, session, caster, spell_name):
    state = read_gameplay_state(session)
    scene = state.world.physical_scene
    anchor = scope(session)
    if (scene is None or scene.model_dump(include=set(anchor)) != anchor
            or scene.width is None or scene.height is None):
        raise _geometry_error(spell_name)
    party = [member for member in await CharacterRoster(db, session).party() if present_in_scene(member, session)]
    positions = {str(member.id): scene.positions.get(str(member.id)) for member in party}
    if (str(caster.id) not in positions or set(positions) & state.world.entities.keys()
            or any(point is None or str(member.session_id) != str(session.id)
                   for member, point in zip(party, positions.values()))):
        raise _geometry_error(spell_name)
    try:
        AuthoredPhysicalSpace(width=scene.width, height=scene.height, plane=scene.plane,
            party_start=list(positions.values()), entities={k: p for k, p in scene.positions.items() if k not in positions},
            grid_data=scene.grid_data)
    except ValidationError as exc:
        raise _geometry_error(spell_name) from exc
    return state, scene, party


def slot_access(caster, level, spell_name=SPELL_NAME):
    spell = spell_service.get(spell_name)
    free = magic_initiate_spell_resource(caster, spell_name=spell_name, spell=spell, spell_level=level)
    cls = _normalize_class(caster.char_class)
    third = is_third_caster(cls, caster.subclass, caster.level)
    preparation = 'known' if third else SPELL_PREPARATION_TYPE.get(cls)
    learned = False
    if spell and preparation:
        names = caster.prepared_spells if preparation in {'spellbook', 'prepared'} else caster.known_spells
        try:
            index = character_spell_index(caster)
            spell_id = index.identity_id(spell_name)
            from services.subclass_spell_service import cleric_domain_has_spell, ranger_bonus_has_spell
            domain = cleric_domain_has_spell(caster, spell_name, index=index)
            ranger_bonus = ranger_bonus_has_spell(caster, spell_name, index=index)
            if cls in ('Cleric', 'Ranger') and spell.get('name_en') == 'Disguise Self':
                learned = domain or ranger_bonus
            else:
                learned = domain or ranger_bonus or bool(spell_id and any(index.identity_id(name) == spell_id for name in names or []))
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        if learned and third:
            learned = not third_caster_spell_access_error(caster, spell_name, spell, level, allow_magic_initiate=False)
    return learned, bool(free and free['uses_remaining'] > 0)


def _world_visible(entity, caster):
    return (not any(entity.state.get(key) for key in ('hidden', 'invisible', 'inaccessible'))
        and entity.state.get('visible') is not False
        and (entity.visibility.scope == 'party' or entity.visibility.scope == 'characters'
             and str(caster.id) in entity.visibility.character_ids))


async def exploration_area_aim(db, session, caster, chosen, *, spell_name, layout=None, include_origin=False):
    state, scene, party = layout or await _layout(db, session, caster, spell_name)
    bounds = (scene.width, scene.height)
    origin = scene.positions[str(caster.id)].model_dump()
    color_spray = spell_name == COLOR_SPRAY
    if color_spray:
        center = origin
        direction = burning_direction(chosen, name=COLOR_SPRAY)

        def in_area(point):
            return color_spray_in_cone(origin, direction, point, scene.grid_data, include_origin, bounds=bounds)
    else:
        center = spell_sphere_center(origin, chosen.model_dump(), scene.grid_data, '睡眠术', bounds=bounds)

        def in_area(point):
            return sphere_affects(center, point, scene.grid_data, 20, bounds=bounds)
    enemies = (session.game_state or {}).get('enemies') or []
    current_ids = [str(member.id) for member in party] + [str(actor.get('id') or '') for actor in enemies]
    if '' in current_ids or len(set(current_ids)) != len(current_ids):
        raise _geometry_error(spell_name)
    current_ids = set(current_ids)
    groups = world_npc_bindings(session)
    published = None
    positions, creatures, names, offboard_npcs = {}, {}, {}, {}

    def consider(actor, actor_id, point, *, visible=True):
        if not in_area(point) or (color_spray and not sees_color_spray_flash(actor, point, origin, scene.grid_data)):
            return
        positions[actor_id] = point
        creatures[actor_id] = actor
        if visible and can_see_fear_source(caster, actor, origin, point, scene.grid_data):
            names[actor_id] = actor.get('name', '生物') if isinstance(actor, dict) else actor.name

    for member in party:
        identity = str(member.id)
        consider(member, identity, scene.positions[identity].model_dump())
    for identity, entity in state.world.entities.items():
        if not positioned_npc(entity, scene):
            continue
        point = scene.positions[identity].model_dump()
        if not in_area(point):
            continue
        candidates = groups.get(identity, [])
        if len(candidates) > 1:
            raise HTTPException(409, '范围内的场景生物缺少唯一的可结算记录。')
        if candidates:
            candidate, = candidates
        else:
            if published is None:
                published = await authored_world_profiles(db, session)
            candidate = authored_world_npc(session, entity, published.get(identity), scene)
        if candidate is None or not npc_matches_scene(candidate, entity, session):
            raise HTTPException(409, '范围内的场景生物缺少可信的生命值或位置。')
        actor = candidate.actor
        actor_id = str(actor['id'])
        if candidate.offboard:
            if actor_id in current_ids or actor_id in offboard_npcs:
                raise _geometry_error(spell_name)
            offboard_npcs[actor_id] = identity, candidate
        consider(actor, actor_id, point, visible=_world_visible(entity, caster))
    return ExplorationAreaAim(origin, center, positions, creatures, names, offboard_npcs)


async def area_spell_view(db, session, caster, chosen=None, *, spell_name=SPELL_NAME, include_origin=False):
    label = spell_label(spell_name)
    allowed, free = slot_access(caster, 1, spell_name)
    result = {'world_tick':world_tick(session), 'session_revision':int(session.session_revision or 0)}
    if not (allowed or free):
        return {**result, 'disabled_reason':f'尚未准备或学习{label}，或免费施法次数已用完。'}
    from services.combat_reaction_service import SLOT_LEVELS
    slots = [level for key, level in SLOT_LEVELS.items() if allowed and (caster.spell_slots or {}).get(key, 0) > 0]
    disabled = None
    if session.combat_active:
        return {**result, 'disabled_reason':'战斗中请使用战场施法。'}
    try:
        layout = await _layout(db, session, caster, spell_name)
    except HTTPException as exc:
        if chosen is not None:
            raise
        return {**result, 'slot_levels':slots, 'magic_initiate':free, 'disabled_reason':str(exc.detail)}
    scene: PhysicalScene = layout[1]
    if action_blocking_reasons(caster):
        disabled = '当前角色无法执行施法动作。'
    elif not slots and not free:
        disabled = f'没有可用的{label}法术位。'
    if disabled is None:
        from services.adjudication_service import assert_no_pending_adjudication
        try:
            assert_no_pending_adjudication(session)
        except HTTPException as exc:
            disabled = str(exc.detail)
    from services.metamagic_service import require_metamagic_choice
    try:
        require_metamagic_choice(caster, 'subtle')
        subtle = True
    except HTTPException:
        subtle = False
    preview = None
    if chosen is not None:
        plan = await exploration_area_aim(db, session, caster, chosen, layout=layout,
            spell_name=spell_name, include_origin=include_origin)
        preview = {'actual_center':plan.center,
            'targets':[{'name':name} for name in sorted(plan.visible_names.values())]}
    return {**result, 'board':{'width':scene.width,'height':scene.height,'origin':scene.positions[str(caster.id)]},
        'slot_levels':slots, 'magic_initiate':free, 'subtle':subtle, 'preview':preview, 'disabled_reason':disabled}
