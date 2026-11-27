"""Shared Absorb and Counterspell choices for saved non-attack elemental damage."""
from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4

from fastapi import HTTPException

from models import Character
from schemas.instant_counterspell import InstantCounterWindow
from schemas.long_casting_reaction import LongCounterFrame
from services.combat_boss_save_damage_service import BOSS_ABSORB
from services.combat_command_service import (
    combat_command_fingerprint, combat_receipt, remember_combat_response,
)
from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.instant_counterspell_service import advance, project, prompt, record_resolution, save, windows

FRAME = 'recharge_absorb'
PARENT = 'pending_recharge_damage'
SAVED_ABSORB_KINDS = {FRAME, BOSS_ABSORB}


def is_enemy_boss_window(window):
    cast = window.cast_state
    original = window.pending_snapshot.get(BOSS_ABSORB) or {}
    return cast.get('parent_kind') == BOSS_ABSORB and (
        bool(cast.get('automatic_enemy')) or 'boss_receipt_key' in cast
        or (original.get('target') or {}).get('target_type') == 'enemy')


def _target_facts(event):
    return {key: deepcopy(event.get(key)) for key in (
        'target_id', 'target_type', 'damage_type', 'damage', 'save_result', 'target_snapshot')}


def _frame_fingerprint(frame):
    original = {key: deepcopy(frame.get(key)) for key in (
        'id', 'version', 'combat_id', 'turn_token', 'source_id', 'ability', 'damage_roll', 'base_damage')}
    original['targets'] = [_target_facts(row) for row in frame.get('targets', [])]
    return combat_command_fingerprint(original)


def _original(combat, pending):
    is_boss = BOSS_ABSORB in pending
    if is_boss:
        from services.combat_boss_save_damage_service import require_boss_frame
        frame = require_boss_frame(combat)
    else:
        from services.combat_recharge_sequence_service import require_recharge_frame
        frame = require_recharge_frame(combat)
    marker = pending.get(BOSS_ABSORB if is_boss else FRAME) or {}
    index = marker.get('target_index')
    targets = frame.get('targets') or []
    order = combat.turn_order or []
    current = combat.current_turn_index or 0
    if (marker.get('version') != 1 or not isinstance(marker.get('frame_id'), str) or not marker['frame_id']
            or not frame or frame.get('id') != marker.get('frame_id')
            or frame.get('combat_id') != str(combat.id) or marker.get('combat_id') != str(combat.id)
            or frame.get('turn_token') != turn_token(combat) or marker.get('turn_token') != frame['turn_token']
            or frame.get('phase') != 'defenses' or frame.get('source_id') != marker.get('source_id')
            or (not is_boss and (not 0 <= current < len(order)
                or str(order[current].get('character_id')) != frame['source_id']))
            or type(index) is not int or not 0 <= index < len(targets)
            or frame.get('target_index') != index
            or marker.get('fingerprint') != _frame_fingerprint(frame)):
        raise HTTPException(409, '原伤害的身份、回合或保存事实已改变，请刷新。')
    event = targets[index]
    if (event.get('defense_resolved') or str(event.get('target_id')) != pending.get('target_id')
            or _target_facts(event) != marker.get('target')):
        raise HTTPException(409, '原伤害的受术者或防御阶段已改变，请刷新。')
    return frame, event


def _save_frame(combat, frame):
    if frame.get('kind') in {'legendary', 'lair'}:
        from services.combat_boss_save_damage_service import save_boss_frame
        save_boss_frame(combat, frame)
        return
    state = get_turn_state(combat, frame['source_id'])
    state[PARENT] = frame
    save_turn_state(combat, frame['source_id'], state)


async def project_recharge_absorb(db, session, combat, actor, pending):
    """Read-only public options: no original save/ability or private parent frame."""
    public = {'trigger': 'incoming_attack', 'resolution_stage': 'before_damage',
        'is_attack': False, 'pending_reaction_id': pending.get('pending_reaction_id'),
        'combat_id': str(combat.id), 'reactor_character_id': str(actor.id),
        'attacker_id': pending.get('attacker_id'), 'attacker_name': pending.get('attacker_name'),
        'target_id': pending.get('attacker_id'), 'incoming_damage': pending.get('incoming_damage', 0),
        'can_react': True, 'can_decline': True, 'options': [], 'available_reactions': []}
    try:
        frame, event = _original(combat, pending)
    except HTTPException:
        return {**public, 'can_react': False, 'can_decline': False,
            'context': '原伤害已变化，请恢复原动作后继续。'}
    from services.combat_action_rules_service import can_take_reaction
    from services.combat_banishment_service import is_banished
    from services.combat_reaction_prompt_service import build_reaction_prompt
    from services.spell_component_service import session_component_others
    state = {**get_turn_state(combat, actor.id), 'pending_attack_reaction': pending}
    others = await session_component_others(db, session)
    _, _, built = build_reaction_prompt(actor, state, actor.id,
        pending['attacker_name'], pending['attacker_id'], pending['incoming_damage'],
        SimpleNamespace(attack_roll=pending['events'][0]), combat=combat, session=session,
        component_others=others, include_empty=True)
    if built:
        public.update(deepcopy(built))
    public.update(is_attack=False, can_decline=True, can_react=True)
    eligible = can_take_reaction(actor) and not is_banished(actor)
    for key in ('options', 'available_reactions'):
        public[key] = [row for row in public.get(key, [])
            if eligible and row.get('type') == 'absorb_elements']
    name = (frame.get('ability') or {}).get('name') or '充能能力'
    stage = '豁免已结算' if event.get('save_result') is not None else '伤害已确定'
    public['context'] = f'{name}：{stage}，尚未扣除生命值。可使用吸收元素或放弃。'
    return public


async def _counter_prompt(db, session, combat, window):
    actor = await db.get(Character, window.reactor_id)
    if actor is None:
        raise HTTPException(409, '原反制角色已缺失，请刷新。')
    return await project(db, session, combat, actor, prompt(window, actor))


async def offer_recharge_absorb(db, session, combat, frame, target_event):
    if target_event.get('defense_resolved'):
        return None
    if target_event.get('target_type') == 'enemy' and frame.get('kind') in {'legendary', 'lair'}:
        from services.combat_enemy_boss_absorb_service import offer_enemy_boss_absorb

        return await offer_enemy_boss_absorb(db, session, combat, frame, target_event)
    if target_event.get('target_type') != 'character':
        return None
    actor = await db.get(Character, target_event['target_id'])
    if actor is None or str(actor.session_id) != str(session.id):
        return None
    state = get_turn_state(combat, actor.id)
    if identity := (state.get('pending_defense_cast') or {}).get('counterspell_id'):
        window = windows(session).get(identity)
        if window is None or not parent_matches(combat, window) or not window.reactor_id:
            raise HTTPException(409, '请先完成原伤害的防御反制。')
        return await _counter_prompt(db, session, combat, window)
    if pending := state.get('pending_attack_reaction'):
        original, event = _original(combat, pending)
        if original['id'] != frame['id'] or _target_facts(event) != _target_facts(target_event):
            raise HTTPException(409, '请先完成原有反应。')
        return await project_recharge_absorb(db, session, combat, actor, pending)
    from services.character_control_service import character_operator
    from services.combat_incoming_attack_service import capture_incoming_hit
    from services.combat_resistance_service import resolve_typed_damage_resistance
    if not await character_operator(db, session, actor):
        return None
    components = [{'damage': target_event['damage'], 'damage_type': target_event['damage_type']}]
    if resolve_typed_damage_resistance(actor, components)['damage'] <= 0:
        return None
    pending = capture_incoming_hit(actor, attacker_id=frame['source_id'],
        attacker_name=frame.get('source_name') or '充能能力来源', attack_roll={'hit': True},
        damage=target_event['damage'], damage_type=target_event['damage_type'],
        is_ranged=False, damage_components=components)
    is_boss = frame.get('kind') in {'legendary', 'lair'}
    parent_kind = BOSS_ABSORB if is_boss else FRAME
    pending.update(is_attack=False, hit_confirmed=True, damage_rolled=False,
        damage_source='boss_save_ability' if is_boss else 'recharge_ability',
        **{parent_kind: {'version': 1, 'frame_id': frame['id'], 'combat_id': str(combat.id),
            'turn_token': frame['turn_token'], 'source_id': frame['source_id'],
            'target_index': frame['target_index'], 'target': _target_facts(target_event),
            'fingerprint': _frame_fingerprint(frame)}})
    public = await project_recharge_absorb(db, session, combat, actor, pending)
    if not public['options']:
        return None
    state['pending_attack_reaction'] = pending
    save_turn_state(combat, actor.id, state)
    return public


def parent_matches(combat, window):
    parent = window.cast_state.get('parent_kind')
    if parent not in SAVED_ABSORB_KINDS or parent not in window.pending_snapshot:
        return False
    if is_enemy_boss_window(window):
        from services.combat_enemy_boss_absorb_service import parent_matches as enemy_boss_matches

        return parent == BOSS_ABSORB and enemy_boss_matches(combat, window)
    try:
        frame, event = _original(combat, window.pending_snapshot)
    except (HTTPException, TypeError, KeyError):
        return False
    return (window.combat_id == str(combat.id) and window.turn_token == frame['turn_token']
        and window.caster_id == str(event['target_id'])
        and (get_turn_state(combat, window.caster_id).get('pending_defense_cast') or {}).get(
            'counterspell_id') == window.pending_spell_id)


def require_origin_receipt(session, window, *, combat=None):
    if is_enemy_boss_window(window):
        from services.combat_enemy_boss_absorb_service import require_origin_receipt as require_enemy_boss_receipt

        return require_enemy_boss_receipt(session, window, combat=combat)
    origin = window.cast_state['origin']
    record = combat_receipt(session, origin['receipt_key'])
    if (record is None or not record.response or record.combat_id != window.combat_id
            or record.actor_character_id != window.caster_id
            or record.fingerprint != combat_command_fingerprint(origin['payload'])
            or (record.response.get('reaction_prompt') or {}).get('instant_spell_id') != window.pending_spell_id):
        raise HTTPException(409, '原防御的付费回执已缺失或改变，请刷新。')
    if window.cast_state.get('parent_kind') == BOSS_ABSORB:
        from services.combat_boss_save_damage_service import require_boss_frame, require_boss_receipt
        require_boss_receipt(session, require_boss_frame(combat), window.reaction_id)
    return record


async def _resume(db, session, combat):
    from api.combat.ai_turn_special import resume
    return await resume(db, session, combat)


async def _resume_parent(db, session, combat, frame):
    if frame.get('kind') in {'legendary', 'lair'}:
        from services.combat_boss_save_damage_service import resume
        return await resume(db, session, combat)
    return await _resume(db, session, combat)


def _settle_window(db, session, combat, actor, window):
    if not parent_matches(combat, window):
        raise HTTPException(409, '原伤害的已付防御身份已改变，请刷新。')
    frame, event = _original(combat, window.pending_snapshot)
    effect = {key: deepcopy(value) for key, value in window.cast_state['payment'].items()
        if key != 'absorption'}
    effect.update(counterspelled=window.outcome == 'countered', cancelled=window.outcome == 'cancelled',
        outcome=window.outcome, counterspell_events=deepcopy(window.events))
    if window.outcome == 'resolved':
        from services.combat_reaction_service import apply_absorb_elements_state
        effect.update(apply_absorb_elements_state(actor, event['damage_type'], effect['slot_level'], combat=combat))
    state = get_turn_state(combat, actor.id)
    state.pop('pending_defense_cast', None)
    save_turn_state(combat, actor.id, state)
    save(session, window, remove=True)
    record_resolution(db, session, window)
    event.update(defense_resolved=True, absorb_elements=deepcopy(effect))
    frame.pop('waiting_prompt', None)
    _save_frame(combat, frame)
    return frame, effect


async def resolve(db, session, combat, caster, req, incoming):
    """Validate the saved ability first; the caller owns permission/commit/receipts."""
    state = get_turn_state(combat, caster.id)
    pending = state.get('pending_attack_reaction') or {}
    frame, event = _original(combat, pending)
    if (incoming != pending or str(caster.id) != str(event['target_id'])
            or req.character_id != str(caster.id) or req.combat_id != str(combat.id)
            or req.pending_reaction_id != pending.get('pending_reaction_id') or req.pending_spell_id
            or req.target_id not in {None, str(frame['source_id'])}
            or req.reaction_type not in {'decline', 'absorb_elements'}):
        raise HTTPException(409, '原伤害的反应目标或选择不匹配，请刷新。')
    if req.reaction_type == 'decline':
        state.pop('pending_attack_reaction', None)
        save_turn_state(combat, caster.id, state)
        event['defense_resolved'] = True
        frame.pop('waiting_prompt', None)
        _save_frame(combat, frame)
        result = await _resume_parent(db, session, combat, frame)
        return {**result, 'reaction_type': 'decline', 'reaction_effect': {'declined': True}}
    from services.combat_reaction_service import choose_absorb_elements_slot
    from services.combat_reaction_component_service import require_reaction_components
    from services.combat_reaction_spell_timing_service import require_reaction_spell_timing, record_reaction_spell
    from services.combat_reaction_command_service import reaction_command_payload
    from services.spell_component_service import session_component_others
    public = await project_recharge_absorb(db, session, combat, caster, pending)
    selected = choose_absorb_elements_slot(caster.spell_slots, slot_level=req.spell_slot_level)
    mode = getattr(req, 'metamagic', None)
    if not selected or not any(row.get('spell_slot_level') == selected[1]
            and row.get('metamagic') == mode for row in public['options']):
        raise HTTPException(409, '所选吸收元素法术位已不可用，或当前不能施放；可放弃本次选择。')
    if state.get('pending_defense_cast'):
        raise HTTPException(409, '已有施放中的防御法术，请先完成原反制链。')
    require_reaction_components(caster, 'absorb_elements', metamagic=mode, session=session,
        others=await session_component_others(db, session))
    require_reaction_spell_timing(combat, caster.id, state)
    from services.defense_counterspell_service import pay_defense_spell
    from services.metamagic_service import tune_spell
    tune_spell(caster, {})
    payment = await pay_defense_spell(db, session, caster, req, pending)
    payment['reaction_spent'] = True
    identity = str(uuid4())
    parent_kind = BOSS_ABSORB if BOSS_ABSORB in pending else FRAME
    window = InstantCounterWindow(engine='defense', combat_id=str(combat.id), turn_token=frame['turn_token'],
        caster_id=str(caster.id), pending_spell_id=identity, pending_snapshot=deepcopy(pending),
        cast_state={'parent_kind': parent_kind, 'actor_name': caster.name, 'kind': 'absorb_elements',
            'payment': payment, 'origin': {'receipt_key': f'reaction:{req.pending_reaction_id}',
                'payload': reaction_command_payload(req)}},
        stack=[LongCounterFrame(id=str(uuid4()), caster_id=str(caster.id), side='party',
            spell_name='吸收元素', spell_level=payment['slot_level'], metamagic=payment.get('metamagic'))])
    record_reaction_spell(combat, caster.id, state)
    state.pop('pending_attack_reaction', None)
    state['pending_defense_cast'] = {'counterspell_id': identity}
    save_turn_state(combat, caster.id, state)
    save(session, window)
    await advance(db, session, combat, window)
    if window.reactor_id:
        effect = {key: value for key, value in payment.items() if key != 'absorption'}
        effect['outcome'] = 'pending'
    else:
        _, effect = _settle_window(db, session, combat, caster, window)
    result = await _resume_parent(db, session, combat, frame)
    return {**result, 'reaction_type': 'absorb_elements', 'reaction_effect': effect}


async def continue_cast(db, session, combat, window):
    if is_enemy_boss_window(window):
        from services.combat_enemy_boss_absorb_service import continue_cast as continue_enemy_boss

        return await continue_enemy_boss(db, session, combat, window)
    frame, _ = _original(combat, window.pending_snapshot)
    actor = await db.get(Character, window.caster_id)
    if actor is None or str(actor.session_id) != str(session.id) or not parent_matches(combat, window):
        raise HTTPException(409, '原防御的施法者或父动作已改变，请刷新。')
    if window.reactor_id:
        effect = {key: deepcopy(value) for key, value in window.cast_state['payment'].items()
            if key != 'absorption'}
        effect['outcome'] = 'pending'
    else:
        _, effect = _settle_window(db, session, combat, actor, window)
    result = await _resume_parent(db, session, combat, frame)
    if window.cast_state.get('parent_kind') == BOSS_ABSORB:
        from schemas.ws_events import CombatUpdate
        from services.combat_boss_save_damage_service import receipt_key
        follow = receipt_key(frame)
        event = CombatUpdate(**result)
    else:
        from services.combat_recharge_receipt_service import refresh_recharge_result
        from services.ai_counterspell_service import identity
        result = await refresh_recharge_result(db, session, combat, frame, result)
        follow = identity(window.combat_id, window.turn_token)
        event = result
    from services.combat_move_continuation_service import public_move_state
    origin = window.cast_state['origin']
    response = {**result, 'reaction_type': 'absorb_elements', 'reaction_resolved': True,
        'pending_reaction_id': window.pending_snapshot['pending_reaction_id'],
        'reaction_effect': effect, 'remaining_slots': dict(actor.spell_slots or {}),
        'turn_state': public_move_state(get_turn_state(combat, actor.id))}
    remember_combat_response(session, key=origin['receipt_key'], combat_id=window.combat_id,
        actor_id=window.caster_id, payload=origin['payload'], response=response,
        follow_spell_receipt=follow)
    return response, event
