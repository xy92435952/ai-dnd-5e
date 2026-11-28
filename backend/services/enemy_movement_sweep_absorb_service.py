"""Resume a paid secondary sweep through its original movement executor."""
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder

from models import Character, CombatState, GameLog
from schemas.instant_counterspell import InstantCounterWindow
from schemas.long_casting_reaction import LongCounterFrame
from schemas.ws_events import CombatUpdate
from services.combat_command_service import combat_command_fingerprint, combat_receipt
from services.combat_death_save_service import turn_token
from services.combat_movement_frame_service import movement_frame
from services.combat_movement_sweeping_service import FRAME, _store, primary_sweep_entries
from services.combat_reaction_service import ABSORB_ELEMENTS_DAMAGE_TYPES
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.enemy_absorb_elements_service import (
    enemy_absorb_payment_choice, pay_enemy_absorb, reaction_weapon_absorb_effect, settle_reaction_weapon_absorb,
)
from services.enemy_shield_counterspell_service import _clear_defense, _enemy
from services.instant_counterspell_service import advance, matches, prompt, save, windows
from services.enemy_sweep_shield_service import choose_sweep_shield, describe_sweep_shield, settle_sweep_shield, sweep_shield_effect
from services.ready_enemy_weapon_shield_service import (
    SWEEP_ABSORB_KIND, SWEEP_DEFENSE_KINDS, SWEEP_SHIELD_KIND, matches_ready_movement, participants,
    pending_weapon_defense_damage,
)
from services.ready_weapon_shield_counterspell_service import (
    _require_movement_receipts, capture_parent, movement_matches,
    require_area_weapon_parent_receipts, require_opportunity_ai_receipt, require_parent_receipts,
)
from services.state_revision_service import mark_session_revision_changed

_STALE = '原移动横扫的参与者、攻击或回执已改变，请刷新。'


def _frame(combat, window):
    return get_turn_state(combat, window.cast_state['parent_id']).get(FRAME)


def _marker(window):
    root = window.stack[0]
    return {'counterspell_id': window.pending_spell_id, 'fingerprint': combat_command_fingerprint({
        'combat_id': window.combat_id, 'turn_token': window.turn_token, 'caster_id': window.caster_id,
        'attack': window.cast_state['parent_frame'], 'payment': window.cast_state['payment'],
        'snapshot': window.pending_snapshot, 'root': (root.id, root.caster_id, root.spell_name, root.spell_level),
        **({'kind': SWEEP_SHIELD_KIND} if window.cast_state['parent_kind'] == SWEEP_SHIELD_KIND else {}),
    })}


def parent_matches(combat, window, *, absent=()):
    cast = window.cast_state
    if (_frame(combat, window) != cast['parent_frame']
            or get_turn_state(combat, window.caster_id).get('pending_defense_cast') != _marker(window)):
        return False
    positions = combat.entity_positions or {}
    if any(positions.get(identity) != point and not (identity in absent and positions.get(identity) is None)
            for identity, point in window.pending_snapshot['positions'].items()):
        return False
    if cast.get('movement_parent'):
        return movement_matches(combat, cast, absent=absent)
    # The first candidate is selected before the executor writes the paused result.
    parent = movement_frame(combat, cast['movement_owner_id'], cast['movement_depth'])
    return bool(parent and parent.get('turn_token') == window.turn_token) or matches_ready_movement(
        combat, cast['movement_owner_id'], cast['movement_depth'])


def bind_movement(session, combat, window):
    cast = window.cast_state
    if not parent_matches(combat, window):
        raise HTTPException(409, _STALE)
    if cast.get('movement_parent'):
        return
    owner, actor_id, frame = cast['movement_owner_id'], cast['parent_id'], cast['parent_frame']
    depth, pending = cast['movement_depth'], frame['pending']
    parent = movement_frame(combat, owner, depth)
    entries = primary_sweep_entries(parent, actor_id, pending)
    if len(entries) != 1 or entries[0].get('sweeping_attack') != frame['summary']:
        raise HTTPException(409, _STALE)
    source = (pending['attack_origin'].get('_movement_sweep_source') or {})
    attack = {'source': source.get('source') or parent['phase'],
        'context': source.get('context', {}), 'movement_owner_id': owner, 'movement_depth': depth}
    binding = capture_parent(session, combat, actor_id, attack, pending['target_id'],
        bind_attack_receipts=True, sweep=True)
    cast.update(movement_parent=binding['movement_parent'], movement_receipts=binding['movement_receipts'])
    save(session, window)


def require_origin_receipt(session, combat, window, absent):
    cast = window.cast_state
    if not cast.get('movement_parent') or not parent_matches(combat, window, absent=absent):
        raise HTTPException(409, _STALE)
    enemy = _enemy(session, window.caster_id)
    if (not get_turn_state(combat, window.caster_id).get('reaction_used')
            or (enemy is not None and (enemy.get('spell_slots') or {}).get(cast['payment']['slot_used'])
                != cast['slot_remaining'])):
        raise HTTPException(409, _STALE)
    require_parent_receipts(session, window)
    pending = cast['parent_frame']['pending']
    origin = pending['attack_origin']
    choice = origin.get('_movement_sweep_choice')
    declaration = (origin.get('_movement_sweep_source') or {}).get('declaration')
    receipts = [item for item in (choice, declaration) if item]
    receipts.extend({'key': f"reaction:{item['event_id']}", 'actor_id': item['actor_id'],
        'payload': item['payload']} for item in window.choices)
    _require_movement_receipts(session, window.combat_id, receipts)
    if choice:
        result = combat_receipt(session, choice['key']).response
        effect = result.get('reaction_effect') or {}
        if (result.get('reaction_type') != 'sweeping_attack' or effect.get('target_id') != pending['target_id']
                or (effect.get('maneuver') or {}).get('target_id') != window.caster_id
                or (result.get('dice_roll') or {}).get('rolls') != pending['sweeping_damage_roll']['rolls']):
            raise HTTPException(409, _STALE)
    root = cast['movement_parent']['frames'][-1]
    frame = root['frame']
    from services.combat_opportunity_trigger_service import AI_ORIGIN

    if frame.get('phase') == 'opportunity' and frame.get(AI_ORIGIN):
        require_opportunity_ai_receipt(session, combat, root['owner_id'])
    if frame.get('kind') == 'area_push' and (frame.get('source') or {}).get('family') == 'area':
        require_area_weapon_parent_receipts(session, combat, root['owner_id'], frame)


def paid_movement_sweep(summary):
    return ((summary.get('enemy_absorption') or {}).get('source') == SWEEP_ABSORB_KIND
        or (summary.get('enemy_shield') or {}).get('source') == SWEEP_SHIELD_KIND)


async def require_waiting_replay(db, session, key, response):
    from services.ready_enemy_weapon_shield_service import require_origin_receipt as require_origin

    move = response.get('movement_result') or response
    current_prompt = response.get('reaction_prompt') or move.get('reaction_prompt') or {}
    pending_sweep = any((row.get('sweeping_attack') or {}).get('awaiting_damage')
        and paid_movement_sweep(row.get('sweeping_attack') or {})
        for row in [*(move.get('ready_action_results') or []), *(move.get('opportunity_attacks') or [])])
    if not pending_sweep and not pending_weapon_defense_damage(current_prompt):
        return
    saved = windows(session)
    window = saved.get(current_prompt.get('instant_spell_id'))
    if window is None and pending_sweep:
        window = next((item for item in saved.values() if item.cast_state.get('parent_kind') in SWEEP_DEFENSE_KINDS
            and any(origin['key'] == key for origin in item.cast_state.get('movement_receipts', []))), None)
    if window and window.cast_state.get('parent_kind') in SWEEP_DEFENSE_KINDS:
        cast = window.cast_state
        known_keys = {origin['key'] for origin in cast.get('movement_receipts', [])}
        choice = (cast['parent_frame']['pending']['attack_origin']).get('_movement_sweep_choice')
        if choice:
            known_keys.add(choice['key'])
        known_keys.update(f"reaction:{item['event_id']}" for item in window.choices)
        if key not in known_keys:
            raise HTTPException(409, _STALE)
        combat = await db.get(CombatState, window.combat_id)
        if combat is not None:
            await require_origin(db, session, combat, window)
            return
    if pending_sweep:
        raise HTTPException(409, _STALE)


async def _settle(db, session, combat, actor, enemy, frame, window):
    from services.combat_hit_maneuver_service import apply_sweeping_damage

    shield = window.cast_state['parent_kind'] == SWEEP_SHIELD_KIND
    if shield:
        summary = settle_sweep_shield(db, session, combat, enemy, window, frame['summary'])
    else:
        hit = {'damage_components': window.pending_snapshot['damage_components']}
        settle_reaction_weapon_absorb(db, session, combat, window, enemy, hit)
        summary = {**frame['summary'], 'total_damage': hit['damage'], 'awaiting_damage': False,
            'enemy_absorption': hit['enemy_absorption']}
        if window.outcome != 'cancelled':
            summary.update(resistance_applied=any(part.get('resistance_applied')
                for part in hit['damage_resolution_components']),
                damage_resolution_components=hit['damage_resolution_components'])
    if window.outcome == 'cancelled':
        summary.update(cancelled=True, resolution='interrupted', target_state=None,
            narration='横扫次目标伤害已取消，保留原攻击及已付费用。')
    else:
        summary = await apply_sweeping_damage(db, session=session, combat=combat, character=actor,
            pending=frame['pending'], enemies=list((session.game_state or {}).get('enemies', [])), prepared=summary)
        if shield:
            describe_sweep_shield(summary, enemy)
    frame.update(phase='effects', summary=summary)
    db.add(GameLog(session_id=session.id, role='system', log_type='combat', content=summary['narration'],
        dice_result={'type': 'sweeping_attack_resolution', 'sweeping_attack': deepcopy(summary)}))
    return summary


async def stage_sweep_defense(db, session, combat, actor, frame, summary):
    from services.combat_damage_service import normalize_damage_type
    from services.combat_enemy_damage_service import enemy_target_state
    from services.spell_component_service import session_component_others

    from services.combat_hit_maneuver_service import ENEMY_SWEEP_SHIELD_POLICY
    from services.enemy_shield_service import pay_enemy_shield

    damage_type = normalize_damage_type(summary['damage_type'])
    can_absorb = damage_type in ABSORB_ELEMENTS_DAMAGE_TYPES and summary['damage_before_resistance'] > 0
    if not summary['hit'] or (ENEMY_SWEEP_SHIELD_POLICY is not True and not can_absorb):
        return None
    owner, depth, actor_id = frame['owner_id'], frame['depth'], str(actor.id)
    origin = frame['pending']['attack_origin']
    parent = movement_frame(combat, owner, depth)
    if parent and parent.get('phase') == 'opportunity' and not origin.get('_movement_sweep_source'):
        # Old already-paid opportunity sweeps may lack the accept-command witness.
        return None
    target = str(summary['target_id'])
    enemy = _enemy(session, target)
    if enemy is None or (parent is None and not matches_ready_movement(combat, owner, depth)):
        return None
    components = [{'damage': summary['damage_before_resistance'], 'damage_type': damage_type,
        'magical': summary.get('magical')}]
    others = await session_component_others(db, session)
    choice = None
    kind, spell, pay = SWEEP_ABSORB_KIND, '吸收元素', pay_enemy_absorb
    if ENEMY_SWEEP_SHIELD_POLICY is True:
        choice = choose_sweep_shield(session, combat, enemy, frame['pending']['attack_roll'], summary, component_others=others)
        if choice is not None:
            kind, spell, pay = SWEEP_SHIELD_KIND, '护盾术', pay_enemy_shield
    if choice is None and can_absorb:
        choice = enemy_absorb_payment_choice(session, combat, enemy, components, component_others=others)
    if choice is None:
        return None
    defender = get_turn_state(combat, target)
    if defender.get('pending_defense_cast'):
        raise HTTPException(409, _STALE)
    payment = pay(session, combat, enemy, choice, component_others=others)
    shield = kind == SWEEP_SHIELD_KIND
    mark_session_revision_changed(session)
    identity = str(uuid4())
    window = InstantCounterWindow(engine='defense', combat_id=str(combat.id), turn_token=turn_token(combat),
        caster_id=target, pending_spell_id=identity,
        pending_snapshot={'movement_hit_confirmation': actor_id, 'movement_owner_id': owner,
            'damage_components': deepcopy(components), 'positions': {
                identity: deepcopy((combat.entity_positions or {}).get(identity)) for identity in (actor_id, target)},
            **({'unblocked': {'total_damage': summary['total_damage'],
                'resistance_applied': summary['resistance_applied']}} if shield else {})},
        cast_state={'parent_kind': kind, 'parent_id': actor_id, 'movement_owner_id': owner,
            'movement_depth': depth, 'actor_name': enemy['name'], 'payment': payment,
            'slot_remaining': enemy['spell_slots'][payment['slot_used']]},
        stack=[LongCounterFrame(id=str(uuid4()), caster_id=target, side='enemy',
            spell_name=spell, spell_level=payment['slot_level'])])
    effect_key = 'enemy_shield' if shield else 'enemy_absorption'
    effect = sweep_shield_effect(window) if shield else reaction_weapon_absorb_effect(window)
    waiting = {**summary, 'total_damage': None, 'awaiting_damage': True, 'target_state': enemy_target_state(enemy),
        effect_key: effect, 'narration': f"横扫攻击等待{enemy['name']}的{spell}结算。"}
    frame.update(phase='enemy_shield' if shield else 'enemy_absorb', summary=jsonable_encoder(waiting))
    window.cast_state['parent_frame'] = jsonable_encoder(frame)
    _store(combat, actor_id, window.cast_state['parent_frame'])
    defender = get_turn_state(combat, target)
    defender['pending_defense_cast'] = _marker(window)
    save_turn_state(combat, target, defender)
    save(session, window)
    await advance(db, session, combat, window)
    if window.reactor_id:
        return frame['summary'], prompt(window, await db.get(Character, window.reactor_id))
    settled = await _settle(db, session, combat, actor, enemy, frame, window)
    _store(combat, actor_id, None)
    return settled, None


async def continue_cast(db, session, combat, window):
    from api.combat.schemas import ReactionRequest
    from services.combat_move_continuation_service import finish_movement_reaction, public_move_state

    cast = window.cast_state
    shield = cast['parent_kind'] == SWEEP_SHIELD_KIND
    actor, enemy, present = await participants(db, session, window)
    frame = deepcopy(_frame(combat, window))
    waiting = None
    if window.reactor_id:
        waiting = prompt(window, await db.get(Character, window.reactor_id))
        effect = sweep_shield_effect(window) if shield else reaction_weapon_absorb_effect(window)
        narration = frame['summary']['narration']
    else:
        closing = bool(cast.get('closing_combat') or not session.combat_active)
        if not frame or frame != cast['parent_frame']:
            save(session, window, remove=True)
            _clear_defense(combat, window)
            raise HTTPException(409, _STALE)
        if closing or not (present and matches(session, combat, window)):
            window.outcome = 'cancelled'
        summary = await _settle(db, session, combat, actor, enemy, frame, window)
        effect = summary['enemy_shield' if shield else 'enemy_absorption']
        narration = summary['narration']
        if closing:
            from services.ready_weapon_shield_counterspell_service import _close_parent
            _store(combat, cast['parent_id'], None)
            _close_parent(db, session, combat, window, sweeping=summary)
            response = {'action': 'reaction', 'reaction_effect': effect, 'pending_counterspell': False,
                'pending_movement': False, 'combat_over': True, 'narration': narration}
            return response, CombatUpdate(**response)
        _store(combat, cast['parent_id'], frame)

    async def result(_session_id, request, _db, _user_id):
        return {'action': 'reaction', 'reaction_type': request.reaction_type, 'reaction_resolved': True,
            'pending_reaction_id': request.pending_reaction_id, 'reaction_effect': effect,
            'pending_counterspell': bool(waiting), 'pending_defense': bool(waiting), 'pending_damage': bool(waiting),
            'reaction_prompt': waiting, 'narration': narration,
            'turn_state': public_move_state(get_turn_state(combat, request.character_id))}

    request = ReactionRequest(**window.choices[-1]['payload'])
    response = await finish_movement_reaction(db, session_id=str(session.id), req=request,
        user_id=session.host_user_id or session.user_id, resolve_reaction=result,
        saved_defense_owner=cast['movement_owner_id'])
    if waiting:
        response['reaction_prompt'] = waiting
    response['reaction_effect'] = effect
    return response, CombatUpdate(**response)
