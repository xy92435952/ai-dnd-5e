"""Bind an exploration Shield cast to its original attack through Counterspell."""

from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4

from fastapi import HTTPException

from models import Character
from schemas.instant_counterspell import InstantCounterWindow
from schemas.long_casting_reaction import LongCounterFrame
from services.character_control_service import character_operator
from services.counterspell_bardic_service import CHOICE
from services.exploration_counter_context import ExplorationCounterContext
from services.exploration_reaction_service import pending_exploration_reaction
from services.exploration_trap_shield_service import PARENT, require_trap_shield_payment


ENGINE = 'exploration_trap_shield'
COUNTER = '_exploration_trap_shield_counterspell'


def _conflict():
    return HTTPException(409, '原陷阱护盾术或反制记录已改变，请刷新。')


def _require_queue(session, original, *, waiting_prompt_id=None):
    from services.exploration_consequence_service import require_trap_shield_consequences

    require_trap_shield_consequences(session, action_id=original[PARENT]['source_action_id'],
        pending=original, waiting_prompt_id=waiting_prompt_id)


def root_pending(session, window):
    """Verify the original request and the still-waiting attack before spending a counterspell."""
    if window.engine != ENGINE or window.mode != 'exploration' or not window.stack:
        return None
    original = window.cast_state.get('original_shield_pending') or {}
    expected = window.reaction_id or window.cast_state.get('waiting_prompt_id')
    current = pending_exploration_reaction(session) or {}
    if not expected or current.get('id') != expected:
        return None
    try:
        payment = require_trap_shield_payment(session, SimpleNamespace(id=window.caster_id), original)
        _require_queue(session, original, waiting_prompt_id=expected)
    except HTTPException:
        return None
    resource, root = payment['resource'], window.stack[0]
    if (payment.get('settled_effect') or payment['fingerprint'] != window.pending_snapshot.get('payment_fingerprint')
            or original[PARENT]['anchor'] != window.exploration_anchor or root.caster_id != window.caster_id
            or root.side != 'party' or root.spell_name != '护盾术' or root.spell_level != resource['slot_level']
            or root.metamagic != resource.get('metamagic')):
        return None
    if expected == original['id']:
        if current.get(PARENT) != original[PARENT]:
            return None
    elif current.get(COUNTER) != window.pending_spell_id or current.get('target_character_id') != window.caster_id:
        return None
    return original


async def _counter_prompt(db, session, window, target):
    from services.instant_counterspell_service import exploration_counterspell_prompt

    reactor = await db.get(Character, window.reactor_id)
    if reactor is None or reactor.session_id not in (None, session.id):
        raise _conflict()
    operator = await character_operator(db, session, reactor)
    if not operator:
        raise _conflict()
    result = await exploration_counterspell_prompt(db, session, window, reactor)
    for key in ('combat_id', 'instant_spell_id', 'pending_reaction_id'):
        result.pop(key, None)
    original = window.cast_state['original_shield_pending']
    result.update(id=window.reaction_id, type=result.get('type') or 'counterspell', can_decline=True,
        reactor_character_name=reactor.name, reactor_user_id=operator,
        target_character_id=str(target.id), target_character_name=target.name,
        trigger_actor_user_id=original.get('trigger_actor_user_id'), **{COUNTER: window.pending_spell_id})
    return result


async def project_trap_shield_counterspell(db, session, actor, pending):
    from services.instant_counterspell_service import project, windows

    window = windows(session).get(pending.get(COUNTER))
    if window is None or window.engine != ENGINE:
        return {**pending, 'options': [], 'context': '原反制记录已改变，请刷新。'}
    live = await project(db, session, ExplorationCounterContext(session), actor,
        {**pending, 'instant_spell_id': window.pending_spell_id, 'pending_reaction_id': pending.get('id')})
    return {**pending, 'options': deepcopy(live.get('options') or []),
        'can_react': live.get('can_react', True), 'context': live['context']}


async def _finish_or_wait(db, session, window, target):
    from services.instant_counterspell_service import record_resolution, save

    if window.reactor_id:
        return None, await _counter_prompt(db, session, window, target)
    if window.outcome not in {'resolved', 'countered', 'cancelled'}:
        raise _conflict()
    save(session, window, remove=True)
    record_resolution(db, session, window)
    return window.outcome, None


async def stage_trap_shield_counterspell(db, session, target, pending):
    from services.instant_counterspell_service import advance, windows

    payment = require_trap_shield_payment(session, target, pending)
    if (pending_exploration_reaction(session) != pending or payment.get('settled_effect')
            or any(window.engine == ENGINE and window.cast_state.get('original_shield_pending', {}).get('id') == pending['id']
                for window in windows(session).values())):
        raise _conflict()
    _require_queue(session, pending)
    context = ExplorationCounterContext(session)
    if context.anchor is None:
        return 'resolved', None
    resource = payment['resource']
    window = InstantCounterWindow(engine=ENGINE, mode='exploration', exploration_anchor=context.anchor,
        combat_id=context.id, turn_token=context.id, caster_id=str(target.id), pending_spell_id=str(uuid4()),
        cast_state={'original_shield_pending': deepcopy(pending), 'waiting_prompt_id': pending['id']},
        pending_snapshot={'payment_fingerprint': payment['fingerprint']},
        stack=[LongCounterFrame(id=str(uuid4()), caster_id=str(target.id), side='party',
            spell_name='护盾术', spell_level=resource['slot_level'], metamagic=resource.get('metamagic'))])
    if root_pending(session, window) is None:
        raise _conflict()
    await advance(db, session, context, window)
    return await _finish_or_wait(db, session, window, target)


async def advance_trap_shield_counterspell(db, session, reactor, target, pending, req, *, automatic=False):
    from services.instant_counterspell_service import (
        advance, clear_prompt, require_exploration_ai_counterspell_choice, resolve_instant_counterspell_check,
        resolve_instant_cutting_words_check, windows,
    )
    from services.long_casting_counterspell_service import _spend, counterspell_option_matches

    window = windows(session).get(pending.get(COUNTER))
    if (window is None or window.engine != ENGINE or window.outcome
            or pending_exploration_reaction(session) != pending
            or window.reactor_id != str(reactor.id) or window.caster_id != str(target.id)
            or window.reaction_id != pending.get('id') or req.prompt_id != pending.get('id')
            or req.character_id not in (None, str(reactor.id))):
        raise _conflict()
    original = root_pending(session, window)
    if original is None:
        raise _conflict()
    require_trap_shield_payment(session, target, original)
    if automatic:
        await require_exploration_ai_counterspell_choice(db, session, reactor, pending, req)
    context = ExplorationCounterContext(session)
    if window.cutting_words_check:
        await resolve_instant_cutting_words_check(db, session, context, window, reactor,
            choice=req.reaction_type, target_id=req.target_id)
    elif window.bardic_check:
        if req.reaction_type not in {CHOICE, 'decline'}:
            raise _conflict()
        await resolve_instant_counterspell_check(db, session, context, window, reactor,
            use=req.reaction_type == CHOICE, target_id=req.target_id)
    else:
        if req.reaction_type not in {'counterspell', 'decline'} or req.target_id is not None:
            raise _conflict()
        frame = window.stack[-1]
        if req.reaction_type == 'counterspell':
            live = await project_trap_shield_counterspell(db, session, reactor, pending)
            if not counterspell_option_matches(live['options'], slot_level=req.spell_slot_level, metamagic=req.metamagic):
                raise HTTPException(409, '所选反制方式或法术位已不可用，请刷新或放弃。')
            _spend(session, context, reactor, frame, window, slot_level=req.spell_slot_level, metamagic=req.metamagic)
            window.choices.append({'actor_id': str(reactor.id), 'event_id': req.prompt_id,
                'payload': req.model_dump(), 'kind': 'counterspell', 'target_id': frame.caster_id})
        frame.answered.append(str(reactor.id))
        clear_prompt(context, window)
    window.cast_state['waiting_prompt_id'] = pending['id']
    await advance(db, session, context, window)
    outcome, prompt = await _finish_or_wait(db, session, window, target)
    return original, outcome, prompt
