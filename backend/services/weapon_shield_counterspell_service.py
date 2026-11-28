"""Resume a weapon hit only after its paid Shield and counters have resolved."""
from contextlib import nullcontext
from copy import deepcopy

from fastapi import HTTPException

from models import Character
from services.banishment_world_service import present_in_scene
from services.combat_command_service import combat_command_fingerprint, combat_receipt, remember_combat_response
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.concentration_identity_service import public_class_resources
from services.instant_counterspell_service import matches, project, prompt, record_resolution, save
from services.state_revision_service import COMBAT_BATCH_KEY, atomic_combat_batch

ACTIVE_WEAPON_HIT = 'active_weapon_hit'
READY_WEAPON_HIT = 'ready_weapon_hit'
WEAPON_SHIELD_PARENTS = frozenset({ACTIVE_WEAPON_HIT, READY_WEAPON_HIT})


async def stage_weapon_shield(db, session, combat, character, req, incoming, *, parent_kind, parent_context):
    from services.spell_defense_counterspell_service import stage_parent

    with nullcontext() if db.sync_session.info.get(COMBAT_BATCH_KEY) else atomic_combat_batch(db):
        return await stage_parent(db, session, combat, character, req, incoming,
            parent_context={**parent_context, 'parent_kind': parent_kind})


def parent_matches(combat, window):
    context = window.cast_state
    if context['parent_kind'] == READY_WEAPON_HIT:
        from services.ready_weapon_shield_counterspell_service import parent_matches as ready_matches
        return ready_matches(combat, window)
    from services.combat_active_hit_service import FRAME
    state = get_turn_state(combat, context['parent_id'])
    return state.get(FRAME) == context['parent_frame'] and state.get('pending_attack') == context['parent_pending']


def require_origin_receipt(session, combat, window, *, kind='shield'):
    origin = window.cast_state['origin']
    reaction_id = window.pending_snapshot.get('pending_reaction_id')
    key = origin.get('receipt_key')
    payload = origin.get('payload') or {}
    row = combat_receipt(session, key) if key else None
    response = row.response if row and row.response else {}
    pending = response.get('reaction_prompt') or {}
    if (not reaction_id or key != f'reaction:{reaction_id}'
            or payload.get('pending_reaction_id') != reaction_id or payload.get('reaction_type') != kind
            or payload.get('character_id') != window.caster_id or payload.get('combat_id') != window.combat_id
            or not row or row.combat_id != window.combat_id or row.actor_character_id != window.caster_id
            or row.fingerprint != combat_command_fingerprint(payload) or not response.get('pending_counterspell')
            or pending.get('instant_spell_id') != window.pending_spell_id
            or pending.get('pending_reaction_id') != window.reaction_id):
        spell_name = '护盾术' if kind == 'shield' else '吸收元素'
        raise HTTPException(409, f'原{spell_name}的已付反制回执已改变，请刷新。')
    context = window.cast_state
    if context['parent_kind'] == ACTIVE_WEAPON_HIT and parent_matches(combat, window):
        from services.combat_active_hit_service import require_active_weapon_shield_origin
        require_active_weapon_shield_origin(session, combat, context['parent_id'], context['parent_frame'])
    if context['parent_kind'] == READY_WEAPON_HIT and parent_matches(combat, window):
        from services.ready_weapon_shield_counterspell_service import require_parent_receipts
        require_parent_receipts(session, window)


async def participants(db, session, window):
    defender = await db.get(Character, window.caster_id)
    attacker = await db.get(Character, window.cast_state['parent_id'])
    return defender, all(
        actor is not None and str(actor.session_id) == str(session.id) and present_in_scene(actor, session)
        for actor in (defender, attacker)
    )


async def continue_cast(db, session, combat, window):
    from services.combat_move_continuation_service import public_move_state

    context = window.cast_state
    payment = deepcopy(context['payment'])
    effect = {**payment, 'hit_blocked': False}
    defender, present = await participants(db, session, window)
    waiting = bool(window.reactor_id)
    ready = context['parent_kind'] == READY_WEAPON_HIT
    if waiting:
        actor = await db.get(Character, window.reactor_id)
        next_prompt = await project(db, session, combat, actor, prompt(window, actor))
        if ready:
            from services.ready_weapon_shield_counterspell_service import wait_ready_weapon_shield as wait
        else:
            from services.combat_active_hit_service import wait_active_weapon_shield as wait
        response, event = await wait(db, session, combat, window, prompt=next_prompt, effect=effect)
    else:
        valid = present and matches(session, combat, window) and not context.get('closing_combat')
        save(session, window, remove=True)
        if not valid:
            window.outcome = 'cancelled'
        record_resolution(db, session, window)
        state = get_turn_state(combat, window.caster_id)
        if (state.get('pending_defense_cast') or {}).get('counterspell_id') == window.pending_spell_id:
            state.pop('pending_defense_cast')
            save_turn_state(combat, window.caster_id, state)
        effect.update(counterspelled=window.outcome == 'countered', cancelled=window.outcome == 'cancelled',
            counterspell_events=deepcopy(window.events))
        paid_defense = {'effect': effect, 'resolved': window.outcome == 'resolved', 'payment': payment}
        if ready:
            from services.ready_weapon_shield_counterspell_service import continue_ready_weapon_shield as finish
        else:
            from services.combat_active_hit_service import continue_active_weapon_shield as finish
        response, event = await finish(db, session, combat, window, paid_defense=paid_defense, valid=valid)

    origin = context['origin']
    owned = defender and str(defender.session_id) == str(session.id)
    response.update(reaction_type='shield', pending_counterspell=waiting, reaction_resolved=not waiting,
        pending_reaction_id=window.pending_snapshot['pending_reaction_id'],
        remaining_slots=dict(defender.spell_slots or {}) if owned else {},
        class_resources=public_class_resources(defender) if owned else {},
        turn_state=public_move_state(get_turn_state(combat, window.caster_id)))
    response.setdefault('reaction_effect', effect)
    remember_combat_response(session, key=origin['receipt_key'], combat_id=window.combat_id,
        actor_id=window.caster_id, payload=origin['payload'], response=response)
    return response, event
