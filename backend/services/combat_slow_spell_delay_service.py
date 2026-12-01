"""Paid action spells delayed to the caster's next combat turn."""
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException

from models import GameLog
from services.combat_action_rules_service import action_blocking_reasons, is_slowed
from services.combat_death_save_service import turn_token
from services.combat_spell_roll_service import CombatSpellRollError, spell_requires_attack_roll, validate_spell_turn_state
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.dnd_rules import roll_dice

DELAYED_SPELL = '_slow_delayed_spell'
AI_PLAYER_COMPLETION = '_slow_ai_player_completion'
MANUAL_AI_COMPLETION = '_slow_manual_ai_completion'
DIRECTIONAL_AREAS = {'burning_hands', 'lightning_bolt', 'thunderwave', 'color_spray'}


def requires_slow_spell_roll(actor, pending, spell):
    return (is_slowed(actor) and pending.get('action_cost') == 'action'
        and str(spell.get('casting_time') or '1 action').strip().lower() in {'action', '1 action'}
        and not pending.get('cast_costs_paid') and not pending.get('slot_already_consumed'))


def roll_slow_spell(db, session_id, caster, spell_name):
    result = roll_dice('1d20')
    name = caster.get('name', '原施法者') if isinstance(caster, dict) else caster.name
    db.add(GameLog(session_id=session_id, role='system', log_type='combat',
        content=f"{name}受迟缓影响，{spell_name}的施法检定掷出{result['total']}。",
        dice_result={'slow_spell_delay_check': True, **result}))
    return result['total']


def delay_paid_spell(combat, caster_id, pending, cast_state):
    stored = deepcopy(pending)
    stored.pop('hit_resolution', None)
    return _store_delayed_spell(combat, caster_id, stored, cast_state, clear='pending_spell')


def _store_delayed_spell(combat, caster_id, pending, cast, *, clear):
    state = get_turn_state(combat, caster_id)
    state.pop(clear, None)
    frame = {'completion_id': str(uuid4()), 'ready': False, 'pending': pending, 'cast': deepcopy(cast)}
    state[DELAYED_SPELL] = [*state.get(DELAYED_SPELL, []), frame]
    save_turn_state(combat, caster_id, state)
    return state


def delay_paid_ai_spell(combat, caster_id, actor_name, context, origin):
    from services.combat_ai_spell_models import AiSpellResolution

    name = context['spell_name']
    spell = context['spell_data']
    cantrip = spell.get('level', 0) == 0
    intent = {key: origin[key] for key in ('decision', 'decided_target_id', 'decided_reason', 'actor_derived')}
    _store_delayed_spell(combat, caster_id,
        {'spell_name': name, 'is_cantrip': cantrip, 'turn_token': origin['turn_token']},
        {'spell': spell, 'ai_intent': intent, 'ai_context': context}, clear='ai_spell_continuation')
    return AiSpellResolution(spell_name=name, spell_level=context['spell_level'], spell_target=None,
        spell_data=deepcopy(spell), is_cantrip=cantrip,
        mechanical_narration=f'迟缓延后了{actor_name}的{name}。下个回合需要用动作完成。',
        dice_detail={'slow_spell_delayed': True, 'slow_spell_roll': context['_slow_spell_roll']})


def ready_delayed_spell(combat, actor, actor_id):
    from services.combat_ai_budget_service import action_allowed

    state = get_turn_state(combat, actor_id)
    token = turn_token(combat)
    return next((frame for frame in state.get(DELAYED_SPELL, [])
        if frame['ready'] and frame['pending']['turn_token'] != token
        and action_allowed(state, 'spell', frame['cast']['spell'], actor=actor)), None)


def take_ready_ai_spell(combat, actor_id, frame, *, manual=None, context=None, destination=None):
    if manual is None:
        from services.combat_ai_budget_service import begin_ai_action
        begin_ai_action(combat, actor_id, kind='spell')
    state = get_turn_state(combat, actor_id)
    state[DELAYED_SPELL] = [item for item in state[DELAYED_SPELL] if item['completion_id'] != frame['completion_id']]
    state['action_used'] = True
    if not frame['pending']['is_cantrip']:
        state['leveled_action_spell_cast'] = True
    cast = frame['cast']
    result = {**deepcopy(cast['ai_intent']), '_slow_ai_completion': True,
        'counter_resolution': {**deepcopy(context if context is not None else cast['ai_context']), '_slow_ai_completion': True}}
    if destination is not None:
        result['decision']['_spell_destination'] = destination
    if manual is not None:
        result[MANUAL_AI_COMPLETION] = manual
        result['turn_token'] = turn_token(combat)
        state['ai_spell_continuation'] = deepcopy(result)
    save_turn_state(combat, actor_id, state)
    return result


async def activate_manual_ai_spell(db, session, combat, caster, frame, origin, **aim):
    from services.combat_slow_ai_target_service import rebuild_manual_ai_spell

    require_delayed_spell_action(combat, caster, frame)
    context, destination = await rebuild_manual_ai_spell(db, session, combat, caster, frame, **aim)
    return take_ready_ai_spell(combat, str(caster.id), frame, manual=origin, context=context, destination=destination)


def manual_ai_spell_pending(state):
    saved = state.get('ai_spell_continuation') or {}
    origin = saved.get(MANUAL_AI_COMPLETION)
    if origin:
        return {'pending_spell_id': origin['payload']['pending_spell_id'], 'pending_defense': True}


def spell_engine_handles_enemy_defense(session, combat, caster):
    from services.character_control_service import is_ai_controlled
    state = get_turn_state(combat, caster.id)
    return bool(is_ai_controlled(session, caster) or manual_ai_spell_pending(state))


def remember_manual_ai_completion(db, session, combat, actor_id, saved, result):
    origin = saved.get(MANUAL_AI_COMPLETION)
    if not origin:
        return result
    from services.combat_command_service import remember_combat_response
    from services.combat_move_continuation_service import public_move_state
    from services.state_revision_service import combat_revision_after_commit

    state = public_move_state(get_turn_state(combat, actor_id))
    state.pop('ai_spell_continuation', None)
    waiting = player_spell_is_waiting(result)
    result = {**result, MANUAL_AI_COMPLETION: origin, 'combat_id': str(combat.id),
        'action': 'reaction_prompt' if waiting else 'spell',
        'combat_revision': combat_revision_after_commit(db, session), 'turn_state': state,
        '_turn_state_owner_id': str(actor_id)}
    if not waiting:
        # The owner can clear the original local wait using the terminal reaction receipt.
        result['_manual_completion_spell_id'] = origin['payload']['pending_spell_id']
        result['_manual_completion_spell_owner_id'] = str(actor_id)
    remember_combat_response(session, key=origin['receipt_key'], combat_id=str(combat.id),
        actor_id=actor_id, payload=origin['payload'], response=result)
    return result


def completed_manual_ai_spell_ids(session, combat_id, viewer_ids):
    if not viewer_ids:
        return {}
    from services.gameplay_domain import read_gameplay_state

    completed = {}
    for key, receipt in read_gameplay_state(session).adjudication.combat_commands.items():
        if not key.startswith('spell-confirm:') or receipt.combat_id != str(combat_id):
            continue
        if receipt.actor_character_id in viewer_ids and (spell_id := (receipt.response or {}).get('_manual_completion_spell_id')):
            completed.setdefault(receipt.actor_character_id, []).append(spell_id)
    return completed


def player_spell_is_waiting(result):
    return bool(result.get('action') == 'reaction_prompt' or result.get('reaction_prompt')
        or any(result.get(flag) for flag in ('pending_save', 'pending_defense', 'pending_damage', 'pending_counterspell',
            'pending_concentration', 'pending_after_damage', 'pending_movement', 'pending_return_placement')))


def find_delayed_spell(combat, completion_id):
    for caster_id, state in (combat.turn_states or {}).items():
        for frame in (state or {}).get(DELAYED_SPELL, []):
            if frame['completion_id'] == completion_id:
                return caster_id, frame
    return None, None


def require_delayed_spell_action(combat, caster, frame):
    state = get_turn_state(combat, caster.id)
    pending = frame['pending']
    saved = frame['cast']
    token = turn_token(combat)
    if not frame['ready'] or token == pending['turn_token']:
        raise HTTPException(409, '要到你的下一个回合才能完成迟缓延后的法术。')
    reasons = action_blocking_reasons(caster)
    if reasons:
        raise HTTPException(400, f"Character cannot act while {', '.join(reasons)}")
    try:
        validate_spell_turn_state(state, is_cantrip=pending['is_cantrip'], actor=caster,
            makes_attack=spell_requires_attack_roll(pending['spell_name'], saved['spell']))
    except CombatSpellRollError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc
    return state, token


async def activate_delayed_spell(db, session, combat, caster, frame, **aim):
    state, token = require_delayed_spell_action(combat, caster, frame)
    pending = await rebuild_delayed_spell_aim(db, session, combat, caster, frame, **aim)
    saved = frame['cast']
    pending['_slow_spell_proposal'] = {'id': pending['pending_spell_id'], 'turn_token': pending['turn_token']}
    pending['_slow_spell_resume'] = deepcopy(saved)
    pending.update(pending_spell_id=frame['completion_id'], turn_token=token, pending_counterspell=False)
    state[DELAYED_SPELL] = [item for item in state[DELAYED_SPELL] if item['completion_id'] != frame['completion_id']]
    state.update(pending_spell=pending, action_used=True)
    if not pending['is_cantrip']:
        state['leveled_action_spell_cast'] = True
    save_turn_state(combat, caster.id, state)
    return pending


async def rebuild_delayed_spell_aim(db, session, combat, caster, frame, *, targets=None, center=None, destination=None,
        direction=None, include_origin=None, face_offset_ft=None):
    from services.combat_core_spell_service import core_spell_kind, is_sleep
    from services.combat_slow_cast_service import is_slow
    from services.combat_spell_prepare_service import prepare_spell_roll
    from services.combat_toll_cast_service import saved_toll_cast
    from services.combat_turn_state_service import DEFAULT_TURN_STATE
    from services.spell_service import spell_service

    stored = frame['pending']
    spell = frame['cast']['spell']
    area = stored.get('area_plan') or {}
    rays = stored.get('ray_sequence') or {}
    missiles = stored.get('magic_missile_plan') or {}
    kind = core_spell_kind(stored['spell_name'], spell)
    shape = area.get('kind')
    if direction is not None and center is not None:
        raise HTTPException(400, '请选择范围朝向或落点，不能同时指定。')
    if shape not in DIRECTIONAL_AREAS and (direction is not None or (include_origin is not None and shape != 'slow')):
        raise HTTPException(400, '这个延后法术不支持独立选择朝向或施法者原点。')
    if face_offset_ft is not None and shape != 'thunderwave':
        raise HTTPException(400, '只有雷鸣波可指定出发面偏移。')
    if center is not None and not stored['is_aoe']:
        raise HTTPException(400, '这个延后法术没有范围落点。')
    if destination is not None and kind != 'teleport':
        raise HTTPException(400, '这个延后法术没有传送落点。')
    if targets is not None and (is_sleep(spell) or (area and not is_slow(spell))):
        raise HTTPException(400, '范围内的受术者会按完成时的位置计算。')
    if (targets is not None and not stored['is_aoe'] and kind != 'banishment' and not (rays or missiles)
            and spell.get('name_en') != 'Acid Splash' and len(targets) > max(1, len(stored.get('target_ids') or []))):
        raise HTTPException(400, '这个延后法术的目标数超过原施法允许的数量。')
    original_targets = missiles.get('dart_target_ids') or rays.get('targets') or stored.get('target_ids') or []
    if rays.get('targeting') == 'sequential':
        original_targets = original_targets[:1]
    chosen = targets if targets is not None else original_targets
    if stored.get('metamagic') == 'twinned' and chosen != original_targets:
        raise HTTPException(400, '请保留原孪生施法的两个目标。')
    if 'illusion_placement' in stored:
        from services.combat_minor_illusion_service import require_illusion_placement
        illusion_placement = require_illusion_placement(stored)
    else:
        illusion_placement = None
    if 'disguise_cast' in stored:
        from services.combat_disguise_service import require_disguise_cast
        disguise_cast = require_disguise_cast(stored)
    else:
        disguise_cast = None
    try:
        prepared = await prepare_spell_roll(db, session=session, combat_obj=combat, caster=caster,
            caster_id=str(caster.id), spell_name=stored['spell_name'], spell=spell, spell_level=stored['spell_level'],
            target_id=chosen[0] if chosen else None, target_ids=chosen,
            aoe_center=center if center is not None else stored.get('aoe_center'),
            destination=destination if destination is not None else stored.get('destination'),
            illusion_placement=illusion_placement,
            disguise_cast=disguise_cast,
            enemies=list((session.game_state or {}).get('enemies', [])),
            default_turn_state=DEFAULT_TURN_STATE, get_turn_state=get_turn_state,
            consume_slot=spell_service.consume_slot, calc_upcast_dice=spell_service.calc_upcast_dice,
            skip_turn_state_validation=True, skip_slot_validation=True, store_pending_spell_result=False,
            completing_paid_spell=True, metamagic=stored.get('metamagic'),
            ray_targeting=rays.get('targeting'), magic_missile_policy=(
                {'version': 2, 'damage': 'shared_1d4_plus_1', 'events': 'each_dart'} if missiles.get('version') == 2 else None),
            chromatic_orb_plan=stored.get('chromatic_orb_plan'),
            single_spell_policy=1 if stored.get('single_cast_snapshot') else None,
            single_cast_snapshot=stored.get('single_cast_snapshot'),
            area_spell_policy=stored.get('area_spell_policy'), area_cast_snapshot=stored.get('area_cast_snapshot'),
            area_include_origin=area.get('include_origin') if include_origin is None else include_origin,
            aoe_direction=(direction or area.get('direction')) if center is None else None,
            area_face_offset_ft=area.get('face_offset_ft') if face_offset_ft is None else face_offset_ft,
            blight_spell_policy=stored.get('blight_spell_policy'), blight_cast_snapshot=stored.get('blight_cast_snapshot'),
            saved_toll=saved_toll_cast(stored))
    except CombatSpellRollError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc
    pending = deepcopy(stored)
    # Only targeting facts are rebuilt. Payment, spell snapshots and provenance
    # still belong to the original command, which has already passed Counterspell.
    for key in ('target_ids', 'aoe_center', 'destination', 'area_plan', 'magic_missile_plan', 'ray_sequence',
            'single_attack', 'fire_bolt_object_plan', 'blight_plant_snapshot', 'attack_roll_deferred',
            'attack_roll', 'hit', 'is_crit'):
        pending.pop(key, None)
        if key in prepared.pending_spell:
            pending[key] = prepared.pending_spell[key]
    return pending


def expire_delayed_spell(db, session, combat, caster_id):
    state = get_turn_state(combat, caster_id)
    frames = state.get(DELAYED_SPELL) or []
    expired = [frame for frame in frames if frame['ready']]
    if not expired:
        return
    state[DELAYED_SPELL] = [frame for frame in frames if not frame['ready']]
    save_turn_state(combat, caster_id, state)
    for frame in expired:
        db.add(GameLog(session_id=session.id, role='system', log_type='combat',
            content=f"回合结束，未能完成延后的{frame['pending']['spell_name']}，已付资源保留。"))


def delayed_spell_choices(frames, *, caster_id=None):
    from services.combat_area_target_service import sphere_point
    from services.combat_core_spell_service import is_sleep
    from services.combat_slow_ai_area_aim_service import area_cell_choice
    from services.combat_slow_ai_target_service import manual_ai_spell_proposal

    choices = []
    for frame in frames or []:
        pending = manual_ai_spell_proposal(frame) if 'ai_context' in frame['cast'] else frame['pending']
        choice = {'pending_spell_id': frame['completion_id'], 'spell_name': pending['spell_name'],
            'available': frame['ready']}
        if (not pending.get('is_aoe') and pending.get('target_ids')
                and pending['target_ids'] != [caster_id or pending.get('caster_id')]):
            choice['target_ids'] = list(pending['target_ids'])
        if pending.get('metamagic') == 'twinned':
            choice['target_selection_locked'] = True
        center = pending.get('aoe_center')
        if center is not None and is_sleep(frame['cast']['spell']):
            try:
                point = sphere_point(center, '睡眠术')
            except HTTPException:
                pass  # Older invalid aims can still be discarded through the existing completion flow.
            else:
                choice['area_selection'] = {'kind': 'sleep', 'origin_height': point['z'],
                    'spell_level': pending['spell_level']}
                if isinstance(center, dict):
                    center = f"{point['x']}_{point['y']}_{point['z']}"
        if isinstance(center, dict):
            center = area_cell_choice(center, pending.get('area_plan') or {})
        if isinstance(center, str) and pending.get('is_aoe'):
            choice['aoe_center'] = center
        if isinstance(pending.get('destination'), str):
            choice['destination'] = pending['destination']
        missiles, rays = pending.get('magic_missile_plan') or {}, pending.get('ray_sequence') or {}
        if missiles.get('version') == 2 and missiles.get('dart_target_ids'):
            choice['target_allocation'] = {'kind': 'missile', 'targets': list(missiles['dart_target_ids'])}
        elif rays.get('targets') and rays.get('targeting') != 'sequential':
            choice['target_allocation'] = {'kind': 'ray', 'targets': list(rays['targets'])}
        area = pending.get('area_plan') or {}
        shape = area.get('kind')
        if shape in DIRECTIONAL_AREAS and isinstance(direction := area.get('direction'), dict):
            choice['area_selection'] = {'kind': shape, 'direction': f"{direction['x']}_{direction['y']}",
                'include_origin': area['include_origin']}
            if shape == 'thunderwave':
                choice['area_selection']['face_offset_ft'] = area['face_offset_ft']
        if shape in {'ice_storm', 'confusion'} and 'aoe_center' in choice:
            start = area.get('requested_center') or area.get('center') or {}
            choice['area_selection'] = {'kind': shape, 'origin_height': start.get('z', 0)}
            if shape == 'confusion':
                choice['area_selection']['spell_level'] = pending['spell_level']
        if shape == 'slow' and 'aoe_center' in choice:
            choice['slow_selection'] = {'targets': list(area['creature_ids']), 'include_origin': area['include_origin']}
        choices.append(choice)
    return choices
