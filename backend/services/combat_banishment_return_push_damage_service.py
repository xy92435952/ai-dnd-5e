"""Paid Ready injuries within a push wait for actual arrivals before Rebuke."""
from contextvars import ContextVar
from copy import deepcopy
from functools import wraps

from models import Character
from services.combat_banishment_return_move_service import AFTER
from services.combat_movement_frame_service import movement_frame
from services.combat_turn_state_service import get_turn_state, save_turn_state

_owner = ContextVar('return_push_owner', default=None)


def push_return_scope(execute):
    @wraps(execute)
    async def scoped(db, *, pending, **kwargs):
        origin = pending.get('attack_origin') or {}
        from services.combat_banishment_return_push_service import embedded_push_source
        from services.combat_banishment_return_nested_move_service import ready_return_source
        source = embedded_push_source(pending)
        supported = origin.get('kind') in {None, 'ai_attack'} or ready_return_source(kwargs['combat'], source)
        token = _owner.set(str(pending['target_id']) if supported else None)
        from services.combat_banishment_return_nested_move_service import _return_route_frames
        route_token = _return_route_frames.set(_return_route_frames.get() | {(str(pending['target_id']), (source or {}).get('depth', 0))}
            if supported else _return_route_frames.get())
        try:
            return await execute(db, pending=pending, **kwargs)
        finally:
            _owner.reset(token)
            _return_route_frames.reset(route_token)
    return scoped


def _owns_push(combat, owner):
    from services.combat_banishment_return_nested_move_service import ready_return_source
    frame = movement_frame(combat, owner) if owner else None
    return bool(owner and ((frame and frame.get('kind') == 'pushing'
        and ((frame.get('source') or {}).get('kind') == 'pushing' or ready_return_source(combat, frame.get('source'))))
        or _owner.get() == str(owner)))


def pushing_hit_return_pending(combat, owner):
    return _owns_push(combat, owner) and bool(get_turn_state(combat, owner).get(AFTER))


async def defer_pushing_hit_return(db, session, combat, character, pending, damage, *, receipts=()):
    from services.combat_banishment_return_reaction_move_service import reaction_returns_pending
    owner = pending.get('movement_owner_id')
    if not _owns_push(combat, owner) or not reaction_returns_pending(combat):
        return False
    from services.combat_command_service import combat_receipt
    saved_receipts = []
    for item in receipts:
        if item:
            old = combat_receipt(session, item['key'])
            saved_receipts.append({**deepcopy(item), 'actor_id': item.get('actor_id') or
                (str(old.actor_character_id) if old else str(character.id))})
    state = get_turn_state(combat, owner)
    state[AFTER] = {'target_id': str(character.id), 'pending_hit': deepcopy(pending), 'damage': damage,
        'receipts': saved_receipts}
    save_turn_state(combat, owner, state)
    return True


async def offer_pushing_hit_after_return(db, session, combat, aftermath, root):
    from services.combat_incoming_attack_service import offer_after_incoming_damage
    from services.combat_pushing_move_continuation_service import pause_pushing
    from services.combat_pushing_hazard_service import update_push_result
    owner = str(aftermath['pending']['target_id'])
    state = get_turn_state(combat, owner)
    after = state.pop(AFTER, None)
    if not after:
        return None
    save_turn_state(combat, owner, state)
    known = {row['key'] for row in aftermath['receipts']}
    aftermath['receipts'].extend(deepcopy(row) for row in after.get('receipts', []) if row['key'] not in known)
    target = await db.get(Character, after['target_id'])
    prompt = await offer_after_incoming_damage(db, session, combat, target, after['pending_hit'], after['damage']) if target else None
    if prompt:
        progress = aftermath['pushing']
        progress['result']['pending_movement'] = True
        pause_pushing(combat, aftermath['pending'], progress, prompt)
        update_push_result(combat, root, progress['result'])
    return prompt
