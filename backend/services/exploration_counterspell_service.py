"""Exploration long-spell reaction queues, current-controller choices and replay.

All mutations run inside the caller's campaign lock and outer transaction. GETs
only project saved choices. Reaction chains add no time or casting-action credit.
"""
from uuid import uuid4

from fastapi import HTTPException

from models import Character
from schemas.long_casting_reaction import LongCounterWindow, LongCounterFrame
from services.gameplay_domain import read_gameplay_state
from services.long_casting_service import ACTIVE, _save, reconcile_long_casting
from services.exploration_counter_context import ExplorationCounterContext, budget, save_budget
from services.counterspell_cutting_words_service import CHECK_CHOICES
from services.long_casting_counterspell_service import (
    _actors, _advance, _orphan, _prompt, _spend, long_counterspell_choice_kind, project_long_counterspell,
    counterspell_option_matches, refresh_long_counterspell_receipts, remember_long_counterspell_choice,
    resolve_long_counterspell_check, resolve_long_counterspell_cutting_words,
)


def windows(session):
    return [row for row in read_gameplay_state(session).adjudication.long_castings.values()
        if row.counter_window and row.counter_window.mode == 'exploration']


def assert_no_exploration_counterspell(session):
    state = read_gameplay_state(session).adjudication
    long_spell = any(row.counter_window and row.counter_window.mode == 'exploration'
                     for row in state.long_castings.values())
    instant_spell = any(row.engine in {'world_absorb', 'exploration_sleep', 'exploration_color_spray', 'exploration_narrative_cantrip'} for row in state.instant_counter_windows.values())
    if long_spell or instant_spell:
        raise HTTPException(409, '请先处理探索中的反制选择；尚未推进时间。')


def pending_window(session):
    return next((row for row in windows(session) if row.counter_window.reactor_id), None)


async def _remember_closed(db, session, caster, row, old_window, *, finish=False):
    from services.long_casting_action_service import refresh_long_casting_step_receipt
    from services.long_casting_service import finish_long_casting
    from services.long_spell_execution_service import resolve_long_spell
    effect = None
    # Passive simultaneous casts wait for their own operator's final confirmation.
    if old_window.step_request:
        if finish and row.phase == 'ready' and row.counter_window is None and caster:
            effect = await finish_long_casting(db, session, caster, row.id, resolve=resolve_long_spell)
            row = reconcile_long_casting(session, caster, row.id)
        refresh_long_casting_step_receipt(session, old_window.step_request, row, result=effect)
    refresh_long_counterspell_receipts(session, old_window, row)
    return row


async def pump(db, session, *, finish=False):
    """Offer at most one human decision, then retain the remaining root windows."""
    if pending_window(session):
        return
    for saved in windows(session):
        row = read_gameplay_state(session).adjudication.long_castings[saved.id]
        old_window = row.counter_window
        caster = await db.get(Character, row.caster_id)
        context = ExplorationCounterContext(session)
        if caster is None or str(caster.session_id) != str(session.id):
            row = _orphan(session, context, row)
        else:
            row = reconcile_long_casting(session, caster, row.id)
            row = await _advance(db, session, context, caster, row)
        await _remember_closed(db, session, caster, row, old_window, finish=finish)
        if row.counter_window and row.counter_window.reactor_id:
            return


async def open_exploration_counterspells(db, session, *, req=None):
    """Observe every registered cast credited in this exact shared interval."""
    from services.long_casting_clock_service import world_tick
    if session.combat_active:
        return
    tick = world_tick(session)
    clock = budget(session)
    context = ExplorationCounterContext(session)
    if context.anchor is None:
        return  # Unknown geometry cannot establish a visible 60-foot trigger.
    for row in list(read_gameplay_state(session).adjudication.long_castings.values()):
        credit = f'exploration:{tick - 1}:{row.caster_id}'
        if (row.phase not in ACTIVE or row.execution is None or row.counter_window
                or row.id in clock.observed or credit not in row.action_credits):
            continue
        clock.observed.append(row.id)
        row.counter_window = LongCounterWindow(mode='exploration', combat_id=context.id,
            turn_token=context.id, exploration_anchor=context.anchor,
            step_request=req.model_dump() if req and req.casting_id == row.id else {},
            stack=[LongCounterFrame(id=str(uuid4()), caster_id=row.caster_id, side='party',
                spell_name=row.spell_name, spell_level=row.spell_level)])
        _save(session, row)
    save_budget(session, clock)
    await pump(db, session)


async def exploration_counter_view(db, session, actor):
    row = pending_window(session)
    if not row or row.counter_window.reactor_id != str(actor.id):
        return None
    window = row.counter_window
    context = ExplorationCounterContext(session)
    if window.cutting_words_check is not None:
        pending = _prompt(row, window.stack[-1], actor, window.reaction_id,
            session=session, combat=context, actors=await _actors(db, session))
    else:
        pending = _prompt(row, window.stack[-1], actor, window.reaction_id)
    projected = await project_long_counterspell(db, session, context, actor, pending)
    origin = {'casting_id': row.id, 'pending_reaction_id': window.reaction_id,
        'expected_world_tick': budget(session).world_tick, 'context': projected['context']}
    kind = long_counterspell_choice_kind(window)
    if kind in CHECK_CHOICES:
        return {**origin, 'type': kind, 'target_id': projected['target_id'],
            'check_roll': projected['check_roll'], 'options': projected['options']}
    return {**origin, 'options': [{'label': option['label'], 'spell_slot_level': option['spell_slot_level'],
        'effect': option['effect'], 'cost': option['cost'],
        **({'metamagic': option['metamagic']} if option.get('metamagic') else {})} for option in projected['options']]}


async def stage_choice(db, session, actor, req):
    from services.combat_command_service import combat_receipt, replay_combat_response
    from services.long_casting_action_service import _response
    from services.database_savepoint_service import transactional_savepoint
    key = f'exploration-counterspell:{req.request_id}'
    old = combat_receipt(session, key)
    if old:
        if old.actor_character_id != str(actor.id):
            raise HTTPException(409, '原反应请求属于另一个角色。')
        return replay_combat_response(old, req.model_dump())
    row = pending_window(session)
    if (not row or row.id != req.casting_id or row.counter_window.reactor_id != str(actor.id)
            or row.counter_window.reaction_id != req.pending_reaction_id):
        raise HTTPException(409, '反制事件已改变，请刷新当前状态。')
    window = row.counter_window
    if req.reaction_type != 'decline' and req.expected_world_tick != budget(session).world_tick:
        raise HTTPException(409, '反应所属时段已改变，请放弃旧反应。')
    async with transactional_savepoint(db):
        context = ExplorationCounterContext(session)
        caster = await db.get(Character, row.caster_id)
        orphan = caster is None or str(caster.session_id) != str(session.id)
        if not orphan:
            row = reconcile_long_casting(session, caster, row.id)
        window = row.counter_window
        if orphan and req.reaction_type in CHECK_CHOICES:
            raise HTTPException(409, '原施法者已离场，可保留原反制检定。')
        check_result = None
        if not orphan and window.cutting_words_check is not None:
            check_result = await resolve_long_counterspell_cutting_words(db, session, context, actor, row, req)
        elif not orphan and window.check is not None:
            await resolve_long_counterspell_check(db, session, context, actor, row, req)
        elif not orphan:
            if req.reaction_type in CHECK_CHOICES or getattr(req, 'target_id', None) is not None:
                raise HTTPException(409, '当前没有对应的反制检定选择。')
            frame = window.stack[-1]
            if req.reaction_type == 'counterspell':
                projected = await exploration_counter_view(db, session, actor)
                if not projected or not counterspell_option_matches(projected['options'],
                        slot_level=req.spell_slot_level, metamagic=req.metamagic):
                    raise HTTPException(409, '所选反制方式或法术位已不可用，请刷新或放弃。')
                _spend(session, context, actor, frame, window, slot_level=req.spell_slot_level, metamagic=req.metamagic)
            frame.answered.append(str(actor.id))
            window.reactor_id, window.reaction_id = None, None
            row.counter_window = window
        row = _orphan(session, context, row) if orphan else await _advance(db, session, context, caster, row)
        row = await _remember_closed(db, session, caster, row, window, finish=True)
        await pump(db, session, finish=True)
        response = _response(row)
        if check_result is not None:
            response['counterspell_check'] = check_result
        remember_long_counterspell_choice(session, row, key=key, combat_id=context.id, actor_id=str(actor.id),
            payload=req.model_dump(), response=response)
        return response


async def resume_ai_exploration_counterspells(db, session):
    from services.character_control_service import is_ai_controlled
    from services.combat_reaction_service import choose_counterspell_slot
    from schemas.long_casting_reaction import ExplorationCounterChoice
    # Every successful choice consumes/declines a distinct saved trigger.
    while row := pending_window(session):
        window = row.counter_window
        actor = await db.get(Character, window.reactor_id)
        if not actor or str(actor.session_id) != str(session.id) or not is_ai_controlled(session, actor):
            return
        view = await exploration_counter_view(db, session, actor)
        # AI never attacks an ally's spell; human same-side choices stay available.
        check = long_counterspell_choice_kind(window) in CHECK_CHOICES
        decline = (check or not view['options'] or window.stack[-1].side == 'party'
            or (actor.class_resources or {}).get('counterspell_policy') == 'never')
        slot = None if decline else choose_counterspell_slot(actor.spell_slots or {}, window.stack[-1].spell_level)
        req = ExplorationCounterChoice(request_id=window.reaction_id, character_id=str(actor.id),
            casting_id=row.id, pending_reaction_id=window.reaction_id, expected_world_tick=budget(session).world_tick,
            reaction_type='counterspell' if slot else 'decline', spell_slot_level=slot[1] if slot else None,
            target_id=view.get('target_id') if check else None)
        await stage_choice(db, session, actor, req)


async def resume_ai_exploration_instant_counterspells(db, session):
    """Resume only the currently blocked, already-paid exploration spell."""
    from api.game_routes.exploration_reactions import resolve_pending_exploration_choice
    from services.character_control_service import character_operator, is_ai_controlled
    from services.exploration_reaction_service import pending_exploration_reaction
    from services.gameplay_domain import read_gameplay_state, write_gameplay_state
    from services.instant_counterspell_service import (
        EXPLORATION_SPELL_ENGINES, exploration_ai_counterspell_request, windows,
    )

    answered = set()
    while not session.combat_active and (pending := pending_exploration_reaction(session)):
        prompt_id = pending['id']
        window = next((window for window in windows(session).values()
            if window.engine in EXPLORATION_SPELL_ENGINES and window.mode == 'exploration'
            and not window.outcome and window.reaction_id == prompt_id
            and window.reactor_id == pending.get('reactor_character_id')), None)
        if window is None:
            return
        reactor = await db.get(Character, window.reactor_id)
        if reactor is None or not is_ai_controlled(session, reactor):
            return
        target = await db.get(Character, window.caster_id)
        if target is None or prompt_id in answered:
            raise HTTPException(409, '原探索反制的施法者或已保存选择已改变，请刷新。')
        request = await exploration_ai_counterspell_request(db, session, reactor, pending)
        operator = await character_operator(db, session, reactor)
        user_id = operator or pending.get('trigger_actor_user_id') or str(session.user_id)
        await resolve_pending_exploration_choice(db, session, reactor, target, pending, request,
            user_id, automatic=True)
        state = read_gameplay_state(session)
        receipt = state.adjudication.reactions.get(prompt_id)
        if receipt is None or receipt['character_id'] != str(reactor.id):
            raise HTTPException(409, '原探索反制回执已改变，请刷新。')
        receipt['automatic_counterspell'] = True
        write_gameplay_state(session, state)
        answered.add(prompt_id)
