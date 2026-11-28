"""The paid character-sheet Mage Armor cast can be interrupted in a trusted scene."""
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException
from models import Character
from schemas.instant_counterspell import InstantCounterWindow
from schemas.long_casting_reaction import LongCounterFrame
from services.combat_command_service import combat_command_fingerprint, combat_receipt
from services.database_savepoint_service import transactional_savepoint
from services.exploration_counter_context import ExplorationCounterContext
from services.exploration_reaction_service import (
    clear_pending_exploration_reaction, persist_pending_exploration_reaction, project_saved_exploration_response,
)
from services.gameplay_domain import read_gameplay_state, write_gameplay_state


ENGINE = 'exploration_mage_armor'
MARKER = '_exploration_mage_armor_counterspell'


def root_pending(window):
    saved, root = window.pending_snapshot, window.stack[0]
    if (window.engine == ENGINE and window.mode == 'exploration'
            and root.caster_id == window.caster_id and root.side == 'party' and root.spell_name == '魔法护甲'
            and root.spell_level == saved.get('spell_level') and saved.get('request_id') and saved.get('target_id')):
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
    return {**result, 'id': window.reaction_id, 'type': result.get('type') or 'counterspell',
        'can_decline': True, 'reactor_character_name': reactor.name,
        'reactor_user_id': await character_operator(db, session, reactor),
        'target_character_id': window.caster_id, 'target_character_name': window.cast_state['caster_name'],
        'trigger_actor_user_id': window.cast_state['trigger_user_id'], MARKER: window.pending_spell_id}


async def project_armor_counterspell(db, session, actor, pending):
    from services.instant_counterspell_service import project, windows

    window = windows(session).get(pending.get(MARKER))
    if not window or window.engine != ENGINE:
        return {**pending, 'options': [], 'context': '原魔法护甲的反制记录已变化。'}
    return await project(db, session, ExplorationCounterContext(session), actor,
                         {**pending, 'pending_reaction_id': pending.get('id')})


async def begin_armor_counterspell(db, session, caster, target, req, user_id):
    from services.instant_counterspell_service import advance, record_resolution, save

    context = ExplorationCounterContext(session)
    if context.anchor is None:
        return None
    window = InstantCounterWindow(engine=ENGINE, mode='exploration', exploration_anchor=context.anchor,
        combat_id=context.id, turn_token=context.id, caster_id=str(caster.id), pending_spell_id=str(uuid4()),
        cast_state={'caster_name': caster.name, 'trigger_user_id': user_id},
        pending_snapshot={'request_id': req.request_id, 'target_id': str(target.id), 'spell_level': req.spell_level,
            'fingerprint': combat_command_fingerprint({'kind': 'use_mage_armor', 'character_id': str(caster.id),
                                                        **req.model_dump()})},
        stack=[LongCounterFrame(id=str(uuid4()), caster_id=str(caster.id), side='party',
                                spell_name='魔法护甲', spell_level=req.spell_level)])
    await advance(db, session, context, window)
    if window.reactor_id:
        persist_pending_exploration_reaction(session, await _prompt(db, session, window))
        return 'waiting'
    save(session, window, remove=True)
    record_resolution(db, session, window)
    return window.outcome


async def resolve_armor_counterspell(db, session, reactor, pending, req, user_id, *, before_commit=None, automatic=False):
    from services.instant_counterspell_service import (
        advance, clear_prompt, record_resolution, require_exploration_ai_counterspell_choice,
        resolve_instant_counterspell_check, resolve_instant_cutting_words_check, save, windows,
    )
    from services.counterspell_bardic_service import CHOICE
    from services.long_casting_counterspell_service import _spend, counterspell_option_matches
    from services.mage_armor_command_service import finish_armor_cast

    window = windows(session).get(pending.get(MARKER))
    saved = root_pending(window) if window else None
    if (not saved or window.outcome or window.reactor_id != str(reactor.id)
            or window.reaction_id != req.prompt_id or window.reaction_id != pending.get('id')
            or pending.get('target_character_id') != window.caster_id or session.combat_active):
        raise HTTPException(409, '所选反制与原魔法护甲不符，请刷新。')
    key = f"character-command:{window.caster_id}:{saved['request_id']}"
    origin = combat_receipt(session, key)
    if (not origin or not origin.response or origin.actor_character_id != window.caster_id
            or origin.combat_id != 'exploration' or origin.fingerprint != saved['fingerprint']
            or origin.response.get('pending_counterspell') is not True):
        raise HTTPException(409, '已付魔法护甲的原命令已改变。')
    caster = await db.get(Character, window.caster_id)
    target = await db.get(Character, saved['target_id'])
    if not caster or not target:
        raise HTTPException(409, '原魔法护甲的施法者或目标已离场。')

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
            if req.reaction_type not in {'counterspell', 'decline'} or req.target_id is not None:
                raise HTTPException(409, '所选反制与原魔法护甲不符。')
            frame = window.stack[-1]
            if req.reaction_type == 'counterspell':
                projected = await project_armor_counterspell(db, session, reactor, pending)
                if not counterspell_option_matches(projected['options'], slot_level=req.spell_slot_level,
                                                  metamagic=req.metamagic):
                    raise HTTPException(409, '所选反制方式或法术位已不可用，请刷新或放弃。')
                _spend(session, context, reactor, frame, window, slot_level=req.spell_slot_level, metamagic=req.metamagic)
            frame.answered.append(str(reactor.id))
            clear_prompt(context, window)

        window.choices.append({'actor_id': str(reactor.id), 'event_id': req.prompt_id,
                               'payload': req.model_dump(), 'kind': req.reaction_type})
        clear_pending_exploration_reaction(session)
        await advance(db, session, context, window)
        if window.reactor_id:
            next_prompt = await _prompt(db, session, window)
            persist_pending_exploration_reaction(session, next_prompt)
            settled = None
        else:
            next_prompt = None
            save(session, window, remove=True)
            settled = await finish_armor_cast(db, session, caster, target,
                request_id=saved['request_id'], spell_level=saved['spell_level'], outcome=window.outcome)
            window.outcome = settled['counterspell_outcome']
            record_resolution(db, session, window)

        response = {'type': 'exploration_reaction', 'action': req.reaction_type, 'reaction_type': 'counterspell',
            'narrative': settled['narration'] if settled else '等待原魔法护甲的下一项反制选择。',
            'exploration_reaction_prompt': next_prompt, 'pending_counterspell': settled is None}
        if settled:
            response['counterspell_outcome'] = window.outcome
        state = read_gameplay_state(session)
        state.adjudication.reactions[req.prompt_id] = {
            'character_id': str(reactor.id), 'reaction_type': req.reaction_type, 'indomitable_die': req.indomitable_die,
            'spell_slot_level': req.spell_slot_level, 'choice_payload': req.model_dump(), 'response': deepcopy(response),
            **({'automatic_counterspell': True} if automatic else {})}
        if settled:
            state.adjudication.combat_commands[key].response = {**origin.response, **settled}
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
