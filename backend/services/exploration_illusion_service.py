"""One escapable image per Minor Illusion cast, observed by individual actors."""
from fastapi import HTTPException
from pydantic import ValidationError

from models import GameLog
from schemas.narrative_cantrip import ObservedImage
from schemas.physical_damage import TouchPosition
from services.banishment_continuation_service import scope
from services.combat_command_service import combat_command_fingerprint, combat_receipt, remember_combat_response, replay_combat_response
from services.combat_core_spell_service import sight_blocked
from services.combat_held_item_service import _reachable
from services.dnd_rules import get_effective_derived, normalize_conditions, roll_skill_check
from services.exploration_interval_service import advance_exploration_interval
from services.gameplay_domain import apply_ability_check_profile, read_gameplay_state, write_gameplay_state
from services.long_casting_action_service import stop_casting_for_activity
from services.long_casting_clock_service import world_tick
from services.state_revision_service import advance_revisions


IMAGE_OBJECTS = {
    'chest': ('木箱', '一个木箱的幻象出现'),
    'chair': ('木椅', '一把木椅的幻象出现'),
    'footprints': ('足迹', '一处足迹的幻象出现'),
}


def illusion_identity(effect):
    # The clock advances before a replacement starts. Legacy casts therefore
    # have a stable distinct identity without a rewrite or a public caster ID.
    return combat_command_fingerprint({
        'caster': effect.caster_id, 'anchor': effect.anchor.model_dump(mode='json'),
        'point': effect.point.model_dump(mode='json'), 'choice': effect.option_id,
        'expires_at_tick': effect.expires_at_tick, 'mode': effect.illusion_mode,
    })


def live_illusions(session, state):
    anchor, tick = scope(session), world_tick(session)
    return (effect for effect in state.adjudication.narrative_cantrips.values()
        if effect.spell == 'minor-illusion' and effect.expires_at_tick > tick and effect.anchor.model_dump() == anchor)


def sees_image(actor, scene, origin, effect):
    return (effect.illusion_mode == 'image' and effect.option_id in IMAGE_OBJECTS
        and 'blinded' not in normalize_conditions(actor.conditions or [])
        and not sight_blocked(scene.grid_data, origin.model_dump(), effect.point.model_dump()))


def reaches_image(scene, origin, effect):
    point = effect.point
    return (abs(origin.z - point.z) <= 5
        and _reachable(scene.grid_data, origin.model_dump(), point.model_dump()))


def observation_view(session, state, actor, scene, origin):
    actor_id = str(actor.id)
    images, own_id = [], None
    for effect in live_illusions(session, state):
        if effect.caster_id == actor_id:
            own_id = illusion_identity(effect)
        if sees_image(actor, scene, origin, effect):
            images.append(ObservedImage(id=illusion_identity(effect), object_name=IMAGE_OBJECTS[effect.option_id][0],
                point=effect.point, faint=actor_id in effect.discerned_by,
                can_touch=reaches_image(scene, origin, effect)))
    return images, own_id


def discern_traversed_images(session, state, actor_id, origin, path):
    if not path:
        return False
    traversed = [TouchPosition.model_validate(origin),
        *(TouchPosition(x=x, y=y, z=origin['z']) for x, y in path)]
    return discern_image_contacts(session, state, actor_id, traversed)


def discern_image_contacts(session, state, actor_id, points):
    noticed = False
    for effect in live_illusions(session, state):
        point = effect.point
        if (effect.illusion_mode == 'image' and actor_id not in effect.discerned_by
                and any(point.x == cell.x and point.y == cell.y and point.z <= cell.z < point.z + 5
                    for cell in points)):
            effect.discerned_by.append(actor_id)
            noticed = True
    return noticed


def bound_combat_illusion_geometry(session, state, combat):
    clock = state.adjudication.combat_clock
    return bool(combat and session.combat_active and str(combat.session_id) == str(session.id)
        and clock and not clock.closed and clock.combat_id == str(combat.id) and clock.illusion_geometry_bound
        and clock.contact_anchor and clock.contact_anchor.model_dump() == scope(session))


def battle_observations(session, state, actor, combat):
    from services.banishment_world_service import present_in_scene

    if not bound_combat_illusion_geometry(session, state, combat) or not present_in_scene(actor, session):
        return []
    identity = str(actor.id)
    if not any(str(row.get('character_id')) == identity for row in combat.turn_order or ()):
        return []
    position = (combat.entity_positions or {}).get(identity)
    if not isinstance(position, dict):
        return []
    try:
        origin = TouchPosition.model_validate({axis: position[axis] for axis in ('x', 'y', 'z') if axis in position})
    except ValidationError:
        return []
    images, _ = observation_view(session, state, actor, combat, origin)
    return images


def mark_combat_image_contacts(session, combat, movements):
    if not movements:
        return
    state = read_gameplay_state(session)
    if not bound_combat_illusion_geometry(session, state, combat):
        return
    changed = False
    enemies = (session.game_state or {}).get('enemies') or []
    from services.stoneskin_presence_service import explicit_world_npc_id

    for move in movements:
        if move['from'] == move['to']:
            continue
        identity = str(move['target_id'])
        try:
            points = [TouchPosition.model_validate({axis: move[key][axis] for axis in ('x', 'y', 'z') if axis in move[key]})
                for key in ('from', 'to')]
        except ValidationError:
            continue
        changed = discern_image_contacts(session, state, identity, points) or changed
        enemy = next((actor for actor in enemies if str(actor.get('id')) == identity), None)
        if enemy and (world_id := explicit_world_npc_id(state, enemy, enemies)):
            changed = discern_image_contacts(session, state, world_id, points) or changed
    if changed:
        from services.state_revision_service import mark_session_revision_changed
        write_gameplay_state(session, state)
        mark_session_revision_changed(session)


def illusion_target(session, state, actor, command):
    from services.exploration_narrative_cantrip_service import assert_ready, positioned_scene

    assert_ready(session, actor)
    scene, origin = positioned_scene(session, actor, state)
    actor_id = str(actor.id)
    effect = next((row for row in live_illusions(session, state) if illusion_identity(row) == command.illusion_id), None)
    if effect is None:
        raise HTTPException(409, '当前没有可交互的对象，请刷新。')
    if command.operation == 'dismiss':
        if effect.caster_id != actor_id:
            raise HTTPException(403, '只有原施法者可以解消这个效果。')
        return effect
    if not sees_image(actor, scene, origin, effect):
        raise HTTPException(409, '当前没有可交互的对象，请刷新。')
    if actor_id in effect.discerned_by:
        raise HTTPException(409, '你已看穿这个图像。')
    if command.operation == 'touch' and not reaches_image(scene, origin, effect):
        raise HTTPException(409, '目标超出触及范围或被阻隔。')
    if command.operation == 'examine' and effect.spell_save_dc is None:
        raise HTTPException(409, '原施法记录缺少可靠的辨析难度。')
    return effect


def investigate(state, actor, effect):
    source = {'derived': get_effective_derived(actor), 'ability_scores': actor.ability_scores,
        'proficient_skills': actor.proficient_skills or [], 'conditions': actor.conditions or [],
        'condition_durations': actor.condition_durations or {}, 'class_resources': actor.class_resources or {},
        'char_class': actor.char_class, 'subclass': actor.subclass, 'level': actor.level}
    check = apply_ability_check_profile(roll_skill_check(source, 'investigation', effect.spell_save_dc), state.rules)
    if check['success']:
        effect.discerned_by.append(str(actor.id))
    return {k: check[k] for k in ('d20', 'total', 'dc', 'success')}


async def interact_illusion(db, session, actor, command, user_id):
    from services.exploration_narrative_cantrip_service import result

    key = f'illusion-interaction:{command.request_id}'
    payload = command.model_dump(mode='json')
    actor_id = str(actor.id)
    old = combat_receipt(session, key)
    if old is not None:
        if old.actor_character_id != actor_id or old.combat_id != 'exploration':
            raise HTTPException(403, '当前角色不能取回该互动。')
        return replay_combat_response(old, payload), None
    if (command.expected_world_tick, command.expected_session_revision) != (
            world_tick(session), int(session.session_revision or 0)):
        raise HTTPException(409, '场景或游戏时间已变化，请重新选择。')
    illusion_target(session, read_gameplay_state(session), actor, command)
    narration, check = None, None

    async def at_interval_start():
        nonlocal narration, check
        try:
            illusion_target(session, read_gameplay_state(session), actor, command)
        except HTTPException as exc:
            if exc.status_code not in {403, 409}:
                raise
            return False
        await stop_casting_for_activity(db, session, actor, activity='other_action')
        state = read_gameplay_state(session)
        effect = illusion_target(session, state, actor, command)
        if command.operation == 'dismiss':
            del state.adjudication.narrative_cantrips[f'{actor_id}:minor-illusion']
            narration = '你解消了次级幻象。'
        elif command.operation == 'touch':
            effect.discerned_by.append(actor_id)
            narration = '手穿过了轮廓，你识破了这道图像。'
        else:
            check = investigate(state, actor, effect)
            narration = '你看穿了图像，它在你眼中变得微弱。' if check['success'] else '你仔细查看，一时没发现异常。'
        write_gameplay_state(session, state)
        return True

    timing = await advance_exploration_interval(db, session, key, on_interval_start=at_interval_start)
    if narration:
        visibility = {'scope': 'characters', 'character_ids': [actor_id]}
        if session.is_multiplayer:
            visibility['visible_to_user_ids'] = [user_id]
        db.add(GameLog(session_id=session.id, role='system', log_type='system', content=narration,
            visibility=visibility, dice_result=check))
    response = result(session, command, 'resolved' if narration else 'interrupted',
        narration or '互动前场景已经变化，本次未完成。', elapsed_seconds=timing['elapsed_rounds'] * 6,
        investigation=check)
    stamp = await advance_revisions(db, session, session_changed=True, combat_changed=False)
    response['session_revision'] = stamp.session_revision
    remember_combat_response(session, key=key, combat_id='exploration', actor_id=actor_id,
        payload=payload, response=response)
    return response, stamp
