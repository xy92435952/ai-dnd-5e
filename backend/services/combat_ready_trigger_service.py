"""A human may ignore one Ready trigger while keeping the held action and reaction."""
from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4

from fastapi import HTTPException

from models import GameLog
from services.character_control_service import is_ai_controlled
from services.combat_action_rules_service import can_take_reaction
from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state, save_turn_state

PROMPT = 'pending_ready_trigger'
FRAME = 'ready_trigger_decision'
READY_LABELS = {'attack': '准备攻击', 'spell': '准备法术', 'move': '准备移动'}


class ReadyTriggerPending(Exception):
    def __init__(self, result):
        self.result = result
        super().__init__('Ready trigger choice')


def shield_ready_spell(ready):
    """Recognize the paid Ready spell families supported by enemy Shield."""
    from services.combat_ready_spell_targets_service import is_magic_missile_ready

    if ready.get('action_type') != 'spell' or ready.get('spell_target_id'):
        return False
    spell = (ready.get('single_cast_snapshot') or {}).get('spell') or {}
    if spell.get('name_en') == 'Fire Bolt':
        return spell.get('rules_version', '5e_2014') == '5e_2014'
    if ready.get('spell_identity') == {'version': 1, 'spell_id': '5e_2014:spell:scorching-ray'}:
        return ready.get('ray_targeting') in (None, 'planned', 'sequential')
    return (is_magic_missile_ready(ready) and ready.get('spell_identity') == {
        'version': 1, 'spell_id': '5e_2014:spell:magic-missile'})


def is_ordinary_ready_single_attack(spell_name, spell):
    """Use the combat roll rules for a reviewed single spell attack."""
    from services.combat_ray_spell_service import is_ray_spell
    from services.combat_spell_roll_service import spell_requires_attack_roll
    from services.spell_identity_service import identity_for_catalog_spell

    return bool(spell.get('casting_time') == 'action' and not spell.get('aoe')
        and spell.get('cantrip_scaling') != 'beams' and not is_ray_spell(spell)
        and spell_requires_attack_roll(spell_name, spell) and identity_for_catalog_spell(spell_name, spell))


def held_ordinary_ready_single_attack(ready):
    from services.combat_spell_reference_service import saved_spell_name
    from services.spell_service import spell_service

    if (ready.get('action_type') != 'spell' or ready.get('spell_target_id')
            or not ready.get('spell_identity') or not ready.get('ready_declaration_origin')):
        return False
    name = saved_spell_name(ready)
    return is_ordinary_ready_single_attack(name, spell_service.get(name) or {})


def held_ordinary_ready_area(ready):
    """Recognize an original paid area declaration without rebuilding its aim."""
    from services.combat_area_cast_service import require_area_cast
    from services.combat_burning_hands_target_service import validate_saved_area_aim
    from services.combat_spell_reference_service import execution_identity_fields

    if (ready.get('action_type') != 'spell' or ready.get('spell_target_id')
            or ready.get('area_spell_policy') != 1 or not ready.get('ready_declaration_origin')
            or ready.get('slot_already_consumed') is not True or not ready.get('spell_identity')):
        return False
    try:
        snapshot = require_area_cast(ready.get('area_cast_snapshot'))
        validate_saved_area_aim(ready, snapshot, ready.get('spell_level'))
    except HTTPException:
        return False
    identity = execution_identity_fields(ready.get('spell_name'), snapshot['spell']).get('spell_identity')
    return identity == ready['spell_identity']


def ordinary_ready_spell_parent(combat, ready, owner_id):
    from services.combat_movement_frame_service import movement_frame
    from services.ready_enemy_weapon_shield_service import matches_ready_movement

    if not ready.get('ready_declaration_origin') or ready.get('_movement_depth', 0):
        return False
    owner = ready.get('_movement_owner_id')
    order, index = combat.turn_order or [], combat.current_turn_index or 0
    if (owner != str(owner_id) or str(ready.get('target_id')) != owner or not 0 <= index < len(order)
            or str(order[index].get('character_id')) != owner or not order[index].get('is_enemy')):
        return False
    movement = (get_turn_state(combat, owner).get('ai_attack_continuation') or {}).get('movement') or {}
    request_id = movement.get('request_id')
    if not request_id or movement.get('completed'):
        return False
    frame = movement_frame(combat, owner, 0)
    if frame:
        return (frame.get('kind') is None and frame.get('phase') == 'ready'
                and frame.get('turn_token') == turn_token(combat)
                and frame.get('request', {}).get('request_id') == request_id)
    return matches_ready_movement(combat, owner, 0, ordinary=True)


def area_ready_spell(combat, ready):
    """Identify a supported Ready spell on a receipt-backed Thunderwave push."""
    from services.combat_area_push_continuation_service import is_area_weapon_parent
    from services.combat_movement_frame_service import movement_frame

    owner = ready.get('_movement_owner_id')
    if (not owner or str(ready.get('target_id')) != str(owner)
            or not (shield_ready_spell(ready) or held_ordinary_ready_area(ready))):
        return False
    parent = movement_frame(combat, owner, ready.get('_movement_depth', 0)) or {}
    return parent.get('phase') == 'ready' and is_area_weapon_parent(parent)


def pushing_ready_spell(combat, ready):
    """Identify the current entered square of a direct, paid Pushing Attack."""
    from services.combat_movement_frame_service import movement_frame

    owner = ready.get('_movement_owner_id')
    if (not owner or str(ready.get('target_id')) != str(owner) or ready.get('_movement_depth', 0)
            or not (shield_ready_spell(ready) or held_ordinary_ready_area(ready))):
        return False
    parent = movement_frame(combat, owner, 0) or {}
    source = parent.get('source') or {}
    pending = parent.get('pending') or {}
    progress = parent.get('progress') or {}
    maneuver = pending.get('maneuver') or {}
    point = (combat.entity_positions or {}).get(str(owner))
    order, index = combat.turn_order or [], combat.current_turn_index or 0
    return bool(parent.get('kind') == source.get('kind') == 'pushing'
        and parent.get('phase') == progress.get('phase') == 'ready' and parent.get('turn_token') == turn_token(combat)
        and point and parent.get('origin') == progress.get('position') == point
        and 0 <= index < len(order) and not order[index].get('is_enemy')
        and source.get('owner_id') == str(order[index].get('character_id')) == str(maneuver.get('source_id'))
        and source.get('pending_attack_id') and source['pending_attack_id'] == pending.get('pending_attack_id')
        and pending.get('target_is_enemy') and str(pending.get('target_id')) == str(owner)
        and pending.get('_pushing_maneuver_origin') and (pending.get('attack_origin') or {}).get('kind') is None
        and maneuver.get('name') == 'pushing' and (maneuver.get('save_result') or {}).get('success') is False)


def movement_ready_spell(combat, ready):
    from services.combat_acid_splash_service import held_ready_acid_splash
    from services.combat_area_enemy_hazard_ready_service import human_ready_wave_movement
    from services.combat_linked_pushing_ready_service import linked_pushing_ready_spell

    return (area_ready_spell(combat, ready) or pushing_ready_spell(combat, ready)
        or human_ready_wave_movement(combat, ready) is not None
        or maneuver_drag_ready_spell(combat, ready) or voluntary_drag_ready_spell(combat, ready)
        or shove_ready_spell(combat, ready) or linked_pushing_ready_spell(combat, ready)
        or (ordinary_ready_spell_parent(combat, ready, ready.get('target_id'))
            and (held_ordinary_ready_single_attack(ready) or held_ordinary_ready_area(ready)
                or held_ready_acid_splash(ready))))


def shove_ready_spell(combat, ready):
    """Recognize a held spell on the enemy actually moved by a direct shove."""
    from services.combat_movement_frame_service import movement_frame
    from services.combat_shove_ready_service import is_shove_ready_parent

    owner = ready.get('_movement_owner_id')
    if (not owner or owner != ready.get('target_id') or ready.get('_movement_depth', 0)
            or not (shield_ready_spell(ready) or held_ordinary_ready_area(ready))):
        return False
    frame = movement_frame(combat, owner, 0)
    return bool(frame and frame.get('phase') == 'ready' and is_shove_ready_parent(combat, frame)
        and any(str(row.get('character_id')) == owner and row.get('is_enemy') for row in combat.turn_order or []))


def maneuver_drag_ready_spell(combat, ready):
    """Verify the entered step and the original dragged target of an active maneuver."""
    from services.combat_movement_frame_service import movement_frame
    from services.combat_reaction_movement_service import is_active_maneuver_move

    owner = ready.get('_movement_owner_id')
    target = ready.get('target_id')
    if (not owner or not target or owner == target or ready.get('_movement_depth', 0)
            or not (shield_ready_spell(ready) or held_ordinary_ready_area(ready))):
        return False
    frame = movement_frame(combat, owner, 0) or {}
    source = frame.get('source') or {}
    triggers = frame.get('ready_triggers') or []
    index = frame.get('ready_trigger_index')
    cursor = frame.get('cursor')
    path = (frame.get('plan') or {}).get('path') or []
    if (frame.get('kind') != 'reaction' or frame.get('phase') != 'ready' or not is_active_maneuver_move(source)
            or frame.get('turn_token') != turn_token(combat) or type(index) is not int or not 0 < index < len(triggers)
            or type(cursor) is not int or not 0 <= cursor < len(path)
            or triggers != (frame.get('step') or {}).get('triggers')
            or (frame.get('result') or {}).get('path') != path[:cursor + 1]):
        return False
    carrier, dragged = triggers[0], triggers[index]
    positions = combat.entity_positions or {}
    return bool((source.get('request') or {}).get('character_id') == owner
        and (source.get('prompt') or {}).get('reactor_character_id') == owner
        and carrier.get('target_id') == owner and dragged.get('target_id') == target
        and carrier.get('to') and carrier['to'] != carrier.get('from')
        and dragged.get('to') and dragged['to'] != dragged.get('from')
        and frame.get('origin') == positions.get(owner) == carrier['to'] and positions.get(target) == dragged['to']
        and any(str(entry.get('character_id')) == str(target) and entry.get('is_enemy')
            for entry in combat.turn_order or []))


def voluntary_drag_ready_spell(combat, ready):
    """Verify a hostile passenger's actual entered step on a native voluntary move."""
    from services.combat_movement_frame_service import movement_frame

    owner = ready.get('_movement_owner_id')
    target = ready.get('target_id')
    if (not owner or not target or owner == target or ready.get('_movement_depth', 0)
            or not (shield_ready_spell(ready) or held_ordinary_ready_area(ready))):
        return False
    frame = movement_frame(combat, owner, 0) or {}
    request = frame.get('request') or {}
    token = turn_token(combat)
    triggers = frame.get('ready_triggers') or []
    index = frame.get('ready_trigger_index')
    order, turn_index = combat.turn_order or [], combat.current_turn_index or 0
    if (frame.get('kind') is not None or frame.get('voluntary_drag_move') is not True
            or frame.get('phase') != 'ready' or frame.get('turn_token') != token
            or not request.get('request_id') or request.get('entity_id') != owner
            or request.get('combat_id') not in {None, str(combat.id)}
            or request.get('expected_turn_token') not in {None, token} or request.get('jump_mode')
            or type(index) is not int or not 0 < index < len(triggers)
            or not 0 <= turn_index < len(order) or order[turn_index].get('is_enemy')
            or str(order[turn_index].get('character_id')) != owner
            or not any(str(entry.get('character_id')) == target and entry.get('is_enemy') for entry in order)):
        return False
    carrier, passenger = triggers[0], triggers[index]
    positions = combat.entity_positions or {}
    drag = frame.get('grapple_drag') or {}
    return bool(carrier.get('target_id') == owner and passenger.get('target_id') == target
        and carrier.get('from') == frame.get('movement_start') and carrier.get('to')
        and carrier['to'] != carrier.get('from') and passenger.get('to') != passenger.get('from')
        and frame.get('origin') == positions.get(owner) == carrier['to']
        and passenger.get('to') and positions.get(target) == passenger['to']
        and drag.get('applied') and drag.get('actor_id') == owner
        and any(entry.get('target_id') == target and entry.get('applied') and not entry.get('rescue')
            and entry.get('from') == passenger.get('from') and entry.get('to') == passenger['to']
            for entry in drag.get('targets') or []))


def clear_ready_trigger(combat, actor_id):
    state = get_turn_state(combat, actor_id)
    state.pop(FRAME, None)
    state.pop(PROMPT, None)
    save_turn_state(combat, actor_id, state)


async def ready_attack_before_roll(db, session, combat, actor, target, ready, old_pos):
    """Runs after weapon validation, before Protection, spending or either roll."""
    await offer_ready_trigger(session, combat, actor, target, ready, old_pos)
    from services.combat_movement_protection_service import ready_character_protection
    return await ready_character_protection(db, session, combat, actor, target,
        movement_owner_id=ready['_movement_owner_id'])


async def ready_action_before_release(db, session, combat, actor, moving_id, ready, old_pos):
    from models import Character
    target = await db.get(Character, moving_id)
    target = SimpleNamespace(id=moving_id, name=target.name if target else ready.get('target_name') or moving_id,
        is_enemy=target is None)
    from services.combat_ready_spell_targets_service import is_slow_ready, is_twinned_ready, release_target_prompt
    selection = await release_target_prompt(db, session, combat, actor, ready)
    if ((is_slow_ready(ready) or is_twinned_ready(ready))
            and len(selection['candidates']) < selection['min_targets']):
        raise ReadyTriggerPending(None)
    await offer_ready_trigger(session, combat, actor, target, ready, old_pos, release_targets=selection)


async def offer_ready_trigger(session, combat, actor, target, ready, old_pos, *, release_targets=None):
    action_type = ready.get('action_type', 'attack')
    reaction_type = f'ready_{action_type}'
    label = READY_LABELS[action_type]
    stage = 'before_attack' if action_type == 'attack' else 'before_ready_action'
    state = get_turn_state(combat, actor.id)
    frame = deepcopy(state.get(FRAME) or {})
    context = {'turn_token': turn_token(combat), 'ready': deepcopy(ready),
        'actor_position': deepcopy((combat.entity_positions or {}).get(str(actor.id))),
        'target_position': deepcopy((combat.entity_positions or {}).get(str(target.id))),
        'old_position': deepcopy(old_pos)}
    if frame and frame['context'] != context:
        if state.get(PROMPT):
            raise HTTPException(409, '准备动作的触发位置或条件已经改变，请刷新。')
        clear_ready_trigger(combat, actor.id)
        frame = {}
    if frame.get('decision') == 'decline':
        result = None
        if not frame.get('reported'):
            frame['reported'] = True
            state = get_turn_state(combat, actor.id)
            state[FRAME] = frame
            save_turn_state(combat, actor.id, state)
            result = {'type': 'ready_action', 'action_type': action_type, 'applied': False,
                'actor_id': str(actor.id), 'actor_name': actor.name, 'target_id': str(target.id),
                'target_name': target.name, 'reason': 'declined_trigger', 'reaction_used': False,
                'narration': f'{actor.name}放弃这次{label}机会，保留准备动作与反应。'}
        raise ReadyTriggerPending(result)
    if frame.get('decision') != reaction_type and not is_ai_controlled(session, actor):
        prompt = state.get(PROMPT)
        if not prompt:
            identity = f'ready-trigger:{uuid4()}'
            prompt = {'pending_reaction_id': identity, 'combat_id': str(combat.id),
                'reactor_character_id': str(actor.id), 'reactor_name': actor.name,
                'target_id': str(target.id), 'target_name': target.name,
                'movement_owner_id': ready['_movement_owner_id'], 'trigger': f'readied_{action_type}',
                'resolution_stage': stage, 'can_react': True,
                'context': f"{target.name}的{'返场' if ready.get('_return_event_id') else '移动'}满足准备条件。发动{label}，或保留反应等待下一次机会？",
                'options': [{'type': reaction_type, 'label': f'发动{label}', 'character_id': str(actor.id),
                    'target_id': str(target.id), 'cost': {
                        'attack': '消耗反应；按已准备的攻击方式结算',
                        'spell': '消耗反应；释放已保留的法术能量，不重复扣法术位',
                        'move': '消耗反应；沿已准备的路线移动，途中仍可能触发借机攻击',
                    }[action_type]}]}
            if ready.get('spell_target_id'):
                prompt['context'] += f"释放将攻击物体{ready.get('spell_target_name') or '原目标'}。"
            if action_type == 'attack':
                from services.combat_reaction_attack_maneuver_service import project_launch_options
                prompt['default_attack_maneuver'] = ready.get('attack_maneuver')
                project_launch_options(actor, combat, prompt)
            if action_type == 'spell':
                prompt['context'] += f"已保留{ready['spell_name']}；忽略后仍须维持专注。"
                if release_targets:
                    prompt['release_targets'] = release_targets
            state[PROMPT] = prompt
            state[FRAME] = {'context': context, 'pending_reaction_id': identity}
            save_turn_state(combat, actor.id, state)
        raise ReadyTriggerPending({'type': 'ready_action', 'action_type': action_type, 'applied': False,
            'actor_id': str(actor.id), 'actor_name': actor.name, 'target_id': str(target.id),
            'target_name': target.name, 'target_is_enemy': target.is_enemy,
            # Existing movement parents discard this pre-execution placeholder on resume.
            'resolution': stage, 'awaiting_attack': True, 'reaction_prompt': deepcopy(prompt),
            'narration': f'{actor.name}的{label}条件满足，等待选择；尚未消耗反应或执行。'})
    if frame.get('spell_target_ids'):
        ready['_release_target_ids'] = list(frame['spell_target_ids'])


async def resolve_ready_trigger(db, *, session, combat, character, req):
    from services.combat_movement_frame_service import movement_frame
    from services.combat_command_service import remember_combat_response
    from services.combat_reaction_command_service import reaction_command_payload
    from services.combat_move_continuation_service import public_move_state
    state = get_turn_state(combat, character.id)
    prompt, frame = state.get(PROMPT) or {}, deepcopy(state.get(FRAME) or {})
    context = frame.get('context') or {}
    ready = context.get('ready') or {}
    action_type = ready.get('action_type', 'attack')
    reaction_type = f'ready_{action_type}'
    parent = movement_frame(combat, ready.get('_movement_owner_id'), ready.get('_movement_depth', 0))
    arrival = bool(parent and parent.get('kind') == 'banishment_return'
        and parent.get('return_event_id') == ready.get('_return_event_id'))
    positions_match = (context.get('actor_position') == (combat.entity_positions or {}).get(str(character.id))
        and context.get('target_position') == (combat.entity_positions or {}).get(str(ready.get('target_id'))))
    if (prompt.get('pending_reaction_id') != req.pending_reaction_id or not prompt
            or frame.get('pending_reaction_id') != req.pending_reaction_id
            or req.combat_id != str(combat.id) or req.pending_spell_id
            or action_type not in READY_LABELS or req.reaction_type not in {reaction_type, 'decline'}
            or req.target_id not in {None, ready.get('target_id')}
            or context.get('turn_token') != turn_token(combat)
            or (not positions_match and not (arrival and req.reaction_type == 'decline'))
            or (ready.get('_return_event_id') and not arrival) or not parent):
        raise HTTPException(409, '这次准备动作机会已经改变，请刷新。')
    from services.combat_ready_spell_concentration_service import ready_spell_concentration_matches
    from services.combat_ready_spell_targets_service import ready_twinned_hold_matches
    held = {key: value for key, value in ready.items() if not key.startswith('_')}
    available = (positions_match and can_take_reaction(character) and not state.get('reaction_used')
        and state.get('ready_action') == held
        and (action_type != 'spell' or ready_spell_concentration_matches(ready, character.concentration))
        and ready_twinned_hold_matches(character, ready))
    accepted = req.reaction_type == reaction_type
    if accepted and not available:
        raise HTTPException(409, '当前无法发动准备动作，可以放弃这次机会。')
    key, payload = f'reaction:{req.pending_reaction_id}', reaction_command_payload(req)
    if action_type == 'move':
        from services.combat_ai_move_continuation_service import recover_legacy_ready_move

        await recover_legacy_ready_move(db, session, combat, ready['_movement_owner_id'], parent, prompt)
    if accepted:
        if action_type == 'move':
            from services.enemy_ready_drag_feather_fall_service import capture_ready_move_parent

            origin = capture_ready_move_parent(session, combat, character, ready, req, parent,
                release={'key': key, 'actor_id': str(character.id), 'payload': payload})
            if origin:
                frame['ready_move_origin'] = origin
        if action_type == 'spell':
            from services.combat_ready_spell_targets_service import is_twinned_ready, validate_release_targets
            if is_twinned_ready(ready):
                offered = {row['id'] for row in (prompt.get('release_targets') or {}).get('candidates', [])}
                if any(identity not in offered for identity in req.ready_spell_target_ids or ()):
                    raise HTTPException(409, '请选择原提示中可触及的目标。')
            frame['spell_target_ids'] = await validate_release_targets(db, session, combat, character,
                ready, req.ready_spell_target_ids)
            if movement_ready_spell(combat, ready):
                frame['release_origin'] = {'key': key, 'actor_id': str(character.id), 'payload': payload}
        from services.combat_reaction_attack_maneuver_service import validate_launch_maneuver
        validate_launch_maneuver(character, combat, ready['target_id'], req.attack_maneuver,
            is_ranged=bool(ready.get('is_ranged')))
        if action_type == 'attack':
            from services.combat_reaction_attack_maneuver_service import launch_options
            from services.combat_ready_precision_service import ready_maneuver_choice
            selected = req.attack_maneuver
            if selected is None:
                selected, _ = ready_maneuver_choice(character, combat, ready)
            options = launch_options(character, combat, reaction_type='ready_attack',
                target_id=ready['target_id'], is_ranged=bool(ready.get('is_ranged')))
            if (selected or 'none') not in {option['attack_maneuver'] for option in options}:
                raise HTTPException(409, '该攻击方式当前无法触及目标，请选择可用战技或忽略这次机会。')
    frame['decision'] = req.reaction_type
    frame['attack_maneuver'] = req.attack_maneuver
    state[FRAME] = frame
    if not available:
        state.pop(FRAME)  # An expired declaration must not leave a private decision behind.
    state.pop(PROMPT)
    save_turn_state(combat, character.id, state)
    narration = (f'{character.name}决定发动{READY_LABELS[action_type]}。' if accepted
        else f'{character.name}放弃这次机会，保留反应。')
    effect = {'type': 'ready_trigger', 'accepted': accepted,
        'target_id': ready['target_id'], 'attack_maneuver': req.attack_maneuver}
    result = {'action': 'reaction', 'actor_id': str(character.id), 'reaction_type': req.reaction_type,
        'pending_reaction_id': req.pending_reaction_id, 'reaction_resolved': True,
        'narration': narration, 'dice_result': effect, 'reaction_effect': effect,
        'turn_state': public_move_state(state)}
    db.add(GameLog(session_id=session.id, role='player', log_type='combat', content=narration, dice_result=effect))
    remember_combat_response(session, key=key, combat_id=str(combat.id), actor_id=str(character.id),
        payload=payload, response=result)
    return result  # The movement parent owns continuation, receipts and the atomic commit.
