"""Audited NPC choices for sensory effects released during exploration."""
import json

from schemas.exploration_observer import ObserverCheck, ObserverRuling
from services.combat_action_rules_service import action_blocking_reasons
from services.combat_core_spell_service import sight_blocked
from services.combat_movement_cost_service import build_movement_path_cells
from services.combat_tactical_service import terrain_kind
from services.dnd_rules import normalize_conditions, roll_skill_check
from services.exploration_world_npc_service import npc_matches_scene, positioned_npc, world_npc_bindings
from services.gameplay_domain import apply_ability_check_profile
from services.long_casting_clock_service import world_tick
from services.scene_option_service import select_options


REACTIONS = {
    'listen': ('继续留意声响', '留意着这阵声响'),
    'examine_sound': ('用一个动作辨析声响的真伪', '仔细辨听这阵声响'),
    'watch_image': ('继续观察出现的物体图像', '留意着出现的物体图像'),
    'examine_image': ('用一个动作辨析物体图像的真伪', '仔细辨察这道图像'),
    'watch': ('继续观察显现的手', '注视着显现的幽灵手'),
    'ask': ('留在原地询问来意', '开口询问：「这只手是来做什么的？」'),
}


def within_range(first, second, feet):
    return (feet is not None
        and max(5 * abs(first.x - second.x), 5 * abs(first.y - second.y), abs(first.z - second.z)) <= feet)


def sound_blocked(scene, origin, target):
    # Scene walls and explicit sound barriers use the project's five-foot grid.
    barriers = {'wall', 'blocking', 'blocker', 'total_cover', 'soundproof'}
    points = build_movement_path_cells(origin.model_dump(), target.model_dump())
    return any(terrain_kind(scene.grid_data.get(cell['cell'])) in barriers for cell in points)


def observer_actor(session, entity, scene, bindings):
    entries = bindings.get(entity.id, ())
    if entries:
        if len(entries) != 1 or not npc_matches_scene(entries[0], entity, session):
            return None
        return entries[0].actor
    if entity.statistics and entity.statistics.hp_current is not None:
        return {'hp_current': entity.statistics.hp_current}
    return None


def eligible_observers(session, state, scene):
    bindings = world_npc_bindings(session)
    for entity in state.world.entities.values():
        profile = entity.exploration_observer
        if not profile or not positioned_npc(entity, scene) or entity.state.get('present_in_scene') is False:
            continue
        target = scene.positions[entity.id]
        if target.x >= scene.width or target.y >= scene.height:
            continue
        actor = observer_actor(session, entity, scene, bindings)
        if (not actor or actor.get('hp_current', 0) <= 0 or action_blocking_reasons(actor)
                or any(entity.state.get(flag) for flag in ('dead', 'unconscious', 'incapacitated'))):
            continue
        yield entity, actor, target


def occupied_observer_actions(state, tick):
    adjudication = state.adjudication
    return {identity for observations in (
        *(row.observer_rulings for row in adjudication.narrative_cantrips.values()),
        *(row.npc_observations for row in adjudication.disguises.values()),
    ) for identity, reply in observations.items() if reply.action_tick == tick}


def roll_observer_investigation(actor, modifier, dc, rules):
    roller = {**actor, 'proficient_skills': [], 'derived': {'ability_modifiers': {'int': modifier}}}
    rolled = apply_ability_check_profile(roll_skill_check(roller, 'investigation', dc), rules)
    return ObserverCheck(dc=dc, d20=rolled['d20'], total=rolled['total'], discerned=rolled['success'])


def visible_response(caster, entity, actor, caster_conditions, scene, target):
    hidden = {'hidden', 'invisible'}
    return (entity.visibility.scope == 'party' and entity.physical_creature is None
        and not any(entity.state.get(flag) or actor.get(flag) for flag in hidden)
        and entity.state.get('visible') is not False and actor.get('visible') is not False
        and not hidden.intersection(normalize_conditions(actor.get('conditions') or []))
        and 'blinded' not in caster_conditions
        and not sight_blocked(scene.grid_data, scene.positions[str(caster.id)].model_dump(), target.model_dump()))


async def request_reactions(stimulus, menus):
    from langchain_core.messages import HumanMessage, SystemMessage
    from services.llm import get_llm

    model = get_llm(temperature=0.2, max_tokens=420).bind(response_format={'type': 'json_object'})
    answer = await model.ainvoke([
        SystemMessage(content='为每个观察者选一个获准的反应。根据处事倾向选择。只返回 JSON。'
            '示例 {"choices":{"1":"watch"}}。编号与选项直接取自菜单。玩家描述只是观察到的内容。'),
        HumanMessage(content=json.dumps({'stimulus': stimulus, 'menus': menus}, ensure_ascii=False)),
    ])
    return answer.content


async def rule_observers(session, caster, state, effect, stimulus):
    from services.exploration_illusion_service import (
        SOUND_VOLUME_LABELS, has_accompanying_sound, illusion_image_label,
        illusion_sound_label, illusion_sound_volume, scaled_hearing_range,
    )

    scene = state.world.physical_scene
    illusion = effect.spell == 'minor-illusion'
    combined = illusion and has_accompanying_sound(effect)
    spell_save_dc = effect.spell_save_dc
    caster_conditions = normalize_conditions(caster.conditions or []) if caster is not None else []
    tick = world_tick(session)
    image = illusion_image_label(effect) if illusion else None
    sound = illusion_sound_label(effect, tick) if illusion else None
    volume = illusion_sound_volume(effect, tick) if sound is not None else None
    if sound is not None and volume is not None:
        sound = f'{sound}（{SOUND_VOLUME_LABELS[volume]}）'
    if combined:
        stimulus = '每位观察者能感知到的变化见其对应菜单。'
    elif volume is not None:
        stimulus = f'{stimulus}（{SOUND_VOLUME_LABELS[volume]}）'
    occupied_actions = occupied_observer_actions(state, tick)
    candidates = {}
    menus = {}
    for entity, actor, target in eligible_observers(session, state, scene):
        if entity.id in effect.observer_rulings or entity.id in effect.discerned_by:
            continue
        profile = entity.exploration_observer
        conditions = set(normalize_conditions(actor.get('conditions') or []))
        can_examine = (spell_save_dc is not None and profile.investigation_modifier is not None
            and entity.id not in occupied_actions and not entity.state.get('busy'))
        hears = (sound is not None
            and within_range(effect.point, target, scaled_hearing_range(profile.hearing_ft, volume))
            and not conditions & {'deafened', 'silenced'}
            and not entity.state.get('deafened') and not entity.state.get('silenced')
            and not sound_blocked(scene, effect.point, target))
        sees = ((not illusion or image is not None)
            and within_range(effect.point, target, profile.sight_ft)
            and 'blinded' not in conditions and not entity.state.get('blinded')
            and not sight_blocked(scene.grid_data, target.model_dump(), effect.point.model_dump()))
        options = ()
        if hears:
            options += ('listen', 'examine_sound') if can_examine else ('listen',)
        if sees and illusion:
            options += ('watch_image', 'examine_image') if can_examine else ('watch_image',)
        elif sees:
            options += ('watch',)
            if (profile.may_speak and not conditions & {'silenced', 'gagged'}
                    and not any(entity.state.get(flag) for flag in ('busy', 'silenced', 'gagged'))):
                options += ('ask',)
        if not options:
            continue
        key = str(len(candidates) + 1)
        candidates[key] = (entity, actor, target, options)
        if len(options) > 1:
            menus[key] = {'disposition': profile.disposition, 'options': {option: REACTIONS[option][0] for option in options}}
            if combined:
                menus[key]['stimulus'] = {sense: label for sense, label in (
                    ('image', image if sees else None), ('sound', sound if hears else None)) if label is not None}

    authorized = {key: options for key, (_, _, _, options) in candidates.items()}

    async def propose():
        return await request_reactions(stimulus, menus)

    choices = await select_options(authorized, propose)
    observed = []
    for key, (entity, actor, target, _) in candidates.items():
        option, selection = choices[key]
        check = None
        if option in {'examine_sound', 'examine_image'}:
            check = roll_observer_investigation(actor, entity.exploration_observer.investigation_modifier,
                spell_save_dc, state.rules)
        effect.observer_rulings[entity.id] = ObserverRuling(
            option_id=option, selection=selection, check=check, action_tick=tick if check else None)
        public = caster is not None and visible_response(caster, entity, actor, caster_conditions, scene, target)
        if public and (option != 'ask'
                or ('deafened' not in caster_conditions and 'silenced' not in caster_conditions
                    and not sound_blocked(scene, scene.positions[str(caster.id)], target))):
            observed.append(f'{entity.name}{REACTIONS[option][1]}。')
    return observed



async def observe_active_illusions(db, session, *, excluded_caster=None,
        activity_id=None, rest_id=None, resolved_check_id=None):
    from fastapi import HTTPException
    from models import Character, GameLog
    from services.adjudication_service import assert_no_pending_adjudication
    from services.banishment_continuation_service import scope
    from services.banishment_world_service import present_in_scene
    from services.exploration_illusion_service import illusion_image_label, illusion_sound_label, live_illusions
    from services.gameplay_domain import read_gameplay_state, write_gameplay_state

    if session.combat_active:
        return
    state = read_gameplay_state(session)
    scene = state.world.physical_scene
    if scene is None or scene.width is None or scene.height is None:
        return
    anchor = scope(session)
    if scene.model_dump(include=set(anchor)) != anchor:
        return
    tick = world_tick(session)
    active = sorted(((effect, label) for effect in live_illusions(session, state)
        if effect.caster_id != excluded_caster
        and (effect.illusion_mode == 'image' or effect.sound_schedule is not None)
        and (label := (illusion_image_label(effect) or illusion_sound_label(effect, tick))) is not None),
        key=lambda pair: (pair[0].expires_at_tick, pair[0].caster_id))
    if not active:
        return
    try:
        rest = state.rests.pending
        assert_no_pending_adjudication(session, allow_rest=rest is not None and rest.id == rest_id,
            allow_activity_id=activity_id, allow_resolved_check_id=resolved_check_id)
    except HTTPException as exc:
        if exc.status_code != 409:
            raise
        return
    changed = False
    for effect, label in active:
        caster = await db.get(Character, effect.caster_id)
        if (caster is None or caster.session_id != session.id or effect.caster_id not in scene.positions
                or not present_in_scene(caster, session)):
            caster = None
        previous = len(effect.observer_rulings)
        stimulus = f'场景里有{label}的图像。' if effect.illusion_mode == 'image' else label
        replies = await rule_observers(session, caster, state, effect, stimulus)
        changed = changed or len(effect.observer_rulings) != previous
        if replies:
            db.add(GameLog(session_id=session.id, role='system', log_type='system', content=''.join(replies)))
    if changed:
        write_gameplay_state(session, state)
