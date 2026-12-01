"""Resolve authored NPC reactions to a character's current visible appearance."""
from fastapi import HTTPException

from models import Character, GameLog
from schemas.exploration_observer import AppearanceObservation
from services.banishment_continuation_service import scope
from services.banishment_world_service import present_in_scene
from services.character_control_service import character_operator
from services.combat_fear_service import _sense_range, can_see_fear_source
from services.combat_held_item_service import can_reach_adjacent
from services.dnd_rules import normalize_conditions
from services.disguise_belongings_service import visible_disguise_belongings
from services.exploration_disguise_service import active_disguise, apparent_description
from services.exploration_npc_ruling_service import (
    eligible_observers, occupied_observer_actions, roll_observer_investigation, sound_blocked, within_range,
)
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.long_casting_clock_service import world_tick
from services.scene_option_service import select_options


REACTIONS = {
    'watch_appearance': '照常看一眼来者',
    'inspect_appearance': '花一个动作仔细查看来者的外观',
    'address_appearance': '从原地问来者为何到这里',
}
CONVERSATION_RANGE_FT = 30


def trusted_scene(session, state):
    scene = state.world.physical_scene
    if session.combat_active or scene is None or scene.width is None or scene.height is None:
        return None
    anchor = scope(session)
    return scene if scene.model_dump(include=set(anchor)) == anchor else None


def caster_position(session, caster, scene):
    if caster is None or str(caster.session_id) != str(session.id) or not present_in_scene(caster, session):
        return None
    point = scene.positions.get(str(caster.id))
    return point if point and point.x < scene.width and point.y < scene.height else None


def npc_sight(entity, actor, target, caster, point, scene):
    """Return whether this observer has an optical view and sees through the illusion."""
    profile = entity.exploration_observer
    if not within_range(target, point, profile.sight_ft):
        return False, False
    conditions = set(normalize_conditions(actor.get('conditions') or []))
    if entity.state.get('blinded') or actor.get('blinded'):
        conditions.add('blinded')
    truesight = max(profile.truesight_ft or 0, _sense_range(actor, 'truesight'))
    observer = {**actor, 'conditions': list(conditions), 'senses': {
        'truesight': truesight, 'darkvision': _sense_range(actor, 'darkvision')}}
    visible = can_see_fear_source(observer, caster, target.model_dump(), point.model_dump(), scene.grid_data,
        optical_only=True)
    return visible, bool(visible and truesight and within_range(target, point, truesight))


def caster_can_see_npc(caster, point, entity, actor, target, scene):
    visibility = entity.visibility
    if (visibility.scope != 'party'
            and not (visibility.scope == 'characters' and str(caster.id) in visibility.character_ids)):
        return False
    conditions = set(normalize_conditions(actor.get('conditions') or []))
    conditions.update(flag for flag in ('hidden', 'invisible') if entity.state.get(flag) or actor.get(flag))
    if (entity.state.get('visible') is False or actor.get('visible') is False
            or 'hidden' in conditions or entity.physical_creature is not None):
        return False
    if caster.hp_current <= 0 or 'unconscious' in normalize_conditions(caster.conditions or []):
        return False
    return can_see_fear_source(caster, {**actor,'conditions':list(conditions)}, point.model_dump(),
        target.model_dump(), scene.grid_data, optical_only=True)


def can_address(entity, actor, target, caster, point, scene):
    actor_conditions = set(normalize_conditions(actor.get('conditions') or []))
    caster_conditions = set(normalize_conditions(caster.conditions or []))
    return (entity.exploration_observer.may_speak
        and not actor_conditions & {'silenced','gagged'}
        and not caster_conditions & {'deafened','silenced','unconscious'}
        and not any(entity.state.get(flag) or actor.get(flag) for flag in ('busy','silenced','gagged'))
        and within_range(target, point, CONVERSATION_RANGE_FT)
        and not sound_blocked(scene, target, point)
        and caster_can_see_npc(caster, point, entity, actor, target, scene))


def can_touch_appearance(entity, actor, target, caster, point, scene, occupied):
    return (entity.exploration_observer.may_touch_appearance and entity.id not in occupied
        and not (entity.state.get('busy') or actor.get('busy'))
        and caster_can_see_npc(caster, point, entity, actor, target, scene)
        and can_reach_adjacent(scene.grid_data, target.model_dump(), point.model_dump()))


async def observe_active_disguises(db, session, *, activity_id=None, resolved_check_id=None):
    """Settle an observation only within the transaction that advances play."""
    from services.adjudication_service import assert_no_pending_adjudication
    from services.exploration_npc_ruling_service import request_reactions

    state = read_gameplay_state(session)
    if not state.adjudication.disguises or (scene := trusted_scene(session, state)) is None:
        return
    try:
        assert_no_pending_adjudication(session, allow_activity_id=activity_id, allow_resolved_check_id=resolved_check_id)
    except HTTPException as exc:
        if exc.status_code != 409:
            raise
        return

    tick = world_tick(session)
    occupied = occupied_observer_actions(state, tick)
    claimed = set()
    candidates, menus, allowed = {}, {}, {}
    changed = False
    observers = list(eligible_observers(session, state, scene))
    for caster_id, effect in sorted(state.adjudication.disguises.items(), key=lambda entry: (
            entry[1].expires_at_tick, entry[0])):
        if effect.expires_at_tick <= tick or caster_id.startswith(('world-npc:', 'combat-npc:')):
            continue
        caster = await db.get(Character, caster_id)
        if (point := caster_position(session, caster, scene)) is None:
            continue
        for entity, actor, target in observers:
            visible, truesight = npc_sight(entity, actor, target, caster, point, scene)
            if not visible:
                continue
            prior = effect.npc_observations.get(entity.id)
            if prior is not None:
                if truesight and not prior.truesight:
                    prior.truesight = True
                    changed = True
                continue
            if truesight:
                effect.npc_observations[entity.id] = AppearanceObservation(
                    option_id='watch_appearance', selection='forced_by_scene', truesight=True)
                changed = True
                continue
            if entity.id in claimed:
                continue
            options = {'watch_appearance': REACTIONS['watch_appearance']}
            profile = entity.exploration_observer
            if (profile.investigation_modifier is not None and entity.id not in occupied
                    and not entity.state.get('busy') and not actor.get('busy')):
                options['inspect_appearance'] = REACTIONS['inspect_appearance']
            if can_address(entity, actor, target, caster, point, scene):
                options['address_appearance'] = REACTIONS['address_appearance']
            contact = {}
            if can_touch_appearance(entity, actor, target, caster, point, scene, occupied):
                for index, item in enumerate(visible_disguise_belongings(caster.id, caster, effect), 1):
                    option = f'touch_belonging_{index}'
                    contact[option] = item.key
                    options[option] = f'花一个动作触碰所见物品：{item.description}'
            key = str(len(candidates) + 1)
            claimed.add(entity.id)
            candidates[key] = (caster, point, effect, entity, actor, target, contact)
            allowed[key] = tuple(options)
            if len(options) > 1:
                # The visual description is observed data. The engine grants the reaction choices.
                menus[key] = {'disposition': profile.disposition,
                    'appearance': _apparent_npc_view(caster, effect, use_real=False),
                    'options': options}

    async def propose():
        return await request_reactions('有人经过，按可见的外观与平常待人的方式选择反应。', menus)

    operators = {}
    for key, (option, selection) in (await select_options(allowed, propose)).items():
        caster, point, effect, entity, actor, target, contact = candidates[key]
        check = None
        tactile_discerned = False
        if option == 'inspect_appearance':
            check = roll_observer_investigation(actor, entity.exploration_observer.investigation_modifier,
                effect.spell_save_dc, state.rules)
        if item_key := contact.get(option):
            option = 'touch_appearance'
            tactile_discerned = any(item.key == item_key and item.touch_evidence
                for item in visible_disguise_belongings(caster.id, caster, effect))
        effect.npc_observations[entity.id] = AppearanceObservation(option_id=option, selection=selection,
            check=check, action_tick=tick if check or option == 'touch_appearance' else None,
            tactile_discerned=tactile_discerned)
        changed = True
        if option == 'watch_appearance' or not caster_can_see_npc(caster, point, entity, actor, target, scene):
            continue
        caster_id = str(caster.id)
        visibility = {'scope':'characters','character_ids':[caster_id]}
        if session.is_multiplayer:
            if caster_id not in operators:
                operators[caster_id] = await character_operator(db, session, caster)
            if not operators[caster_id]:
                continue
            visibility['visible_to_user_ids'] = [operators[caster_id]]
        response = {'inspect_appearance': '仔细打量了你的外观。', 'touch_appearance': '伸手碰了碰你身上的饰物。',
            'address_appearance': '朝你开口：「你为何到此？」'}[option]
        db.add(GameLog(session_id=session.id, role='system', log_type='system', content=f'{entity.name}{response}',
            visibility=visibility))
    if changed:
        write_gameplay_state(session, state)


def _apparent_npc_view(caster, effect, *, use_real=True):
    description = apparent_description(caster, effect, use_real=use_real)
    altered = [item.description for item in visible_disguise_belongings(caster.id, caster, effect) if item.altered]
    return '，'.join([description, *altered])


def npc_appearance_context(session, state, caster):
    """Give the narrative DM each known interlocutor's view, without private rolls."""
    scene = trusted_scene(session, state)
    if scene is None or caster is None or (effect := active_disguise(session, state, caster.id)) is None:
        return {}
    if (point := caster_position(session, caster, scene)) is None:
        return {}
    views = {}
    for entity, actor, target in eligible_observers(session, state, scene):
        sees, truesight = npc_sight(entity, actor, target, caster, point, scene)
        if not sees or not caster_can_see_npc(caster, point, entity, actor, target, scene):
            continue
        observation = effect.npc_observations.get(entity.id)
        recognized = truesight or (observation is not None and observation.recognized)
        views[entity.id] = {'appearance': _apparent_npc_view(caster, None if recognized else effect)}
        if observation and observation.option_id == 'address_appearance':
            views[entity.id]['addressed_actor'] = True
    return views
