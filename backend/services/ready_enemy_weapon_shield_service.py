"""Resolve an enemy's Shield while a weapon reaction owns the movement pause."""
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException

from models import Character
from schemas.instant_counterspell import InstantCounterWindow
from schemas.long_casting_reaction import LongCounterFrame
from schemas.ws_events import CombatUpdate
from services.banishment_world_service import present_in_scene
from services.combat_death_save_service import turn_token
from services.combat_movement_precision_service import FRAME, PROMPT
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.enemy_shield_counterspell_service import _clear_defense, _effect, _enemy
from services.instant_counterspell_service import advance, matches, prompt, record_resolution, save, windows
from services.state_revision_service import mark_session_revision_changed


KIND = 'ready_enemy_weapon_shield'
ABSORB_KIND = 'enemy_movement_weapon_absorb'
SWEEP_ABSORB_KIND = 'enemy_movement_sweep_absorb'
SWEEP_SHIELD_KIND = 'enemy_movement_sweep_shield'
SWEEP_DEFENSE_KINDS = {SWEEP_ABSORB_KIND, SWEEP_SHIELD_KIND}
ABSORB_KINDS = {ABSORB_KIND, SWEEP_ABSORB_KIND}
WEAPON_DEFENSE_KINDS = {KIND, *ABSORB_KINDS, SWEEP_SHIELD_KIND}
# Legacy transport used by saved movement consumers for an enemy weapon defense.
FLAG = 'ready_enemy_weapon_shield_counterspell'
ABSORB_FLAG = 'enemy_movement_weapon_absorb_counterspell'
SWEEP_SHIELD_FLAG = 'enemy_movement_sweep_shield_counterspell'
_move_parent = ContextVar('ready_enemy_shield_move_parent', default=None)


def pending_weapon_defense_damage(prompt):
    return bool(prompt.get(ABSORB_FLAG) or prompt.get(SWEEP_SHIELD_FLAG))


@contextmanager
def resuming_ready_movement(session, combat, owner_id, depth, *, ordinary=False):
    token = _move_parent.set((str(session.id), str(combat.id), str(owner_id), depth, ordinary))
    try:
        yield
    finally:
        _move_parent.reset(token)


def matches_ready_movement(combat, owner_id, depth, *, ordinary=False):
    scope = _move_parent.get()
    return bool(scope and scope[:4] == (str(combat.session_id), str(combat.id), str(owner_id), depth)
        and (not ordinary or scope[4]))


def parent_matches(combat, window, *, absent=()):
    from services.ready_weapon_shield_counterspell_service import _matches as saved_move_matches

    context = window.cast_state
    if context.get('parent_kind') in SWEEP_DEFENSE_KINDS:
        from services.enemy_movement_sweep_absorb_service import parent_matches as sweep_matches
        return sweep_matches(combat, window, absent=absent)
    if get_turn_state(combat, context['parent_id']).get(FRAME) != context['parent_frame']:
        return False
    if context.get('movement_parent'):
        frame = context['parent_frame']
        positions = combat.entity_positions or {}
        for field, identity in (('actor_position', context['parent_id']), ('target_position', window.caster_id)):
            live = positions.get(identity)
            if live != frame[field] and not (live is None and identity in absent):
                return False
        return saved_move_matches(combat, window, absent=absent)
    # The movement executor holds its frame in this request until it pauses.
    return matches_ready_movement(combat, context['movement_owner_id'], context['movement_depth'])


def owns_request(session, state, req):
    pending = state.get('pending_spell_reaction') or {}
    if pending.get('pending_reaction_id') != req.pending_reaction_id:
        return False
    window = windows(session).get(pending.get('instant_spell_id'))
    return bool(window and window.cast_state.get('parent_kind') in WEAPON_DEFENSE_KINDS)


async def participants(db, session, window):
    attacker = await db.get(Character, window.cast_state['parent_id'])
    enemy = _enemy(session, window.caster_id)
    present = (attacker is not None and str(attacker.session_id) == str(session.id)
        and present_in_scene(attacker, session) and enemy is not None
        and int(enemy.get('hp_current') or 0) > 0 and present_in_scene(enemy, session))
    return attacker, enemy, present


def bind_movement(session, combat, reaction_prompt):
    """Capture the paused route and receipts after the movement executor saves them."""
    from services.ready_weapon_shield_counterspell_service import capture_parent

    if not (reaction_prompt or {}).get(FLAG):
        return
    window = windows(session).get(reaction_prompt.get('instant_spell_id'))
    if (window is None or window.cast_state.get('parent_kind') not in WEAPON_DEFENSE_KINDS
            or window.reaction_id != reaction_prompt.get('pending_reaction_id')):
        raise HTTPException(409, '准备攻击的原护盾术窗口已改变，请刷新。')
    cast = window.cast_state
    if cast['parent_kind'] in SWEEP_DEFENSE_KINDS:
        from services.enemy_movement_sweep_absorb_service import bind_movement as bind_sweep
        bind_sweep(session, combat, window)
        return
    if get_turn_state(combat, cast['parent_id']).get(FRAME) != cast['parent_frame']:
        raise HTTPException(409, '准备攻击的原命中已改变，请刷新。')
    cast.update(capture_parent(session, combat, cast['parent_id'], cast['parent_frame'], window.caster_id,
        bind_attack_receipts=True))
    save(session, window)


def bind_opening_movement(session, combat, req, result):
    """At the completed pause, save the actual originating move (including internal AI moves)."""
    from services.combat_command_service import remember_combat_response
    from services.combat_evasive_service import move_command_payload
    from services.combat_opportunity_trigger_service import ordinary_enemy_opportunity_offer

    reaction_prompt = result.get('reaction_prompt') or {}
    shield = bool(reaction_prompt.get(FLAG))
    if not shield and not ordinary_enemy_opportunity_offer(session, combat, req.entity_id, reaction_prompt):
        return
    if shield:
        result.update(pending_counterspell=True, pending_defense=True, pending_save=True)
        if pending_weapon_defense_damage(reaction_prompt):
            result['pending_damage'] = True
    remember_combat_response(session, key=f'move:{req.request_id}', combat_id=str(combat.id),
        actor_id=req.entity_id, payload=move_command_payload(req), response=result)
    if shield:
        bind_movement(session, combat, reaction_prompt)


async def _absent_participants(db, session, window):
    from services.combat_banishment_service import is_banished

    attacker, enemy, _ = await participants(db, session, window)
    return {identity for identity, entity in ((window.cast_state['parent_id'], attacker),
        (window.caster_id, enemy)) if is_banished(entity)}


async def require_origin_receipt(db, session, combat, window):
    from services.ready_weapon_shield_counterspell_service import (
        require_area_weapon_parent_receipts, require_opportunity_ai_receipt, require_parent_receipts,
    )

    absent = await _absent_participants(db, session, window)
    if window.cast_state.get('parent_kind') in SWEEP_DEFENSE_KINDS:
        from services.enemy_movement_sweep_absorb_service import require_origin_receipt as require_sweep
        require_sweep(session, combat, window, absent)
        return
    if not window.cast_state.get('movement_parent') or not parent_matches(combat, window, absent=absent):
        raise HTTPException(409, '准备攻击的原移动或已付护盾术已改变，请刷新。')
    require_parent_receipts(session, window)
    if window.cast_state['parent_frame'].get('source') == 'opportunity':
        require_opportunity_ai_receipt(session, combat, window.caster_id)
    parent = window.cast_state['movement_parent']['frames'][-1]
    frame = parent['frame']
    if frame.get('kind') == 'area_push' and (frame.get('source') or {}).get('family') == 'area':
        require_area_weapon_parent_receipts(session, combat, parent['owner_id'], frame)


def _block(roll):
    roll.update(target_ac=roll['target_ac'] + 5, hit=False, is_crit=False, forced_crit=None)


def _movement_effect(window, outcome):
    frame = window.cast_state['parent_frame']
    if window.cast_state.get('parent_kind') == ABSORB_KIND:
        return {**window.cast_state['payment'], 'type': 'absorb_elements',
            'source': 'enemy_opportunity' if frame['source'] == 'opportunity' else 'enemy_ready_weapon',
            'caster_id': window.caster_id, 'outcome': outcome, 'reaction_spent': True,
            'counterspelled': outcome == 'countered', 'cancelled': outcome == 'cancelled',
            'original_damage_roll': deepcopy(frame['rolled_attack']['damage_roll']),
            'damage_components': deepcopy(frame['paid_enemy_damage']['components']),
            'counterspell_events': deepcopy(window.events)}
    effect = _effect(window, outcome=outcome)
    if frame['source'] == 'opportunity':
        effect.update(source='enemy_opportunity', original_damage_roll=deepcopy(frame['rolled_attack']['damage_roll']))
    else:
        effect['source'] = 'enemy_ready_weapon'
    return effect


def _settle(db, session, combat, window, enemy, outcome):
    from services.enemy_shield_service import apply_enemy_shield

    save(session, window, remove=True)
    _clear_defense(combat, window)
    window.outcome = outcome
    record_resolution(db, session, window)
    if window.cast_state.get('parent_kind') == ABSORB_KIND:
        from services.enemy_absorb_elements_service import apply_enemy_absorb
        from services.combat_resistance_service import resolve_typed_damage_resistance

        effect = _movement_effect(window, outcome)
        mark_session_revision_changed(session)
        if outcome == 'cancelled':
            return {**effect, 'damage_prevented': 0, 'actual_damage': 0}
        components = effect['damage_components']
        original = resolve_typed_damage_resistance(enemy, components)['damage']
        if outcome == 'resolved':
            effect.update(apply_enemy_absorb(session, combat, enemy, window.cast_state['payment']))
        actual = resolve_typed_damage_resistance(enemy, components)
        return {**effect, 'original_damage': original, 'reduced_damage': actual['damage'],
            'actual_damage': actual['damage'], 'damage_prevented': original - actual['damage'],
            'damage_resolution_components': actual['components']}
    if outcome == 'resolved':
        apply_enemy_shield(session, combat, enemy, window.cast_state['payment']['slot_level'])
    mark_session_revision_changed(session)
    return _movement_effect(window, outcome)


async def stage_ready_enemy_shield(db, session, combat, actor, ready, context, attack):
    owner_id, depth = ready.get('_movement_owner_id'), ready.get('_movement_depth', 0)
    if not matches_ready_movement(combat, owner_id, depth):
        return None
    return await _stage_enemy_shield(db, session, combat, actor, context, attack, owner_id, depth, ready=ready)


async def stage_opportunity_enemy_shield(db, session, combat, actor, context, attack):
    if not _opportunity_can_pause(session, combat, context):
        return None
    return await _stage_enemy_shield(db, session, combat, actor, context, attack,
        context['target_id'], context.get('movement_depth', 0))


def _opportunity_can_pause(session, combat, context):
    from services.combat_command_service import combat_receipt
    from services.ready_weapon_shield_counterspell_service import opportunity_ai_origin

    owner_id, depth = context['target_id'], context.get('movement_depth', 0)
    order = combat.turn_order or []
    owner = order[combat.current_turn_index or 0] if order else {}
    if (depth != 0 or str(owner.get('character_id')) != owner_id or not owner.get('is_enemy')
            or not matches_ready_movement(combat, owner_id, depth, ordinary=True)):
        return False
    # A pre-upgrade manual offer has neither original AI receipt nor the new
    # authenticated parent. Let its existing move finish in the older form.
    if not context.get('opportunity_automatic') and combat_receipt(session, opportunity_ai_origin(combat, owner_id)['key']) is None:
        return False
    return True


async def stage_enemy_weapon_absorb(db, session, combat, actor, *, frame, damage_components):
    """Pay an enemy defense against fully rolled damage without applying injury."""
    from fastapi.encoders import jsonable_encoder
    from services.combat_reaction_service import ABSORB_ELEMENTS_DAMAGE_TYPES
    from services.enemy_absorb_elements_service import enemy_absorb_payment_choice, pay_enemy_absorb
    from services.spell_component_service import session_component_others

    if not any(part['damage'] > 0 and part['damage_type'] in ABSORB_ELEMENTS_DAMAGE_TYPES
            for part in damage_components):
        return None, None
    context = frame['context']
    owner, depth = frame['movement_owner_id'], frame['movement_depth']
    if not (context.get('target_is_enemy') and frame['attack_roll'].get('hit') and present_in_scene(actor, session)
            and matches_ready_movement(combat, owner, depth)):
        return None, None
    if frame['source'] == 'opportunity' and not _opportunity_can_pause(session, combat, context):
        return None, None
    attacker_id, enemy_id = str(actor.id), str(context['target_id'])
    enemy = _enemy(session, enemy_id)
    if enemy is None:
        return None, None
    others = await session_component_others(db, session)
    choice = enemy_absorb_payment_choice(session, combat, enemy, damage_components, component_others=others)
    if choice is None:
        return None, None
    defender_state = get_turn_state(combat, enemy_id)
    if defender_state.get('pending_defense_cast'):
        raise HTTPException(409, '已有施放中的防御法术，请先完成原反制链。')
    payment = pay_enemy_absorb(session, combat, enemy, choice, component_others=others)
    mark_session_revision_changed(session)
    identity = str(uuid4())
    frame = deepcopy(frame)
    frame.update(maneuver_stage='waiting_enemy_damage', pending_reaction_id=identity)
    frame['paid_enemy_damage']['components'] = deepcopy(damage_components)
    frame = jsonable_encoder(frame)
    state = get_turn_state(combat, attacker_id)
    previous = state.get(FRAME)
    state.update({FRAME: frame, 'reaction_used': True})
    save_turn_state(combat, attacker_id, state)
    defender_state = get_turn_state(combat, enemy_id)
    defender_state['pending_defense_cast'] = {'counterspell_id': identity}
    save_turn_state(combat, enemy_id, defender_state)
    window = InstantCounterWindow(engine='defense', combat_id=str(combat.id), turn_token=turn_token(combat),
        caster_id=enemy_id, pending_spell_id=identity,
        pending_snapshot={'movement_hit_confirmation': attacker_id, 'movement_owner_id': owner},
        cast_state={'parent_kind': ABSORB_KIND, 'parent_id': attacker_id, 'parent_frame': deepcopy(frame),
            'movement_owner_id': owner, 'movement_depth': depth, 'actor_name': enemy['name'], 'payment': payment},
        stack=[LongCounterFrame(id=str(uuid4()), caster_id=enemy_id, side='enemy',
            spell_name='吸收元素', spell_level=payment['slot_level'])])
    save(session, window)
    await advance(db, session, combat, window)
    if window.reactor_id:
        operator = await db.get(Character, window.reactor_id)
        return prompt(window, operator), None
    state = get_turn_state(combat, attacker_id)
    if previous is None:
        state.pop(FRAME, None)
    else:
        state[FRAME] = previous
    save_turn_state(combat, attacker_id, state)
    return None, _settle(db, session, combat, window, _enemy(session, enemy_id), window.outcome)


async def _stage_enemy_shield(db, session, combat, actor, context, attack, owner_id, depth, *, ready=None):
    from services.combat_movement_hit_maneuver_service import capture_opportunity_enemy_hit, capture_ready_enemy_hit
    from services.combat_movement_precision_service import MovementPrecisionPending
    from services.combat_reaction_service import character_knows_shield
    from services.enemy_shield_service import enemy_shield_payment_choice, pay_enemy_shield
    from services.spell_component_service import session_component_others

    if not context.get('target_is_enemy') or not attack.attack_roll.get('hit'):
        return None
    attacker_id, enemy_id = str(actor.id), str(context['target_id'])
    enemy = _enemy(session, enemy_id)
    if enemy is None or not character_knows_shield(enemy) or not present_in_scene(actor, session):
        return None
    others = await session_component_others(db, session)
    payment_choice = enemy_shield_payment_choice(session, combat, enemy, attack.attack_roll, component_others=others)
    if payment_choice is None:
        return None
    payment = pay_enemy_shield(session, combat, enemy, payment_choice, component_others=others)
    mark_session_revision_changed(session)
    identity = str(uuid4())
    attack_frame = (capture_ready_enemy_hit(combat, actor, context, attack, ready) if ready is not None
        else capture_opportunity_enemy_hit(combat, actor, context, attack))
    attack_frame.update(maneuver_stage='enemy_shield', pending_reaction_id=identity)
    state = get_turn_state(combat, attacker_id)
    previous = state.get(FRAME)
    state.update({FRAME: attack_frame, 'reaction_used': True})
    save_turn_state(combat, attacker_id, state)
    state = get_turn_state(combat, enemy_id)
    state['pending_defense_cast'] = {'counterspell_id': identity}
    save_turn_state(combat, enemy_id, state)
    window = InstantCounterWindow(engine='defense', combat_id=str(combat.id), turn_token=turn_token(combat),
        caster_id=enemy_id, pending_spell_id=identity,
        pending_snapshot={'movement_hit_confirmation': attacker_id, 'movement_owner_id': owner_id},
        cast_state={'parent_kind': KIND, 'parent_id': attacker_id, 'parent_frame': deepcopy(attack_frame),
            'movement_owner_id': owner_id, 'movement_depth': depth, 'actor_name': enemy['name'], 'payment': payment},
        stack=[LongCounterFrame(id=str(uuid4()), caster_id=enemy_id, side='enemy',
            spell_name='护盾术', spell_level=payment['slot_level'])])
    save(session, window)
    await advance(db, session, combat, window)
    if window.reactor_id:
        operator = await db.get(Character, window.reactor_id)
        label = '准备攻击' if ready is not None else '借机攻击'
        raise MovementPrecisionPending({**({'type': 'ready_action', 'action_type': 'attack', 'applied': False}
                if ready is not None else {}),
            'actor_id': attacker_id, 'actor_name': actor.name, 'target_id': enemy_id,
            'target_name': context['target_name'], 'target_is_enemy': True,
            'awaiting_attack': True, 'pending_counterspell': True, 'reaction_used': True,
            'attack_result': deepcopy(attack.attack_roll), 'reaction_prompt': prompt(window, operator),
            'narration': f'{enemy["name"]}施放护盾术，原{label}等待反制。'})

    state = get_turn_state(combat, attacker_id)
    if previous is None:
        state.pop(FRAME, None)
    else:
        state[FRAME] = previous
    save_turn_state(combat, attacker_id, state)
    effect = _settle(db, session, combat, window, _enemy(session, enemy_id), window.outcome)
    if effect['hit_blocked']:
        _block(attack.attack_roll)
        attack.damage, attack.damage_roll = 0, None
        effect['new_ac'] = attack.attack_roll['target_ac']
    return effect


async def _resume_attack(db, session, combat, window, attacker, effect):
    from services.combat_movement_hit_maneuver_service import offer_saved_movement_hit_maneuver

    cast = window.cast_state
    frame = deepcopy(cast['parent_frame'])
    if cast.get('parent_kind') == ABSORB_KIND:
        frame.update(maneuver_stage='paid_enemy_damage', decision='continue', enemy_absorb_effect=deepcopy(effect))
        state = get_turn_state(combat, cast['parent_id'])
        state.pop(PROMPT, None)
        state[FRAME] = frame
        save_turn_state(combat, cast['parent_id'], state)
        return None
    roll = frame['rolled_attack']['attack_roll']
    if effect['hit_blocked']:
        _block(roll)
        frame['rolled_attack'].update(damage=0, damage_roll=None)
        effect['new_ac'] = roll['target_ac']
    effect_key = 'ready_enemy_shield_effect' if frame['source'] == 'ready' else 'opportunity_enemy_shield_effect'
    frame['context'].update(hit_confirmed=True, **{effect_key: deepcopy(effect)})
    frame['hit_pending'].update(hit=roll['hit'], is_crit=bool(roll.get('is_crit')), attack_roll=deepcopy(roll))
    frame.update(maneuver_stage='hit', attack_roll=deepcopy(roll))
    if not effect['hit_blocked']:
        future = await offer_saved_movement_hit_maneuver(db, session, combat, attacker, frame)
        if future:
            return future
    frame['decision'] = 'decline'
    state = get_turn_state(combat, cast['parent_id'])
    state.pop(PROMPT, None)
    state[FRAME] = frame
    save_turn_state(combat, cast['parent_id'], state)
    return None


async def _cancel_attack(db, session, combat, window, effect):
    from services.combat_movement_attack_absence_service import cancel_absent_movement_attack
    from services.combat_movement_frame_service import movement_frame, save_movement_frame

    cast = window.cast_state
    absent = await _absent_participants(db, session, window)
    if not parent_matches(combat, window, absent=absent):
        return False
    owner, depth = cast['movement_owner_id'], cast['movement_depth']
    source = cast['parent_frame']['source']
    cancel_absent_movement_attack(combat, actor_id=cast['parent_id'], target_id=window.caster_id,
        owner_id=owner, source=source, depth=depth, rolled=True, attack_roll=cast['parent_frame']['attack_roll'])
    saved = movement_frame(combat, owner, depth)
    if owner in absent and (combat.entity_positions or {}).get(owner) is None:
        saved['banished_during_ready'] = True
    effect['cancellation_reason'] = 'participant_absent'
    entry = saved['ready_actions'][-1] if source == 'ready' else saved['opportunities'][-1]['result']
    entry['reaction_effect'] = deepcopy(effect)
    save_movement_frame(combat, owner, saved)
    return True


async def continue_cast(db, session, combat, window):
    from api.combat.schemas import ReactionRequest
    from services.combat_move_continuation_service import finish_movement_reaction, public_move_state

    cast = window.cast_state
    if cast.get('parent_kind') in SWEEP_DEFENSE_KINDS:
        from services.enemy_movement_sweep_absorb_service import continue_cast as continue_sweep
        return await continue_sweep(db, session, combat, window)
    label = '准备攻击' if cast['parent_frame']['source'] == 'ready' else '借机攻击'
    spell = '吸收元素' if cast.get('parent_kind') == ABSORB_KIND else '护盾术'
    attacker, enemy, present = await participants(db, session, window)
    if window.reactor_id:
        operator = await db.get(Character, window.reactor_id)
        waiting = prompt(window, operator)
        effect = _movement_effect(window, None)
        narration = f'{cast["actor_name"]}的{spell}等待反制。'
    else:
        valid = present and matches(session, combat, window) and not cast.get('closing_combat')
        outcome = window.outcome if valid else 'cancelled'
        effect = _settle(db, session, combat, window, enemy, outcome)
        if outcome == 'cancelled':
            closing = bool(cast.get('closing_combat') or not session.combat_active)
            waiting, narration = None, f'{label}的原参与者或战斗已改变，本次{spell}等待结束。'
            if closing or not await _cancel_attack(db, session, combat, window, effect):
                if closing and parent_matches(combat, window):
                    from services.ready_weapon_shield_counterspell_service import _close_parent
                    _close_parent(db, session, combat, window)
                response = {'action': 'reaction', 'reaction_effect': effect, 'pending_counterspell': False,
                    'pending_movement': False, 'combat_over': closing, 'narration': narration}
                return response, CombatUpdate(**response)
        else:
            waiting = await _resume_attack(db, session, combat, window, attacker, effect)
            if effect.get('hit_blocked'):
                narration = f'{cast["actor_name"]}的{spell}挡下了{label}。'
            else:
                outcome_text = '被反制' if effect['counterspelled'] else '生效'
                narration = f'{cast["actor_name"]}的{spell}{outcome_text}，结算原{label}。'

    async def result(_session_id, request, _db, _user_id):
        return {'action': 'reaction', 'reaction_type': request.reaction_type, 'reaction_resolved': True,
            'pending_reaction_id': request.pending_reaction_id, 'reaction_effect': effect,
            'pending_counterspell': bool(window.reactor_id), 'pending_defense': bool(window.reactor_id),
            'reaction_prompt': waiting, 'narration': narration,
            'turn_state': public_move_state(get_turn_state(combat, request.character_id))}

    choice = window.choices[-1]
    request = ReactionRequest(**choice['payload'])
    response = await finish_movement_reaction(db, session_id=str(session.id), req=request,
        user_id=session.host_user_id or session.user_id, resolve_reaction=result,
        saved_defense_owner=cast['movement_owner_id'])
    if window.reactor_id:
        # Movement resumes with host authorization. The outer reaction boundary
        # projects the current window for the actual operator and each viewer.
        response['reaction_prompt'] = waiting
    response['reaction_effect'] = effect
    return response, CombatUpdate(**response)
