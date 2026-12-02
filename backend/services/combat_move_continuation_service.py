"""Durable normal movement interrupted by an incoming opportunity attack.

Normal and reaction movement share saved child defenses. Nested Ready movement
retains each parent frame until its own route has finished.
"""
from copy import deepcopy
from contextlib import nullcontext
from services.state_revision_service import COMBAT_BATCH_KEY

from models import GameLog
from services.combat_incoming_attack_service import (
    capture_incoming_hit, offer_incoming_reaction, settle_incoming_hit,
)
from services.combat_turn_state_service import get_turn_state, save_turn_state

from services.combat_movement_frame_service import (
    PENDING_MOVE, movement_frame, save_movement_frame, take_movement_frame,
)


async def resolve_movement_hit(db, session, combat, character, *, attacker, result,
                               damage_components, movement_stop=None, is_ranged=False, source='opportunity',
                               deferred_hit_effects=None, movement_owner_id=None, pending_metadata=None):
    movement_owner_id = str(movement_owner_id or character.id)
    if not result.attack_roll['hit']:
        from services.combat_riposte_service import offer_riposte
        prompt = await offer_riposte(db, session, combat, character, attacker_id=attacker['id'],
            attacker_name=attacker['name'], attack=result.attack_roll, is_ranged=is_ranged,
            movement_owner_id=movement_owner_id)
        label = '借机攻击' if source == 'opportunity' else '准备攻击'
        narration = f"{attacker['name']} 的{label}未命中 {character.name}。" + ('等待反击选择。' if prompt else '')
        payload = {**result.to_dict(), 'actor_id': str(attacker['id']),
            'damage': 0, 'raw_damage': 0, 'awaiting_damage': False, 'narration': narration}
        return {'attacker': attacker['name'], 'target': character.name, 'result': payload, 'reaction_prompt': prompt,
            'log': GameLog(session_id=session.id, role='system', content=narration, log_type='combat',
                dice_result={'opportunity': source == 'opportunity', 'attack': deepcopy(result.attack_roll), **payload})}
    pending = capture_incoming_hit(character, attacker_id=attacker['id'],
        attacker_name=attacker['name'], attack_roll=result.attack_roll, damage=result.damage,
        damage_type=result.damage_type or damage_components[0]['damage_type'],
        damage_components=damage_components, is_ranged=is_ranged)
    pending['movement_owner_id'] = movement_owner_id
    pending.update(deepcopy(pending_metadata or {}))
    if deferred_hit_effects:
        pending['deferred_hit_effects'] = deepcopy(deferred_hit_effects)
        pending['hit_confirmed'] = bool(deferred_hit_effects.get('hit_confirmed'))
    prompt = await offer_incoming_reaction(db, session, combat, character, pending)
    settled = None
    if not prompt:
        settled = await settle_incoming_hit(db, session, combat, character, pending)
        prompt = settled['reaction_prompt']
    payload = result.to_dict()
    payload['actor_id'] = str(attacker['id'])
    payload.update(damage=settled['damage'] if settled else 0,
        awaiting_damage=settled is None, raw_damage=result.damage)
    if movement_stop:
        payload['movement_stop' if settled else 'pending_movement_stop'] = movement_stop
    if settled:
        payload['incoming_attack'] = {key: value for key, value in settled.items() if key != 'reaction_prompt'}
    label = {'opportunity': '借机攻击', 'sweeping': '横扫攻击'}.get(source, '准备攻击')
    narration = (f"⚔️ {label}！{attacker['name']} 对 {character.name} 命中，等待防御反应。"
                 if not settled else f"⚔️ {label}！{attacker['name']} 对 {character.name} 造成 {settled['damage']} 点伤害。")
    payload['narration'] = narration
    return {'attacker': attacker['name'], 'target': character.name, 'result': payload,
        'reaction_prompt': prompt, 'log': GameLog(session_id=session.id, role='system',
            content=narration, log_type='combat', dice_result={'opportunity': source == 'opportunity', 'attack': deepcopy(result.attack_roll), **payload})}


def save_paused_move(combat, req, *, turn_state, stand_result, evasive, opp_results,
                     movement_cost, movement_cost_breakdown, grapple_drag, phase='opportunity',
                     movement_start=None, moved_distance=0, movement_stop=None, ready_action_results=None,
                     ready_trigger_index=0, ready_triggers=None, hazard_targets=None, hazard_results=None,
                     fall_group=None):
    # Never persist ORM logs or an old copy of the actor's reaction/resources.
    from services.combat_death_save_service import turn_token
    frame = {'request': req.model_dump(), 'stand': {'stood_up': stand_result.stood_up,
        'movement_cost': stand_result.movement_cost},
        'origin': deepcopy(combat.entity_positions[req.entity_id]), 'turn_token': turn_token(combat),
        'phase': phase, 'movement_start': deepcopy(movement_start), 'moved_distance': moved_distance,
        'movement_stop': deepcopy(movement_stop), 'ready_actions': deepcopy(ready_action_results or []),
        'ready_trigger_index': ready_trigger_index, 'ready_triggers': deepcopy(ready_triggers),
        'hazard_targets': deepcopy(hazard_targets), 'hazard_results': deepcopy(hazard_results or {}),
        'evasive': deepcopy(evasive), 'opportunities': [
            {key: deepcopy(value) for key, value in entry.items() if key not in {'log', 'reaction_prompt'}}
            for entry in opp_results], 'movement_cost': movement_cost,
        'movement_cost_breakdown': deepcopy(movement_cost_breakdown), 'grapple_drag': deepcopy(grapple_drag)}
    if fall_group is not None:
        from services.combat_fall_move_service import GROUP
        frame[GROUP] = deepcopy(fall_group)
    state = {**turn_state, **get_turn_state(combat, req.entity_id)}
    save_turn_state(combat, req.entity_id, state)
    return save_movement_frame(combat, req.entity_id, frame)


def record_settled_movement_hit(combat, actor_id, settled, *, refresh=False):
    state = get_turn_state(combat, actor_id)
    frame = deepcopy(state.get(PENDING_MOVE))
    if not frame or not settled:
        return
    ready = frame.get('phase') == 'ready'
    result = frame['ready_actions'][-1] if ready else frame['opportunities'][-1]['result']
    if not result.get('awaiting_damage') and not refresh:
        return
    result.update(awaiting_damage=False, damage=settled['damage'], incoming_attack=deepcopy(settled))
    if settled.get('maneuver_effect'):
        result['maneuver_effect'] = deepcopy(settled['maneuver_effect'])
    result.pop('reaction_prompt', None)
    stop = result.pop('pending_movement_stop', None)
    if stop and not settled.get('hit_blocked'):
        result['movement_stop'] = stop
    if attack := settled.get('attack_result'):
        result['attack_result'] = {**result['attack_result'], **attack}
    if settled.get('hit_blocked'):
        result['attack_result'] = {**result['attack_result'], 'hit': False, 'blocked_by_reaction': True}
    result['narration'] = f"{'准备' if ready else '借机'}攻击结算：承受 {settled['damage']} 点伤害。"
    if settled.get('cancelled'):
        result.update(cancelled=True, narration='攻击者或目标已离场，本次攻击取消。')
        result['attack_result'].pop('blocked_by_reaction', None)
        result['attack_result']['cancelled'] = True
    if ready:
        result.update(target_new_hp=settled['target_state']['hp_current'], target_state=deepcopy(settled['target_state']))
        source_state = get_turn_state(combat, result['actor_id'])
        source_state['ready_action_resolved'] = {**source_state.get('ready_action_resolved', {}),
            'damage': settled['damage'], 'hit': not settled.get('hit_blocked'), 'awaiting_damage': False}
        save_turn_state(combat, result['actor_id'], source_state)
        result['turn_state'] = public_move_state(source_state)
    state[PENDING_MOVE] = frame
    save_turn_state(combat, actor_id, state)


def public_move_state(state):
    from services.combat_active_miss_service import public_miss_state
    state = public_miss_state(state)
    state.pop('_slow_delayed_spell', None)
    state.pop('_dodge_ready_event', None)
    pending_hazard = state.get('pending_attack_reaction') or {}
    if pending_hazard.get('trigger') == 'hazard_absorb' and pending_hazard.get('hazard_absorb'):
        # The move response carries the separately projected reaction_prompt.
        # A fresh snapshot may already contain the correct public turn-state prompt.
        state = {key: value for key, value in state.items() if key != 'pending_attack_reaction'}
    if isinstance(state.get('pending_attack'), dict):
        state = {**state, 'pending_attack': {key: value for key, value in state['pending_attack'].items()
            if key != '_sustained_damage_context'}}
    if state.get('pending_spell'):
        pending = dict(state['pending_spell'])
        pending.pop('hit_resolution', None)
        pending.pop('temporary_hp_resolution', None)
        pending.pop('temporary_hp_decision', None)
        pending.pop('pending_enemy_spell_shield', None)
        pending.pop('enemy_spell_shield_effects', None)
        from services.metamagic_service import ROLL_ORIGINS
        for origin in ROLL_ORIGINS.values():
            pending.pop(origin, None)
        for key in ('acid_sequence', 'acid_damage', 'acid_cast_state', 'acid_save_choices',
                    'area_sequence', 'area_damage', 'area_cast_state', 'area_save_choices', 'area_roll_origin',
                    'area_absorb_roll_origin', 'area_absorb_origins', 'acid_absorb_roll_origin', 'acid_absorb_origins'):
            pending.pop(key, None)
        state = {**state, 'pending_spell': pending}
    if (state.get('pending_spell') or {}).get('ray_sequence'):
        pending = dict(state['pending_spell'])
        sequence = pending.pop('ray_sequence')
        pending.pop('hit_resolution', None)
        pending.pop('ray_damage', None)
        pending.pop('ray_cast_state', None)
        pending['ray_targets'] = list(sequence['targets'])
        pending['ray_index'] = sequence['index'] + 1
        state = {**state, 'pending_spell': pending}
    return {key: value for key, value in state.items() if key not in {
        PENDING_MOVE, 'pending_temporary_hp_resolution', 'pending_ready_cast', 'pending_defense_cast', 'ai_attack_continuation', 'ai_spell_continuation', 'ai_spell_return_prefix', '_ai_incoming_return', '_movement_return_after', 'ai_action_in_progress', 'ai_continue_turn', 'ai_start_token', 'pending_movement_attack', 'pending_commanders_resolution', 'pending_legendary_resolution',
        'pending_riposte_resolution', 'pending_active_hit', 'pending_spell_hit', 'pending_ready_spell_hit', 'pending_active_damage', 'pending_active_aftermath',
        'pending_opportunity_control_save'}}


def movement_owner_for_prompt(pending):
    return (pending.get('movement_owner_id') or
        (pending.get('continuation') or {}).get('movement_owner_id') or
        ((pending.get('continuation') or {}).get('pending_hit') or {}).get('movement_owner_id'))


async def refresh_ordinary_move_counter_receipts(db, session, combat, window, prompt, owner_id):
    """Advance a nested counter window without bypassing an owned AI turn receipt."""
    from api.combat.schemas import MoveRequest
    from fastapi import HTTPException
    from services.combat_ai_move_continuation_service import (
        ai_move_fall_receipt_key, remember_ai_move_fall_progress, require_ai_move_fall_parent,
    )
    from services.combat_command_service import combat_receipt
    from services.hazard_absorb_counterspell_service import refresh_waiting_receipts

    frame = movement_frame(combat, owner_id, 0)
    parent = require_ai_move_fall_parent(session, combat, owner_id, frame) if frame else None
    if parent:
        previous = parent.response.get('reaction_prompt') or {}
        if previous.get('instant_spell_id') != window.pending_spell_id:
            raise HTTPException(409, '原AI移动的防御反制窗口已改变，请刷新。')
    key = ai_move_fall_receipt_key(window.combat_id, window.turn_token) if parent else None
    refresh_waiting_receipts(session, window, prompt, exclude_receipt_key=key)
    if parent:
        request = MoveRequest(**frame['request'])
        moved = combat_receipt(session, f'move:{request.request_id}').response
        await remember_ai_move_fall_progress(db, session, combat, owner_id, request, moved)


def movement_waiting_prompt(states, owner_id, *, combat=None):
    """Only saved children of this move can hold up or resume its execution."""
    ordered = [owner_id, *(actor_id for actor_id in states if actor_id != owner_id)]
    for actor_id in ordered:
        state = states.get(actor_id) or {}
        for key in ('pending_spell_reaction', 'pending_temporary_hp_choice', 'pending_weapon_dice', 'pending_ready_trigger', 'pending_opportunity_trigger', 'pending_movement_maneuver', 'pending_maneuver_move', 'pending_protection', 'pending_bardic_spell_save_reaction', 'pending_indomitable', 'pending_maneuver_save', 'pending_reaction_save', 'pending_riposte', 'pending_attack_reaction'):
            pending = state.get(key) or {}
            owner = movement_owner_for_prompt(pending)
            if combat is not None and owner is not None and owner != owner_id:
                child = movement_frame(combat, owner)
                while child:
                    source = child.get('source') or {}
                    if source.get('kind') in {'ready', 'movement_hit'}:
                        next_owner, next_depth = source['parent_owner_id'], source['parent_depth']
                    elif (source.get('kind') == 'area_push' and source.get('family') in {'area_ready', 'area_ready_ai'}
                            and (pending.get('enemy_hazard_absorb_counterspell')
                                or pending.get('area_push_feather_fall_counterspell')) and child.get('phase') == 'hazard'
                            and pending.get('instant_spell_id') == (child.get('prompt') or {}).get('instant_spell_id')):
                        ready = child['cast_state']['origin']['ready_action']
                        next_owner, next_depth = ready.get('_movement_owner_id'), ready.get('_movement_depth', 0)
                    else:
                        break
                    if not next_owner or next_depth >= child.get('depth', 0):
                        break
                    owner = next_owner
                    if owner == owner_id:
                        break
                    child = movement_frame(combat, owner, next_depth)
            if owner != owner_id and not (actor_id == owner_id and owner is None):
                continue
            if pending and (key == 'pending_indomitable' or pending.get('can_react') or
                    pending.get('resolution_stage') == 'before_damage'):
                return pending
    return None


def ready_enemy_spell_movement_child(combat, owner_id, frame, prompt):
    """Find the active Ready spell on an enemy move or a voluntary drag."""
    from services.combat_acid_splash_service import held_ready_acid_splash
    from services.combat_death_save_service import turn_token
    from services.combat_ray_spell_service import is_focused_ray_target, is_ray_spell, is_selected_ready_ray
    from services.combat_ready_spell_hit_service import ENEMY_SHIELD_SOURCE, FRAME
    from services.combat_ready_spell_targets_service import is_magic_missile_ready
    from services.combat_ready_trigger_service import held_ordinary_ready_area, ordinary_ready_spell_parent, voluntary_drag_ready_spell
    from services.enemy_spell_shield_counterspell_service import ABSORB_EFFECTS, EFFECTS
    from services.ready_enemy_spell_shield_counterspell_service import FLAG

    moves = frame.get('ready_actions') or []
    prompt_owner = movement_owner_for_prompt(prompt)
    if (frame.get('kind') is not None or frame.get('phase') != 'ready' or not moves
            or not moves[-1].get('awaiting_damage') or prompt.get(FLAG)
            or not prompt.get('pending_reaction_id') or prompt_owner not in {None, owner_id}):
        return None
    caster_id = moves[-1]['actor_id']
    spell = get_turn_state(combat, caster_id).get(FRAME) or {}
    ready = spell.get('ready_action') or {}
    pending = (spell.get('context') or {}).get('pending') or {}
    dragged = frame.get('voluntary_drag_move') and voluntary_drag_ready_spell(combat, ready)
    target_id = ready.get('target_id')
    if (spell.get('combat_id') != str(combat.id) or spell.get('turn_token') != turn_token(combat)
            or spell.get('pending_reaction_id') != prompt['pending_reaction_id']
            or ready.get('_movement_owner_id') != owner_id or not (dragged or target_id == owner_id)):
        return None
    reactor_id = prompt.get('reactor_character_id')
    if not reactor_id and prompt.get('ready_spell_hit_owner_id') == caster_id:
        reactor_id = prompt.get('target_id')
    if (pending.get('area_plan') and spell.get('target_id') == reactor_id
            and held_ordinary_ready_area(ready)
            and (dragged or ordinary_ready_spell_parent(combat, ready, owner_id))):
        return spell
    if (pending.get('acid_sequence') and spell.get('target_id') == reactor_id and held_ready_acid_splash(ready)
            and ordinary_ready_spell_parent(combat, ready, owner_id)):
        return spell
    rules = spell.get('spell') or {}
    ray = is_ray_spell(rules) and rules.get('rules_version', '5e_2014') == '5e_2014'
    focused_ray = (ray and ready.get('ray_targeting') in {None, 'planned'} and is_focused_ray_target(pending, target_id))
    selected_ray = False
    if ray and ready.get('ray_targeting') == 'sequential' and ready.get('ready_declaration_origin'):
        order = combat.turn_order or []
        current_turn = combat.current_turn_index or 0
        current = order[current_turn] if 0 <= current_turn < len(order) else {}
        sequence = pending.get('ray_sequence') or {}
        index = sequence.get('index')
        targets = sequence.get('targets') or []
        if ((dragged or current.get('is_enemy')) and str(current.get('character_id')) == owner_id
                and sequence.get('targeting') == 'sequential' and type(index) is int and 0 < index < len(targets)):
            if (prompt.get('trigger') == 'ray_target_choice' and prompt.get('reactor_character_id') == caster_id
                    and (prompt.get('ray_progress') or {}).get('current') == index + 1
                    and index > sequence.get('selected_index', 0)):
                return spell
            selected_ray = is_selected_ready_ray(pending, targets[index])
    missile = is_magic_missile_ready(ready) and pending.get('missile_sequence')
    if (missile or focused_ray or selected_ray) and any(effect.get('source') == ENEMY_SHIELD_SOURCE
            for key in (EFFECTS, ABSORB_EFFECTS) for effect in pending.get(key, [])):
        return spell
    return None


def require_ready_spell_move_receipts(session, combat, owner_id, frame, spell):
    from services.ready_enemy_spell_shield_counterspell_service import require_ready_spell_origin
    from services.ready_weapon_shield_counterspell_service import _require_movement_receipts

    ready = spell['ready_action']
    target_id = ready['target_id'] if frame.get('voluntary_drag_move') else owner_id
    require_ready_spell_origin(session, combat, ready, target_id, required=True)
    _require_movement_receipts(session, str(combat.id),
        [*frame.get('child_receipts', []), *frame.get('protection_receipts', []),
            *frame.get('bound_parent_receipts', [])])


def bind_voluntary_drag_shield_after_choices(session, combat, prompt, choices):
    from fastapi import HTTPException
    from services.ready_enemy_spell_shield_counterspell_service import FLAG, bind_movement

    if not (prompt or {}).get(FLAG) or not prompt.get('voluntary_drag_pending'):
        return
    owner_id = prompt['movement_owner_id']
    frame = movement_frame(combat, owner_id, 0)
    if not frame or frame.get('kind') is not None or not frame.get('voluntary_drag_move'):
        raise HTTPException(409, '护盾术的原拖带移动已经改变，请刷新。')
    tracked = {origin['key']: origin for origin in frame.get('bound_parent_receipts', [])}
    for choice in choices:
        key = f"reaction:{choice['event_id']}"
        tracked[key] = {'key': key, 'actor_id': choice['actor_id'], 'payload': deepcopy(choice['payload'])}
    frame['bound_parent_receipts'] = list(tracked.values())
    save_movement_frame(combat, owner_id, frame)
    bind_movement(session, combat, prompt)


async def refresh_movement_hit_state(db, combat, owner_id, reactor_id, response):
    """Saved results follow completed child saves without replaying damage."""
    from models import Character
    from services.combat_temporary_hp_service import build_character_target_state
    state = get_turn_state(combat, owner_id)
    frame = deepcopy(state.get(PENDING_MOVE))
    if not frame or frame.get('phase') == 'hazard':
        return
    ready = frame.get('phase') == 'ready'
    entries = frame.get('ready_actions' if ready else 'opportunities') or []
    if not entries:
        return
    result = entries[-1] if ready else entries[-1]['result']
    if ready:
        result['turn_state'] = public_move_state(get_turn_state(combat, result['actor_id']))
    incoming = result.get('incoming_attack')
    if incoming:
        target = incoming['target_state']
        retaliation = target.get('retaliation')
        if retaliation and str(retaliation.get('target_id')) == str(reactor_id):
            reactor = await db.get(Character, reactor_id)
            retaliation.update(target_state=build_character_target_state(reactor), target_new_hp=reactor.hp_current)
            if response.get('concentration_check'):
                retaliation['concentration_check'] = deepcopy(response['concentration_check'])
        defender_id = result.get('target_id') or owner_id
        if str(defender_id) == str(reactor_id) and response.get('concentration_check'):
            incoming['concentration_check'] = deepcopy(response['concentration_check'])
        defender = await db.get(Character, defender_id)
        incoming['target_state'] = {**target, **build_character_target_state(defender)}
        result['target_state'] = deepcopy(incoming['target_state'])
        result['target_new_hp'] = defender.hp_current
    state[PENDING_MOVE] = frame
    save_turn_state(combat, owner_id, state)


def jump_contact_payload(jump, position, *, moved):
    """Distinguish entering a drop from reaching its ground."""
    if jump.get('landing_model') != 'authored_drop':
        return {**jump, 'landed': moved and position == jump['landing']}
    fall_from = (jump.get('fall_entry') or jump['landing']).get('z', 0)
    landed = moved and (position.get('z') or 0) < fall_from
    return {**jump, 'landed': landed, 'in_flight': False,
        **({'actual_landing': deepcopy(position)} if landed else {})}


async def pause_move(db, session, combat, req, *, entity_name, pending_prompt, enemy_inventory_before, **frame_args):
    from api.combat._shared import _build_combat_snapshot, _broadcast_combat
    from services.combat_enemy_weapon_service import enemy_inventory_snapshot
    from services.combat_evasive_service import stop_evasive
    from services.state_revision_service import commit_revisioned
    from schemas.ws_events import CombatUpdate
    state = save_paused_move(combat, req, **frame_args)
    from services.combat_opportunity_control_save_service import is_opportunity_control_prompt
    from services.combat_hazard_control_save_service import is_hazard_control_prompt
    after_damage = is_opportunity_control_prompt(pending_prompt) or is_hazard_control_prompt(pending_prompt)
    feather_counter = pending_prompt.get('move_feather_fall_counterspell')
    if pending_prompt.get('trigger') == 'fall_damage' or feather_counter:
        frame = movement_frame(combat, req.entity_id)
        frame['fall_wait'] = pending_prompt['instant_spell_id'] if feather_counter else pending_prompt['pending_reaction_id']
        save_movement_frame(combat, req.entity_id, frame)
    stop_evasive(req.entity_id)
    await commit_revisioned(db, session, session_changed=enemy_inventory_snapshot(session) != enemy_inventory_before, combat_changed=True)
    snapshot = await _build_combat_snapshot(db, session, combat, viewer_character_id=str(req.entity_id))
    await _broadcast_combat(session, combat, CombatUpdate(actor_id=req.entity_id, action='move', reaction_prompt=pending_prompt,
        **({'pending_movement': True, 'pending_after_damage': True, 'pending_save': True} if after_damage else {})), db=db)
    positions = dict(combat.entity_positions or {})
    current = positions[req.entity_id]
    evasive = frame_args.get('evasive')
    moved = frame_args.get('phase') in {'ready', 'hazard'}
    jump = (frame_args.get('movement_cost_breakdown') or {}).get('jump')
    enemy_hazard = pending_prompt.get('enemy_hazard_absorb_counterspell')
    hazard_wait = ('已进入当前格，等待羽落术反制' if feather_counter else
        '已进入当前格，等待吸收元素反制' if enemy_hazard else
        {'hazard_absorb': '已进入当前格，等待处理环境元素伤害',
            'fall_damage': '已经开始坠落，等待羽落术选择'}.get(
                pending_prompt.get('trigger'), '已进入当前格，等待环境豁免选择'))
    return {'entity_id': req.entity_id, 'x': current['x'], 'y': current['y'],
        'positions': positions, 'entity_positions': positions, 'combat': snapshot,
        'combat_revision': int(session.combat_revision or 0), 'session_revision': int(session.session_revision or 0),
        'pending_movement': True, 'reaction_prompt': pending_prompt,
        **({'pending_counterspell': True, 'pending_damage': True, 'pending_defense': True}
            if enemy_hazard or feather_counter else {'pending_damage': True} if pending_prompt.get('trigger') == 'fall_damage' else {}),
        **({'pending_after_damage': True} if after_damage else {}),
        'pending_save': after_damage or bool(state.get('pending_indomitable'))
            or pending_prompt.get('trigger') in {'failed_saving_throw', 'spell_save'},
        'turn_state': public_move_state(state), 'movement_used': state['movement_used'], 'movement_max': state['movement_max'],
        'narration': (f'{entity_name} 的移动暂停，等待反击选择。' if pending_prompt.get('trigger') == 'melee_attack_missed'
            else f"{entity_name} {hazard_wait if frame_args.get('phase') == 'hazard' else '已进入当前格，等待准备动作结算' if moved else '的移动等待反应结算，尚未离开当前格'}。"),
        'movement': {'type': 'movement', 'pending': True, 'from': frame_args.get('movement_start') or current,
            'to': current, 'attempted_to': {'x': req.to_x, 'y': req.to_y},
            **({'jump': jump_contact_payload(jump, current, moved=moved)} if jump else {}),
            **({'evasive_footwork': {**evasive, 'ended': False}} if evasive else {})},
        'opportunity_attacks': [{'attacker': entry['attacker'], 'target': entry['target'], **entry['result']}
            for entry in frame_args['opp_results']], 'ready_action_results': frame_args.get('ready_action_results') or [],
        'combat_over': False, 'outcome': None}


async def finish_movement_reaction(db, *, session_id, req, user_id, resolve_reaction, saved_defense_owner=None):
    """One transaction for the choice, resumed movement and both request receipts."""
    from sqlalchemy import select
    from models import Character, CombatState
    from api.deps import get_session_or_404, assert_session_access
    from api.combat._shared import _build_combat_snapshot, _broadcast_combat, _project_ai_control_prompts_for_user
    from api.combat.movement import _execute_combat_move
    from api.combat.schemas import MoveRequest
    from services.combat_command_service import combat_receipt, replay_for_current_operator, remember_combat_response
    from services.combat_evasive_service import move_command_payload
    from services.combat_reaction_command_service import (
        reaction_command_payload, project_pending_reactions, strip_nested_ready_prompts,
    )
    from services.combat_temporary_hp_service import build_character_target_state
    from services.state_revision_service import atomic_combat_batch, combat_revision_after_commit, commit_revisioned
    from schemas.ws_events import CombatUpdate
    from schemas.combat_responses import MoveResult

    session = await get_session_or_404(session_id, db)
    await assert_session_access(session, user_id, db)
    combat = await db.scalar(select(CombatState).where(CombatState.session_id == session_id))
    state = get_turn_state(combat, req.character_id) if combat else {}
    from services.ready_spell_defense_counterspell_service import owns_defense_request
    from services.movement_defense_counterspell_service import owns_defense_request as owns_weapon_defense
    from services.ready_weapon_shield_counterspell_service import (
        FLAG as READY_WEAPON_SHIELD, owns_defense_request as owns_ready_weapon_shield,
    )
    from services.ready_enemy_weapon_shield_service import (
        FLAG as ENEMY_READY_SHIELD, bind_movement as bind_enemy_ready_shield, pending_weapon_defense_damage,
        owns_request as owns_enemy_ready_shield, resuming_ready_movement,
    )
    from services.ready_enemy_spell_shield_counterspell_service import (
        FLAG as ENEMY_READY_SPELL_SHIELD, bind_movement as bind_enemy_ready_spell_shield,
        owns_request as owns_enemy_ready_spell_shield,
    )
    from services.combat_opportunity_trigger_service import AI_ORIGIN as OPPORTUNITY_AI_ORIGIN
    from services.movement_rebuke_counterspell_service import owns_request as owns_movement_rebuke
    from services.hazard_absorb_counterspell_service import owns_counter_request
    from services.move_feather_fall_counterspell_service import owns_counter_request as owns_fall_counter
    from services.reaction_move_feather_fall_counterspell_service import owns_counter_request as owns_reaction_fall_counter
    from services.area_push_feather_fall_counterspell_service import owns_counter_request as owns_area_fall_counter
    from services.linked_pushing_feather_fall_counterspell_service import owns_counter_request as owns_linked_fall_counter
    if saved_defense_owner is None and (owns_counter_request(session, state, req)
            or owns_linked_fall_counter(session, state, req)
            or owns_area_fall_counter(session, state, req)
            or owns_reaction_fall_counter(session, state, req)
            or owns_fall_counter(session, state, req)
            or await owns_defense_request(db, session, combat, state, req)
            or await owns_weapon_defense(db, session, combat, state, req)
            or await owns_ready_weapon_shield(db, session, combat, state, req)
            or owns_enemy_ready_shield(session, state, req)
            or owns_enemy_ready_spell_shield(session, state, req)
            or await owns_movement_rebuke(db, session, combat, state, req)):
        return await resolve_reaction(session_id, req, db, user_id)
    owner_id = saved_defense_owner or req.character_id
    riposte_origin = None
    protection_choice = False
    protection_trigger = None
    hazard_depth = None
    from services.combat_control_damage_choice_service import KIND as CONTROL_DAMAGE_SAVE
    ready_spell_prompt = {}
    control_save_choice = False
    for name in ('pending_temporary_hp_choice', 'pending_weapon_dice', 'pending_ready_trigger', 'pending_opportunity_trigger', 'pending_movement_maneuver', 'pending_maneuver_move', 'pending_protection', 'pending_bardic_spell_save_reaction', 'pending_indomitable', 'pending_maneuver_save', 'pending_reaction_save', 'pending_riposte', 'pending_attack_reaction'):
        pending = state.get(name) or {}
        if pending.get('pending_reaction_id') == req.pending_reaction_id:
            owner_id = movement_owner_for_prompt(pending) or owner_id
            control_save_choice = (pending.get('continuation') or {}).get('kind') == CONTROL_DAMAGE_SAVE
            if pending.get('trigger') == 'hazard_absorb' or any(pending.get(kind) for kind in (
                    'reaction_move_fall', 'area_push_fall', 'linked_pushing_fall')):
                hazard_depth = pending.get('movement_depth')
            if (pending.get('continuation') or {}).get('source') in {'reaction_move_fall', 'area_push_fall', 'linked_pushing_fall'}:
                hazard_depth = pending['continuation'].get('movement_depth')
            protection_choice = name == 'pending_protection'
            if protection_choice:
                protection_trigger = deepcopy(pending)
            riposte_origin = deepcopy(((pending.get('continuation') or {}).get('pending_hit') or {}).get('riposte_origin'))
            if protection_choice and pending.get('parent_kind') == 'riposte':
                riposte = get_turn_state(combat, pending['attacker_id']).get('pending_riposte_resolution') or {}
                if riposte:
                    riposte_origin = {'key': f'reaction:{riposte["request"]["pending_reaction_id"]}',
                        'actor_id': pending['attacker_id'], 'target_id': riposte['target_id'], 'payload': riposte['payload']}
            if name in {'pending_temporary_hp_choice', 'pending_indomitable', 'pending_attack_reaction'}:
                ready_spell_prompt = pending
    owner_state = get_turn_state(combat, owner_id) if combat else {}
    frame = deepcopy(owner_state.get(PENDING_MOVE))
    if not frame:
        return await resolve_reaction(session_id, req, db, user_id)
    key = f'reaction:{req.pending_reaction_id}'
    payload = reaction_command_payload(req)
    replay = None if saved_defense_owner is not None else await replay_for_current_operator(db, session, user_id, key, payload)
    if replay is not None:
        return await _project_ai_control_prompts_for_user(db, session, user_id, replay)
    from fastapi import HTTPException
    if hazard_depth is not None and frame.get('depth', 0) != hazard_depth:
        raise HTTPException(409, '环境反应所属的原移动层已改变，请刷新。')
    from services.combat_death_save_service import turn_token
    from services.combat_banishment_service import is_banished
    from services.combat_movement_actor_service import load_movement_actor
    owner_absent = is_banished(await load_movement_actor(db, session, owner_id))
    origin = (combat.entity_positions or {}).get(owner_id)
    arrival = frame.get('kind') == 'banishment_return'
    if frame['turn_token'] != turn_token(combat) or (not arrival and frame['origin'] != origin and not (owner_absent and origin is None)):
        raise HTTPException(409, '待恢复移动的位置或回合已经改变，请刷新。')
    triggers = frame.get('ready_triggers') or []
    if triggers and frame.get('phase') == 'ready' and not arrival:
        trigger = triggers[frame.get('ready_trigger_index', 0)]
        target_position = (combat.entity_positions or {}).get(trigger['target_id'])
        target_absent = is_banished(await load_movement_actor(db, session, trigger['target_id']))
        if trigger.get('displaced_to', trigger['to']) != target_position and not (target_absent and target_position is None):
            raise HTTPException(409, '待结算移动的受击者位置已经改变，请刷新。')

    from services.combat_confusion_opportunity_service import KIND as CONFUSION_OPPORTUNITY

    if frame.get('kind') == CONFUSION_OPPORTUNITY:
        from services.combat_confusion_opportunity_service import finish_confusion_movement_reaction
        return await finish_confusion_movement_reaction(db, session=session, combat=combat, frame=frame,
            owner_id=owner_id, req=req, user_id=user_id, resolve_reaction=resolve_reaction,
            saved_defense=saved_defense_owner is not None)
    if frame.get('kind') == 'shove':
        from services.combat_shove_ready_continuation_service import finish_shove_ready_child
        return await finish_shove_ready_child(db, session=session, combat=combat, frame=frame,
            owner_id=owner_id, req=req, user_id=user_id, resolve_reaction=resolve_reaction,
            saved_defense=saved_defense_owner is not None)
    if frame.get('kind') == 'area_push':
        from services.combat_area_push_continuation_service import finish_area_push_child
        return await finish_area_push_child(db, session=session, combat=combat, frame=frame,
            owner_id=owner_id, req=req, user_id=user_id, resolve_reaction=resolve_reaction,
            riposte_origin=riposte_origin, protection_trigger=protection_trigger)
    if frame.get('kind') == 'pushing' and (frame.get('source') or {}).get('kind') != 'movement_hit':
        from services.combat_pushing_move_continuation_service import finish_pushing_move_child
        return await finish_pushing_move_child(db, session=session, combat=combat, frame=frame,
            owner_id=owner_id, req=req, user_id=user_id, resolve_reaction=resolve_reaction,
            riposte_origin=riposte_origin, protection_trigger=protection_trigger)
    if frame.get('kind') in {'reaction', 'pushing', 'banishment_return'}:
        from services.combat_reaction_move_continuation_service import finish_reaction_move_child
        return await finish_reaction_move_child(db, session=session, combat=combat, frame=frame,
            owner_id=owner_id, req=req, user_id=user_id, resolve_reaction=resolve_reaction,
            riposte_origin=riposte_origin, protection_trigger=protection_trigger,
            saved_defense=saved_defense_owner is not None)

    from services.combat_ai_move_continuation_service import (
        ready_wave_fall_wait, remember_ai_move_fall_progress, require_ai_move_fall_parent,
    )
    if saved_defense_owner is None:
        require_ai_move_fall_parent(session, combat, owner_id, frame)
    previous_spell_wait = ready_enemy_spell_movement_child(combat, owner_id, frame, ready_spell_prompt)
    voluntary_drag = bool(frame.get('voluntary_drag_move'))
    with nullcontext() if db.sync_session.info.get(COMBAT_BATCH_KEY) else atomic_combat_batch(db):
        scope = (resuming_ready_movement(session, combat, owner_id, 0, ordinary=True)
            if voluntary_drag and previous_spell_wait else nullcontext())
        with scope:
            if previous_spell_wait:
                require_ready_spell_move_receipts(session, combat, owner_id, frame, previous_spell_wait)
            response = await resolve_reaction(session_id, req, db, user_id)
        protection_receipts = deepcopy([*frame.get('protection_receipts', []), *frame.get('child_receipts', [])])
        protection_receipts = list({origin['key']: origin for origin in protection_receipts}.values())
        protection_receipts.append({'key': key, 'actor_id': req.character_id, 'payload': payload})
        settled = (response.get('reaction_effect') or {}).get('incoming_attack')
        active_target = ((frame.get('ready_actions') or [{}])[-1].get('target_id')
            if frame.get('phase') == 'ready' else owner_id)
        if settled and str((settled.get('target_state') or {}).get('target_id')) == str(active_target):
            record_settled_movement_hit(combat, owner_id, settled)
        await refresh_movement_hit_state(db, combat, owner_id, req.character_id, response)
        from services.combat_movement_sweeping_service import resume_movement_sweeps
        await resume_movement_sweeps(db, session=session, combat=combat, owner_id=owner_id, settled=settled)
        from services.combat_movement_pushing_service import resume_movement_pushes
        await resume_movement_pushes(db, session=session, combat=combat, owner_id=owner_id)
        from services.combat_movement_maneuvering_service import resume_movement_maneuvering
        await resume_movement_maneuvering(db, session=session, combat=combat, owner_id=owner_id)
        state = get_turn_state(combat, owner_id)
        move_req = MoveRequest(**frame['request'])
        projected = await project_pending_reactions(db, combat)
        waiting = movement_waiting_prompt(projected, owner_id, combat=combat)
        if voluntary_drag and waiting:
            raw = movement_waiting_prompt(combat.turn_states or {}, owner_id, combat=combat) or {}
            if (raw.get('pending_reaction_id') == waiting.get('pending_reaction_id')
                    and (raw.get('voluntary_drag_pending') or raw.get('trigger') == 'ray_target_choice')):
                waiting = {**raw, **waiting}
        from services.combat_banishment_return_move_service import ordinary_return_due, begin_move_return
        if not waiting and ordinary_return_due(combat, move_req):
            from services.combat_ready_move_continuation_service import paused_normal_move
            frame = movement_frame(combat, owner_id, 0)
            frame['child_receipts'] = deepcopy(protection_receipts)
            save_movement_frame(combat, owner_id, frame)
            paused = paused_normal_move(session, combat, owner_id, frame, {'trigger': 'return_checkpoint'})
            moved = await begin_move_return(db, session, combat, owner_id, frame, paused)
        elif not waiting:
            from services.combat_linked_pushing_ready_service import resuming_linked_pushing_root

            frame = take_movement_frame(combat, owner_id, 0)
            with (
                resuming_ready_movement(session, combat, owner_id, frame.get('depth', 0), ordinary=True),
                resuming_linked_pushing_root(combat, owner_id, frame),
            ):
                moved = await _execute_combat_move(session_id, move_req, db, user_id, continuation=frame)
        else:
            receipt = combat_receipt(session, f'move:{move_req.request_id}') if move_req.request_id else None
            moved = deepcopy(receipt.response) if receipt else {
                'entity_id': owner_id, **(combat.entity_positions or {}).get(owner_id, {})}
            moved.update(pending_movement=True, pending_save=waiting.get('trigger') in {'failed_saving_throw', 'spell_save', 'reaction_saving_throw', 'maneuver_saving_throw', 'weapon_damage_dice'},
                reaction_prompt=waiting, turn_state=public_move_state(state))
            counter = bool(waiting.get('hazard_absorb_counterspell') or waiting.get('move_feather_fall_counterspell')
                or waiting.get('area_push_feather_fall_counterspell')
                or waiting.get('reaction_move_feather_fall_counterspell'))
            fall_waiting = waiting.get('trigger') == 'fall_damage'
            if waiting.get(READY_WEAPON_SHIELD) or waiting.get(ENEMY_READY_SHIELD) or waiting.get(ENEMY_READY_SPELL_SHIELD):
                moved.update(pending_counterspell=True, pending_damage=False, pending_defense=True)
            elif counter or moved.get('pending_counterspell') or fall_waiting or frame.get('fall_wait'):
                defending = counter or waiting.get('trigger') == 'hazard_absorb'
                moved.update(pending_counterspell=counter,
                    pending_damage=defending or fall_waiting, pending_defense=defending)
            if (fall_waiting or frame.get('fall_wait') or waiting.get('move_feather_fall_counterspell')
                    or waiting.get('area_push_feather_fall_counterspell')
                    or waiting.get('reaction_move_feather_fall_counterspell')):
                # An impact can already have changed positions while its
                # concentration choice keeps the original movement paused.
                positions = deepcopy(combat.entity_positions or {})
                moved.update(positions=positions, entity_positions=positions)
                if current := positions.get(owner_id):
                    moved.update(x=current['x'], y=current['y'])
                    if movement := moved.get('movement'):
                        movement.update(to=deepcopy(current), position=deepcopy(current))
                        jump = movement.get('jump') or {}
                        if jump.get('landing_model') == 'authored_drop':
                            movement['jump'] = jump_contact_payload(jump, current, moved=True)
                        moved.update(dice_result=deepcopy(movement), special_action=deepcopy(movement))
            saved = movement_frame(combat, owner_id, frame.get('depth', 0))
            # Interrupted-jump terminal frames already carry the original attack lists.
            if not saved.get('terminal_move_response'):
                completed = (saved.get('route') or {}).get('completed') or []
                moved['opportunity_attacks'] = [*[attack for piece in completed for attack in piece.get('opportunity_attacks') or []],
                    *[{'attacker': entry['attacker'], 'target': entry['target'], **entry['result']} for entry in saved['opportunities']]]
                moved['ready_action_results'] = [*[ready for piece in completed for ready in piece.get('ready_action_results') or []],
                    *[{key: value for key, value in entry.items() if key != 'reaction_prompt'} for entry in saved.get('ready_actions', [])]]
        if voluntary_drag:
            for entry in moved.get('ready_action_results') or []:
                strip_nested_ready_prompts(entry)
        prompt = moved.get('reaction_prompt') or {}
        enemy_ready_wait = bool(prompt.get(ENEMY_READY_SHIELD))
        enemy_weapon_damage_wait = pending_weapon_defense_damage(prompt)
        enemy_ready_spell_wait = bool(prompt.get(ENEMY_READY_SPELL_SHIELD))
        current_frame = movement_frame(combat, owner_id, 0) or {}
        enemy_opportunity_wait = enemy_ready_wait and current_frame.get('phase') == 'opportunity'
        enemy_opportunity_result = ((response.get('reaction_effect') or {}).get('source') == 'enemy_opportunity'
            or any((entry.get('reaction_effect') or {}).get('source') == 'enemy_opportunity'
                for entry in moved.get('opportunity_attacks') or []))
        if enemy_ready_wait or enemy_ready_spell_wait:
            moved.update(pending_counterspell=True, pending_defense=True)
        if enemy_ready_spell_wait or enemy_opportunity_wait:
            moved.update(pending_save=True, pending_damage=False)
        if enemy_weapon_damage_wait:
            moved.update(pending_save=True, pending_damage=True)
            response.update(pending_damage=True)
        if enemy_ready_wait or (response.get('reaction_effect') or {}).get('source') == 'enemy_ready_weapon':
            response.update(pending_counterspell=enemy_ready_wait, pending_defense=enemy_ready_wait)
        enemy_ready_spell_result = (response.get('reaction_effect') or {}).get('source') == 'enemy_ready_spell'
        if enemy_opportunity_wait or enemy_opportunity_result:
            response.update(pending_counterspell=bool(moved.get('pending_counterspell')),
                pending_defense=bool(moved.get('pending_defense')), pending_damage=bool(moved.get('pending_damage')))
        next_spell_wait = ready_enemy_spell_movement_child(combat, owner_id, current_frame, prompt)
        if next_spell_wait:
            ready_result = current_frame['ready_actions'][-1]
            moved.update(pending_counterspell=False, pending_damage=False, pending_save=True,
                pending_concentration=bool(ready_result.get('pending_concentration')), pending_defense=bool(ready_result.get('pending_defense')),
                pending_after_damage=bool(ready_result.get('pending_after_damage')))
        if enemy_ready_spell_wait or enemy_ready_spell_result or previous_spell_wait or next_spell_wait:
            response.update(pending_counterspell=enemy_ready_spell_wait, pending_defense=enemy_ready_spell_wait, pending_damage=False)
            if next_spell_wait:
                response.update(pending_defense=moved['pending_defense'], pending_concentration=moved['pending_concentration'],
                    pending_after_damage=moved['pending_after_damage'])
        control_save_wait = (prompt.get('continuation') or {}).get('kind') == CONTROL_DAMAGE_SAVE
        if control_save_wait:
            save_flags = {'pending_save': True, 'pending_after_damage': True, 'pending_defense': False}
            moved.update(save_flags)
            response.update(save_flags)
        enemy_hazard_wait = bool(prompt.get('enemy_hazard_absorb_counterspell'))
        linked_fall_wait = bool(prompt.get('linked_pushing_feather_fall_counterspell'))
        fall_counter_wait = linked_fall_wait or bool(prompt.get('area_push_feather_fall_counterspell')
            or prompt.get('reaction_move_feather_fall_counterspell'))
        if enemy_hazard_wait or fall_counter_wait:
            hazard_flags = {'pending_counterspell': True, 'pending_defense': True, 'pending_damage': True}
            moved.update(hazard_flags)
            response.update(hazard_flags)
        fall_progress = bool(frame.get('fall_wait') or prompt.get('trigger') == 'fall_damage'
            or prompt.get('move_feather_fall_counterspell') or fall_counter_wait)
        if fall_progress:
            response.update({flag: bool(moved.get(flag)) for flag in ('pending_counterspell', 'pending_damage', 'pending_defense')})
        from services.combat_ai_move_continuation_service import record_ai_move_result
        from services.character_control_service import is_ai_controlled
        mover = await db.get(Character, owner_id)
        record_ai_move_result(combat, owner_id, move_req, moved,
            continue_attack=bool((mover and is_ai_controlled(session, mover)) or (not mover and any(
                str(enemy.get('id')) == str(owner_id) for enemy in (session.game_state or {}).get('enemies', [])))))
        stamp = combat_revision_after_commit(db, session)
        state = get_turn_state(combat, req.character_id)
        actor = await db.get(Character, req.character_id)
        actor_state = {**(response.get('actor_state') or {}), **build_character_target_state(actor),
            'target_name': actor.name}
        snapshot = None if moved.get('combat_over') else await _build_combat_snapshot(
            db, session, combat, viewer_character_id=str(owner_id))
        moved.update(combat_revision=stamp, combat=snapshot)
        moved = MoveResult.model_validate(moved).model_dump(mode='json')
        actor_move_view = deepcopy(moved)
        if str(owner_id) != str(req.character_id) and snapshot is not None:
            actor_move_view['combat'] = await _build_combat_snapshot(db, session, combat, viewer_character_id=str(req.character_id))
        response.update(combat_revision=stamp, combat=deepcopy(actor_move_view['combat']),
            movement_result=actor_move_view, actor_id=req.character_id,
            entity_positions=dict(combat.entity_positions or {}), actor_state=actor_state,
            turn_state=public_move_state(state), pending_movement=bool(get_turn_state(combat, owner_id).get(PENDING_MOVE)),
            reaction_prompt=moved.get('reaction_prompt'), pending_save=bool(moved.get('pending_save')),
            awaiting_attack=((moved.get('reaction_prompt') or {}).get('resolution_stage') in {'before_attack', 'before_ready_action', 'before_attack_effect'}
                or (moved.get('reaction_prompt') or {}).get('trigger') == 'weapon_damage_dice'),
            combat_over=bool(moved.get('combat_over')), outcome=moved.get('outcome'))
        if moved.get('return_movement'):
            from services.combat_banishment_return_attack_service import return_attack_fields
            response.update(return_attack_fields(moved))
        if protection_receipts:
            saved = movement_frame(combat, owner_id, 0)
            if saved:
                saved['child_receipts'] = protection_receipts
                saved.pop('protection_receipts', None)
                if ready_wave_fall_wait(combat, owner_id, prompt):
                    # The creature that triggered Ready can itself be pushed
                    # off the ledge while this original route is still open.
                    saved['origin'] = deepcopy((combat.entity_positions or {}).get(owner_id))
                    for trigger in saved.get('ready_triggers') or []:
                        if trigger['target_id'] == owner_id and trigger['to'] != saved['origin']:
                            trigger['displaced_to'] = deepcopy(saved['origin'])
                if frame.get(OPPORTUNITY_AI_ORIGIN) and saved.get('kind') is None:
                    saved[OPPORTUNITY_AI_ORIGIN] = deepcopy(frame[OPPORTUNITY_AI_ORIGIN])
                if voluntary_drag and frame.get('bound_parent_receipts'):
                    saved['bound_parent_receipts'] = deepcopy(frame['bound_parent_receipts'])
                save_movement_frame(combat, owner_id, saved)
            for origin in protection_receipts:
                if origin['key'] == key:
                    continue
                record = combat_receipt(session, origin['key'])
                if record and record.response:
                    previous = deepcopy(record.response)
                    previous.update(combat_revision=stamp, movement_result=deepcopy(moved),
                        pending_movement=response['pending_movement'], pending_save=response['pending_save'],
                        awaiting_attack=response['awaiting_attack'],
                        reaction_prompt=response['reaction_prompt'], entity_positions=response['entity_positions'],
                        combat_over=response['combat_over'], outcome=response['outcome'],
                        turn_state=public_move_state(get_turn_state(combat, origin['actor_id'])))
                    if control_save_choice or control_save_wait:
                        previous['pending_after_damage'] = bool(response.get('pending_after_damage'))
                    if next_spell_wait or previous_spell_wait:
                        for flag in ('pending_concentration', 'pending_after_damage'):
                            previous[flag] = bool(moved.get(flag))
                    if (moved.get('pending_counterspell') or previous.get('pending_counterspell') or previous_spell_wait
                            or next_spell_wait or enemy_opportunity_wait or enemy_opportunity_result or fall_progress):
                        previous.update(pending_counterspell=bool(moved.get('pending_counterspell')),
                            pending_damage=bool(moved.get('pending_damage')), pending_defense=bool(moved.get('pending_defense')))
                    previous['combat'] = None if response['combat_over'] else await _build_combat_snapshot(
                        db, session, combat, viewer_character_id=str(origin['actor_id']))
                    previous['movement_result']['combat'] = deepcopy(previous['combat'])
                    previous_actor = await db.get(Character, origin['actor_id'])
                    previous['actor_state'] = build_character_target_state(previous_actor) if previous_actor else None
                    remember_combat_response(session, key=origin['key'], combat_id=str(combat.id),
                        actor_id=origin['actor_id'], payload=origin['payload'], response=previous,
                        follow_spell_receipt=record.follow_spell_receipt)
        if (response.get('target_state') or {}).get('target_id') == req.character_id:
            response['target_state'] = {**response['target_state'], **actor_state}
        if protection_trigger and protection_trigger.get('parent_kind') != 'riposte':
            attacks = [*moved.get('opportunity_attacks', []), *moved.get('ready_action_results', [])]
            triggered = next((entry for entry in attacks
                if entry.get('actor_id') == protection_trigger['attacker_id'] and entry.get('attack_result')), None)
            if triggered:
                attack = deepcopy(triggered['attack_result'])
                response['dice_result'] = {**(response.get('dice_result') or {}), 'attack': attack}
                response['narration'] = f'{response.get("narration", "")} {triggered.get("narration", "")}'.strip()
                rolls = [attack['d20']] + ([attack['other_roll']] if attack.get('other_roll') is not None else [])
                response['dice_roll'] = {'faces': 20, 'result': attack['d20'], 'rolls': rolls,
                    'count': len(rolls), 'label': '移动触发的攻击'}
        if move_req.request_id:
            remember_combat_response(session, key=f'move:{move_req.request_id}', combat_id=str(combat.id),
                actor_id=owner_id, payload=move_command_payload(move_req), response=moved)
        remember_combat_response(session, key=key, combat_id=str(combat.id), actor_id=req.character_id,
            payload=payload, response=response)
        if enemy_hazard_wait:
            from services.combat_linked_pushing_hazard_service import bind_linked_enemy_hazard
            bind_linked_enemy_hazard(session, combat, prompt)
        if linked_fall_wait:
            from services.linked_pushing_feather_fall_counterspell_service import bind_linked_enemy_fall
            bind_linked_enemy_fall(session, combat, prompt)
        if enemy_ready_wait:
            bind_enemy_ready_shield(session, combat, prompt)
        if enemy_ready_spell_wait and (saved_defense_owner is None or previous_spell_wait
                or not prompt.get('voluntary_drag_pending')):
            bind_enemy_ready_spell_shield(session, combat, prompt)
        if moved.get('return_movement'):
            from services.combat_banishment_return_move_service import register_move_return_children
            await register_move_return_children(db, session, combat, moved, protection_receipts)
            # Receipt refresh also normalizes live actor fields; return that
            # exact value so a lost-response retry cannot differ from delivery.
            response = deepcopy(combat_receipt(session, key).response)
        if riposte_origin and not response['awaiting_attack']:
            from services.combat_riposte_service import refresh_riposte_receipt
            await refresh_riposte_receipt(db, session, combat, riposte_origin,
                reactor_id=req.character_id, concentration_check=response.get('concentration_check'),
                movement=moved if riposte_origin['actor_id'] == str(owner_id) else None)
        await remember_ai_move_fall_progress(db, session, combat, owner_id, move_req, moved)
    await commit_revisioned(db, session, session_changed=bool(response['combat_over']), combat_changed=True)
    shield_fields = ({key: response[key] for key in ('pending_counterspell', 'pending_defense',
        'pending_damage', 'pending_movement', 'pending_save', 'pending_concentration', 'pending_after_damage')
        if key in response} if (enemy_ready_spell_wait or enemy_ready_spell_result or previous_spell_wait or next_spell_wait
            or enemy_opportunity_wait or enemy_opportunity_result or enemy_hazard_wait or fall_counter_wait
            or control_save_choice or control_save_wait) else {})
    await _broadcast_combat(session, None if response['combat_over'] else combat,
        CombatUpdate(actor_id=req.character_id, action='reaction', narration=response.get('narration'),
            reaction_prompt=response.get('reaction_prompt'), reaction_type=req.reaction_type,
            reaction_effect=response.get('reaction_effect'), entity_positions=response['entity_positions'],
            dice_result=response.get('dice_result'), combat_over=response['combat_over'], outcome=response['outcome'],
            **shield_fields), db=db)
    return await _project_ai_control_prompts_for_user(db, session, user_id, response)
