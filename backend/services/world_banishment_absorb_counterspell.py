"""A paid world-return Absorb cast uses the real instantaneous spell stack.

The parent is a saved return injury, not a combat or a long-casting record.
Initial staging belongs to that parent's transaction. Later choices commit only
after its original injury, concentration and all receipt descendants are saved.
"""
from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4

from fastapi import HTTPException

from models import Character
from schemas.instant_counterspell import InstantCounterWindow
from schemas.long_casting_reaction import LongCounterFrame
from services.counterspell_bardic_service import CHOICE
from services.exploration_counter_context import ExplorationCounterContext
from services.exploration_reaction_service import (
    pending_exploration_reaction, persist_pending_exploration_reaction,
    clear_pending_exploration_reaction, project_saved_exploration_response,
)
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.world_banishment_return_service import journal, save_event

MARKER = '_world_absorb_counterspell'
PARENT = '_world_banishment_return'


def root_pending(session, window):
    """An altered paid parent is a conflict, never a new source to reconstruct."""
    if window.engine != 'world_absorb' or window.mode != 'exploration' or not window.stack:
        return None
    event = journal(session)['events'].get(window.cast_state.get('return_event_id'))
    if (not event or event.get('result') or event.get('absorb_resolved')
            or event.get('target_id') != window.caster_id):
        return None
    from services.world_banishment_return_absorb import require_world_return_absorb_payment
    try:
        payment = require_world_return_absorb_payment(session, event, SimpleNamespace(id=window.caster_id))
    except HTTPException:
        return None
    root = window.stack[0]
    if (payment.get('instant_spell_id') != window.pending_spell_id
            or payment.get('stamp') != window.pending_snapshot.get('payment_stamp')
            or root.caster_id != window.caster_id or root.side != 'party' or root.spell_name != '吸收元素'
            or root.spell_level != payment['slot_level'] or root.metamagic != payment.get('metamagic')):
        return None
    return event


async def _prompt(db, session, window):
    from services.character_control_service import character_operator
    from services.instant_counterspell_service import exploration_counterspell_prompt
    actor = await db.get(Character, window.reactor_id)
    if actor is None or str(actor.session_id) != str(session.id):
        raise HTTPException(409, '原反制角色不存在，请恢复原场景记录。')
    target = await db.get(Character, window.caster_id)
    result = await exploration_counterspell_prompt(db, session, window, actor)
    result.pop('combat_id', None)
    result.pop('pending_reaction_id', None)
    result.update(id=window.reaction_id, type=result.get('type') or 'counterspell', can_decline=True,
        reactor_character_name=actor.name,
        reactor_user_id=await character_operator(db, session, actor),
        target_character_id=window.caster_id,
        target_character_name=target.name if target else '原受伤角色',
        trigger_actor_user_id=window.cast_state['trigger_user_id'],
        **{MARKER: window.pending_spell_id, PARENT: window.cast_state['return_event_id']})
    return result


async def project_world_absorb_counterspell(db, session, actor, pending):
    """Read current range/components without changing the saved stack or clock."""
    from services.instant_counterspell_service import windows, project
    window = windows(session).get(pending.get(MARKER) or pending.get('instant_spell_id'))
    if not window or window.engine != 'world_absorb':
        return {**pending, 'options': [], 'context': '原反制记录已变化，请恢复原选择。'}
    result = await project(db, session, ExplorationCounterContext(session), actor,
        {**pending, 'pending_reaction_id': pending.get('id')})
    # Identity/authorization are those of the single exploration prompt.
    return {**pending, 'options': deepcopy(result.get('options') or []),
        'can_react': result.get('can_react', True), 'context': result['context']}


def _close(db, session, event, window):
    from services.instant_counterspell_service import save, record_resolution
    event['absorb_counter_outcome'] = window.outcome
    event['absorb_payment']['counterspell_events'] = deepcopy(window.events)
    save_event(session, event)
    save(session, window, remove=True)
    record_resolution(db, session, window)


async def stage_world_return_absorption(db, session, event, target, *, user_id):
    from services.instant_counterspell_service import advance, windows
    from services.world_banishment_return_absorb import require_world_return_absorb_payment
    payment = require_world_return_absorb_payment(session, event, target)
    if previous := payment.get('instant_spell_id'):
        window = windows(session).get(previous)
        if window is not None and root_pending(session, window):
            return await _prompt(db, session, window) if window.reactor_id else None
        if event.get('absorb_counter_outcome') in {'resolved', 'countered', 'cancelled'}:
            return None
        raise HTTPException(409, '原吸收反制记录缺失，请恢复原已付选择。')
    context = ExplorationCounterContext(session)
    if context.anchor is None:
        # Retained encounter geometry alone cannot establish a visible trigger.
        event['absorb_counter_outcome'] = 'resolved'
        save_event(session, event)
        return None
    identity = str(uuid4())
    payment['instant_spell_id'] = identity
    save_event(session, event)
    window = InstantCounterWindow(engine='world_absorb', mode='exploration',
        exploration_anchor=context.anchor, combat_id=context.id, turn_token=context.id,
        caster_id=str(target.id), pending_spell_id=identity,
        cast_state={'return_event_id': event['id'], 'trigger_user_id': user_id},
        pending_snapshot={'payment_stamp': payment['stamp']},
        stack=[LongCounterFrame(id=str(uuid4()), caster_id=str(target.id), side='party',
            spell_name='吸收元素', spell_level=payment['slot_level'], metamagic=payment.get('metamagic'))])
    await advance(db, session, context, window)
    if window.reactor_id:
        return await _prompt(db, session, window)
    _close(db, session, event, window)
    return None


async def resolve_counterspell_choice(db, session, reactor, pending, req, user_id, *,
                                      before_commit=None, automatic=False, defer_commit=False):
    from services.instant_counterspell_service import (
        advance, clear_prompt, require_exploration_ai_counterspell_choice, resolve_instant_counterspell_check,
        resolve_instant_cutting_words_check, windows,
    )
    from services.long_casting_counterspell_service import _spend, counterspell_option_matches
    from services.database_savepoint_service import transactional_savepoint
    from services.world_banishment_return_reaction import (
        finish_world_return_absorption, _bind_prompt, _response, _sync_receipts,
    )
    window = windows(session).get(pending.get(MARKER))
    if (not window or window.engine != 'world_absorb' or window.outcome
            or window.reactor_id != str(reactor.id) or window.reaction_id != pending.get('id')
            or req.prompt_id != pending.get('id')
            or pending.get(PARENT) != window.cast_state.get('return_event_id')
            or pending.get('target_character_id') != window.caster_id):
        raise HTTPException(409, '反制选择与原返场事件不符，请恢复原选择。')
    event = root_pending(session, window)
    if (not event or event.get('phase') != 'awaiting_choice'
            or event.get('waiting_prompt_id') != pending['id']):
        raise HTTPException(409, '已付吸收的原返场或选择记录已改变。')
    target = await db.get(Character, window.caster_id)
    if target is None or str(target.session_id) != str(session.id):
        raise HTTPException(409, '原受伤角色不存在，请恢复原返场记录。')
    async with transactional_savepoint(db):
        if automatic:
            await require_exploration_ai_counterspell_choice(db, session, reactor, pending, req)
        context = ExplorationCounterContext(session)
        if window.cutting_words_check:
            await resolve_instant_cutting_words_check(db, session, context, window, reactor,
                choice=req.reaction_type, target_id=req.target_id)
        elif window.bardic_check:
            if req.reaction_type not in {CHOICE, 'decline'}:
                raise HTTPException(409, '当前请选择是否对原反制检定使用诗人激励。')
            await resolve_instant_counterspell_check(db, session, context, window, reactor,
                use=req.reaction_type == CHOICE, target_id=req.target_id)
        else:
            if req.reaction_type not in {'counterspell', 'decline'} or req.target_id is not None:
                raise HTTPException(409, '反制选择与原返场事件不符，请恢复原选择。')
            frame = window.stack[-1]
            if req.reaction_type == 'counterspell':
                projected = await project_world_absorb_counterspell(db, session, reactor, pending)
                if not counterspell_option_matches(projected['options'],
                        slot_level=req.spell_slot_level, metamagic=req.metamagic):
                    raise HTTPException(409, '所选反制方式或法术位已不可用，请刷新或放弃。')
                _spend(session, context, reactor, frame, window, slot_level=req.spell_slot_level, metamagic=req.metamagic)
                window.choices.append({'actor_id': str(reactor.id), 'event_id': req.prompt_id,
                    'payload': req.model_dump(), 'kind': 'counterspell', 'target_id': frame.caster_id})
            frame.answered.append(str(reactor.id))
            clear_prompt(context, window)
        clear_pending_exploration_reaction(session)
        event['reaction_ids'] = list(dict.fromkeys([*(event.get('reaction_ids') or []), pending['id']]))
        save_event(session, event)
        await advance(db, session, context, window)
        if window.reactor_id:
            persist_pending_exploration_reaction(session, await _prompt(db, session, window))
            _bind_prompt(session, event)
            response = _response(session, event, target, kind='counterspell', action=req.reaction_type)
        else:
            _close(db, session, event, window)
            response = await finish_world_return_absorption(db, session, event, target,
                outcome=window.outcome, user_id=user_id)
        response = {**response, 'reaction_type': 'counterspell', 'action': req.reaction_type}
        response.pop('reaction_effect', None)
        state = read_gameplay_state(session)
        state.adjudication.reactions[pending['id']] = {'character_id': str(reactor.id),
            'reaction_type': req.reaction_type, 'indomitable_die': req.indomitable_die,
            'spell_slot_level': req.spell_slot_level, 'choice_payload': req.model_dump(), 'response': deepcopy(response),
            **({'automatic_counterspell': True} if automatic else {})}
        write_gameplay_state(session, state)
        _sync_receipts(session, event, response)
        if before_commit:
            await before_commit(project_saved_exploration_response(session, response, viewer_user_id=user_id))
    if not defer_commit:
        from services.state_revision_service import commit_revisioned
        await commit_revisioned(db, session, session_changed=True, combat_changed=False)
        from api.deps import broadcast_to_session
        from schemas.ws_events import GameplayUpdated
        await broadcast_to_session(session, GameplayUpdated(reason='world_banishment_return').with_revisions(
            session_revision=session.session_revision, combat_revision=session.combat_revision))
    return project_saved_exploration_response(session, response, viewer_user_id=user_id)
