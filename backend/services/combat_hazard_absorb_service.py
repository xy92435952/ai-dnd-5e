"""A saved elemental contact offers protection before HP and concentration."""
from copy import deepcopy
from hashlib import sha256
import json
from types import SimpleNamespace
from uuid import uuid4

from fastapi import HTTPException

from services.combat_banishment_service import is_banished
from services.combat_death_save_service import turn_token
from services.combat_hazard_absence_service import hazard_position_matches
from services.combat_hazard_service import preview_hazard_damage
from services.combat_movement_frame_service import movement_frame
from services.combat_reaction_prompt_service import build_reaction_prompt
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.combat_temporary_hp_service import build_character_target_state

SOURCES = {'ordinary_move', 'turn_start', 'pushing', 'area_push', 'reaction_move',
    'arcane_charge', 'banishment_return'}
FRAME = 'hazard_absorb'


def supports_hazard_absorption(continuation):
    """Admit known parents only with their original source-specific facts."""
    source = continuation.get('source')
    if source not in SOURCES:
        return False
    returning = source == 'banishment_return' or 'return_event_id' in continuation
    if returning and (source not in {'banishment_return', 'turn_start'}
            or not isinstance(continuation.get('return_event_id'), str) or not continuation['return_event_id']
            or not isinstance(continuation.get('turn_start_owner_id'), str) or not continuation['turn_start_owner_id']
            or not isinstance(continuation.get('after'), dict) or not continuation['after']):
        raise HTTPException(409, '原返场事件及其父命令事实不完整，请恢复原记录。')
    if source == 'arcane_charge' and (not isinstance(continuation.get('feature_request'), dict)
            or not isinstance(continuation.get('feature_narration'), str)):
        raise HTTPException(409, '原奥能冲锋命令事实不完整，请恢复原记录。')
    return True


def _fingerprint(frame):
    return sha256(json.dumps({k: v for k, v in frame.items() if k != 'fingerprint'},
        ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def _current_contact(character, combat, frame):
    return (frame.get('turn_token') == turn_token(combat)
        and hazard_position_matches(combat, character, frame['continuation']))


def _original(character, combat, pending, *, require_current=True):
    frame = pending.get(FRAME) or {}
    continuation = frame.get('continuation') or {}
    if (pending.get('trigger') != 'hazard_absorb' or frame.get('version') != 1
            or frame.get('combat_id') != str(combat.id) or frame.get('target_id') != str(character.id)
            or frame.get('fingerprint') != _fingerprint(frame)
            or not supports_hazard_absorption(continuation)
            or not isinstance(continuation.get('hazard'), dict) or not isinstance(continuation.get('position'), dict)
            or (require_current and not _current_contact(character, combat, frame))):
        raise HTTPException(409, '原环境伤害的反应、位置或回合已改变，请刷新。')
    return frame, continuation


def _require_parent(character, combat, continuation):
    if continuation['source'] == 'ordinary_move':
        owner = continuation.get('movement_owner_id')
        parent = movement_frame(combat, owner, 0) if owner else None
        if (not parent or parent.get('phase') != 'hazard' or parent.get('turn_token') != turn_token(combat)
                or str(character.id) not in (parent.get('hazard_targets') or [])
                or str(character.id) in (parent.get('hazard_results') or {})
                or (parent.get('request') or {}).get('entity_id') != owner):
            raise HTTPException(409, '原移动的环境伤害阶段已改变，请刷新。')
    elif continuation['source'] == 'turn_start' and not continuation.get('return_event_id'):
        current = combat.turn_order[combat.current_turn_index or 0]
        after = continuation.get('after')
        if str(current.get('character_id')) != str(character.id) or not isinstance(after, dict):
            raise HTTPException(409, '原回合开始的环境伤害阶段已改变，请刷新。')


def project_hazard_absorption(character, combat, pending, *, session=None, component_others=()):
    """Pure public projection; never publish the hazard save or parent frame."""
    frame, continuation = _original(character, combat, pending, require_current=False)
    current = _current_contact(character, combat, frame)
    state = {**get_turn_state(combat, character.id), 'pending_attack_reaction': pending}
    _, _, built = build_reaction_prompt(character, state, character.id,
        continuation['hazard'].get('label') or '环境危险', str(character.id),
        pending['incoming_damage'], SimpleNamespace(attack_roll={}),
        combat=combat, session=session, component_others=component_others, include_empty=True)
    built = built or {}
    options = [item for item in built.get('options', []) if item['type'] == 'absorb_elements']
    reactions = [item for item in built.get('available_reactions', []) if item['type'] == 'absorb_elements']
    if not current or is_banished(character):
        options, reactions = [], []
    public = {key: deepcopy(built[key]) for key in (
        'damage_basis', 'damage_without_reaction', 'damage_resolution_components',
        'target_hp_before_damage', 'target_temporary_hp_before_damage', 'target_wild_shape_hp_before_damage',
        'spell_slots', 'spell_casting_block_reason') if key in built}
    public.update(trigger='hazard_absorb', resolution_stage='before_damage', is_attack=False,
        damage_source='environment', pending_reaction_id=pending['pending_reaction_id'],
        combat_id=str(combat.id), reactor_character_id=str(character.id), target_id=str(character.id),
        hazard_label=continuation['hazard'].get('label') or '环境危险',
        incoming_damage=pending['incoming_damage'], can_react=True, can_decline=True,
        reaction_used=bool(state.get('reaction_used')), options=options, available_reactions=reactions)
    stage_text = '豁免已结算' if frame['save'] is not None else '伤害已确定'
    public['context'] = f'{public["hazard_label"]}：{stage_text}，尚未扣除生命值。可使用吸收元素或放弃。'
    if 'movement_owner_id' in continuation:
        public['movement_owner_id'] = continuation['movement_owner_id']
    if is_banished(character):
        public.update(cancelled_action='hazard', cancellation_reason='participant_absent',
            context='角色已离场。结束未结算的环境伤害，保留原骰点和已付移动消耗。')
    if not current:
        public.update(can_react=False, can_decline=False,
            context='原位置或回合已改变，暂不能处理此环境伤害；请恢复原父动作后继续。')
    return public


def stage_hazard_absorption(*, character, combat, continuation, save, req=None, session=None, component_others=()):
    if (not supports_hazard_absorption(continuation)
            or continuation.get('hazard_absorption_resolved') or continuation.get('completed_hazard')):
        return None, None
    preview = preview_hazard_damage(character, continuation['hazard'], save)
    if preview['resolution']['damage'] <= 0 or is_banished(character):
        return None, None
    state = get_turn_state(combat, character.id)
    saved = deepcopy(continuation)
    if req:
        from services.combat_reaction_command_service import reaction_command_payload
        saved['hazard_receipts'] = [*saved.get('hazard_receipts', []),
            {'key': f'reaction:{req.pending_reaction_id}', 'actor_id': str(character.id),
             'payload': reaction_command_payload(req)}]
    frame = {'version': 1, 'combat_id': str(combat.id), 'target_id': str(character.id),
        'turn_token': turn_token(combat), 'continuation': saved, 'save': deepcopy(save)}
    frame['fingerprint'] = _fingerprint(frame)
    target = build_character_target_state(character)
    pending = {'trigger': 'hazard_absorb', 'pending_reaction_id': str(uuid4()),
        'resolution_stage': 'before_damage', 'is_attack': False, 'hit_confirmed': True,
        'damage_basis': 'raw_v1', 'damage_rolled': False, 'damage_source': 'environment',
        'reactor_character_id': str(character.id), 'target_id': str(character.id),
        'incoming_damage': preview['damage_after_save'], 'target_hp_before_damage': character.hp_current,
        'target_conditions_before_damage': list(character.conditions or []),
        'target_temporary_hp_before_damage': target.get('temporary_hp'),
        'target_wild_shape_hp_before_damage': target.get('wild_shape_hp'),
        'events': [{'hit': True, 'damage': preview['damage_after_save'],
            'damage_type': preview['component']['damage_type'], 'damage_components': [preview['component']]}], FRAME: frame}
    for key in ('movement_owner_id', 'movement_depth'):
        if key in continuation:
            pending[key] = continuation[key]
    prompt = project_hazard_absorption(character, combat, pending, session=session, component_others=component_others)
    if not prompt['options']:
        return None, None
    if state.get('pending_attack_reaction'):
        raise HTTPException(409, '请先完成原有反应，再处理环境伤害。')
    state['pending_attack_reaction'] = pending
    save_turn_state(combat, character.id, state)
    return _waiting_hazard_result(character, continuation, save, preview['damage_after_save']), prompt


def _waiting_hazard_result(character, continuation, save, damage_after_save):
    return {**deepcopy(continuation['hazard']), 'applied': False, 'pending_damage': True,
        'target_id': str(character.id), 'target_name': character.name, 'target_type': 'character',
        'hp_before': character.hp_current, 'hp_after': character.hp_current,
        'damage': 0, 'final_damage': 0, 'damage_after_save': damage_after_save,
        'saving_throw': deepcopy(save), 'save_success': save.get('success') if save else None,
        'target_state': build_character_target_state(character)}


def _choice(character, combat, req):
    state = get_turn_state(combat, character.id)
    pending = state.get('pending_attack_reaction') or {}
    frame, continuation = _original(character, combat, pending)
    if (req is None or req.pending_reaction_id != pending.get('pending_reaction_id') or req.pending_spell_id
            or req.target_id not in {None, str(character.id)} or req.character_id != str(character.id)
            or req.combat_id != str(combat.id) or req.reaction_type not in {'absorb_elements', 'decline'}):
        raise HTTPException(409, '原环境伤害的反应目标或选择不匹配，请刷新。')
    return state, pending, frame, continuation


async def resolve_hazard_absorption(db, *, session, combat, character, req):
    from services.combat_hazard_decision_service import resume_hazard_save
    from services.combat_reaction_command_service import reaction_command_payload
    from services.combat_command_service import combat_receipt, remember_combat_response
    _, pending, frame, continuation = _choice(character, combat, req)
    _require_parent(character, combat, continuation)
    key, payload = f'reaction:{req.pending_reaction_id}', reaction_command_payload(req)
    # No state is changed here. Each canonical parent validates its real saved
    # attack/route/depth before its injury call consumes this local choice.
    continuation = {**deepcopy(continuation),
        'hazard_absorption_choice': {'pending_reaction_id': pending['pending_reaction_id']}}
    response = await resume_hazard_save(db, session=session, combat=combat, character=character,
        req=req, continuation=continuation, save=deepcopy(frame['save']))
    if isinstance(response, dict) and response.get('pending_counterspell') and not combat_receipt(session, key):
        remember_combat_response(session, key=key, combat_id=str(combat.id), actor_id=str(character.id),
            payload=payload, response=response)
    return response


async def settle_hazard_absorption_choice(db, *, session, combat, character, continuation, save, req):
    """Called by the injury routine only after the canonical parent accepted it."""
    from services.combat_reaction_service import choose_absorb_elements_resource, matches_absorb_elements_option
    from services.combat_reaction_component_service import pay_absorb_elements
    from services.combat_reaction_spell_timing_service import require_reaction_spell_timing, record_reaction_spell
    from services.spell_component_service import session_component_others
    state, pending, frame, original = _choice(character, combat, req)
    expected = {**deepcopy(original),
        'hazard_absorption_choice': {'pending_reaction_id': pending['pending_reaction_id']}}
    if continuation != expected or save != frame['save']:
        raise HTTPException(409, '原环境伤害的保存事实或续行已改变，请刷新。')
    if is_banished(character):
        continuation['completed_hazard'] = {**deepcopy(continuation['hazard']), 'applied': False,
            'cancelled': True, 'cancellation_reason': 'participant_absent', 'target_id': str(character.id),
            'target_name': character.name, 'target_type': 'character', 'hp_before': character.hp_current,
            'hp_after': character.hp_current, 'damage': 0, 'final_damage': 0, 'damage_after_save': 0,
            'saving_throw': deepcopy(frame['save']), 'target_state': build_character_target_state(character)}
    elif req.reaction_type == 'absorb_elements':
        others = await session_component_others(db, session) if db is not None else ()
        mode = getattr(req, 'metamagic', None)
        source = getattr(req, 'absorb_elements_source', None)
        prompt = project_hazard_absorption(character, combat, pending, session=session, component_others=others)
        choice = choose_absorb_elements_resource(character, slot_level=req.spell_slot_level,
            absorb_elements_source=source)
        if not matches_absorb_elements_option(prompt['options'], choice, mode,
                damage_type=getattr(req, 'absorb_elements_damage_type', None)):
            raise HTTPException(409, '当前不能使用所选吸收元素资源，可放弃本次选择。')
        require_reaction_spell_timing(combat, character.id, state)
        from services.metamagic_service import tune_spell
        tune_spell(character, {})
        payment = pay_absorb_elements(character, slot_level=req.spell_slot_level, absorb_elements_source=source,
            metamagic=mode, session=session, component_others=others)
        slot, level = payment['slot_used'], payment['slot_level']
        extras = {key: value for key, value in payment.items() if key not in {'slot_used', 'slot_level'}}
        record_reaction_spell(combat, character.id, state)
        state.pop('pending_attack_reaction', None)
        save_turn_state(combat, character.id, state)
        continuation.pop('hazard_absorption_choice')
        from services.hazard_absorb_counterspell_service import stage, counter_prompt, finish_payment
        source_fields = {'resource_payment' if source else 'metamagic_payment': extras} if extras else {}
        window = await stage(db, session=session, combat=combat, character=character,
            req=req, pending=pending, slot=slot, level=level, **source_fields)
        if window.reactor_id:
            result = _waiting_hazard_result(character, continuation, save, pending['incoming_damage'])
            result.update(pending_counterspell=True, absorb_elements={
                **payment, 'reaction_spent': True, 'outcome': 'pending'})
            return result, await counter_prompt(db, session, combat, window)
        continuation.update(hazard_absorption_effect=finish_payment(db, session, combat, character, window),
            hazard_absorption_resolved=True)
        return None
    state.pop('pending_attack_reaction', None)
    save_turn_state(combat, character.id, state)
    continuation.pop('hazard_absorption_choice')
    continuation['hazard_absorption_resolved'] = True
