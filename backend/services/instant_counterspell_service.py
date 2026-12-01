"""Paid ordinary casts wait for nested Counterspell before any target effect.

The campaign lock and outer transaction belong to the calling command. Shared
eligibility/payment helpers also serve long spells; no fake long cast is created.
"""
from contextlib import nullcontext
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException

from models import Character, CombatState, GameLog
from schemas.instant_counterspell import InstantCounterCheck, InstantCounterWindow
from schemas.long_casting_reaction import LongCounterFrame
from services.character_control_service import is_ai_controlled
from services.combat_action_rules_service import can_take_reaction
from services.banishment_world_service import present_in_scene
from services.combat_core_spell_service import field
from services.combat_command_service import combat_command_fingerprint, combat_receipt
from services.exploration_counter_context import context_token as turn_token, save_counter_turn as save_turn_state
from services.combat_reaction_service import choose_counterspell_slot, resolve_counterspell_result
from services.combat_turn_state_service import get_turn_state
from services.dnd_rules import roll_dice
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.long_casting_counterspell_service import (
    _actors, _side, _spend, _visible_in_range, counterspell_cast_modes,
    counterspell_option_matches, counterspell_options, counterspell_reason, paid_counterspell_matches,
)


BARDIC_CHECK = 'bardic_counterspell_check'
CUTTING_WORDS_CHECK = 'cutting_words_counterspell_check'
COUNTERSPELL_CHECKS = {BARDIC_CHECK, CUTTING_WORDS_CHECK}
EXPLORATION_COUNTERSPELL_MARKERS = {
    'world_absorb': '_world_absorb_counterspell',
    'exploration_trap_absorb': '_exploration_trap_absorb_counterspell',
    'exploration_trap_shield': '_exploration_trap_shield_counterspell',
    'exploration_feather_fall': '_exploration_feather_fall_counterspell',
    'exploration_mage_armor': '_exploration_mage_armor_counterspell',
    'exploration_sleep': '_exploration_sleep_counterspell',
    'exploration_color_spray': '_exploration_color_spray_counterspell',
    'exploration_narrative_cantrip': '_exploration_narrative_cantrip_counterspell',
}
EXPLORATION_SPELL_ENGINES = frozenset(EXPLORATION_COUNTERSPELL_MARKERS)


FALL_COUNTER_PARENTS = {'move_feather_fall', 'pushing_feather_fall', 'shove_feather_fall',
    'reaction_move_feather_fall', 'area_push_feather_fall', 'linked_pushing_feather_fall', 'return_feather_fall', 'arcane_charge_feather_fall', 'recharge_feather_fall', 'boss_feather_fall'}


def windows(session):
    return read_gameplay_state(session).adjudication.instant_counter_windows


def save(session, window, *, remove=False):
    state = read_gameplay_state(session)
    if remove:
        state.adjudication.instant_counter_windows.pop(window.pending_spell_id, None)
    else:
        state.adjudication.instant_counter_windows[window.pending_spell_id] = window
    write_gameplay_state(session, state)


def root_pending(combat, window):
    if window.engine in {'exploration_sleep', 'exploration_color_spray', 'exploration_narrative_cantrip'}:
        from services.exploration_sleep_counterspell import root_pending as area_root
        return area_root(window)
    if window.engine == 'exploration_mage_armor':
        from services.exploration_mage_armor_counterspell import root_pending as armor_root
        return armor_root(window)
    if window.engine == 'exploration_trap_shield':
        from services.exploration_trap_shield_counterspell import root_pending as shield_root
        return shield_root(combat.session, window)
    if window.engine == 'exploration_feather_fall':
        from services.exploration_feather_fall_counterspell import root_pending as feather_root
        return feather_root(combat.session, window)
    if window.engine == 'exploration_trap_absorb':
        from services.exploration_trap_absorb_counterspell import root_pending as trap_root
        return trap_root(combat.session, window)
    if window.engine == 'world_absorb':
        from services.world_banishment_absorb_counterspell import root_pending as world_root
        return world_root(combat.session, window)
    if window.engine == 'player' and window.cast_state.get('parent_kind') == 'wild_magic_fireball':
        from services.combat_wild_magic_continuation_service import counter_root
        return counter_root(combat, window)
    if window.engine == 'spell_defense':
        from services.spell_defense_counterspell_service import root_pending as defense_root
        return defense_root(combat, window)
    if window.engine == 'defense':
        from services.combat_active_damage_service import ABSORB_PARENT, active_absorb_parent_matches
        if window.cast_state.get('parent_kind') == ABSORB_PARENT and not active_absorb_parent_matches(combat, window):
            return None
        if window.cast_state.get('parent_kind') in {'enemy_allied_ai_weapon_absorb', 'enemy_allied_ai_weapon_shield'}:
            from services.enemy_allied_ai_weapon_absorb_service import parent_matches as allied_weapon_absorb_matches
            if not allied_weapon_absorb_matches(combat, window):
                return None
        if window.cast_state.get('parent_kind') == 'enemy_active_weapon_absorb':
            from services.enemy_active_weapon_absorb_service import parent_matches as weapon_absorb_matches
            if not weapon_absorb_matches(combat, window):
                return None
        from services.enemy_shield_counterspell_service import KIND as ENEMY_SHIELD, parent_matches as enemy_shield_matches
        if window.cast_state.get('parent_kind') == ENEMY_SHIELD and not enemy_shield_matches(combat, window):
            return None
        from services.enemy_spell_shield_counterspell_service import ENEMY_SPELL_DEFENSE_KINDS, parent_matches as spell_shield_matches
        if window.cast_state.get('parent_kind') in ENEMY_SPELL_DEFENSE_KINDS and not spell_shield_matches(combat, window):
            return None
        from services.ready_enemy_weapon_shield_service import WEAPON_DEFENSE_KINDS, parent_matches as ready_enemy_matches
        if window.cast_state.get('parent_kind') in WEAPON_DEFENSE_KINDS and not ready_enemy_matches(combat, window):
            return None
        from services.ready_enemy_spell_shield_counterspell_service import KIND as READY_SPELL_SHIELD, parent_matches as ready_spell_matches
        if window.cast_state.get('parent_kind') == READY_SPELL_SHIELD and not ready_spell_matches(combat, window):
            return None
        from services.ai_spell_enemy_shield_service import KINDS as AI_SHIELDS, parent_matches as ai_shield_matches
        if window.cast_state.get('parent_kind') in AI_SHIELDS and not ai_shield_matches(combat, window):
            return None
        from services.combat_recharge_absorb_service import SAVED_ABSORB_KINDS, parent_matches
        if window.cast_state.get('parent_kind') in SAVED_ABSORB_KINDS:
            if not parent_matches(combat, window):
                return None
        if window.cast_state.get('parent_kind') == 'incoming_rebuke_absorb':
            from services.incoming_rebuke_absorb_service import parent_matches as rebuke_absorb_matches
            if not rebuke_absorb_matches(combat, window):
                return None
        if window.cast_state.get('parent_kind') == 'hazard_absorb':
            from services.hazard_absorb_counterspell_service import parent_matches
            if not parent_matches(combat, window):
                return None
        if window.cast_state.get('parent_kind') == 'enemy_hazard_absorb':
            from services.enemy_hazard_absorb_service import parent_matches
            if not parent_matches(combat, window):
                return None
        if window.cast_state.get('parent_kind') == 'incoming_agathys_absorb':
            from services.incoming_agathys_absorb_service import parent_matches
            if not parent_matches(combat, window):
                return None
        if window.cast_state.get('parent_kind') == 'boss_feather_fall':
            from services.combat_boss_feather_fall_counterspell_service import parent_matches
            if not parent_matches(combat, window):
                return None
        if window.cast_state.get('parent_kind') == 'recharge_feather_fall':
            from services.combat_recharge_feather_fall_counterspell_service import parent_matches
            if not parent_matches(combat, window):
                return None
        if window.cast_state.get('parent_kind') == 'arcane_charge_feather_fall':
            from services.arcane_charge_feather_fall_counterspell_service import parent_matches
            if not parent_matches(combat, window):
                return None
        if window.cast_state.get('parent_kind') == 'return_feather_fall':
            from services.combat_banishment_return_fall_reaction_service import parent_matches
            if not parent_matches(combat, window):
                return None
        if window.cast_state.get('parent_kind') == 'move_feather_fall':
            from services.move_feather_fall_counterspell_service import parent_matches
            if not parent_matches(combat, window):
                return None
        if window.cast_state.get('parent_kind') == 'pushing_feather_fall':
            from services.pushing_feather_fall_counterspell_service import parent_matches
            if not parent_matches(combat, window):
                return None
        if window.cast_state.get('parent_kind') == 'linked_pushing_feather_fall':
            from services.linked_pushing_feather_fall_counterspell_service import parent_matches
            if not parent_matches(combat, window):
                return None
        if window.cast_state.get('parent_kind') == 'area_push_feather_fall':
            from services.area_push_feather_fall_counterspell_service import parent_matches
            if not parent_matches(combat, window):
                return None
        if window.cast_state.get('parent_kind') == 'reaction_move_feather_fall':
            from services.reaction_move_feather_fall_counterspell_service import parent_matches
            if not parent_matches(combat, window):
                return None
        if window.cast_state.get('parent_kind') == 'shove_feather_fall':
            from services.shove_feather_fall_counterspell_service import parent_matches
            if not parent_matches(combat, window):
                return None
        if window.cast_state.get('parent_kind') in {'active_rebuke', 'incoming_rebuke', 'movement_rebuke', 'ray_rebuke', 'legendary_rebuke', 'riposte_rebuke', 'commanders_rebuke', 'ai_return_rebuke'}:
            from services.rebuke_counterspell_service import parent_matches
            if not parent_matches(combat, window):
                return None
        if window.cast_state.get('parent_kind') == 'active_retaliation':
            from services.retaliation_defense_counterspell_service import parent_matches
            if not parent_matches(combat, window):
                return None
        if window.cast_state.get('parent_kind') == 'riposte_hit':
            from services.riposte_defense_counterspell_service import parent_matches
            if not parent_matches(combat, window):
                return None
        if window.cast_state.get('parent_kind') in {'enemy_active_sweep_absorb', 'enemy_active_sweep_shield'}:
            from services.enemy_active_sweep_absorb_service import parent_matches as sweep_defense_matches
            if not sweep_defense_matches(combat, window):
                return None
        from services.enemy_riposte_weapon_absorb_service import KINDS as RIPOSTE_DEFENSES, parent_matches as riposte_matches
        if window.cast_state.get('parent_kind') in RIPOSTE_DEFENSES and not riposte_matches(combat, window):
            return None
        from services.enemy_commanders_weapon_absorb_service import KINDS as COMMANDERS_DEFENSES, parent_matches as commanded_matches
        if window.cast_state.get('parent_kind') in COMMANDERS_DEFENSES:
            if not commanded_matches(combat, window):
                return None
        if window.cast_state.get('parent_kind') == 'commanders_hit':
            from services.commanders_defense_counterspell_service import parent_matches
            if not parent_matches(combat, window):
                return None
        if window.cast_state.get('parent_kind') == 'enemy_boss_weapon_shield':
            from services.combat_enemy_boss_shield_service import parent_matches
            if not parent_matches(combat, window):
                return None
        if window.cast_state.get('parent_kind') == 'legendary_hit':
            from services.legendary_defense_counterspell_service import parent_matches
            if not parent_matches(combat, window):
                return None
        if window.cast_state.get('parent_kind') == 'movement_hit':
            from services.movement_defense_counterspell_service import parent_matches
            if not parent_matches(combat, window):
                return None
        state = get_turn_state(combat, window.caster_id)
        pending = state.get('pending_defense_cast') or {}
        return pending if (pending.get('counterspell_id') == window.pending_spell_id
            and not state.get('pending_attack_reaction')) else None
    if window.engine == 'ready':
        pending = get_turn_state(combat, window.caster_id).get('pending_ready_cast') or {}
        return pending if pending.get('counterspell_id') == window.pending_spell_id else None
    if window.engine == 'ai':
        pending = get_turn_state(combat, window.caster_id).get('ai_spell_continuation') or {}
        return pending if pending.get('counterspell_id') == window.pending_spell_id else None
    pending = get_turn_state(combat, window.caster_id).get('pending_spell') or {}
    return pending if pending.get('pending_spell_id') == window.pending_spell_id else None


def matches(session, combat, window):
    if window.engine in EXPLORATION_SPELL_ENGINES:
        from services.exploration_counter_context import context_matches
        return context_matches(session, combat, window) and root_pending(combat, window) is not None
    if window.cast_state.get('parent_kind') == 'ai_return_rebuke':
        from services.ai_return_rebuke_counterspell_service import receipt_matches
        if not receipt_matches(session, window):
            return False
    if window.cast_state.get('parent_kind') in {'riposte_rebuke','commanders_rebuke'}:
        from services.maneuver_rebuke_counterspell_service import receipt_matches
        if not receipt_matches(session, window):
            return False
    if window.cast_state.get('parent_kind') == 'ray_rebuke':
        from services.ray_rebuke_counterspell_service import receipt_context_matches
        if not receipt_context_matches(session, window.cast_state):
            return False
    if window.cast_state.get('parent_kind') == 'legendary_rebuke':
        from services.legendary_rebuke_counterspell_service import receipt_matches
        if not receipt_matches(session, window):
            return False
    if window.cast_state.get('parent_kind') == 'incoming_rebuke_absorb':
        from services.incoming_rebuke_absorb_service import receipt_matches
        if not receipt_matches(session, window):
            return False
    return (session.combat_active and window.combat_id == str(combat.id)
        and window.turn_token == turn_token(combat) and root_pending(combat, window) is not None)


def _paid_counter_choice(window, finished, parent):
    choice = next((row for row in reversed(window.choices)
        if row.get('kind') == 'counterspell' and row.get('actor_id') == finished.caster_id), None)
    if not choice or not choice.get('event_id'):
        return None
    payload = choice.get('payload') or {}
    if window.mode == 'exploration':
        matches_origin = (payload.get('prompt_id') == choice['event_id']
            and payload.get('character_id') in (None, finished.caster_id)
            and choice.get('target_id') == parent.caster_id)
    else:
        matches_origin = (payload.get('pending_reaction_id') == choice['event_id']
            and payload.get('combat_id') == window.combat_id and payload.get('character_id') == finished.caster_id
            and payload.get('target_id') in (None, parent.caster_id))
    if (not matches_origin or payload.get('reaction_type') != 'counterspell'
            or payload.get('spell_slot_level') not in (None, finished.spell_level)
            or payload.get('metamagic') != finished.metamagic
            or not paid_counterspell_matches(window, finished, parent)):
        return None
    return choice


def _check_fingerprint(window, finished, parent, origin, check):
    return combat_command_fingerprint({'combat_id': window.combat_id, 'turn_token': window.turn_token,
        'spell_id': window.pending_spell_id, 'reaction_id': window.reaction_id,
        'finished': finished.model_dump(), 'parent': parent.model_dump(), 'origin': origin, 'check': check})


def _check_frames(window):
    saved = window.bardic_check
    if not saved or len(window.stack) < 2:
        raise HTTPException(409, '原反制检定已改变，请刷新。')
    finished, parent = window.stack[-1], window.stack[-2]
    origin = _paid_counter_choice(window, finished, parent)
    if (finished.id != saved.finished_frame_id or parent.id != saved.parent_frame_id
            or finished.caster_id != window.reactor_id or finished.countered or parent.countered
            or not origin or origin['event_id'] != saved.counter_reaction_id
            or saved.fingerprint != _check_fingerprint(window, finished, parent, origin, saved.check)):
        raise HTTPException(409, '原反制检定已改变，请刷新。')
    return finished, parent, origin


def _pending_check_type(window):
    if window.cutting_words_check:
        from services.counterspell_cutting_words_service import current_counterspell_check

        participant = current_counterspell_check(window.cutting_words_check)
        return participant.kind if participant else None
    return BARDIC_CHECK if window.bardic_check else None


def _cutting_words_witness(window, check):
    if len(window.stack) >= 2:
        finished, parent = window.stack[-1], window.stack[-2]
        paid = [event for event in window.events if event.get('kind') == 'paid'
            and event.get('caster_id') == finished.caster_id and event.get('target_frame_id') == parent.id
            and event.get('slot_level') == finished.spell_level]
        if (len(paid) == 1 and finished.spell_name == 'Counterspell' and not finished.countered
                and not parent.countered and finished.caster_id == check.caster_id
                and finished.id == check.frame_id and parent.id == check.parent_frame_id
                and finished.spell_level < parent.spell_level):
            return finished, parent, paid[0], _paid_counter_choice(window, finished, parent)
    raise HTTPException(409, '原反制检定或已支付资源已改变，请刷新。')


def _cutting_words_fingerprint(window, check, finished, parent, paid, origin):
    return _check_fingerprint(window, finished, parent,
        {'paid': paid, 'choice': origin, 'observer_id': window.reactor_id}, check.model_dump())


def _validate_cutting_words_check(session, window):
    from services.counterspell_cutting_words_service import current_counterspell_check

    check = window.cutting_words_check
    participant = current_counterspell_check(check) if check else None
    if not participant or participant.actor_id != window.reactor_id or not window.reaction_id:
        raise HTTPException(409, '原反制检定已改变，请刷新。')
    finished, parent, paid, origin = _cutting_words_witness(window, check)
    if window.cutting_words_fingerprint != _cutting_words_fingerprint(window, check, finished, parent, paid, origin):
        raise HTTPException(409, '原反制检定或已支付资源已改变，请刷新。')
    if origin:
        _require_paid_check_receipt(session, window, finished.caster_id, origin)
    return finished, parent


def _install_cutting_words_prompt(session, combat, window, actors, check):
    from services.counterspell_cutting_words_service import current_counterspell_check, counterspell_check_prompt

    participant = current_counterspell_check(check)
    finished, parent, paid, origin = _cutting_words_witness(window, check)
    window.reactor_id, window.reaction_id = participant.actor_id, str(uuid4())
    window.cutting_words_check = check
    window.cutting_words_fingerprint = _cutting_words_fingerprint(window, check, finished, parent, paid, origin)
    window.cutting_words_prompt = counterspell_check_prompt(
        session, combat, actors, check, reaction_id=window.reaction_id)
    state = get_turn_state(combat, window.reactor_id)
    state['pending_spell_reaction'] = prompt(window, actors[window.reactor_id])
    save_turn_state(combat, window.reactor_id, state)


def _open_cutting_words_check(session, combat, window, actors, finished, parent, result):
    from services.counterspell_cutting_words_service import create_counterspell_check

    if window.mode == 'exploration' and window.engine not in EXPLORATION_SPELL_ENGINES:
        return False
    check = create_counterspell_check(session, combat, actors, finished, parent, result)
    if not check:
        return False
    _install_cutting_words_prompt(session, combat, window, actors, check)
    return True


def _open_bardic_check(session, combat, window, actor, result):
    from services.counterspell_bardic_service import freeze_bardic_counterspell_check

    if (not isinstance(actor, Character)
            or window.mode == 'exploration' and window.engine not in EXPLORATION_SPELL_ENGINES):
        return False
    finished, parent = window.stack[-1], window.stack[-2]
    origin = _paid_counter_choice(window, finished, parent)
    if not origin:
        return False
    check = freeze_bardic_counterspell_check(session, actor, result)
    if not check:
        return False
    window.reactor_id, window.reaction_id = str(actor.id), str(uuid4())
    window.bardic_check = InstantCounterCheck(
        finished_frame_id=finished.id, parent_frame_id=parent.id, counter_reaction_id=origin['event_id'],
        check=check, fingerprint=_check_fingerprint(window, finished, parent, origin, check))
    state = get_turn_state(combat, actor.id)
    state['pending_spell_reaction'] = prompt(window, actor)
    save_turn_state(combat, actor.id, state)
    return True


def _complete_counter_frame(window, result):
    finished = window.stack.pop()
    parent = window.stack[-1]
    window.events.append({'kind': 'resolved', 'caster_id': finished.caster_id, 'frame_id': finished.id,
        'target_frame_id': parent.id, **result})
    if result['success']:
        parent.countered = True


def _project_bardic_check(session, combat, actor, pending, window, actors):
    from services.counterspell_bardic_service import freeze_bardic_counterspell_check

    try:
        finished, parent, origin = _check_frames(window)
        _require_paid_check_receipt(session, window, finished.caster_id, origin)
    except HTTPException:
        return {**pending, 'options': [], 'available_reactions': [], 'context': '原反制检定已改变，请刷新。'}
    result = prompt(window, actor)
    reason = _visible_in_range(session, combat, actors.get(str(actor.id)), actors.get(parent.caster_id))
    if reason or not can_take_reaction(actor):
        return {**result, 'options': [], 'available_reactions': [],
            'context': '反制的参与者或距离已改变，可免费结束原检定。'}
    saved = window.bardic_check.check
    current = freeze_bardic_counterspell_check(session, actor, saved['result'])
    if not current or current['inspiration'] != saved['inspiration']:
        return {**result, 'options': [], 'available_reactions': [], 'context': '原诗人激励骰已不可用，可保留原检定。'}
    return result


def _require_paid_check_receipt(session, window, actor_id, origin):
    if window.mode == 'exploration':
        receipt = read_gameplay_state(session).adjudication.reactions.get(origin['event_id'])
        valid = (receipt and receipt.get('character_id') == actor_id
            and receipt.get('reaction_type') == 'counterspell'
            and receipt.get('choice_payload') == origin['payload'])
    else:
        receipt = combat_receipt(session, f"reaction:{origin['event_id']}")
        valid = (receipt and receipt.combat_id == window.combat_id and receipt.actor_character_id == actor_id
            and receipt.response is not None and receipt.fingerprint == combat_command_fingerprint(origin['payload']))
    if not valid:
        raise HTTPException(409, '已支付的原反制回执已改变，请刷新。')


async def resolve_instant_counterspell_check(db, session, combat, window, actor, *, use, target_id):
    """Resolve the already-paid check, then let the caller resume its original spell."""
    from services.counterspell_bardic_service import resolve_bardic_counterspell_check

    finished, parent, origin = _check_frames(window)
    if (str(actor.id) != finished.caster_id or str(target_id) != parent.caster_id
            or use and is_ai_controlled(session, actor)):
        raise HTTPException(409, '反制检定的施法者或原目标已改变，请刷新。')
    _require_paid_check_receipt(session, window, finished.caster_id, origin)
    if not matches(session, combat, window):
        if use:
            raise HTTPException(409, '原施法已变化，可免费结束原检定。')
        clear_prompt(combat, window)
        return
    actors = await _actors(db, session)
    if _visible_in_range(session, combat, actors.get(finished.caster_id), actors.get(parent.caster_id)) or not can_take_reaction(actor):
        if use:
            raise HTTPException(409, '反制的参与者或距离已改变，可免费结束原检定。')
        result = {'success': False, 'cancelled': True, 'reason': 'participant_or_range_changed'}
    else:
        result = resolve_bardic_counterspell_check(actor, window.bardic_check.check,
            use=use, roll_dice_func=roll_dice)
    _complete_counter_frame(window, result)
    clear_prompt(combat, window)


async def resolve_instant_cutting_words_check(db, session, combat, window, actor, *, choice, target_id):
    """Settle one decision using the original roll, then move to the next observer."""
    from services.counterspell_cutting_words_service import (
        counterspell_check_result, current_counterspell_check, resolve_counterspell_check_choice,
        skip_absent_counterspell_participants,
    )

    finished, parent = _validate_cutting_words_check(session, window)
    if (str(actor.id) != window.reactor_id or str(target_id) != finished.caster_id
            or choice not in {_pending_check_type(window), 'decline'}):
        raise HTTPException(409, '原反制检定与当前观察者已改变，请刷新。')
    if not matches(session, combat, window):
        if choice != 'decline':
            raise HTTPException(409, '原施法已变化，可免费结束原检定。')
        clear_prompt(combat, window)
        return
    actors = await _actors(db, session)
    finisher = actors.get(finished.caster_id)
    if _visible_in_range(session, combat, finisher, actors.get(parent.caster_id)) or not can_take_reaction(finisher):
        if choice != 'decline':
            raise HTTPException(409, '反制的参与者或距离已改变，可免费结束原检定。')
        _complete_counter_frame(window, {'success': False, 'cancelled': True, 'reason': 'participant_or_range_changed'})
        clear_prompt(combat, window)
        return

    check = window.cutting_words_check
    resolve_counterspell_check_choice(session, combat, actors, check, actor=actor, choice=choice,
        target_id=target_id, roll_dice_func=roll_dice)
    skip_absent_counterspell_participants(actors, check)
    if window.mode == 'exploration':
        while (next_choice := current_counterspell_check(check)) and is_ai_controlled(session, actors[next_choice.actor_id]):
            resolve_counterspell_check_choice(session, combat, actors, check, actor=actors[next_choice.actor_id],
                choice='decline', target_id=target_id, roll_dice_func=roll_dice)
            skip_absent_counterspell_participants(actors, check)
    result = counterspell_check_result(check)
    clear_prompt(combat, window)
    if result is not None:
        _complete_counter_frame(window, result)
    else:
        _install_cutting_words_prompt(session, combat, window, actors, check)


def prompt(window, actor, *, visible_caster_name=None, modes=None):
    from services.ready_enemy_weapon_shield_service import (
        ABSORB_KINDS as MOVEMENT_WEAPON_ABSORB, ABSORB_FLAG, SWEEP_SHIELD_FLAG,
        SWEEP_SHIELD_KIND as MOVEMENT_SWEEP_SHIELD, WEAPON_DEFENSE_KINDS,
    )
    from services.enemy_allied_ai_weapon_absorb_service import PROMPT_FLAGS as ALLIED_WEAPON_FLAGS, SHIELD_KIND as ALLIED_WEAPON_SHIELD
    from services.ai_spell_enemy_shield_service import ABSORB_FLAG as AI_ABSORB_FLAG, ABSORB_KIND as AI_ABSORB_KIND
    from services.ai_spell_enemy_shield_service import FLAG as AI_RAY_FLAG, KIND as AI_RAY_KIND, SPELL_FLAG as AI_SPELL_FLAG, SPELL_KIND as AI_SPELL_KIND
    from services.enemy_spell_shield_counterspell_service import ABSORB_KIND
    frame = window.stack[-1]
    name = '反制法术' if frame.spell_name == 'Counterspell' else frame.spell_name
    parent_kind = window.cast_state.get('parent_kind')
    from services.enemy_riposte_weapon_absorb_service import PROMPT_FLAGS as RIPOSTE_DEFENSE_FLAGS, SHIELD_KIND as RIPOSTE_SHIELD
    from services.enemy_active_sweep_absorb_service import PROMPT_FLAGS as SWEEP_DEFENSE_FLAGS, SHIELD_KIND as SWEEP_SHIELD
    named_shield = parent_kind in {AI_SPELL_KIND, ALLIED_WEAPON_SHIELD, 'enemy_commanders_weapon_shield', RIPOSTE_SHIELD, SWEEP_SHIELD, MOVEMENT_SWEEP_SHIELD} or (parent_kind == 'ready_enemy_weapon_shield'
        and (window.cast_state.get('parent_frame') or {}).get('source') == 'opportunity')
    movement_family = window.cast_state.get('movement_family') if parent_kind == 'ready_enemy_spell_shield' else None
    named_absorb = (parent_kind in {ABSORB_KIND, AI_ABSORB_KIND, 'incoming_rebuke_absorb',
            'enemy_hazard_absorb', 'incoming_agathys_absorb', 'enemy_active_weapon_absorb', 'enemy_allied_ai_weapon_absorb',
            'enemy_commanders_weapon_absorb', 'enemy_riposte_weapon_absorb', 'enemy_active_sweep_absorb', *MOVEMENT_WEAPON_ABSORB}
        or parent_kind == 'ready_enemy_spell_shield' and window.cast_state.get('defense') == 'absorb_elements')
    named_defense = (named_shield or named_absorb or window.cast_state.get('automatic_enemy')
        or movement_family in {'area', 'pushing', 'maneuver_drag', 'voluntary_drag', 'shove', 'linked_pushing'})
    caster_name = visible_caster_name or ((window.cast_state.get('actor_name') or '')
        if named_defense and frame.caster_id == window.caster_id else '')
    hazard_prompt = {}
    if parent_kind in {'hazard_absorb', 'enemy_hazard_absorb'}:
        hazard_prompt['hazard_absorb_counterspell'] = True
        if parent_kind == 'enemy_hazard_absorb':
            hazard_prompt.update(enemy_hazard_absorb_counterspell=True, hazard_target_id=window.caster_id)
            continuation = window.cast_state['continuation']
            if continuation['source'] == 'area_push':
                hazard_prompt['area_push_pending'] = True
            elif continuation['source'] == 'pushing' and continuation.get('movement_depth') is None:
                hazard_prompt.update(pending_pushing=True, active_aftermath_owner_id=continuation['owner_id'],
                    pending_attack_id=continuation['pending_attack_id'])
        if owner := window.pending_snapshot.get('movement_owner_id'):
            hazard_prompt['movement_owner_id'] = owner
    result = {'trigger':'spell_cast', 'instant_spell_id':window.pending_spell_id,
        **hazard_prompt,
        **({ALLIED_WEAPON_FLAGS[parent_kind]: True} if parent_kind in ALLIED_WEAPON_FLAGS else {}),
        **({'enemy_commanders_weapon_shield_counterspell': True} if parent_kind == 'enemy_commanders_weapon_shield' else {}),
        **({RIPOSTE_DEFENSE_FLAGS[parent_kind]: True} if parent_kind in RIPOSTE_DEFENSE_FLAGS else {}),
        **({SWEEP_DEFENSE_FLAGS[parent_kind]: True, 'active_after_damage_owner_id': window.cast_state['attacker_id'],
            'pending_attack_id': window.cast_state['attack_id']} if parent_kind in SWEEP_DEFENSE_FLAGS else {}),
        **({'enemy_agathys_absorb_counterspell': True, 'retaliation_target_id': window.caster_id}
            if parent_kind == 'incoming_agathys_absorb' else {}),
        **({'boss_feather_fall_counterspell': True}
            if window.cast_state.get('parent_kind') == 'boss_feather_fall' else {}),
        **({'recharge_feather_fall_counterspell': True}
            if window.cast_state.get('parent_kind') == 'recharge_feather_fall' else {}),
        **({'arcane_charge_feather_fall_counterspell': True}
            if window.cast_state.get('parent_kind') == 'arcane_charge_feather_fall' else {}),
        **({'return_feather_fall_counterspell': True,
            **({'hazard_target_id': window.pending_snapshot['target_id']} if window.cast_state.get('automatic_enemy') else {})}
            if parent_kind == 'return_feather_fall' else {}),
        **({'move_feather_fall_counterspell': True, 'movement_owner_id': window.pending_snapshot['movement_owner_id']}
            if window.cast_state.get('parent_kind') == 'move_feather_fall' else {}),
        **({'pushing_feather_fall_counterspell': True, 'pending_pushing': True,
            'active_aftermath_owner_id': window.cast_state['owner_id'], 'pending_attack_id': window.cast_state['attack_id']}
            if window.cast_state.get('parent_kind') == 'pushing_feather_fall' else {}),
        **({'linked_pushing_feather_fall_counterspell': True, 'movement_owner_id': window.cast_state['movement_owner_id']}
            if window.cast_state.get('parent_kind') == 'linked_pushing_feather_fall' else {}),
        **({'area_push_feather_fall_counterspell': True, 'area_push_pending': True,
            'movement_owner_id': window.cast_state['movement_owner_id']}
            if window.cast_state.get('parent_kind') == 'area_push_feather_fall' else {}),
        **({'reaction_move_feather_fall_counterspell': True, 'movement_owner_id': window.cast_state['movement_owner_id']}
            if window.cast_state.get('parent_kind') == 'reaction_move_feather_fall' else {}),
        **({'shove_feather_fall_counterspell': True, 'shove_fall_owner_id': window.cast_state['owner_id']}
            if window.cast_state.get('parent_kind') == 'shove_feather_fall' else {}),
        **({'active_after_damage_owner_id': window.cast_state['parent_id'],
            'pending_attack_id': window.pending_snapshot['pending_attack_id']}
            if window.cast_state.get('parent_kind') == 'active_rebuke' else {}),
        **({'active_aftermath_owner_id': window.cast_state['parent_id'],
            'pending_attack_id': window.pending_snapshot['pending_attack_id']}
            if window.cast_state.get('parent_kind') == 'active_retaliation' else {}),
        **({'ready_weapon_shield_counterspell': True, 'movement_owner_id': window.cast_state['movement_owner_id']}
            if window.cast_state.get('parent_kind') == 'ready_weapon_hit' else {}),
        **({'ready_enemy_weapon_shield_counterspell': True, 'movement_owner_id': window.cast_state['movement_owner_id']}
            if parent_kind in WEAPON_DEFENSE_KINDS else {}),
        **({ABSORB_FLAG: True} if parent_kind in MOVEMENT_WEAPON_ABSORB else {}),
        **({SWEEP_SHIELD_FLAG: True} if parent_kind == MOVEMENT_SWEEP_SHIELD else {}),
        **({'ready_enemy_spell_shield_counterspell': True, 'movement_owner_id': window.cast_state['movement_owner_id']}
            if window.cast_state.get('parent_kind') == 'ready_enemy_spell_shield' else {}),
        **({'area_push_pending': True} if movement_family == 'area' else {}),
        **({'pending_pushing': True} if movement_family == 'pushing' else {}),
        **({'maneuver_drag_pending': True} if movement_family == 'maneuver_drag' else {}),
        **({'voluntary_drag_pending': True} if movement_family == 'voluntary_drag' else {}),
        **({'shove_ready_pending': True} if movement_family == 'shove' else {}),
        **({'linked_pushing_ready_pending': True} if movement_family == 'linked_pushing' else {}),
        **({AI_RAY_FLAG: True} if parent_kind == AI_RAY_KIND else {}),
        **({'ray_progress': {'current': window.cast_state['ray_index'],
            'total': len(window.pending_snapshot['ray_sequence']['targets'])}}
            if parent_kind in {AI_RAY_KIND, AI_ABSORB_KIND} and window.cast_state.get('ray_index') else {}),
        **({AI_SPELL_FLAG: True} if parent_kind == AI_SPELL_KIND else {}),
        **({AI_ABSORB_FLAG: True} if parent_kind == AI_ABSORB_KIND else {}),
        **({'movement_owner_id': window.cast_state['movement_owner_id']}
            if window.cast_state.get('parent_kind') in {'ready_hit', 'movement_hit', 'movement_rebuke'}
            or window.cast_state.get('parent_kind') == 'ray_rebuke' and window.cast_state.get('movement_owner_id') else {}),
        'pending_reaction_id':window.reaction_id, 'combat_id':window.combat_id,
        'caster_id':frame.caster_id, 'reactor_character_id':str(actor.id), 'reactor_name':actor.name,
        'spell_name':name, 'spell_level':frame.spell_level, 'can_react':True,
        'context':f'{caster_name}正在施放{name}（{frame.spell_level}环）。反制也能被反制；已经支付的施法资源与反应保留。'
            + (' 你若使用反制，反应恢复前将无法释放准备法术。' if window.engine == 'ready' and str(actor.id) == window.caster_id else ''),
        'options': counterspell_options(actor, frame,
            modes=(window.counterspell_modes or (None,)) if modes is None else modes)}
    if window.bardic_check:
        from services.counterspell_bardic_service import bardic_counterspell_check_prompt
        _, parent, _ = _check_frames(window)
        result.update(bardic_counterspell_check_prompt(actor, window.bardic_check.check,
            reaction_id=window.reaction_id, target_id=parent.caster_id))
    elif window.cutting_words_check:
        result.update(deepcopy(window.cutting_words_prompt))
    return result


def _unavailable_prompt(pending, reason):
    result = {**pending, 'options': [], 'context': reason}
    if pending.get('type') in COUNTERSPELL_CHECKS:
        result['available_reactions'] = []
    return result


async def project(db, session, combat, actor, pending):
    window = windows(session).get(pending.get('instant_spell_id'))
    if (not window or not matches(session,combat,window) or window.outcome
            or window.reactor_id != str(actor.id) or window.reaction_id != pending.get('pending_reaction_id')):
        return _unavailable_prompt(
            {**pending, 'can_react': True}, '原施法已变化，请结束旧反应；不会新增扣费。')
    from services.combat_active_damage_service import ABSORB_PARENT, active_absorb_participants_available
    if (window.cast_state.get('parent_kind') == ABSORB_PARENT
            and not await active_absorb_participants_available(db, session, window)):
        return _unavailable_prompt(pending, '原武器伤害参与者已离场，可结束本次反制。')
    actors = await _actors(db,session)
    from services.enemy_shield_counterspell_service import KIND as ENEMY_SHIELD, participants as enemy_shield_participants
    if (window.cast_state.get('parent_kind') in {
            ENEMY_SHIELD, 'enemy_active_weapon_absorb', 'enemy_allied_ai_weapon_absorb', 'enemy_allied_ai_weapon_shield',
            'enemy_commanders_weapon_absorb', 'enemy_commanders_weapon_shield',
            'enemy_riposte_weapon_absorb', 'enemy_riposte_weapon_shield', 'enemy_active_sweep_absorb', 'enemy_active_sweep_shield'}
            and not (await enemy_shield_participants(db, session, window))[2]):
        return _unavailable_prompt(pending, '原攻击或敌方施法者已离场，可结束本次反制。')
    if window.cast_state.get('parent_kind') == 'enemy_boss_weapon_shield':
        from services.combat_enemy_boss_shield_service import participants_present
        if not participants_present(session, combat, window):
            return _unavailable_prompt(pending, '原传奇或巢穴攻击参与者已离场，可结束本次反制。')
    from services.enemy_spell_shield_counterspell_service import ENEMY_SPELL_DEFENSE_KINDS, participants as spell_shield_participants
    if window.cast_state.get('parent_kind') in ENEMY_SPELL_DEFENSE_KINDS and not (await spell_shield_participants(db, session, window))[2]:
        return _unavailable_prompt(pending, '原法术参与者已离场，可结束本次反制。')
    from services.ready_enemy_weapon_shield_service import WEAPON_DEFENSE_KINDS, participants as ready_enemy_participants
    if window.cast_state.get('parent_kind') in WEAPON_DEFENSE_KINDS and not (await ready_enemy_participants(db, session, window))[2]:
        return _unavailable_prompt(pending, '原准备攻击参与者已离场，可结束本次反制。')
    from services.ready_enemy_spell_shield_counterspell_service import KIND as READY_SPELL_SHIELD, participants as ready_spell_participants
    if window.cast_state.get('parent_kind') == READY_SPELL_SHIELD and not (await ready_spell_participants(db, session, window))[2]:
        return _unavailable_prompt(pending, '原准备法术参与者已离场，可结束本次反制。')
    from services.ai_spell_enemy_shield_service import KINDS as AI_SHIELDS, participants as ai_shield_participants
    if window.cast_state.get('parent_kind') in AI_SHIELDS and not (await ai_shield_participants(db, session, window))[2]:
        return _unavailable_prompt(pending, '原法术参与者已离场，可结束本次反制。')
    from services.weapon_shield_counterspell_service import WEAPON_SHIELD_PARENTS, participants
    if window.cast_state.get('parent_kind') in WEAPON_SHIELD_PARENTS and not (await participants(db, session, window))[1]:
        return _unavailable_prompt(pending, '原武器攻击参与者已离场，可结束本次反制。')
    if window.cast_state.get('parent_kind') in {'hazard_absorb', 'enemy_hazard_absorb', 'incoming_agathys_absorb'}:
        caster = actors.get(window.caster_id)
        if caster is None or not present_in_scene(caster, session):
            return _unavailable_prompt(pending, '原施法者已离场，可结束本次反制。')
    if window.engine == 'ready':
        from services.ready_counterspell_service import hold_matches
        if not hold_matches(actors.get(window.caster_id), window):
            return _unavailable_prompt(
                {**pending, 'can_react': True}, '原准备专注已结束，可免费结束本次反制等待。')
    if window.bardic_check:
        return _project_bardic_check(session, combat, actor, pending, window, actors)
    if window.cutting_words_check:
        from services.counterspell_cutting_words_service import counterspell_check_prompt

        try:
            finished, parent = _validate_cutting_words_check(session, window)
        except HTTPException:
            return _unavailable_prompt(pending, '原反制检定已改变，请刷新。')
        finisher = actors.get(finished.caster_id)
        if _visible_in_range(session, combat, finisher, actors.get(parent.caster_id)) or not can_take_reaction(finisher):
            return _unavailable_prompt(pending, '反制的参与者或距离已改变，可免费结束原检定。')
        live = counterspell_check_prompt(session, combat, actors, window.cutting_words_check,
            reaction_id=window.reaction_id)
        return {**pending, **live}
    frame = window.stack[-1]
    modes, reason = (counterspell_cast_modes(session, combat, actor, frame, actors)
        if str(actor.id) in actors else ([], '反制者已离开队伍。'))
    visible_caster_name = (field(actors[frame.caster_id], 'name')
        if modes and frame.caster_id != window.caster_id else None)
    result = prompt(window, actor, visible_caster_name=visible_caster_name, modes=modes)
    return result if modes else {**result, 'context': reason + ' 可放弃本次反制。'}


async def exploration_counterspell_prompt(db, session, window, actor):
    """Build the staged prompt with the same visible caster as its receipt projection."""
    caster_name = None
    if window.stack[-1].caster_id != window.caster_id:
        caster = (await _actors(db, session)).get(window.stack[-1].caster_id)
        caster_name = field(caster, 'name') if caster is not None else None
    return prompt(window, actor, visible_caster_name=caster_name)


async def project_instant_counterspell_prompt(db, session, combat, actor, window):
    """Revalidate a previously opened check in a freshly loaded context."""
    return await project(db, session, combat, actor, prompt(window, actor))


async def refresh_bardic_check_response(db, session, response):
    """Refresh each saved combat check from its exact current window, without writing."""
    checked = {}
    current_windows = None

    async def refresh(value):
        nonlocal current_windows
        if isinstance(value, list):
            return [await refresh(item) for item in value]
        if not isinstance(value, dict):
            return value
        window_id = value.get('instant_spell_id')
        reaction_id = value.get('pending_reaction_id')
        if value.get('type') not in COUNTERSPELL_CHECKS or not window_id or not reaction_id:
            return {key: await refresh(item) for key, item in value.items()}

        identity = (window_id, reaction_id)
        if identity not in checked:
            if current_windows is None:
                current_windows = windows(session)
            window = current_windows.get(window_id)
            checked[identity] = None
            if (window and window.mode == 'combat' and _pending_check_type(window) == value.get('type')
                    and not window.outcome and window.reaction_id == reaction_id and window.reactor_id):
                combat = await db.get(CombatState, window.combat_id)
                if combat is not None and str(combat.session_id) == str(session.id):
                    current = get_turn_state(combat, window.reactor_id).get('pending_spell_reaction') or {}
                    if (current.get('type') == value.get('type') and current.get('instant_spell_id') == window_id
                            and current.get('pending_reaction_id') == reaction_id):
                        actor = await db.get(Character, window.reactor_id)
                        if actor is not None:
                            checked[identity] = await project(db, session, combat, actor, current)
        return checked[identity]

    return await refresh(response)


def clear_prompt(combat, window):
    if window.reactor_id:
        state = get_turn_state(combat,window.reactor_id)
        if (state.get('pending_spell_reaction') or {}).get('instant_spell_id') == window.pending_spell_id:
            state.pop('pending_spell_reaction',None)
            save_turn_state(combat,window.reactor_id,state)
    window.reactor_id, window.reaction_id = None, None
    window.counterspell_modes = None
    window.bardic_check = None
    window.cutting_words_check = None
    window.cutting_words_fingerprint = None
    window.cutting_words_prompt = None


def record_resolution(db, session, window):
    if not window.events:
        return
    if window.mode == 'exploration':
        name = {'exploration_feather_fall': '羽落术', 'exploration_trap_shield': '护盾术',
                'exploration_mage_armor': '魔法护甲', 'exploration_sleep': '睡眠术',
                'exploration_color_spray': '七彩喷射'}.get(window.engine, '吸收元素')
        if window.engine == 'exploration_narrative_cantrip':
            name = window.stack[0].spell_name
        db.add(GameLog(session_id=session.id, role='system', log_type='system',
            content=f'探索{name}的反制结算完成。' + ('原法术生效。' if window.outcome == 'resolved' else '原法术未生效。'),
            dice_result={'type': 'instant_counterspell', 'outcome': window.outcome,
                'events': [{key: deepcopy(value) for key, value in event.items()
                    if key not in {'frame_id', 'target_frame_id'}} for event in window.events]}))
        return
    message = '反制链已结算，原法术被打断。' if window.outcome == 'countered' else (
        '反制链已结束，原施法失效。' if window.outcome == 'cancelled' else (
            '反制链已结算，准备法术成立，等待触发。' if window.engine == 'ready' else '反制链已结算，继续原法术的效果与防御选择。'))
    db.add(GameLog(session_id=session.id, role='system', log_type='combat', content=message,
        dice_result={'type': 'instant_counterspell', 'pending_spell_id': window.pending_spell_id,
            'outcome': window.outcome, 'events': deepcopy(window.events)}))


def _automatic_counterspell_allowed(actor, frame):
    return (_side(actor) != frame.side
        and (field(actor, 'class_resources', {}) or {}).get('counterspell_policy') != 'never')


async def advance(db, session, combat, window):
    actors = await _actors(db,session)
    root = actors.get(window.caster_id)
    from services.ready_counterspell_service import hold_matches
    # This parent has already completed its arrivals. If its injured actor can
    # no longer retaliate against the original enemy, close the paid spell now
    # instead of offering another counter against an impossible retaliation.
    ai_rebuke_target = actors.get(window.cast_state.get('target_id'))
    absent_ai_rebuke = window.cast_state.get('parent_kind') == 'ai_return_rebuke' and (
        ai_rebuke_target is None or not present_in_scene(ai_rebuke_target, session)
        or int(field(ai_rebuke_target, 'hp_current', 0) or 0) <= 0)
    from services.weapon_shield_counterspell_service import WEAPON_SHIELD_PARENTS, participants
    weapon_hit_absent = (window.cast_state.get('parent_kind') in WEAPON_SHIELD_PARENTS
        and not (await participants(db, session, window))[1])
    from services.enemy_shield_counterspell_service import KIND as ENEMY_SHIELD, participants as enemy_shield_participants
    enemy_weapon_absent = (window.cast_state.get('parent_kind') in {
        ENEMY_SHIELD, 'enemy_active_weapon_absorb', 'enemy_allied_ai_weapon_absorb', 'enemy_allied_ai_weapon_shield',
        'enemy_commanders_weapon_absorb', 'enemy_commanders_weapon_shield',
        'enemy_riposte_weapon_absorb', 'enemy_riposte_weapon_shield', 'enemy_active_sweep_absorb', 'enemy_active_sweep_shield'}
        and not (await enemy_shield_participants(db, session, window))[2])
    from services.enemy_spell_shield_counterspell_service import ENEMY_SPELL_DEFENSE_KINDS, participants as spell_shield_participants
    spell_shield_absent = (window.cast_state.get('parent_kind') in ENEMY_SPELL_DEFENSE_KINDS
        and not (await spell_shield_participants(db, session, window))[2])
    from services.ready_enemy_weapon_shield_service import WEAPON_DEFENSE_KINDS, participants as ready_enemy_participants
    ready_enemy_absent = (window.cast_state.get('parent_kind') in WEAPON_DEFENSE_KINDS
        and not (await ready_enemy_participants(db, session, window))[2])
    from services.ready_enemy_spell_shield_counterspell_service import KIND as READY_SPELL_SHIELD, participants as ready_spell_participants
    ready_spell_absent = (window.cast_state.get('parent_kind') == READY_SPELL_SHIELD
        and not (await ready_spell_participants(db, session, window))[2])
    from services.ai_spell_enemy_shield_service import KINDS as AI_SHIELDS, participants as ai_shield_participants
    ai_shield_absent = (window.cast_state.get('parent_kind') in AI_SHIELDS
        and not (await ai_shield_participants(db, session, window))[2])
    from services.combat_active_damage_service import ABSORB_PARENT, active_absorb_participants_available
    active_absorb_absent = (window.cast_state.get('parent_kind') == ABSORB_PARENT
        and not await active_absorb_participants_available(db, session, window))
    from services.combat_enemy_boss_shield_service import KIND as ENEMY_BOSS_SHIELD, participants_present
    boss_shield_absent = (window.cast_state.get('parent_kind') == ENEMY_BOSS_SHIELD
        and not participants_present(session, combat, window))
    from services.combat_action_rules_service import action_blocking_reasons
    root_blocked = (bool(action_blocking_reasons(root)) if window.engine in {'player', 'ai', 'ready', 'exploration_sleep', 'exploration_color_spray',
                        'exploration_narrative_cantrip'}
        else not can_take_reaction(root))
    if (not matches(session,combat,window) or root is None or not present_in_scene(root, session)
            or boss_shield_absent or active_absorb_absent or absent_ai_rebuke or weapon_hit_absent or enemy_weapon_absent or spell_shield_absent
            or ready_enemy_absent or ready_spell_absent or ai_shield_absent or root_blocked
            or window.engine == 'ready' and not hold_matches(root, window)):
        clear_prompt(combat,window)
        window.outcome='cancelled'
        save(session,window)
        return
    if window.cutting_words_check:
        save(session, window)
        return
    if window.bardic_check:
        return
    order = [str(row.get('character_id')) for row in combat.turn_order or []]
    identities = sorted(actors,key=lambda identity:(order.index(identity) if identity in order else len(order),identity))
    while window.stack:
        frame = window.stack[-1]
        if frame.countered:
            window.events.append({'kind':'countered','caster_id':frame.caster_id,'frame_id':frame.id})
            if len(window.stack)==1:
                window.outcome='countered'
                break
            window.stack.pop()
            continue
        candidate = next((actors[identity] for identity in identities
            if identity != frame.caster_id and identity not in frame.answered
            and (not isinstance(actors[identity], dict) and not is_ai_controlled(session, actors[identity])
                or _automatic_counterspell_allowed(actors[identity], frame))
            and not counterspell_reason(session, combat, actors[identity], frame, actors)), None)
        if candidate is not None:
            identity = str(field(candidate,'id'))
            if not isinstance(candidate,dict) and not is_ai_controlled(session,candidate):
                window.reactor_id,window.reaction_id=identity,str(uuid4())
                state=get_turn_state(combat,identity)
                modes, _ = counterspell_cast_modes(session, combat, candidate, frame, actors)
                window.counterspell_modes = modes if 'subtle' in modes else None
                state['pending_spell_reaction']=prompt(window,candidate)
                save_turn_state(combat,identity,state)
                break
            frame.answered.append(identity)
            _spend(session,combat,candidate,frame,window)
            continue
        if len(window.stack)==1:
            window.outcome='resolved'
            break
        finished, parent = window.stack[-1], window.stack[-2]
        finisher = actors.get(finished.caster_id)
        if _visible_in_range(session,combat,finisher,actors.get(parent.caster_id)) or not can_take_reaction(finisher):
            result={'success':False,'cancelled':True,'reason':'participant_or_range_changed'}
        else:
            result=await resolve_counterspell_result(db,session,combat,caster=finisher,
                countered_spell_level=parent.spell_level,counterspell_slot_level=finished.spell_level,roll_dice_func=roll_dice)
            if _open_cutting_words_check(session, combat, window, actors, finished, parent, result):
                break
            if _open_bardic_check(session, combat, window, finisher, result):
                break
        _complete_counter_frame(window, result)
    save(session,window)


async def cancelled_result(db,session,combat,caster,pending,window):
    if window.engine == 'player' and window.cast_state.get('parent_kind') == 'wild_magic_fireball':
        from services.combat_wild_magic_continuation_service import finish_countered_child
        return await finish_countered_child(db, session=session, combat=combat,
            caster=caster, pending=pending, window=window)
    from services.combat_spell_hit_reaction_service import _cancel_spell
    from services.concentration_identity_service import INSTANCE_KEY
    from services.combat_concentration_effect_service import set_concentration_with_cleanup
    if window.concentration_id and (caster.class_resources or {}).get(INSTANCE_KEY,{}).get('id')==window.concentration_id:
        await set_concentration_with_cleanup(db,session,caster,None)
    previous = deepcopy(get_turn_state(combat, window.caster_id)) if root_pending(combat, window) is None else None
    result=_cancel_spell(combat,str(caster.id),pending,caster=caster)
    if previous is not None:
        # A stale window must not remove or charge a different saved command.
        save_turn_state(combat, window.caster_id, previous)
        result.turn_state = previous
    message='法术被反制，未产生效果；已经支付的动作、法术位及材料保留。' if window.outcome=='countered' else '原施法已失效，保留已付资源并结束等待。'
    result.narration=result.mechanical_narration=message
    result.dice_detail={'counterspelled':window.outcome=='countered','counterspell_events':deepcopy(window.events),'cancelled':True}
    result.log_dice_result={**result.dice_detail,'damage':0,'heal':0}
    result.concentration_effect_updates=window.cast_state.get('concentration_effect_updates',[])
    return result


async def stage(db, *, session,combat,caster,pending,cast_state):
    if cast_state['origin'].get('source') not in {'spell_confirm', 'ready_wild_magic'} or pending.get('counterspell_checked'):
        return None
    from services.spell_component_service import subtle_spell_components
    perceptible = (cast_state['origin']['source'] != 'spell_confirm' or pending.get('metamagic') != 'subtle'
        or bool(subtle_spell_components(cast_state['spell'])))
    window = None
    if perceptible:
        from services.concentration_identity_service import INSTANCE_KEY

        concentration = (caster.class_resources or {}).get(INSTANCE_KEY, {})
        window = InstantCounterWindow(combat_id=str(combat.id), turn_token=turn_token(combat), caster_id=str(caster.id),
            pending_spell_id=pending['pending_spell_id'], cast_state=deepcopy(cast_state), pending_snapshot=deepcopy(pending),
            concentration_id=concentration.get('id') if cast_state['spell'].get('concentration')
                and pending.get('_slow_spell_roll', 0) <= 10 else None,
            stack=[LongCounterFrame(id=str(uuid4()), caster_id=str(caster.id), side='party',
                spell_name=pending['spell_name'], spell_level=pending['spell_level'])])
    pending.update(counterspell_checked=True,pending_counterspell=perceptible,cast_costs_paid=True,slot_already_consumed=True)
    state=get_turn_state(combat,caster.id)
    # Pay the action now so an own-turn bonus spell also constrains Counterspell.
    action=pending.get('action_cost','action')
    if action=='bonus': state.update(bonus_action_used=True,bonus_spell_cast=True)
    elif action=='action':
        state['action_used']=True
        if not pending['is_cantrip']: state['leveled_action_spell_cast']=True
    state['pending_spell']=deepcopy(pending)
    save_turn_state(combat,caster.id,state)
    if window is None:
        return None
    await advance(db,session,combat,window)
    if window.reactor_id:
        from services.combat_spell_hit_reaction_service import SpellHitPending
        actor=await db.get(Character,window.reactor_id)
        raise SpellHitPending(prompt(window,actor))
    save(session,window,remove=True)
    record_resolution(db, session, window)
    pending['pending_counterspell'] = False
    if window.outcome!='resolved': return await cancelled_result(db,session,combat,caster,pending,window)
    return None


async def continue_cast(db, session, combat, window):
    """Return the original command's result, including its next human choice."""
    if window.engine == 'spell_defense':
        from services.spell_defense_counterspell_service import continue_cast as continue_spell_defense
        return await continue_spell_defense(db, session, combat, window)
    if window.engine == 'defense':
        from services.defense_counterspell_service import continue_cast as continue_defense_cast
        return await continue_defense_cast(db, session, combat, window)
    if window.engine == 'ready':
        from services.ready_counterspell_service import continue_cast as continue_ready_cast
        return await continue_ready_cast(db, session, combat, window)
    if window.engine == 'ai':
        from services.ai_counterspell_service import continue_cast as continue_ai_cast
        return await continue_ai_cast(db, session, combat, window)
    from types import SimpleNamespace
    from services.combat_confirmed_spell_response_service import build_confirmed_spell_response, build_waiting_spell_response
    from services.combat_spell_confirm_service import confirm_pending_spell
    from services.combat_spell_hit_reaction_service import SpellHitPending
    from services.combat_spell_save_phase_service import SpellSavePending
    from services.combat_outcome_service import check_and_cleanup_combat_outcome
    from services.combat_banishment_return_ray_service import RayReturnPending, decorate_ray_return, ray_return_event
    from services.combat_banishment_return_spell_service import begin_spell_return
    from services.combat_command_service import remember_combat_response

    caster = await db.get(Character, window.caster_id)
    pending = deepcopy(root_pending(combat, window) or {})
    if not pending:
        window.outcome = 'cancelled'
        pending = deepcopy(window.pending_snapshot)
    if caster is None or str(caster.session_id) != str(session.id):
        window.outcome = 'cancelled'
        caster = SimpleNamespace(id=window.caster_id, name='原施法者', is_player=True,
            class_resources={}, spell_slots={}, concentration=None)
    if window.reactor_id:
        actor = await db.get(Character, window.reactor_id)
        response, event = build_waiting_spell_response(session=session, combat=combat, caster=caster,
            pending=pending, prompt=prompt(window, actor))
    else:
        from services.combat_acid_splash_service import is_acid_splash
        if window.outcome == 'resolved' and is_acid_splash(window.cast_state['spell']):
            # This window precedes every save and damage roll. Payment does not
            # make an absent original target an already-formed Acid injury.
            from services.combat_core_spell_service import resolve_target
            enemies = (session.game_state or {}).get('enemies', [])
            targets = [await resolve_target(db, enemies, str(identity))
                for identity in pending.get('target_ids') or []]
            if any(target is None or not present_in_scene(target, session) for target in targets):
                window.outcome = 'cancelled'
        # Remove before effects: a winning spell may end combat and close windows.
        save(session, window, remove=True)
        record_resolution(db, session, window)
        pending['pending_counterspell'] = False
        pending['hit_resolution'] = deepcopy(window.cast_state)  # Request-local only.
        try:
            if window.outcome != 'resolved':
                confirmed = await cancelled_result(db, session, combat, caster, pending, window)
            else:
                confirmed = await confirm_pending_spell(db, session_id=session.id, session=session,
                    combat_obj=combat, caster=caster, caster_entity_id=window.caster_id, pending=pending,
                    spell=window.cast_state['spell'], state=session.game_state or {},
                    enemies=list((session.game_state or {}).get('enemies', [])), damage_values=None,
                    check_combat_outcome_func=check_and_cleanup_combat_outcome, resume_counterspell=True)
                if confirmed.cancelled:
                    window.outcome = 'cancelled'
                    confirmed = await cancelled_result(db, session, combat, caster, pending, window)
                confirmed.log_dice_result['counterspell_events'] = deepcopy(window.events)
            from services.enemy_spell_shield_counterspell_service import attach_settled_shields, attach_settled_absorptions
            attach_settled_shields(confirmed, pending)
            attach_settled_absorptions(confirmed, pending)
            response, event = build_confirmed_spell_response(db, session=session, combat=combat,
                caster=caster, confirmed=confirmed)
            response.update(pending_save=False, pending_defense=False, reaction_prompt=None,
                pending_spell_id=window.pending_spell_id)
            response, event = await begin_spell_return(db, session=session, combat=combat, caster=caster,
                origin=window.cast_state['origin'], response=response, event=event,
                closing=bool(window.cast_state.get('closing_combat')))
        except (SpellHitPending, SpellSavePending) as waiting:
            response, event = build_waiting_spell_response(session=session, combat=combat, caster=caster,
                pending=pending, prompt=waiting.prompt)
        except RayReturnPending as waiting:
            response = waiting.response
            event = ray_return_event(caster, response)
        response = await decorate_ray_return(db, session, combat, pending, response, prompt=event.reaction_prompt)
        if response.get('return_spell'):
            event = ray_return_event(caster, response)
    origin = window.cast_state['origin']
    remember_combat_response(session, key=origin['receipt_key'], combat_id=window.combat_id,
        actor_id=window.caster_id, payload=origin['payload'], response=response)
    from services.combat_spell_save_decision_service import remember_bardic_spell_response
    await remember_bardic_spell_response(db, session=session, combat=combat, origin=origin,
        caster_response=response, prompt=event.reaction_prompt)
    return response, event


async def stage_choice(db, session, combat, actor, req):
    """Caller owns the campaign lock, authorization and outer transaction."""
    from services.combat_reaction_command_service import require_reaction_trigger
    from services.database_savepoint_service import transactional_savepoint
    incoming, _ = require_reaction_trigger(combat, actor.id, req, get_turn_state(combat, actor.id))
    window = windows(session).get(incoming.get('instant_spell_id'))
    if (not window or window.reaction_id != req.pending_reaction_id or window.reactor_id != str(actor.id)
            or window.combat_id != str(combat.id)):
        raise HTTPException(409, '反制事件已变化，请刷新当前状态。')
    check_type = _pending_check_type(window)
    allowed = (check_type or 'counterspell', 'decline')
    if (req.reaction_type not in allowed or req.pending_spell_id
            or check_type != (incoming.get('type') if incoming.get('type') in COUNTERSPELL_CHECKS else None)
            or check_type and req.spell_slot_level is not None):
        raise HTTPException(409, '该选择不属于当前反制阶段，请刷新。')
    from services.combat_recharge_absorb_service import SAVED_ABSORB_KINDS
    from services.weapon_shield_counterspell_service import WEAPON_SHIELD_PARENTS
    from services.enemy_shield_counterspell_service import KIND as ENEMY_SHIELD
    from services.enemy_spell_shield_counterspell_service import ENEMY_SPELL_DEFENSE_KINDS
    from services.ready_enemy_weapon_shield_service import WEAPON_DEFENSE_KINDS
    from services.ready_enemy_spell_shield_counterspell_service import KIND as READY_SPELL_SHIELD
    from services.ai_spell_enemy_shield_service import KINDS as AI_SHIELDS
    from services.combat_active_damage_service import ABSORB_PARENT
    saved_parent = window.cast_state.get('parent_kind') in SAVED_ABSORB_KINDS | FALL_COUNTER_PARENTS | WEAPON_SHIELD_PARENTS | AI_SHIELDS | ENEMY_SPELL_DEFENSE_KINDS | WEAPON_DEFENSE_KINDS | {
        ENEMY_SHIELD, READY_SPELL_SHIELD, ABSORB_PARENT, 'confusion_hit', 'enemy_boss_weapon_shield',
        'incoming_rebuke_absorb', 'enemy_hazard_absorb', 'incoming_agathys_absorb', 'enemy_active_weapon_absorb',
        'enemy_allied_ai_weapon_absorb', 'enemy_allied_ai_weapon_shield',
        'enemy_commanders_weapon_absorb', 'enemy_commanders_weapon_shield',
        'enemy_riposte_weapon_absorb', 'enemy_riposte_weapon_shield', 'enemy_active_sweep_absorb', 'enemy_active_sweep_shield'}
    from services.state_revision_service import COMBAT_BATCH_KEY, atomic_combat_batch
    batch = atomic_combat_batch(db) if saved_parent and not db.sync_session.info.get(COMBAT_BATCH_KEY) else nullcontext()
    with batch:
        async with transactional_savepoint(db):
            response, event = await _apply_saved_choice(db, session, combat, actor, req, incoming, window)
    return response, event


async def _apply_saved_choice(db, session, combat, actor, req, incoming, window):
    from services.combat_reaction_command_service import reaction_command_payload

    if window.cast_state.get('parent_kind') == 'confusion_hit':
        from services.combat_confusion_shield_service import require_counter_receipts

        await require_counter_receipts(db, session, combat, window, paying=req.reaction_type != 'decline')
    if window.engine == 'ready':
        from services.ready_counterspell_service import require_ready_metamagic_receipt

        require_ready_metamagic_receipt(session, combat, window.caster_id, window.pending_snapshot, window=window)
    if window.engine == 'player':
        pending = root_pending(combat, window) or {}
        from services.metamagic_service import ROLL_ORIGINS, require_metamagic_roll_receipt
        saved = window.pending_snapshot
        if saved.get('metamagic') == 'twinned' or ROLL_ORIGINS['twinned'] in saved:
            require_metamagic_roll_receipt(session, combat, window.caster_id, saved)
            if pending:
                if pending.get('metamagic') != 'twinned':
                    raise HTTPException(409, '原孪生施法的超魔选择已改变，请刷新。')
                require_metamagic_roll_receipt(session, combat, window.caster_id, pending)
        if pending.get('area_roll_origin'):
            from services.ready_weapon_shield_counterspell_service import require_area_weapon_roll_receipt
            require_area_weapon_roll_receipt(session, combat, window.caster_id, pending)
    from services.enemy_shield_counterspell_service import KIND as ENEMY_SHIELD, require_origin_receipt as require_enemy_shield
    if window.cast_state.get('parent_kind') == ENEMY_SHIELD:
        require_enemy_shield(session, window)
    from services.combat_active_damage_service import (
        ABSORB_PARENT, active_absorb_participants_available, require_active_absorb_receipts,
    )
    if window.cast_state.get('parent_kind') == ABSORB_PARENT:
        require_active_absorb_receipts(session, combat, window)
        if req.reaction_type != 'decline' and not await active_absorb_participants_available(db, session, window):
            raise HTTPException(409, '原武器伤害参与者已离场，可结束本次反制。')
    if window.cast_state.get('parent_kind') == 'enemy_active_weapon_absorb':
        from services.enemy_active_weapon_absorb_service import require_origin_receipt as require_weapon_absorb
        require_weapon_absorb(session, combat, window)
    if window.cast_state.get('parent_kind') in {'enemy_active_sweep_absorb', 'enemy_active_sweep_shield'}:
        from services.enemy_active_sweep_absorb_service import require_origin_receipt as require_sweep_defense
        require_sweep_defense(session, combat, window)
    from services.enemy_riposte_weapon_absorb_service import KINDS as RIPOSTE_DEFENSES, require_origin_receipt as require_riposte_defense
    if window.cast_state.get('parent_kind') in RIPOSTE_DEFENSES:
        require_riposte_defense(session, combat, window)
    from services.enemy_commanders_weapon_absorb_service import KINDS as COMMANDERS_DEFENSES, require_origin_receipt as require_commanded_defense
    if window.cast_state.get('parent_kind') in COMMANDERS_DEFENSES:
        require_commanded_defense(session, combat, window)
    if window.cast_state.get('parent_kind') in {'enemy_allied_ai_weapon_absorb', 'enemy_allied_ai_weapon_shield'}:
        from services.enemy_allied_ai_weapon_absorb_service import require_origin_receipt as require_allied_weapon_absorb
        require_allied_weapon_absorb(session, combat, window)
    from services.enemy_spell_shield_counterspell_service import ENEMY_SPELL_DEFENSE_KINDS, require_origin_receipt as require_spell_shield
    if window.cast_state.get('parent_kind') in ENEMY_SPELL_DEFENSE_KINDS:
        require_spell_shield(session, window)
    from services.ready_enemy_weapon_shield_service import WEAPON_DEFENSE_KINDS, require_origin_receipt as require_ready_enemy
    if window.cast_state.get('parent_kind') in WEAPON_DEFENSE_KINDS:
        await require_ready_enemy(db, session, combat, window)
    from services.ready_enemy_spell_shield_counterspell_service import KIND as READY_SPELL_SHIELD, require_origin_receipt as require_ready_spell
    if window.cast_state.get('parent_kind') == READY_SPELL_SHIELD:
        await require_ready_spell(db, session, combat, window)
    from services.ai_spell_enemy_shield_service import KINDS as AI_SHIELDS, require_ai_shield_origin
    if window.cast_state.get('parent_kind') in AI_SHIELDS:
        require_ai_shield_origin(session, combat, window)
    from services.weapon_shield_counterspell_service import WEAPON_SHIELD_PARENTS, require_origin_receipt as require_weapon_shield
    if window.cast_state.get('parent_kind') in WEAPON_SHIELD_PARENTS:
        require_weapon_shield(session, combat, window)

    from services.combat_recharge_absorb_service import SAVED_ABSORB_KINDS, require_origin_receipt
    if window.cast_state.get('parent_kind') in SAVED_ABSORB_KINDS:
        require_origin_receipt(session, window, combat=combat)
    if window.cast_state.get('parent_kind') == 'enemy_boss_weapon_shield':
        from services.combat_enemy_boss_shield_service import participants_present, require_origin_receipt as require_boss_shield
        require_boss_shield(session, window, combat=combat)
        if req.reaction_type != 'decline' and not participants_present(session, combat, window):
            raise HTTPException(409, '原传奇或巢穴攻击参与者已离场，可结束本次反制。')
    if window.cast_state.get('parent_kind') == 'incoming_rebuke_absorb':
        from services.incoming_rebuke_absorb_service import require_origin_receipt as require_rebuke_absorb
        require_rebuke_absorb(session, combat, window)
    if window.cast_state.get('parent_kind') == 'hazard_absorb':
        from services.hazard_absorb_counterspell_service import require_origin_receipt
        require_origin_receipt(session, window)
    if window.cast_state.get('parent_kind') == 'enemy_hazard_absorb':
        from services.enemy_hazard_absorb_service import require_origin_receipt
        await require_origin_receipt(db, session, combat, window)
    if window.cast_state.get('parent_kind') == 'incoming_agathys_absorb':
        from services.incoming_agathys_absorb_service import require_origin_receipt
        require_origin_receipt(session, combat, window)
    if window.cast_state.get('parent_kind') == 'boss_feather_fall':
        from services.combat_boss_feather_fall_counterspell_service import require_origin_receipt
        require_origin_receipt(session, window, combat=combat)
    if window.cast_state.get('parent_kind') == 'recharge_feather_fall':
        from services.combat_recharge_feather_fall_counterspell_service import require_origin_receipt
        require_origin_receipt(session, window, combat=combat)
    if window.cast_state.get('parent_kind') == 'arcane_charge_feather_fall':
        from services.arcane_charge_feather_fall_counterspell_service import require_origin_receipt
        require_origin_receipt(session, window, combat=combat)
    if window.cast_state.get('parent_kind') == 'return_feather_fall':
        from services.combat_banishment_return_fall_reaction_service import require_origin_receipt
        require_origin_receipt(session, window, combat=combat)
    if window.cast_state.get('parent_kind') == 'move_feather_fall':
        from services.move_feather_fall_counterspell_service import require_origin_receipt
        require_origin_receipt(session, window, combat=combat)
    if window.cast_state.get('parent_kind') == 'pushing_feather_fall':
        from services.pushing_feather_fall_counterspell_service import require_origin_receipt
        require_origin_receipt(session, window, combat=combat)
    if window.cast_state.get('parent_kind') == 'linked_pushing_feather_fall':
        from services.linked_pushing_feather_fall_counterspell_service import require_origin_receipt
        await require_origin_receipt(db, session, window, combat=combat)
    if window.cast_state.get('parent_kind') == 'area_push_feather_fall':
        from services.area_push_feather_fall_counterspell_service import require_origin_receipt
        await require_origin_receipt(db, session, window, combat=combat)
    if window.cast_state.get('parent_kind') == 'reaction_move_feather_fall':
        from services.reaction_move_feather_fall_counterspell_service import require_origin_receipt
        await require_origin_receipt(db, session, window, combat=combat)
    if window.cast_state.get('parent_kind') == 'shove_feather_fall':
        from services.shove_feather_fall_counterspell_service import require_origin_receipt
        require_origin_receipt(session, window, combat=combat)
    if window.cutting_words_check:
        await resolve_instant_cutting_words_check(db, session, combat, window, actor,
            choice=req.reaction_type, target_id=req.target_id or incoming.get('target_id'))
    elif window.bardic_check:
        await resolve_instant_counterspell_check(db, session, combat, window, actor,
            use=req.reaction_type == BARDIC_CHECK, target_id=req.target_id or incoming.get('target_id'))
    else:
        frame = window.stack[-1]
        if req.reaction_type == 'counterspell':
            projected = await project(db, session, combat, actor, incoming)
            metamagic = getattr(req, 'metamagic', None)
            if not counterspell_option_matches(projected['options'], slot_level=req.spell_slot_level, metamagic=metamagic):
                raise HTTPException(409, projected['context'] if not projected['options']
                    else '所选反制法术位或超魔已不可用；未消耗反应。')
            _spend(session, combat, actor, frame, window, slot_level=req.spell_slot_level, metamagic=metamagic)
        frame.answered.append(str(actor.id))
        clear_prompt(combat, window)
    window.choices.append({'actor_id': str(actor.id), 'event_id': req.pending_reaction_id,
        'payload': reaction_command_payload(req), 'kind': req.reaction_type})
    await advance(db, session, combat, window)
    response, event = await continue_cast(db, session, combat, window)
    answers = await remember_choices(db, session, combat, window, response)
    if window.engine == 'player' or window.cast_state.get('movement_family') == 'area':
        from services.combat_area_spell_continuation_service import bind_area_shield_after_choices
        # The finished stack can reveal a different enemy's Shield. Bind its
        # parent after saving the actual choices from this stack.
        bind_area_shield_after_choices(session, combat, event.reaction_prompt, [
            {'key': f"reaction:{choice['event_id']}", 'actor_id': choice['actor_id'], 'payload': choice['payload']}
            for choice in window.choices])
    elif window.cast_state.get('movement_family') == 'pushing':
        from services.combat_pushing_move_continuation_service import bind_pushing_shield_after_choices
        bind_pushing_shield_after_choices(session, combat, event.reaction_prompt, window.choices)
    elif window.cast_state.get('movement_family') == 'maneuver_drag':
        from services.combat_reaction_move_continuation_service import bind_maneuver_shield_after_choices
        bind_maneuver_shield_after_choices(session, combat, event.reaction_prompt, window.choices)
    elif window.cast_state.get('movement_family') == 'voluntary_drag':
        from services.combat_move_continuation_service import bind_voluntary_drag_shield_after_choices
        bind_voluntary_drag_shield_after_choices(session, combat, event.reaction_prompt, window.choices)
    elif window.cast_state.get('movement_family') == 'shove':
        from services.combat_shove_ready_continuation_service import bind_shove_shield_after_choices
        bind_shove_shield_after_choices(session, combat, event.reaction_prompt, window.choices)
    elif window.cast_state.get('movement_family') == 'linked_pushing':
        from services.combat_reaction_move_continuation_service import bind_linked_pushing_shield_after_choices
        bind_linked_pushing_shield_after_choices(session, combat, event.reaction_prompt, window.choices)
    return answers[req.pending_reaction_id], event


async def remember_choices(db, session, combat, window, response):
    from services.combat_command_service import combat_receipt, remember_combat_response
    from services.concentration_identity_service import public_class_resources
    from services.combat_move_continuation_service import public_move_state
    from services.combat_recharge_absorb_service import SAVED_ABSORB_KINDS
    from services.weapon_shield_counterspell_service import WEAPON_SHIELD_PARENTS
    from services.enemy_shield_counterspell_service import KIND as ENEMY_SHIELD
    from services.enemy_spell_shield_counterspell_service import ENEMY_SPELL_DEFENSE_KINDS
    from services.ready_enemy_weapon_shield_service import WEAPON_DEFENSE_KINDS
    from services.ready_enemy_spell_shield_counterspell_service import KIND as READY_SPELL_SHIELD
    from services.ai_spell_enemy_shield_service import KINDS as AI_SHIELDS
    parent_kind = window.cast_state.get('parent_kind')
    ready_enemy = parent_kind in WEAPON_DEFENSE_KINDS or parent_kind == READY_SPELL_SHIELD
    movement_receipt = (window.cast_state.get('area_spell_receipt') or window.cast_state.get('pushing_damage_receipt')
        or window.cast_state.get('maneuver_move_receipt') or window.cast_state.get('voluntary_move_receipt')
        or window.cast_state.get('shove_move_receipt') or window.cast_state.get('linked_pushing_move_receipt'))
    # These engines return the original window caster's turn state. Special
    # defense parents may instead return the interrupted attacker or mover.
    window_turn_state_owner = window.caster_id if (window.engine in {'player', 'ready', 'ai', 'spell_defense'}
        or (window.engine == 'defense' and parent_kind is None)) else None
    caster_turn_state_owner = response.get('_turn_state_owner_id', window_turn_state_owner)
    answers = {}
    for choice in window.choices:
        actor = await db.get(Character, choice['actor_id'])
        answer = {**response, 'reaction_type': choice['kind'], 'reaction_resolved': True,
            'pending_reaction_id': choice['event_id'], 'remaining_slots': dict(actor.spell_slots or {}) if actor else {},
            'class_resources': public_class_resources(actor) if actor else {},
            'caster_turn_state': response.get('turn_state'),
            '_caster_turn_state_owner_id': caster_turn_state_owner,
            '_turn_state_owner_id': choice['actor_id'],
            'turn_state': public_move_state(get_turn_state(combat, choice['actor_id']))}
        key = f"reaction:{choice['event_id']}"
        if window.cast_state.get('automatic_enemy') or parent_kind in {
                'enemy_hazard_absorb', 'incoming_agathys_absorb', 'enemy_allied_ai_weapon_absorb', 'enemy_allied_ai_weapon_shield',
                'confusion_hit',
                'enemy_commanders_weapon_absorb', 'enemy_commanders_weapon_shield',
                'enemy_riposte_weapon_absorb', 'enemy_riposte_weapon_shield', 'enemy_active_sweep_absorb', 'enemy_active_sweep_shield'}:
            follow = None  # Each stack choice is refreshed from the paid parent on every decision.
        elif window.cast_state.get('ai_ready_turn'):
            from services.ai_counterspell_service import identity
            follow = identity(window.combat_id, window.turn_token)
        else:
            follow = movement_receipt if ready_enemy else window.cast_state['origin']['receipt_key']
        remember_combat_response(session, key=key, combat_id=window.combat_id,
            actor_id=choice['actor_id'], payload=choice['payload'], response=answer, follow_spell_receipt=follow)
        if follow and (window.cast_state.get('ai_ready_turn') or movement_receipt or parent_kind in SAVED_ABSORB_KINDS | FALL_COUNTER_PARENTS
                | WEAPON_SHIELD_PARENTS | AI_SHIELDS | ENEMY_SPELL_DEFENSE_KINDS
                | {ENEMY_SHIELD, 'incoming_rebuke_absorb', 'enemy_active_weapon_absorb'}):
            answer = await replay_following_spell(db, session, combat_receipt(session, key), answer)
        answers[choice['event_id']] = answer
    return answers


async def replay_following_spell(db, session, record, previous):
    """Read the latest cast receipt after authenticating the original reaction.

    The private link survives closing the counter window. Never execute a spell
    again or resurrect an evicted receipt while following Shield/save/ray choices.
    """
    from models import CombatState
    from services.combat_command_service import combat_receipt, without_closed_move_spell_prompt
    from services.combat_move_continuation_service import public_move_state
    from services.concentration_identity_service import public_class_resources
    from services.ai_spell_enemy_shield_service import ABSORB_KIND as AI_ABSORB_KIND, KINDS as AI_SHIELDS, require_ai_shield_followup
    parent, seen, defense, followed_state = record, set(), None, None
    parent_key, followed_state_owner = None, None
    # A counter of Shield follows the defense, which in turn follows its paid
    # attack spell. Bounded traversal cannot revive an evicted or cyclic receipt.
    for _ in range(16):
        saved = parent.response or {}
        effect = saved.get('reaction_effect') or {}
        if (saved.get('reaction_type') in {'shield', 'absorb_elements', 'feather_fall'}
                or parent.follow_spell_receipt and effect.get('type') == 'shield'
                and (effect.get('ray_index') or effect.get('source') in AI_SHIELDS | {'enemy_ready_spell'})
                or parent.follow_spell_receipt and effect.get('type') == 'absorb_elements'
                and (effect.get('source') == AI_ABSORB_KIND
                    or effect.get('source') in {'enemy_spell', 'enemy_ready_spell'} and effect.get('acid_target_id'))):
            defense = deepcopy(effect) if effect else None
        if not parent.follow_spell_receipt:
            break
        key = parent.follow_spell_receipt
        if key in seen:
            raise HTTPException(409, '施法回执关系已失效，请刷新战斗状态。')
        seen.add(key)
        prior = parent
        parent = combat_receipt(session, key)
        parent_key = key
        if parent is None or parent.response is None or parent.combat_id != record.combat_id:
            raise HTTPException(409, '该施法已处理，详细回执已过期；请刷新战斗状态。')
        if effect.get('source') in AI_SHIELDS:
            require_ai_shield_followup(prior, parent)
        if len(seen) == 1:
            followed_state = deepcopy(without_closed_move_spell_prompt(parent.response).get('turn_state'))
            followed_state_owner = parent.response.get('_turn_state_owner_id', parent.actor_character_id)
    else:
        raise HTTPException(409, '施法回执关系过长，请刷新战斗状态。')
    answer = deepcopy(without_closed_move_spell_prompt(parent.response))
    if parent_key is not None:
        from services.enemy_active_sweep_absorb_service import require_waiting_replay as require_sweep_replay
        from services.enemy_active_weapon_absorb_service import require_waiting_replay

        await require_waiting_replay(db, session, parent_key, answer)
        await require_sweep_replay(db, session, parent_key, answer)
    voluntary_move = parent_key is not None and parent_key.startswith('move:')
    shoved = (parent_key is not None and parent_key.startswith('turn-command:') and answer.get('action') == 'shove')
    if (defense or {}).get('source') == 'enemy_ready_spell' and (
            answer.get('action') == 'reaction_movement' or voluntary_move or shoved):
        movement = answer
        answer = deepcopy(previous)
        if voluntary_move:
            movement['combat'] = deepcopy(previous.get('combat'))
            answer['movement_result'] = movement
        elif shoved:
            answer['shove_result'] = movement
        else:
            answer['reaction_movement_result'] = movement['reaction_effect']
        answer.update({field: movement[field] for field in ('pending_movement', 'pending_counterspell',
            'pending_defense', 'pending_damage', 'pending_save', 'reaction_prompt',
            'entity_positions', 'combat_revision', 'combat_over', 'outcome') if field in movement})
    if defense is not None:
        answer['reaction_effect'] = defense
        if not answer.get('action') and previous.get('action') == 'spell':
            answer['action'] = 'spell'
    answer.pop('ai_counter_complete', None)  # Private AI continuation checkpoint, not a public reaction field.
    answer.update(reaction_type=previous['reaction_type'], reaction_resolved=previous.get('reaction_resolved', True),
        pending_reaction_id=previous['pending_reaction_id'], caster_turn_state=followed_state,
        _caster_turn_state_owner_id=followed_state_owner)
    actor = await db.get(Character, record.actor_character_id)
    combat = await db.get(CombatState, record.combat_id)
    actor_turn = get_turn_state(combat, record.actor_character_id) if combat else None
    answer['remaining_slots'] = dict(actor.spell_slots or {}) if actor else {}
    answer['class_resources'] = public_class_resources(actor) if actor else {}
    turn_state = public_move_state(actor_turn) if actor_turn is not None else previous.get('turn_state', {})
    if isinstance(turn_state, dict) and (current := turn_state.get('pending_spell_reaction')):
        # A live choice for this actor may come from a later, independent cast.
        # Keep only a prompt tied to the followed receipt or to this stack's own choice.
        window_id = current.get('instant_spell_id')
        choice_id = current.get('pending_reaction_id')
        actor_id = record.actor_character_id
        previous_id = previous['pending_reaction_id']
        latest = answer.get('reaction_prompt') or {}
        window = windows(session).get(window_id) if window_id else None
        belongs = window and ((latest.get('instant_spell_id') == window_id
                and latest.get('pending_reaction_id') == choice_id and latest.get('reactor_character_id') == actor_id)
            or any(choice['event_id'] == previous_id and choice['actor_id'] == actor_id for choice in window.choices))
        if (not belongs or not choice_id or choice_id == previous_id or not combat
                or str(combat.session_id) != str(session.id) or window.mode != 'combat' or window.outcome
                or current.get('reactor_character_id') != actor_id or window.reactor_id != actor_id
                or window.reaction_id != choice_id or not matches(session, combat, window)):
            turn_state = {key: value for key, value in turn_state.items() if key != 'pending_spell_reaction'}
    answer['turn_state'] = turn_state
    answer['_turn_state_owner_id'] = record.actor_character_id
    # The cast receipt can hide a defender's save prompt from the caster.
    # Recover it from the defender's own receipt only while that choice is live.
    prompt = previous.get('reaction_prompt') or {}
    pending = (actor_turn or {}).get('pending_indomitable') or {}
    if (answer.get('pending_concentration') and not answer.get('reaction_prompt')
            and prompt.get('reactor_character_id') == record.actor_character_id
            and pending.get('pending_reaction_id')
            and pending['pending_reaction_id'] == prompt.get('pending_reaction_id')):
        answer.update(reaction_prompt=prompt, player_can_react=True)
    return answer


async def resolve(db, session, combat, actor, req, *, user_id):
    from services.state_revision_service import commit_revisioned
    from api.combat._shared import _broadcast_combat, _project_combat_event_for_user
    response, event = await stage_choice(db, session, combat, actor, req)
    await commit_revisioned(db, session, session_changed=True, combat_changed=True)
    if isinstance(event, dict):
        from api.combat.ai_turn import _broadcast_ai_turn_result
        await _broadcast_ai_turn_result(session, None if response.get('combat_over') else combat, db, event, user_id)
    else:
        await _broadcast_combat(session, None if response.get('combat_over') else combat, event, db=db)
    return await _project_combat_event_for_user(db, session, user_id, response)


async def exploration_ai_counterspell_request(db, session, actor, pending):
    """Derive one server choice for a saved world prompt now owned by AI."""
    from schemas.game_requests import ExplorationReactionRequest
    from services.exploration_counter_context import ExplorationCounterContext
    from services.exploration_reaction_service import pending_exploration_reaction

    conflict = '原探索反制提示或托管角色已改变，请恢复原选择。'
    actor_id = str(actor.id)
    marked = [(engine, pending[marker]) for engine, marker in EXPLORATION_COUNTERSPELL_MARKERS.items()
        if pending.get(marker)]
    if (len(marked) != 1 or not pending.get('id') or pending_exploration_reaction(session) != pending
            or pending.get('reactor_character_id') != actor_id or not is_ai_controlled(session, actor)):
        raise HTTPException(409, conflict)
    engine, identity = marked[0]
    window = windows(session).get(identity)
    context = ExplorationCounterContext(session)
    if (window is None or window.engine != engine or window.outcome or not window.stack
            or window.reactor_id != actor_id or window.reaction_id != pending['id']
            or not matches(session, context, window)):
        raise HTTPException(409, conflict)
    check = _pending_check_type(window)
    if pending.get('type') != (check or 'counterspell'):
        raise HTTPException(409, conflict)
    command = {'character_id': actor_id, 'prompt_id': pending['id'], 'reaction_type': 'decline'}
    if window.cutting_words_check:
        finished, _ = _validate_cutting_words_check(session, window)
        command['target_id'] = finished.caster_id
    elif window.bardic_check:
        _, parent, _ = _check_frames(window)
        command['target_id'] = parent.caster_id
    else:
        actors = await _actors(db, session)
        if actor_id not in actors or isinstance(actors[actor_id], dict):
            raise HTTPException(409, conflict)
        frame = window.stack[-1]
        if pending.get('caster_id') != frame.caster_id or frame.countered or actor_id in frame.answered:
            raise HTTPException(409, conflict)
        if (_automatic_counterspell_allowed(actor, frame)
                and not counterspell_reason(session, context, actor, frame, actors)
                and (slot := choose_counterspell_slot(actor.spell_slots or {}, frame.spell_level))):
            command.update(reaction_type='counterspell', spell_slot_level=slot[1])
    return ExplorationReactionRequest(**command)


async def require_exploration_ai_counterspell_choice(db, session, actor, pending, req):
    expected = await exploration_ai_counterspell_request(db, session, actor, pending)
    if req.model_dump() != expected.model_dump():
        raise HTTPException(409, '托管反制选择已改变，请恢复原反应。')


async def resume_ai(db, session, combat):
    from api.combat.schemas import ReactionRequest
    changed = False
    for window in list(windows(session).values()):
        if window.combat_id != str(combat.id) or not window.reactor_id:
            continue
        actor = await db.get(Character, window.reactor_id)
        if not actor or str(actor.session_id) != str(session.id) or not is_ai_controlled(session, actor):
            continue
        incoming = get_turn_state(combat, actor.id).get('pending_spell_reaction') or {}
        projected = await project(db, session, combat, actor, incoming)
        choice = choose_counterspell_slot(actor.spell_slots or {}, window.stack[-1].spell_level) if (
            not (window.bardic_check or window.cutting_words_check) and projected['options']
            and _automatic_counterspell_allowed(actor, window.stack[-1])) else None
        target_id = window.stack[-2 if window.bardic_check else -1].caster_id
        req = ReactionRequest(character_id=str(actor.id), combat_id=str(combat.id),
            pending_reaction_id=window.reaction_id, target_id=target_id,
            reaction_type='counterspell' if choice else 'decline', spell_slot_level=choice[1] if choice else None)
        await stage_choice(db, session, combat, actor, req)
        changed = True
    return changed


async def close_windows(db, session, combat):
    from services.combat_wild_magic_ready_service import ai_ready_wild_turn
    for window in list(windows(session).values()):
        if window.combat_id != str(combat.id):
            continue
        clear_prompt(combat, window)
        if (window.engine in {'ai', 'defense', 'spell_defense'} or window.cast_state.get('ai_ready_turn')
                or ai_ready_wild_turn(window.cast_state.get('origin'))):
            window.cast_state['closing_combat'] = True
        window.outcome = 'cancelled'
        response, _ = await continue_cast(db, session, combat, window)
        await remember_choices(db, session, combat, window, response)
