"""Suspend a paid environmental defense without consuming the saved injury."""
from contextlib import nullcontext
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException
from models import Character
from schemas.instant_counterspell import InstantCounterWindow
from schemas.long_casting_reaction import LongCounterFrame
from schemas.ws_events import CombatUpdate
from services.combat_command_service import combat_command_fingerprint, combat_receipt, remember_combat_response
from services.combat_death_save_service import turn_token
from services.combat_reaction_command_service import reaction_command_payload
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.instant_counterspell_service import advance, matches, project, prompt, record_resolution, save, windows
from services.state_revision_service import atomic_combat_batch, COMBAT_BATCH_KEY


async def stage(db, *, session, combat, character, req, pending, slot, level,
                metamagic_payment=None, resource_payment=None):
    state = get_turn_state(combat, character.id)
    if state.get('pending_defense_cast'):
        raise HTTPException(409, '已有施放中的防御法术，请先完成原反制链。')
    identity = str(uuid4())
    payment = {'slot_used': slot, 'slot_level': level, 'reaction_spent': True,
        **(metamagic_payment or {}), **(resource_payment or {})}
    window = InstantCounterWindow(engine='defense', combat_id=str(combat.id), turn_token=turn_token(combat),
        caster_id=str(character.id), pending_spell_id=identity, pending_snapshot=deepcopy(pending),
        cast_state={'parent_kind': 'hazard_absorb', 'actor_name': character.name,
            'payment': payment,
            'origin': {'receipt_key': f'reaction:{req.pending_reaction_id}', 'payload': reaction_command_payload(req)}},
        stack=[LongCounterFrame(id=str(uuid4()), caster_id=str(character.id), side='party',
            spell_name='吸收元素', spell_level=level, metamagic=payment.get('metamagic'))])
    state['pending_defense_cast'] = {'counterspell_id': identity}
    save_turn_state(combat, character.id, state)
    save(session, window)
    await advance(db, session, combat, window)
    return window


async def counter_prompt(db, session, combat, window):
    actor = await db.get(Character, window.reactor_id)
    if not actor:
        raise HTTPException(409, '原反制角色已缺失，请刷新。')
    return await project(db, session, combat, actor, prompt(window, actor))


def owns_counter_request(session, state, req):
    pending = state.get('pending_spell_reaction') or {}
    if not pending.get('hazard_absorb_counterspell') or pending.get('pending_reaction_id') != req.pending_reaction_id:
        return False
    window = windows(session).get(pending.get('instant_spell_id'))
    return bool(window and window.cast_state.get('parent_kind') == 'hazard_absorb')


def require_origin_receipt(session, window):
    origin = window.cast_state['origin']
    record = combat_receipt(session, origin['receipt_key'])
    if (not record or not record.response or record.combat_id != window.combat_id
            or record.actor_character_id != window.caster_id
            or record.fingerprint != combat_command_fingerprint(origin['payload'])
            or (record.response.get('reaction_prompt') or {}).get('instant_spell_id') != window.pending_spell_id):
        raise HTTPException(409, '原环境反应回执已缺失或改变，请刷新。')
    return record


def absorb_elements_payment_matches(window):
    cast = window.cast_state
    source = (cast.get('origin', {}).get('payload') or {}).get('absorb_elements_source')
    payment = cast.get('payment') or {}
    if source is None and payment.get('absorb_elements_source') is None:
        return payment.get('resource_source') is None
    if not window.stack or source != 'magic_initiate':
        return False
    root = window.stack[0]
    return (payment.get('absorb_elements_source') == payment.get('resource_source') == source
        and payment.get('slot_used') is None and payment.get('slot_level') == 1
        and root.caster_id == window.caster_id and root.side == 'party' and root.spell_name == '吸收元素'
        and root.spell_level == 1 and root.metamagic == payment.get('metamagic'))


def parent_matches(combat, window):
    from services.combat_hazard_absorb_service import FRAME, _fingerprint
    from services.combat_movement_frame_service import movement_frame
    from services.combat_banishment_return_hazard_service import event_for
    from services.combat_banishment_return_command_service import command_frame
    from services.combat_active_aftermath_service import FRAME as PUSHING_FRAME
    raw = window.pending_snapshot.get(FRAME) or {}
    continuation = raw.get('continuation') or {}
    position = (combat.entity_positions or {}).get(window.caster_id)
    if (raw.get('combat_id') != str(combat.id) or raw.get('target_id') != window.caster_id
            or raw.get('turn_token') != window.turn_token or raw.get('fingerprint') != _fingerprint(raw)
            or not absorb_elements_payment_matches(window)
            or position is not None and position != continuation.get('position')):
        return False
    if event_id := continuation.get('return_event_id'):
        event = event_for(combat, event_id)
        if (not event or event['target_id'] != window.caster_id or event['position'] != continuation['position']
                or event.get('hazard_wait') not in {window.pending_spell_id, window.pending_snapshot['pending_reaction_id']}
                or event.get('hazard_result') is not None):
            return False
    source = continuation['source']
    if source == 'banishment_return':
        return (command_frame(combat) or {}).get('id') == continuation['after'].get('command_id')
    if source == 'pushing' and continuation.get('movement_depth') is None:
        parent = get_turn_state(combat, continuation['owner_id']).get(PUSHING_FRAME) or {}
        pushing = parent.get('pushing') or {}
        return ((parent.get('pending') or {}).get('pending_attack_id') == continuation['pending_attack_id']
            and pushing.get('phase') == 'hazard' and pushing.get('cursor') == continuation['cursor'])
    if owner := continuation.get('movement_owner_id'):
        parent = movement_frame(combat, owner, continuation.get('movement_depth', 0)) or {}
        return parent.get('phase') == 'hazard' and parent.get('turn_token') == window.turn_token
    if source == 'arcane_charge':
        return bool(get_turn_state(combat, window.caster_id).get('arcane_charge_used'))
    return source == 'turn_start'


def finish_payment(db, session, combat, character, window):
    from services.combat_reaction_service import apply_absorb_elements_state
    state = get_turn_state(combat, window.caster_id)
    if (state.get('pending_defense_cast') or {}).get('counterspell_id') == window.pending_spell_id:
        state.pop('pending_defense_cast')
        save_turn_state(combat, window.caster_id, state)
    save(session, window, remove=True)
    record_resolution(db, session, window)
    effect = dict(window.cast_state['payment'])
    if window.events or window.outcome != 'resolved' or window.choices:
        effect.update(outcome=window.outcome, counterspelled=window.outcome == 'countered',
            counterspell_events=deepcopy(window.events))
    if window.outcome == 'resolved':
        damage_type = window.pending_snapshot['events'][0]['damage_type']
        effect.update(apply_absorb_elements_state(character, damage_type, effect['slot_level'], combat=combat))
    return effect


def settle_paid(db, session, combat, character, req, continuation, saving):
    from services.combat_banishment_service import is_banished
    from services.combat_hazard_absorb_service import _original, _require_parent
    from services.combat_temporary_hp_service import build_character_target_state
    identity = continuation['hazard_absorption_paid']
    window = windows(session).get(identity)
    if (not window or window.cast_state.get('parent_kind') != 'hazard_absorb' or window.reactor_id
            or window.outcome not in {'resolved', 'countered', 'cancelled'}
            or window.caster_id != str(character.id) or not matches(session, combat, window)
            or reaction_command_payload(req) != window.cast_state['origin']['payload']):
        raise HTTPException(409, '环境吸收元素的已付施法或原命令已改变，请刷新。')
    frame, original = _original(character, combat, window.pending_snapshot)
    if continuation != {**original, 'hazard_absorption_paid': identity} or saving != frame['save']:
        raise HTTPException(409, '原环境伤害的保存事实已改变，请刷新。')
    _require_parent(character, combat, original)
    effect = finish_payment(db, session, combat, character, window)
    continuation.pop('hazard_absorption_paid')
    continuation.update(hazard_absorption_resolved=True, hazard_absorption_effect=effect)
    if is_banished(character):
        continuation['completed_hazard'] = {**deepcopy(original['hazard']), 'applied': False,
            'cancelled': True, 'cancellation_reason': 'participant_absent', 'target_id': str(character.id),
            'target_name': character.name, 'target_type': 'character', 'hp_before': character.hp_current,
            'hp_after': character.hp_current, 'damage': 0, 'final_damage': 0, 'damage_after_save': 0,
            'saving_throw': deepcopy(saving), 'target_state': build_character_target_state(character),
            'absorb_elements': effect}


def refresh_waiting_receipts(session, window, public, *, from_reaction_id=None, hidden_origin=None,
        exclude_receipt_key=None):
    from services.gameplay_domain import read_gameplay_state, write_gameplay_state
    from services.move_feather_fall_counterspell_service import discard_spent_move_counter_prompts
    state = read_gameplay_state(session)
    for key, row in state.adjudication.combat_commands.items():
        if key == exclude_receipt_key or row.combat_id != window.combat_id or not row.response:
            continue
        if key == hidden_origin and row.response.get('pending_movement') and not row.response.get('reaction_prompt'):
            # The original caster's receipt deliberately omits a different
            # character's prompt but must still describe the paid wait.
            row.response.update(pending_counterspell=True, pending_damage=True, pending_save=False)
        refreshed = False
        for view in (row.response, row.response.get('movement_result') or {}):
            old = view.get('reaction_prompt') or {}
            original = (from_reaction_id and old.get('pending_reaction_id') == from_reaction_id
                and old.get('reactor_character_id') == window.caster_id)
            if not original and old.get('instant_spell_id') != window.pending_spell_id:
                continue
            view.update(reaction_prompt=deepcopy(public), pending_counterspell=True,
                pending_damage=True, pending_defense=True, pending_save=False)
            refreshed = True
            for name in ('banishment_return', 'turn_start_hazard'):
                detail = view.get(name) or {}
                if detail.get('pending_reaction_id') == old['pending_reaction_id']:
                    detail['pending_reaction_id'] = public['pending_reaction_id']
        if refreshed:
            discard_spent_move_counter_prompts(row.response, window)
    write_gameplay_state(session, state)


async def continue_cast(db, session, combat, window):
    from api.combat.schemas import ReactionRequest
    from services.character_control_service import character_operator
    from services.combat_hazard_decision_service import resume_hazard_save
    from services.combat_move_continuation_service import (
        finish_movement_reaction, refresh_ordinary_move_counter_receipts,
    )
    origin = window.cast_state['origin']
    original = window.pending_snapshot['hazard_absorb']
    owner = original['continuation'].get('movement_owner_id')
    character = await db.get(Character, window.caster_id)
    if window.reactor_id:
        public = await counter_prompt(db, session, combat, window)
        if owner and original['continuation'].get('source') == 'ordinary_move':
            await refresh_ordinary_move_counter_receipts(db, session, combat, window, public, owner)
        else:
            refresh_waiting_receipts(session, window, public)
        response = deepcopy(combat_receipt(session, origin['receipt_key']).response)
    elif not character or not matches(session, combat, window) or window.cast_state.get('closing_combat'):
        window.outcome = 'cancelled'
        effect = finish_payment(db, session, combat, character, window)
        response = {'action': 'reaction', 'reaction_type': 'absorb_elements', 'reaction_resolved': True,
            'pending_reaction_id': window.pending_snapshot['pending_reaction_id'], 'actor_id': window.caster_id,
            'reaction_effect': {'absorb_elements': effect}, 'reaction_prompt': None, 'cancelled': True,
            'pending_counterspell': False, 'narration': '原环境施法已失效，保留已付反应和法术位。'}
    else:
        continuation = {**deepcopy(original['continuation']), 'hazard_absorption_paid': window.pending_spell_id}
        request = ReactionRequest(**origin['payload'])

        async def resume(_session_id, _request, _db, _user_id):
            return await resume_hazard_save(db, session=session, combat=combat, character=character,
                req=request, continuation=continuation, save=deepcopy(original['save']))

        with nullcontext() if db.sync_session.info.get(COMBAT_BATCH_KEY) else atomic_combat_batch(db):
            if owner:
                operator = await character_operator(db, session, character)
                response = await finish_movement_reaction(db, session_id=str(session.id), req=request,
                    user_id=operator or session.host_user_id or session.user_id, resolve_reaction=resume,
                    saved_defense_owner=owner)
            else:
                response = await resume(str(session.id), request, db, None)
        response['pending_counterspell'] = bool((response.get('reaction_prompt') or {}).get('instant_spell_id'))
    remember_combat_response(session, key=origin['receipt_key'], combat_id=window.combat_id,
        actor_id=window.caster_id, payload=origin['payload'], response=response)
    return response, CombatUpdate(**response)
