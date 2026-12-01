"""Resolve a visible, paid Feather Fall while the original exploration injury waits."""
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException

from models import Character
from schemas.instant_counterspell import InstantCounterWindow
from schemas.long_casting_reaction import LongCounterFrame
from services.combat_command_service import combat_command_fingerprint
from services.exploration_counter_context import ExplorationCounterContext
from services.feather_fall_service import FEATHER_FALL_FREE_SOURCES
from services.artificer_initiate_service import SLOT_SOURCE
from services.exploration_reaction_service import pending_exploration_reaction

ENGINE = 'exploration_feather_fall'
MARKER = '_exploration_feather_fall_counterspell'


def _conflict():
    return HTTPException(409, '羽落术的原坠落事件、反制或付款已改变，请恢复原选择。')


def root_pending(session, window):
    current = pending_exploration_reaction(session) or {}
    saved = window.cast_state.get('original')
    payment = window.cast_state.get('payment')
    request = window.cast_state.get('request')
    material = (payment or {}).get('material_cost') or {}
    source = (payment or {}).get('feather_fall_source')
    if (not saved or not payment or not request or saved['id'] != request.get('prompt_id')
            or payment.get('caster_id') != window.caster_id or payment.get('metamagic') != request.get('metamagic')
            or (request.get('spell_slot_level') is not None
                and payment.get('slot_level_number') != request['spell_slot_level'])
            or source != request.get('feather_fall_source')
            or (source in FEATHER_FALL_FREE_SOURCES and (payment.get('resource_source') != source
                or payment.get('slot_level') is not None or payment.get('slot_level_number') != 1))
            or (source == SLOT_SOURCE and (payment.get('resource_source') != source
                or not payment.get('slot_level') or request.get('spell_slot_level') is None))
            or not payment.get('reaction_spent') or material.get('spell_id') != '5e_2014:spell:feather-fall'
            or (payment.get('metamagic') == 'subtle' and payment.get('sorcery_points_paid') != 1)
            or window.pending_snapshot.get('paid_fingerprint') != combat_command_fingerprint([saved, payment, request])):
        return None
    if current == saved:
        return saved
    if (current.get(MARKER) == window.pending_spell_id
            and current.get('id') == window.cast_state.get('bound_prompt_id')
            and current.get('target_character_id') == window.caster_id):
        return saved
    return None


async def _prompt(db, session, window):
    from services.character_control_service import character_operator
    from services.instant_counterspell_service import exploration_counterspell_prompt

    reactor = await db.get(Character, window.reactor_id)
    caster = await db.get(Character, window.caster_id)
    if not reactor or not caster:
        raise _conflict()
    operator = await character_operator(db, session, reactor)
    if not operator:
        raise _conflict()
    result = await exploration_counterspell_prompt(db, session, window, reactor)
    for key in ('combat_id', 'pending_reaction_id', 'instant_spell_id'):
        result.pop(key, None)
    result.update(id=window.reaction_id, type=result.get('type') or 'counterspell', can_decline=True,
        reactor_character_name=reactor.name, reactor_user_id=operator,
        target_character_id=window.caster_id, target_character_name=caster.name,
        trigger_actor_user_id=window.cast_state['original'].get('trigger_actor_user_id'),
        **{MARKER: window.pending_spell_id})
    return result


async def project_feather_counterspell(db, session, actor, pending):
    from services.instant_counterspell_service import project, windows

    window = windows(session).get(pending.get(MARKER))
    if not window or window.engine != ENGINE:
        return {**pending, 'options': [], 'context': '原羽落反制已改变，请刷新。'}
    live = await project(db, session, ExplorationCounterContext(session), actor,
        {**pending, 'instant_spell_id': window.pending_spell_id, 'pending_reaction_id': pending['id']})
    return {**pending, 'options': live.get('options', []), 'context': live['context']}


async def _finish_or_wait(db, session, window):
    from services.instant_counterspell_service import record_resolution, save

    if window.reactor_id:
        window.cast_state['bound_prompt_id'] = window.reaction_id
        save(session, window)
        return None, await _prompt(db, session, window)
    if window.outcome not in {'resolved', 'countered', 'cancelled'}:
        raise _conflict()
    save(session, window, remove=True)
    record_resolution(db, session, window)
    return window.outcome, None


async def begin_feather_counterspell(db, session, caster, pending, req, payment):
    from services.instant_counterspell_service import advance

    context = ExplorationCounterContext(session)
    if session.combat_active or context.anchor is None:
        return 'resolved', None
    original, paid, request = deepcopy(pending), deepcopy(payment), req.model_dump()
    window = InstantCounterWindow(engine=ENGINE, mode='exploration', exploration_anchor=context.anchor,
        combat_id=context.id, turn_token=context.id, caster_id=str(caster.id), pending_spell_id=str(uuid4()),
        cast_state={'actor_name': caster.name, 'original': original, 'payment': paid, 'request': request,
            'bound_prompt_id': original['id']},
        pending_snapshot={'paid_fingerprint': combat_command_fingerprint([original, paid, request])},
        stack=[LongCounterFrame(id=str(uuid4()), caster_id=str(caster.id), side='party',
            spell_name='羽落术', spell_level=paid['slot_level_number'])])
    if root_pending(session, window) is None:
        raise _conflict()
    await advance(db, session, context, window)
    return await _finish_or_wait(db, session, window)


async def resolve_feather_counterspell(db, session, reactor, pending, req, *, automatic=False):
    from services.counterspell_bardic_service import CHOICE
    from services.instant_counterspell_service import (
        advance, clear_prompt, matches, require_exploration_ai_counterspell_choice,
        resolve_instant_counterspell_check, resolve_instant_cutting_words_check, windows,
    )
    from services.long_casting_counterspell_service import _spend, counterspell_option_matches

    context = ExplorationCounterContext(session)
    window = windows(session).get(pending.get(MARKER))
    if (not window or window.engine != ENGINE or window.outcome or not matches(session, context, window)
            or window.reactor_id != str(reactor.id) or window.reaction_id != pending['id']
            or req.prompt_id != pending['id']):
        raise _conflict()
    if automatic:
        await require_exploration_ai_counterspell_choice(db, session, reactor, pending, req)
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
        interrupted = window.stack[-1]
        if req.reaction_type == 'counterspell':
            live = await project_feather_counterspell(db, session, reactor, pending)
            if not counterspell_option_matches(live['options'], slot_level=req.spell_slot_level,
                    metamagic=req.metamagic):
                raise HTTPException(409, '所选反制方式或环位不可用，可放弃本次选择。')
            _spend(session, context, reactor, interrupted, window, slot_level=req.spell_slot_level,
                metamagic=req.metamagic)
            window.choices.append({'actor_id': str(reactor.id), 'event_id': req.prompt_id,
                'payload': req.model_dump(), 'kind': 'counterspell', 'target_id': interrupted.caster_id})
        interrupted.answered.append(str(reactor.id))
        clear_prompt(context, window)
    await advance(db, session, context, window)
    outcome, prompt = await _finish_or_wait(db, session, window)
    return outcome, prompt, deepcopy(window.cast_state['original']), deepcopy(window.cast_state['payment'])
