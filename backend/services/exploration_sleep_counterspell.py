"""Counterspell continuation for a paid exploration area spell, using the shared stack."""
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException
from pydantic import ValidationError

from models import Character
from schemas.exploration_sleep import ExplorationColorSprayCommand, ExplorationSleepCommand
from schemas.instant_counterspell import InstantCounterWindow
from schemas.narrative_cantrip import (
    CantripIntent, DisguiseSelfCast, ExplorationCureWoundsCast, ExplorationDispelCast, ExplorationHideousLaughterCast,
)
from schemas.long_casting_reaction import LongCounterFrame
from services.combat_command_service import combat_command_fingerprint, combat_receipt, remember_combat_response
from services.database_savepoint_service import transactional_savepoint
from services.exploration_counter_context import ExplorationCounterContext
from services.exploration_reaction_service import (
    clear_pending_exploration_reaction, persist_pending_exploration_reaction, project_saved_exploration_response,
)
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.exploration_sleep_service import spell_label


AREA_COMMANDS = {command.counter_engine: command
    for command in (ExplorationSleepCommand, ExplorationColorSprayCommand, CantripIntent)}
AREA_COUNTERSPELL_MARKERS = {engine: f'_{engine}_counterspell' for engine in AREA_COMMANDS}


def cast_label(request):
    if isinstance(request, DisguiseSelfCast):
        return '易容术'
    if isinstance(request, ExplorationDispelCast):
        return '消除魔法'
    if isinstance(request, ExplorationCureWoundsCast):
        return '治愈创伤'
    if isinstance(request, ExplorationHideousLaughterCast):
        return '塔莎狂笑术'
    if isinstance(request, CantripIntent):
        from services.exploration_narrative_cantrip_service import CANTRIPS
        return CANTRIPS[request.spell].label
    return spell_label(request.spell_name)


def window_command(engine, value):
    command = AREA_COMMANDS[engine]
    if command is CantripIntent and isinstance(value, dict):
        match value.get('spell'):
            case 'disguise-self':
                command = DisguiseSelfCast
            case 'dispel-magic':
                command = ExplorationDispelCast
            case 'cure-wounds':
                command = ExplorationCureWoundsCast
            case 'hideous-laughter':
                command = ExplorationHideousLaughterCast
    return command.model_validate(value)


def _pending_window(session, pending):
    from services.instant_counterspell_service import windows
    opened = windows(session)
    for engine, marker in AREA_COUNTERSPELL_MARKERS.items():
        if pending.get(marker):
            window = opened.get(pending[marker])
            if window and window.engine == engine:
                return window
    return None


def root_pending(window):
    saved, root = window.pending_snapshot, window.stack[0]
    command = AREA_COMMANDS.get(window.engine)
    if command is None or not isinstance(saved, dict):
        return None
    try:
        req = window_command(window.engine, saved.get('request'))
    except ValidationError:
        return None
    facts = saved.get('facts')
    if not isinstance(facts, dict):
        return None
    fields = set(facts)
    if isinstance(req, DisguiseSelfCast) or (isinstance(req, CantripIntent)
            and req.spell == 'minor-illusion' and 'spell_save_dc' in fields):
        if type(facts.get('spell_save_dc')) is not int:
            return None
        fields.remove('spell_save_dc')
    if isinstance(req, DisguiseSelfCast) and req.appearance.item_changes:
        from services.disguise_belongings_service import disguise_binding_matches
        if not disguise_binding_matches(req.appearance, facts.get('disguise_appearance')):
            return None
        fields.remove('disguise_appearance')
    if isinstance(req, ExplorationHideousLaughterCast):
        if (type(facts.get('spell_save_dc')) is not int or facts['spell_save_dc'] <= 0
                or not isinstance(facts.get('control_target'), str) or not facts['control_target']):
            return None
        fields -= {'spell_save_dc', 'control_target'}
    if isinstance(req, (ExplorationDispelCast, ExplorationCureWoundsCast)):
        if type(facts.get('spell_modifier')) is not int:
            return None
        fields.remove('spell_modifier')
    if isinstance(req, ExplorationCureWoundsCast):
        if (not isinstance(facts.get('healing_target'), str) or not facts['healing_target']
                or type(facts.get('bonus_healing')) is not bool):
            return None
        fields -= {'healing_target', 'bonus_healing'}
        if req.metamagic == 'twinned':
            from schemas.physical_damage import TouchPosition

            second = facts.get('healing_second')
            if (not isinstance(second, dict) or set(second) != {'actor_id', 'point'}
                    or not isinstance(second['actor_id'], str) or not second['actor_id']
                    or second['actor_id'] == facts['healing_target']):
                return None
            try:
                TouchPosition.model_validate(second['point'])
            except ValidationError:
                return None
            fields.remove('healing_second')
    if (window.mode == 'exploration'
            and root.spell_name == cast_label(req) and root.side == 'party'
            and root.caster_id == window.caster_id == req.character_id and root.spell_level == req.spell_level
            and fields == {'anchor','origin','actual_center'}):
        return saved
    return None


async def _prompt(db, session, window):
    from services.character_control_service import character_operator
    from services.instant_counterspell_service import exploration_counterspell_prompt

    reactor = await db.get(Character, window.reactor_id)
    if reactor is None:
        raise HTTPException(409, '原反制角色已离场，请刷新。')
    result = await exploration_counterspell_prompt(db, session, window, reactor)
    result.pop('combat_id', None)
    result.pop('pending_reaction_id', None)
    return {**result, 'id':window.reaction_id, 'type':result.get('type') or 'counterspell',
        'can_decline':True, 'reactor_character_name':reactor.name,
        'reactor_user_id':await character_operator(db,session,reactor),
        'target_character_id':window.caster_id, 'target_character_name':window.cast_state['caster_name'],
        'trigger_actor_user_id':window.cast_state['trigger_user_id'], AREA_COUNTERSPELL_MARKERS[window.engine]:window.pending_spell_id}


async def project_area_counterspell(db, session, actor, pending):
    from services.instant_counterspell_service import project

    window = _pending_window(session, pending)
    if window is None or root_pending(window) is None:
        return {**pending, 'options':[], 'context':'原探索法术的反制记录已变化。'}
    return await project(db, session, ExplorationCounterContext(session), actor,
        {**pending, 'pending_reaction_id':pending['id']})


async def begin_area_counterspell(db, session, caster, req, user_id, facts):
    from services.instant_counterspell_service import advance, save

    context = ExplorationCounterContext(session)
    if context.anchor is None:
        return None
    window = InstantCounterWindow(engine=req.counter_engine, mode='exploration', exploration_anchor=context.anchor,
        combat_id=context.id, turn_token=context.id, caster_id=str(caster.id), pending_spell_id=str(uuid4()),
        cast_state={'caster_name':caster.name, 'trigger_user_id':user_id},
        pending_snapshot={'request':req.model_dump(mode='json' if isinstance(req, (CantripIntent, DisguiseSelfCast, ExplorationDispelCast, ExplorationCureWoundsCast)) else 'python'),
                          'facts':facts},
        stack=[LongCounterFrame(id=str(uuid4()), caster_id=str(caster.id), side='party',
                                spell_name=cast_label(req), spell_level=req.spell_level)])
    await advance(db, session, context, window)
    if window.reactor_id:
        persist_pending_exploration_reaction(session, await _prompt(db, session, window))
    else:
        save(session, window, remove=True)
    return window


async def resolve_area_counterspell(db, session, reactor, pending, req, user_id, *, before_commit=None, automatic=False):
    from services.instant_counterspell_service import (
        advance, clear_prompt, record_resolution, require_exploration_ai_counterspell_choice,
        resolve_instant_counterspell_check, resolve_instant_cutting_words_check, save,
    )
    from services.counterspell_bardic_service import CHOICE
    from services.long_casting_counterspell_service import _spend, counterspell_option_matches
    from services.state_revision_service import advance_revisions

    window = _pending_window(session, pending)
    saved = root_pending(window) if window else None
    if (not saved or window.outcome or window.reactor_id != str(reactor.id)
            or window.reaction_id != req.prompt_id or window.reaction_id != pending.get('id')
            or pending.get('target_character_id') != window.caster_id or session.combat_active):
        raise HTTPException(409, '所选反制与原探索法术不符，请刷新。')
    cast_req = window_command(window.engine, saved['request'])
    label = cast_label(cast_req)
    if isinstance(cast_req, DisguiseSelfCast):
        from services.exploration_disguise_service import finish_disguise_cast as finish_cast, receipt_key
    elif isinstance(cast_req, ExplorationDispelCast):
        from services.exploration_dispel_service import finish_dispel as finish_cast, receipt_key
    elif isinstance(cast_req, ExplorationCureWoundsCast):
        from services.exploration_cure_wounds_service import finish_cure_wounds as finish_cast, receipt_key
    elif isinstance(cast_req, ExplorationHideousLaughterCast):
        from services.exploration_control_spell_service import finish_laughter as finish_cast, receipt_key
    elif isinstance(cast_req, CantripIntent):
        from services.exploration_narrative_cantrip_service import finish_cantrip as finish_cast, receipt_key
    else:
        from services.exploration_sleep_command_service import finish_area_cast as finish_cast, receipt_key
    key = receipt_key(cast_req)
    origin = combat_receipt(session, key)
    caster = await db.get(Character, cast_req.character_id)
    if (not caster or not origin or not origin.response or origin.actor_character_id != window.caster_id
            or origin.combat_id != 'exploration' or origin.fingerprint != combat_command_fingerprint(saved['request'])
            or origin.response.get('status') != 'pending_counterspell'):
        raise HTTPException(409, f'已付{label}的原命令已改变。')

    async with transactional_savepoint(db):
        context = ExplorationCounterContext(session)
        if automatic:
            await require_exploration_ai_counterspell_choice(db, session, reactor, pending, req)
        if window.cutting_words_check:
            await resolve_instant_cutting_words_check(db, session, context, window, reactor,
                choice=req.reaction_type, target_id=req.target_id)
        elif window.bardic_check:
            if req.reaction_type not in {CHOICE, 'decline'}:
                raise HTTPException(409, '请选择是否在原检定使用诗人激励。')
            await resolve_instant_counterspell_check(db, session, context, window, reactor,
                use=req.reaction_type == CHOICE, target_id=req.target_id)
        else:
            if req.reaction_type not in {'counterspell','decline'} or req.target_id is not None:
                raise HTTPException(409, f'所选反制与原{label}不符。')
            frame = window.stack[-1]
            if req.reaction_type == 'counterspell':
                projected = await project_area_counterspell(db, session, reactor, pending)
                if not counterspell_option_matches(projected['options'], slot_level=req.spell_slot_level,
                                                  metamagic=req.metamagic):
                    raise HTTPException(409, '所选反制方式或法术位已不可用，请刷新或放弃。')
                _spend(session, context, reactor, frame, window, slot_level=req.spell_slot_level, metamagic=req.metamagic)
            frame.answered.append(str(reactor.id))
            clear_prompt(context, window)

        window.choices.append({'actor_id':str(reactor.id), 'event_id':req.prompt_id,
                               'payload':req.model_dump(), 'kind':req.reaction_type})
        clear_pending_exploration_reaction(session)
        await advance(db, session, context, window)
        settled = None
        if window.reactor_id:
            next_prompt = await _prompt(db, session, window)
            persist_pending_exploration_reaction(session, next_prompt)
        else:
            next_prompt = None
            save(session, window, remove=True)
            settled = await finish_cast(db, session, caster, cast_req, saved['facts'], window.outcome)
            if settled['status'] == 'interrupted':
                window.outcome = 'cancelled'
            record_resolution(db, session, window)
            stamp = await advance_revisions(db, session, session_changed=True, combat_changed=False)
            settled['session_revision'] = stamp.session_revision
            remember_combat_response(session, key=key, combat_id='exploration', actor_id=caster.id,
                payload=saved['request'], response=settled)

        response = {'type':'exploration_reaction', 'action':req.reaction_type,'reaction_type':'counterspell',
            'narrative':settled['narration'] if settled else f'等待原{label}的下一项反制选择。',
            'exploration_reaction_prompt':next_prompt, 'pending_counterspell':settled is None}
        if settled:
            response['counterspell_outcome'] = window.outcome
        state = read_gameplay_state(session)
        state.adjudication.reactions[req.prompt_id] = {
            'character_id':str(reactor.id), 'reaction_type':req.reaction_type, 'indomitable_die':req.indomitable_die,
            'spell_slot_level':req.spell_slot_level, 'choice_payload':req.model_dump(), 'response':deepcopy(response),
            **({'automatic_counterspell':True} if automatic else {})}
        if settled:
            for choice in window.choices:
                entry = state.adjudication.reactions.get(choice['event_id'])
                if entry and entry.get('character_id') == choice['actor_id']:
                    entry['response'].update(narrative=settled['narration'], exploration_reaction_prompt=None,
                        pending_counterspell=False, counterspell_outcome=window.outcome)
        write_gameplay_state(session, state)
        result = project_saved_exploration_response(session, response, viewer_user_id=user_id)
        if before_commit:
            await before_commit(result)
    if not automatic:
        from api.deps import broadcast_to_session
        from schemas.ws_events import GameplayUpdated
        from services.state_revision_service import commit_revisioned

        await commit_revisioned(db, session, session_changed=True, combat_changed=False)
        if session.is_multiplayer:
            await broadcast_to_session(session, GameplayUpdated(reason='character_changed').with_revisions(
                session_revision=session.session_revision, combat_revision=session.combat_revision))
    return result
