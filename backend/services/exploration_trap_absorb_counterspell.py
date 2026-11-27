"""Keep a paid trap Absorb Elements attached to its real exploration counterspell stack."""

from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4

from fastapi import HTTPException

from models import Character
from schemas.instant_counterspell import InstantCounterWindow
from schemas.long_casting_reaction import LongCounterFrame
from services.character_control_service import character_operator
from services.exploration_consequence_service import require_trap_absorb_consequences
from services.counterspell_bardic_service import CHOICE
from services.exploration_counter_context import ExplorationCounterContext
from services.exploration_reaction_service import pending_exploration_reaction
from services.exploration_trap_absorb_service import PARENT, require_trap_absorb_payment


ENGINE = 'exploration_trap_absorb'
COUNTER = '_exploration_trap_absorb_counterspell'


def _conflict():
    return HTTPException(409, '原探索陷阱的吸收元素或反制记录已改变，请刷新。')


def root_pending(session, window):
    """Authenticate the paid spell against the actual event still waiting in the queue."""
    if window.engine != ENGINE or window.mode != 'exploration' or not window.stack:
        return None
    original = window.cast_state.get('original_absorb_pending') or {}
    target = SimpleNamespace(id=window.caster_id)
    expected = window.reaction_id or window.cast_state.get('waiting_prompt_id')
    current = pending_exploration_reaction(session) or {}
    if not expected or current.get('id') != expected:
        return None
    try:
        payment = require_trap_absorb_payment(session, target, original)
        require_trap_absorb_consequences(session, action_id=original[PARENT]['source_action_id'],
            pending=original, waiting_prompt_id=expected)
    except HTTPException:
        return None
    root = window.stack[0]
    if (payment.get('settled_effect') or payment['fingerprint'] != window.pending_snapshot.get('payment_fingerprint')
            or original[PARENT]['anchor'] != window.exploration_anchor or root.caster_id != window.caster_id
            or root.side != 'party' or root.spell_name != '吸收元素' or root.spell_level != payment['slot_level']
            or root.metamagic != payment.get('metamagic')):
        return None
    if expected == original['id']:
        if current.get(PARENT) != original[PARENT]:
            return None
    elif current.get(COUNTER) != window.pending_spell_id or current.get('target_character_id') != window.caster_id:
        return None
    return original


async def _counter_prompt(db, session, window, target):
    from services.instant_counterspell_service import exploration_counterspell_prompt

    actor = await db.get(Character, window.reactor_id)
    if actor is None or actor.session_id not in (None, session.id):
        raise _conflict()
    operator = await character_operator(db, session, actor)
    if not operator:
        raise _conflict()
    result = await exploration_counterspell_prompt(db, session, window, actor)
    result.pop('combat_id', None)
    result.pop('instant_spell_id', None)
    result.pop('pending_reaction_id', None)
    original = window.cast_state['original_absorb_pending']
    result.update(id=window.reaction_id, type=result.get('type') or 'counterspell', can_decline=True,
        reactor_character_name=actor.name, reactor_user_id=operator,
        target_character_id=str(target.id), target_character_name=target.name,
        trigger_actor_user_id=original.get('trigger_actor_user_id'), **{COUNTER: window.pending_spell_id})
    return result


async def project_trap_absorb_counterspell(db, session, actor, pending):
    """Refresh the visible options for this saved counterspell choice without advancing it."""
    from services.instant_counterspell_service import project, windows

    window = windows(session).get(pending.get(COUNTER))
    if window is None or window.engine != ENGINE:
        return {**pending, 'options': [], 'context': '原反制记录已改变，请刷新。'}
    current = await project(db, session, ExplorationCounterContext(session), actor,
        {**pending, 'instant_spell_id': window.pending_spell_id, 'pending_reaction_id': pending.get('id')})
    return {**pending, 'options': deepcopy(current.get('options') or []),
        'can_react': current.get('can_react', True), 'context': current['context']}


def _close(db, session, window):
    from services.instant_counterspell_service import record_resolution, save

    if window.outcome not in {'resolved', 'countered', 'cancelled'}:
        raise _conflict()
    save(session, window, remove=True)
    record_resolution(db, session, window)
    return window.outcome


async def stage_trap_absorb_counterspell(db, session, target, pending):
    """Use the original paid choice before allowing damage to resume."""
    from services.instant_counterspell_service import advance, windows

    payment = require_trap_absorb_payment(session, target, pending)
    current = pending_exploration_reaction(session)
    if (current != pending or payment.get('settled_effect')
            or any(window.engine == ENGINE and
                window.cast_state.get('original_absorb_pending', {}).get('id') == pending['id']
                for window in windows(session).values())):
        raise _conflict()
    require_trap_absorb_consequences(session, action_id=pending[PARENT]['source_action_id'], pending=pending)
    context = ExplorationCounterContext(session)
    if context.anchor is None:
        return 'resolved', None
    window = InstantCounterWindow(engine=ENGINE, mode='exploration', exploration_anchor=context.anchor,
        combat_id=context.id, turn_token=context.id, caster_id=str(target.id), pending_spell_id=str(uuid4()),
        cast_state={'original_absorb_pending': deepcopy(pending), 'waiting_prompt_id': pending['id']},
        pending_snapshot={'payment_fingerprint': payment['fingerprint']},
        stack=[LongCounterFrame(id=str(uuid4()), caster_id=str(target.id), side='party',
            spell_name='吸收元素', spell_level=payment['slot_level'], metamagic=payment.get('metamagic'))])
    if root_pending(session, window) is None:
        raise _conflict()
    await advance(db, session, context, window)
    if window.reactor_id:
        return None, await _counter_prompt(db, session, window, target)
    return _close(db, session, window), None


async def advance_trap_absorb_counterspell(db, session, reactor, target, pending, req, *, automatic=False):
    """Apply precisely the current authorized counterspell and leave the injury to its caller."""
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
    require_trap_absorb_payment(session, target, original)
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
            refreshed = await project_trap_absorb_counterspell(db, session, reactor, pending)
            if not counterspell_option_matches(refreshed['options'],
                    slot_level=req.spell_slot_level, metamagic=req.metamagic):
                raise HTTPException(409, '所选反制方式或法术位已不可用，请刷新或放弃。')
            _spend(session, context, reactor, frame, window, slot_level=req.spell_slot_level, metamagic=req.metamagic)
            window.choices.append({'actor_id': str(reactor.id), 'event_id': req.prompt_id,
                'payload': req.model_dump(), 'kind': 'counterspell', 'target_id': frame.caster_id})
        frame.answered.append(str(reactor.id))
        clear_prompt(context, window)
    window.cast_state['waiting_prompt_id'] = pending['id']
    await advance(db, session, context, window)
    if window.reactor_id:
        return original, None, await _counter_prompt(db, session, window, target)
    return original, _close(db, session, window), None
