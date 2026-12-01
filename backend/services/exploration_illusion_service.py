"""Minor Illusion sensory projections and individual interactions."""
from fastapi import HTTPException
from pydantic import ValidationError

from models import CombatState, GameLog
from schemas.narrative_cantrip import AppearanceInteraction, IllusionCombatOptions, ObservedImage, ObservedSound
from schemas.physical_damage import TouchPosition
from services.banishment_continuation_service import scope
from services.combat_action_rules_service import action_blocking_reasons, slow_action_error
from services.combat_boss_command_service import assert_no_pending_boss_window
from services.combat_command_service import (
    assert_no_pending_attack, assert_no_pending_smite, assert_no_pending_spell,
    combat_command_fingerprint, combat_receipt, remember_combat_response, replay_combat_response,
)
from services.combat_core_spell_service import sight_blocked
from services.combat_death_save_service import turn_token
from services.combat_held_item_service import _reachable, spend_object_interaction
from services.combat_reaction_command_service import assert_no_pending_reaction
from services.combat_reaction_spell_timing_service import is_own_turn
from services.combat_turn_state_service import get_turn_state, save_turn_state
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

ILLUSION_SOUNDS = {'bell': '一声铃响', 'footsteps': '一串脚步声', 'rustle': '一阵轻微窸窣声'}
PLAYER_NORMAL_SOUND_RANGE_FT = 30
SOUND_RANGE_MULTIPLIERS = {'whisper': 0.5, 'normal': 1, 'scream': 5}
SOUND_VOLUME_LABELS = {'whisper': '耳语', 'normal': '普通音量', 'scream': '尖叫'}


def illusion_identity(effect):
    # The clock advances before a replacement starts. Legacy casts therefore
    # have a stable distinct identity without a rewrite or a public caster ID.
    return combat_command_fingerprint({
        'caster': effect.caster_id, 'anchor': effect.anchor.model_dump(mode='json'),
        'point': effect.point.model_dump(mode='json'), 'choice': effect.option_id,
        'expires_at_tick': effect.expires_at_tick, 'mode': effect.illusion_mode,
        **({'cast_id': effect.cast_id} if effect.cast_id else {}),
    })


def live_illusions(session, state, combat=None):
    anchor, tick = scope(session), world_tick(session)
    combat_id = str(combat.id) if combat is not None else None
    imported = combat is None or bound_combat_illusion_geometry(session, state, combat)
    return (effect for effect in state.adjudication.narrative_cantrips.values()
        if effect.spell == 'minor-illusion' and effect.expires_at_tick > tick and effect.anchor.model_dump() == anchor
        and (effect.combat_id == combat_id or (imported and effect.combat_id is None)))


def current_sound_cue(schedule, tick):
    offset = tick - schedule.start_tick
    return next((cue for cue in schedule.cues if cue.offset_rounds == offset), None)


def illusion_sound_volume(effect, tick):
    if effect.sound_schedule is None:
        return effect.sound_volume
    cue = current_sound_cue(effect.sound_schedule, tick)
    return cue.sound_volume if cue is not None else None


def scaled_hearing_range(normal_range_ft, volume):
    return None if normal_range_ft is None else normal_range_ft * SOUND_RANGE_MULTIPLIERS[volume or 'normal']


def illusion_image_label(effect):
    if effect.illusion_mode != 'image':
        return None
    if effect.option_id == 'custom':
        return effect.illusion_description
    return IMAGE_OBJECTS.get(effect.option_id, (None,))[0]


def illusion_sound_label(effect, tick):
    if effect.sound_schedule is not None:
        cue = current_sound_cue(effect.sound_schedule, tick)
        return cue.description if cue is not None else None
    if effect.illusion_mode == 'image':
        return effect.accompanying_sound_description
    if effect.option_id == 'custom':
        return effect.illusion_description
    return ILLUSION_SOUNDS.get(effect.option_id)


def has_accompanying_sound(effect):
    return effect.illusion_mode == 'image' and (
        effect.sound_schedule is not None or effect.accompanying_sound_description is not None)


def sees_image(actor, scene, origin, effect):
    return (effect.illusion_mode == 'image'
        and 'blinded' not in normalize_conditions(actor.conditions or [])
        and not sight_blocked(scene.grid_data, origin.model_dump(), effect.point.model_dump()))


def reaches_image(scene, origin, effect):
    point = effect.point
    return (abs(origin.z - point.z) <= 5
        and _reachable(scene.grid_data, origin.model_dump(), point.model_dump()))


def hears_sound(actor, scene, origin, effect, volume):
    from services.exploration_npc_ruling_service import sound_blocked, within_range

    return (not {'deafened', 'silenced', 'unconscious'}.intersection(normalize_conditions(actor.conditions or []))
        and within_range(effect.point, origin, scaled_hearing_range(PLAYER_NORMAL_SOUND_RANGE_FT, volume))
        and not sound_blocked(scene, effect.point, origin))


def observation_view(session, state, actor, scene, origin, *, combat=None):
    actor_id = str(actor.id)
    tick = world_tick(session)
    images, sounds, own_id = [], [], None
    for effect in live_illusions(session, state, combat):
        identity = illusion_identity(effect)
        if effect.caster_id == actor_id:
            own_id = identity
        image = illusion_image_label(effect)
        sound = illusion_sound_label(effect, tick)
        faint = actor_id in effect.discerned_by
        if image is not None and sees_image(actor, scene, origin, effect):
            images.append(ObservedImage(id=identity, object_name=image, point=effect.point,
                faint=faint, can_touch=reaches_image(scene, origin, effect)))
        if sound is not None:
            volume = illusion_sound_volume(effect, tick)
            if hears_sound(actor, scene, origin, effect, volume):
                sounds.append(ObservedSound(id=identity, description=sound, point=effect.point,
                    faint=faint, sound_volume=volume))
    return images, sounds, own_id


def discern_traversed_images(session, state, actor_id, origin, path):
    if not path:
        return False
    traversed = [TouchPosition.model_validate(origin),
        *(TouchPosition(x=x, y=y, z=origin['z']) for x, y in path)]
    return discern_image_contacts(session, state, actor_id, traversed)


def discern_image_contacts(session, state, actor_id, points, combat=None):
    noticed = False
    for effect in live_illusions(session, state, combat):
        point = effect.point
        if (effect.illusion_mode == 'image' and actor_id not in effect.discerned_by
                and any(point.x == cell.x and point.y == cell.y and point.z <= cell.z < point.z + 5
                    for cell in points)):
            effect.discerned_by.append(actor_id)
            noticed = True
    return noticed


def active_illusion_battle(session, state, combat):
    clock = state.adjudication.combat_clock
    return bool(combat and session.combat_active and str(combat.session_id) == str(session.id)
        and clock and not clock.closed and clock.combat_id == str(combat.id))


def bound_combat_illusion_geometry(session, state, combat):
    clock = state.adjudication.combat_clock
    return bool(active_illusion_battle(session, state, combat) and clock.illusion_geometry_bound
        and clock.contact_anchor and clock.contact_anchor.model_dump() == scope(session))


def battle_position(session, state, actor, combat):
    from services.banishment_world_service import present_in_scene
    from services.combat_ai_movement_service import GRID_HEIGHT, GRID_WIDTH
    from services.spell_component_service import field

    if not active_illusion_battle(session, state, combat) or not present_in_scene(actor, session):
        return None
    identity = str(field(actor, 'id'))
    if not any(str(row.get('character_id')) == identity for row in combat.turn_order or ()):
        return None
    position = (combat.entity_positions or {}).get(identity)
    if not isinstance(position, dict):
        return None
    try:
        point = TouchPosition.model_validate({axis: position[axis] for axis in ('x', 'y', 'z') if axis in position})
    except ValidationError:
        return None
    return point if point.x < GRID_WIDTH and point.y < GRID_HEIGHT else None


def can_spend_illusion_action(actor, turn_state):
    return not (turn_state.get('action_used') or turn_state.get('attacks_made')
        or slow_action_error(actor, turn_state, 'action'))


def battle_observations(session, state, actor, combat, view):
    origin = battle_position(session, state, actor, combat)
    if origin is None:
        return
    view.observed_images, view.observed_sounds, view.dismissible_illusion_id = observation_view(
        session, state, actor, combat, origin, combat=combat)
    if view.observed_images or view.observed_sounds or view.dismissible_illusion_id:
        view.battle = battle_illusion_options(session, actor, combat)


def battle_illusion_options(session, actor, combat):
    if not is_own_turn(combat, actor.id) or action_blocking_reasons(actor):
        return None
    turn_state = get_turn_state(combat, actor.id)
    action_available = can_spend_illusion_action(actor, turn_state)
    touch_cost = 'object_interaction'
    if turn_state.get('object_interaction_used'):
        touch_cost = 'action' if action_available else None
    return IllusionCombatOptions(combat_id=str(combat.id), expected_turn_token=turn_token(combat),
        expected_combat_revision=int(session.combat_revision or 0),
        action_available=action_available, touch_cost=touch_cost)


def mark_combat_image_contacts(session, combat, movements):
    if not movements:
        return
    state = read_gameplay_state(session)
    if not active_illusion_battle(session, state, combat):
        return
    if not any(row.illusion_mode == 'image' for row in live_illusions(session, state, combat)):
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
        changed = discern_image_contacts(session, state, identity, points, combat) or changed
        enemy = next((actor for actor in enemies if str(actor.get('id')) == identity), None)
        if enemy and (world_id := explicit_world_npc_id(state, enemy, enemies)):
            changed = discern_image_contacts(session, state, world_id, points, combat) or changed
    if changed:
        from services.state_revision_service import mark_session_revision_changed
        write_gameplay_state(session, state)
        mark_session_revision_changed(session)


def illusion_target(session, state, actor, command, scene, origin, *, combat=None):
    actor_id = str(actor.id)
    effect = next((row for row in live_illusions(session, state, combat) if illusion_identity(row) == command.illusion_id), None)
    if effect is None:
        raise HTTPException(409, '当前没有可交互的对象，请刷新。')
    if command.operation == 'dismiss':
        if effect.caster_id != actor_id:
            raise HTTPException(403, '只有原施法者可以解消这个效果。')
        return effect
    tick = world_tick(session)
    sees = illusion_image_label(effect) is not None and sees_image(actor, scene, origin, effect)
    hears = (command.operation == 'examine' and illusion_sound_label(effect, tick) is not None
        and hears_sound(actor, scene, origin, effect, illusion_sound_volume(effect, tick)))
    if not (sees or hears):
        raise HTTPException(409, '当前没有可交互的对象，请刷新。')
    if actor_id in effect.discerned_by:
        raise HTTPException(409, '你已辨认出这个幻象。')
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


def apply_interaction(state, actor, effect, operation):
    actor_id = str(actor.id)
    if operation == 'dismiss':
        del state.adjudication.narrative_cantrips[f'{actor_id}:minor-illusion']
        return '你解消了次级幻象。', None
    if operation == 'touch':
        effect.discerned_by.append(actor_id)
        return ('手穿过了轮廓，你识破了这道幻象。' if has_accompanying_sound(effect)
            else '手穿过了轮廓，你识破了这道图像。'), None
    check = investigate(state, actor, effect)
    if has_accompanying_sound(effect):
        narration = '你识破了这道幻象。' if check['success'] else '你仔细辨析，一时没发现异常。'
    elif effect.illusion_mode == 'image':
        narration = '你看穿了图像，它在你眼中变得微弱。' if check['success'] else '你仔细查看，一时没发现异常。'
    else:
        narration = '你辨认出声响是幻象，在你听来变得微弱。' if check['success'] else '你仔细辨听，一时没发现异常。'
    return narration, check


async def combat_interaction(db, session, actor, command, subject=None):
    from services.banishment_world_service import present_in_scene
    from services.exploration_disguise_service import apply_appearance_interaction, interaction_target

    appearance = isinstance(command, AppearanceInteraction)
    battle = command.battle
    combat = await db.get(CombatState, battle.combat_id)
    state = read_gameplay_state(session)
    origin = battle_position(session, state, actor, combat)
    self_dismissal = (appearance and command.operation == 'dismiss'
        and active_illusion_battle(session, state, combat) and present_in_scene(actor, session))
    if ((origin is None and not self_dismissal)
            or battle.expected_combat_revision != int(session.combat_revision or 0)):
        raise HTTPException(409, '战斗或战场已变化，请刷新。')
    if not is_own_turn(combat, actor.id):
        raise HTTPException(403, '现在不是你的回合。')
    if battle.expected_turn_token != turn_token(combat):
        raise HTTPException(409, '当前回合已变化，请刷新。')
    if action_blocking_reasons(actor):
        raise HTTPException(400, '当前角色无法执行该互动。')
    assert_no_pending_boss_window(session)
    assert_no_pending_attack(combat)
    assert_no_pending_spell(combat)
    assert_no_pending_smite(combat)
    await assert_no_pending_reaction(db, combat)
    def target(state):
        if appearance:
            return interaction_target(session, state, actor, subject, command, combat=combat, origin=origin)
        return illusion_target(session, state, actor, command, combat, origin, combat=combat)

    effect = target(state)

    turn_state = get_turn_state(combat, actor.id)
    if command.operation == 'touch' and not appearance:
        turn_state, cost = spend_object_interaction(turn_state, allow_action=bool(command.allow_action), actor=actor)
    else:
        if not can_spend_illusion_action(actor, turn_state):
            raise HTTPException(400, '本回合没有可用的完整动作。')
        turn_state['action_used'] = True
        cost = 'action'
    if cost == 'action':
        await stop_casting_for_activity(db, session, actor, activity='other_action')
        state = read_gameplay_state(session)
        effect = target(state)
    if appearance:
        narration, check = apply_appearance_interaction(state, actor, effect, command)
    else:
        narration, check = apply_interaction(state, actor, effect, command.operation)
    write_gameplay_state(session, state)
    save_turn_state(combat, actor.id, turn_state)
    return narration, check


async def interact_illusion(db, session, actor, command, user_id):
    from services.exploration_narrative_cantrip_service import assert_ready, positioned_scene, result

    key = f'illusion-interaction:{command.request_id}'
    payload = command.model_dump(mode='json')
    actor_id = str(actor.id)
    appearance = isinstance(command, AppearanceInteraction)
    battle = command.battle
    combat_id = battle.combat_id if battle else 'exploration'
    old = combat_receipt(session, key)
    if old is not None:
        if old.actor_character_id != actor_id or old.combat_id != combat_id:
            raise HTTPException(403, '当前角色不能取回该互动。')
        return replay_combat_response(old, payload), None
    if (command.expected_world_tick, command.expected_session_revision) != (
            world_tick(session), int(session.session_revision or 0)):
        raise HTTPException(409, '场景或游戏时间已变化，请重新选择。')
    narration, check = None, None
    elapsed_seconds = 0
    subject = None
    if appearance:
        from services.character_roster import CharacterRoster
        from services.exploration_disguise_service import apply_appearance_interaction, appearance_enemies, interaction_target
        if command.operation != 'dismiss':
            subject = next((member for member in await CharacterRoster(db, session).party()
                if str(member.id) == command.subject_id), None)
            if subject is None and battle and session.combat_active:
                subject = next((enemy for enemy in appearance_enemies(session)
                    if str(enemy['id']) == command.subject_id), None)

    def exploration_target(state):
        if appearance:
            current_subject = subject
            if current_subject is None and command.operation != 'dismiss':
                current_subject = state.world.entities.get(command.subject_id)
            return interaction_target(session, state, actor, current_subject, command)
        assert_ready(session, actor)
        scene, origin = positioned_scene(session, actor, state)
        return illusion_target(session, state, actor, command, scene, origin)

    async def at_interval_start():
        nonlocal narration, check
        try:
            exploration_target(read_gameplay_state(session))
        except HTTPException as exc:
            if exc.status_code not in {403, 409}:
                raise
            return False
        await stop_casting_for_activity(db, session, actor, activity='other_action')
        state = read_gameplay_state(session)
        effect = exploration_target(state)
        if appearance:
            narration, check = apply_appearance_interaction(state, actor, effect, command)
        else:
            narration, check = apply_interaction(state, actor, effect, command.operation)
        write_gameplay_state(session, state)
        return True

    if battle:
        narration, check = await combat_interaction(db, session, actor, command, subject)
    else:
        exploration_target(read_gameplay_state(session))
        timing = await advance_exploration_interval(db, session, key, on_interval_start=at_interval_start)
        elapsed_seconds = timing['elapsed_rounds'] * 6
    if narration:
        visibility = {'scope': 'characters', 'character_ids': [actor_id]}
        if session.is_multiplayer:
            visibility['visible_to_user_ids'] = [user_id]
        db.add(GameLog(session_id=session.id, role='system', log_type='system', content=narration,
            visibility=visibility, dice_result=check))
    response = result(session, command, 'resolved' if narration else 'interrupted',
        narration or '互动前场景已经变化，本次未完成。', elapsed_seconds=elapsed_seconds,
        investigation=check)
    stamp = await advance_revisions(db, session, session_changed=True, combat_changed=battle is not None)
    response['session_revision'] = stamp.session_revision
    remember_combat_response(session, key=key, combat_id=combat_id, actor_id=actor_id,
        payload=payload, response=response)
    return response, stamp
