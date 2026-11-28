"""Counterspell windows for paid combat actions of registered long spells.

The stack is private and durable. Each reaction spends its own resource once,
then offers other eligible creatures a chance to interrupt it before resolving its parent.
Caller owns the campaign lock and transaction; no model calls or turn advance.
"""
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy.orm.attributes import flag_modified

from models import Character, GameLog
from schemas.long_casting_reaction import LongCounterCheck, LongCounterFrame, LongCounterWindow
from schemas.physical_damage import TouchPosition
from services.banishment_world_service import present_in_scene
from services.character_control_service import is_ai_controlled
from services.combat_action_rules_service import can_take_reaction
from services.combat_core_spell_service import field, sight_blocked
from services.exploration_counter_context import context_token as turn_token, context_matches
from services.combat_fear_service import can_see_fear_source
from services.combat_reaction_component_service import reaction_component_error, subtle_reaction_error
from services.combat_reaction_service import SLOT_LEVELS, character_knows_counterspell, choose_counterspell_slot, resolve_counterspell_result
from services.combat_reaction_spell_timing_service import reaction_spell_error, record_reaction_spell
from services.combat_turn_state_service import get_turn_state
from services.counterspell_bardic_service import CHOICE
from services.exploration_counter_context import save_counter_turn as save_turn_state
from services.dnd_rules import roll_dice, SPELL_PREPARATION_TYPE, _normalize_class
from services.gameplay_domain import read_gameplay_state
from services.long_casting_service import ACTIVE, _save, cancel_long_casting, reconcile_long_casting



async def _actors(db, session):
    from services.character_roster import CharacterRoster
    party = [actor for actor in await CharacterRoster(db, session).party()
             if actor.session_id is None or str(actor.session_id) == str(session.id)]
    enemies = deepcopy((session.game_state or {}).get('enemies') or [])
    actors = {}
    for actor in [*party, *enemies]:
        identity = str(field(actor, 'id'))
        if identity in actors:
            raise HTTPException(409, '反制参与者编号重复，请先修复战场记录。')
        actors[identity] = actor
    return actors


def _side(actor):
    return 'enemy' if isinstance(actor, dict) else 'party'


def _prepared(actor):
    cls = _normalize_class(field(actor, 'char_class', ''))
    if isinstance(actor, dict) and SPELL_PREPARATION_TYPE.get(cls) in {'prepared', 'spellbook'}:
        return character_knows_counterspell({**actor, 'known_spells': []})
    return character_knows_counterspell(actor)


def _subtle_counterspell_error(session, actor, metamagic):
    if metamagic != 'subtle':
        return '所选反制超魔不可用。'
    return subtle_reaction_error(session, actor, 'counterspell')


def _reason(session, combat, actor, frame, actors, *, slots=True, learning_source=None, metamagic=None):
    if frame.metamagic == 'subtle':
        return '这次精妙施法没有可感知的施法成分，不能触发反制。'
    caster = actors.get(frame.caster_id)
    if caster is None or not present_in_scene(caster, session) or not present_in_scene(actor, session):
        return '施法者或反制者已不在当前场景。'
    if frame.spell_name == 'Mending':
        from services.mending_casting_state_service import ignores_mending_components
        if ignores_mending_components(caster, learning_source=learning_source):
            return '这次修复术没有可感知的施法成分，不能触发反制。'
    actor_id = str(field(actor, 'id'))
    state = get_turn_state(combat, actor_id)
    if state.get('reaction_used') or not can_take_reaction(actor):
        return '当前不能再使用反应。'
    if not _prepared(actor):
        return '当前未学会或未准备反制法术。'
    if reason := reaction_spell_error(combat, actor_id, state):
        return reason
    component_error = (reaction_component_error(actor, 'counterspell', others=tuple(actors.values()))
        if metamagic is None else _subtle_counterspell_error(session, actor, metamagic))
    if component_error:
        return component_error
    if slots and not choose_counterspell_slot(field(actor, 'spell_slots', {}), frame.spell_level):
        return '没有可用的三环或更高法术位。'
    return _visible_in_range(session, combat, actor, caster)


def counterspell_cast_modes(session, combat, actor, frame, actors, *, learning_source=None):
    """List legal modes without changing the legacy automatic choice."""
    normal_error = _reason(session, combat, actor, frame, actors, learning_source=learning_source)
    modes = [] if normal_error else [None]
    if (not isinstance(actor, dict) and _normalize_class(field(actor, 'char_class', '')) == 'Sorcerer'
            and not _reason(session, combat, actor, frame, actors, learning_source=learning_source, metamagic='subtle')):
        modes.append('subtle')
    return modes, normal_error


def counterspell_reason(session, combat, actor, frame, actors, *, learning_source=None):
    modes, normal_error = counterspell_cast_modes(session, combat, actor, frame, actors,
        learning_source=learning_source)
    return None if modes else normal_error


def counterspell_options(actor, frame, *, modes=(None,)):
    slots = field(actor, 'spell_slots', {}) or {}
    actor_id = str(field(actor, 'id'))
    options = []
    for mode in modes:
        for key, level in SLOT_LEVELS.items():
            if level < 3 or int(slots.get(key) or 0) <= 0:
                continue
            option = {'type': 'counterspell', 'label': f'反制法术（{level}环）',
                'target_id': frame.caster_id, 'character_id': actor_id, 'spell_slot_level': level,
                'cost': f'反应 + {level}环法术位',
                'effect': '自动反制（仍可能被反制）' if level >= frame.spell_level
                    else f'施法属性检定 DC {10 + frame.spell_level}'}
            if mode == 'subtle':
                option.update(metamagic='subtle', label=f'精妙反制法术（{level}环）',
                    cost=f'反应 + {level}环法术位 + 1术法点',
                    effect='自动反制' if level >= frame.spell_level else option['effect'])
            options.append(option)
    return options


def counterspell_option_matches(options, *, slot_level=None, metamagic=None):
    if metamagic is not None and slot_level is None:
        return False
    return any(row.get('type', 'counterspell') == 'counterspell' and row.get('metamagic') == metamagic
        and (slot_level is None or row.get('spell_slot_level') == slot_level) for row in options)


def _visible_in_range(session, combat, actor, caster):
    if actor is None or caster is None or not present_in_scene(actor, session) or not present_in_scene(caster, session):
        return '施法者已不在当前场景。'
    if hasattr(combat, 'visible_to') and not combat.visible_to(actor, caster):
        return '当前无法辨认该施法者。'
    positions = combat.entity_positions or {}
    try:
        origin = TouchPosition.model_validate(positions.get(str(field(actor, 'id')))).model_dump()
        target = TouchPosition.model_validate(positions.get(str(field(caster, 'id')))).model_dump()
    except ValidationError:
        return '缺少可核实的施法者位置。'
    if max(abs(origin['x'] - target['x']) * 5, abs(origin['y'] - target['y']) * 5,
           abs(origin['z'] - target['z'])) > 60:
        return '施法者超出反制法术的60尺范围。'
    if (not can_see_fear_source(actor, caster, origin, target, combat.grid_data or {})
            or sight_blocked(combat.grid_data or {}, origin, target)):
        return '必须能够看见且不被完全遮挡的施法者。'
    return None


def _clear_prompts(combat, casting_id):
    for actor_id, state in list((combat.turn_states or {}).items()):
        if (state.get('pending_spell_reaction') or {}).get('long_casting_id') == casting_id:
            changed = dict(state)
            changed.pop('pending_spell_reaction', None)
            save_turn_state(combat, actor_id, changed)


def long_counterspell_choice_kind(window):
    from services.counterspell_cutting_words_service import current_counterspell_check

    if window.cutting_words_check is not None:
        participant = current_counterspell_check(window.cutting_words_check)
        if participant is None or participant.actor_id != window.reactor_id:
            raise HTTPException(409, '原反制检定的参与者已改变，请刷新。')
        return participant.kind
    return CHOICE if window.check else 'counterspell'


def long_counterspell_choice_target(window):
    if window.cutting_words_check is not None:
        return window.cutting_words_check.caster_id
    return window.stack[-2 if window.check else -1].caster_id


def _prompt(record, frame, actor, reaction_id, *, session=None, combat=None, actors=None, modes=(None,)):
    window = record.counter_window
    if window.cutting_words_check is not None:
        from services.counterspell_cutting_words_service import counterspell_check_prompt

        return {
            **counterspell_check_prompt(session, combat, actors, window.cutting_words_check, reaction_id=reaction_id),
            'long_casting_id': record.id, 'long_counter_frame_id': frame.id, 'combat_id': window.combat_id,
        }
    if window.check:
        from services.counterspell_bardic_service import bardic_counterspell_check_prompt
        return {
            **bardic_counterspell_check_prompt(actor, _check_data(window), reaction_id=reaction_id,
                target_id=window.stack[-2].caster_id),
            'long_casting_id': record.id, 'long_counter_frame_id': frame.id, 'combat_id': window.combat_id,
        }
    actor_id = str(field(actor, 'id'))
    return {'trigger': 'spell_cast', 'long_casting_id': record.id, 'long_counter_frame_id': frame.id,
        'pending_reaction_id': reaction_id, 'caster_id': frame.caster_id, 'reactor_id': actor_id,
        'reactor_character_id': actor_id, 'combat_id': record.counter_window.combat_id,
        'spell_name': frame.spell_name, 'spell_level': frame.spell_level, 'spell_target_id': None,
        'context': '眼前的施法者正在施法。反制可能被再次反制；已经使用的反应和法术位不会退还。',
        'can_react': True, 'options': counterspell_options(actor, frame, modes=modes)}


def _check_data(window):
    return {'result': window.check.result, 'inspiration': window.check.inspiration}


def _paid_check_invalid(session, combat, actor, window, actors):
    identity = str(field(actor, 'id'))
    finished, parent = window.stack[-1], window.stack[-2]
    return (identity not in actors or not can_take_reaction(actor)
            or finished.metamagic == 'subtle' and not paid_counterspell_matches(window, finished, parent)
            or _visible_in_range(session, combat, actor, actors.get(parent.caster_id)))


async def project_long_counterspell(db, session, combat, actor, pending):
    from services.counterspell_cutting_words_service import CUTTING_WORDS_CHECK

    projected = {**pending, 'can_react': True, 'options': []}
    if pending.get('type') in {CHOICE, CUTTING_WORDS_CHECK}:
        projected['available_reactions'] = []
    record = read_gameplay_state(session).adjudication.long_castings.get(pending.get('long_casting_id'))
    window = record.counter_window if record else None
    if (not actor or not record or record.phase not in ACTIVE or not window
            or not context_matches(session, combat, window)
            or window.reaction_id != pending.get('pending_reaction_id')
            or window.reactor_id != str(actor.id) or window.stack[-1].id != pending.get('long_counter_frame_id')):
        return {**projected, 'cancellation_reason': 'casting_changed', 'context': '这次施法已改变，请结束旧反应；不会再次扣费。'}
    actors = await _actors(db, session)
    if str(actor.id) not in actors:
        return {**projected, 'cancellation_reason': 'participant_absent', 'context': '反制者已离开当前队伍，可结束旧反应；不会再次扣费。'}
    root = actors.get(record.caster_id)
    from services.long_casting_service import _concentrating
    from services.long_spell_execution_service import execution_error
    if not root or not _concentrating(root, record) or await execution_error(db, session, root, record):
        return {**projected, 'cancellation_reason': 'casting_changed', 'context': '原施法已经失效，可结束旧反应；不会再次扣费。'}
    if window.cutting_words_check is not None:
        checker = actors.get(window.cutting_words_check.caster_id)
        if _paid_check_invalid(session, combat, checker, window, actors):
            return {**projected, 'cancellation_reason': 'participant_absent',
                'context': '反制者或原目标已不符合条件，可结束检定；不会再次扣费。'}
        return _prompt(record, window.stack[-1], actor, window.reaction_id,
            session=session, combat=combat, actors=actors)
    if window.check:
        from services.counterspell_bardic_service import freeze_bardic_counterspell_check

        if _paid_check_invalid(session, combat, actor, window, actors):
            return {**projected, 'cancellation_reason': 'participant_absent',
                'context': '反制者或原目标已不符合条件，可结束检定；不会再次扣费。'}
        if freeze_bardic_counterspell_check(session, actor, window.check.result) != _check_data(window):
            return {**projected, 'context': '原诗人激励骰已不可用，可保留原检定。'}
        return _prompt(record, window.stack[-1], actor, window.reaction_id)
    frame = window.stack[-1]
    if frame.caster_id == str(actor.id):
        return {**projected, 'context': '不能反制自己正在施放的法术。可放弃反应继续结算。'}
    modes, reason = counterspell_cast_modes(session, combat, actor, frame, actors,
        learning_source=record.execution.learning_source if record.execution else None)
    if not modes:
        return {**projected, 'context': reason + ' 可放弃反应继续结算。'}
    return _prompt(record, frame, actor, window.reaction_id, modes=modes)


def _spend(session, combat, actor, frame, window, *, slot_level=None, metamagic=None):
    from services.combat_ai_spell_service import consume_named_spell_slot
    from services.metamagic_service import spend_metamagic

    if frame.metamagic == 'subtle':
        raise HTTPException(409, '这次反制没有可感知的施法成分。')
    if metamagic is not None:
        if slot_level is None:
            raise HTTPException(409, '精妙反制必须选择法术位。')
        if error := _subtle_counterspell_error(session, actor, metamagic):
            raise HTTPException(409, error)
    choice = choose_counterspell_slot(field(actor, 'spell_slots', {}), frame.spell_level)
    if slot_level is not None:
        choice = next(((key, value) for key, value in SLOT_LEVELS.items() if value == slot_level and value >= 3
            and int((field(actor, 'spell_slots', {}) or {}).get(key) or 0) > 0), None)
    if not choice:
        raise HTTPException(409, '所选反制法术位已不可用；未消耗反应。')
    slot_key, level = choice
    if not consume_named_spell_slot(actor, slot_key):
        raise HTTPException(409, '反制法术位已改变；未消耗反应。')
    spend_metamagic(actor, metamagic)
    actor_id = str(field(actor, 'id'))
    state = get_turn_state(combat, actor_id)
    state.pop('pending_spell_reaction', None)
    record_reaction_spell(combat, actor_id, state)
    save_turn_state(combat, actor_id, state)
    if isinstance(actor, dict):
        enemies = deepcopy((session.game_state or {}).get('enemies') or [])
        matches = [row for row in enemies if str(row.get('id')) == actor_id]
        if len(matches) != 1:
            raise HTTPException(409, '反制者已离开当前战场。')
        from services.enemy_reaction_slot_service import record_enemy_reaction_slot

        matches[0]['spell_slots'] = deepcopy(actor['spell_slots'])
        session.game_state = {**(session.game_state or {}), 'enemies': enemies}
        flag_modified(session, 'game_state')
        record_enemy_reaction_slot(session, actor, slot_key)
    else:
        flag_modified(actor, 'spell_slots')
    window.events.append({'kind': 'paid', 'caster_id': actor_id, 'slot_key': slot_key, 'slot_level': level,
        'target_frame_id': frame.id,
        **({'metamagic': 'subtle', 'sorcery_points_paid': 1} if metamagic == 'subtle' else {})})
    window.stack.append(LongCounterFrame(id=str(uuid4()), caster_id=actor_id, side=_side(actor),
        spell_name='Counterspell', spell_level=level, metamagic=metamagic))


def paid_counterspell_matches(window, finished, parent):
    return any(event.get('kind') == 'paid' and event.get('caster_id') == finished.caster_id
        and event.get('target_frame_id') == parent.id and event.get('slot_level') == finished.spell_level
        and event.get('metamagic') == finished.metamagic
        and (finished.metamagic is None or event.get('sorcery_points_paid') == 1)
        for event in window.events)


def refresh_long_counterspell_receipts(session, window, record):
    """Update progress on this window's earlier choices while retaining their own payment and rolls."""
    if not window.choice_receipts:
        return
    from services.gameplay_domain import write_gameplay_state

    state = read_gameplay_state(session)
    changed = False
    progress = {'phase': record.phase, 'credited_rounds': record.credited_rounds,
        'awaiting_reaction': record.counter_window is not None}
    for origin in window.choice_receipts:
        receipt = state.adjudication.combat_commands.get(origin.key)
        if receipt is None or receipt.response is None:
            continue  # Bounded historical receipts do not gain a new lifetime.
        if (receipt.combat_id != window.combat_id or receipt.actor_character_id != origin.actor_id
                or receipt.fingerprint != origin.fingerprint or receipt.response.get('casting_id') != record.id):
            raise HTTPException(409, '此前反制选择的回执已改变，请刷新。')
        previous = receipt.response
        refreshed = {**previous, **progress}
        if 'interruption_reason' in previous:
            refreshed['interruption_reason'] = record.interruption_reason

        if previous != refreshed:
            receipt.response = refreshed
            changed = True
    if changed:
        write_gameplay_state(session, state)


def remember_long_counterspell_choice(session, record, *, key, combat_id, actor_id, payload, response):
    from schemas.long_casting_reaction import LongCounterChoiceReceipt
    from services.combat_command_service import combat_command_fingerprint, remember_combat_response

    remember_combat_response(session, key=key, combat_id=combat_id, actor_id=actor_id, payload=payload, response=response)
    if record.counter_window is not None:
        record.counter_window.choice_receipts.append(LongCounterChoiceReceipt(
            key=key, actor_id=actor_id, fingerprint=combat_command_fingerprint(payload)))
        _save(session, record)


def _close(db, session, combat, caster, record, *, countered=False, reason=None):
    window = record.counter_window
    _clear_prompts(combat, record.id)
    events = deepcopy(window.events)
    record.counter_window = None
    _save(session, record)
    if countered or reason:
        record = cancel_long_casting(session, caster, record.id, reason=reason or 'counterspelled')
    if events:
        db.add(GameLog(session_id=session.id, role='system', log_type='system' if window.mode == 'exploration' else 'combat',
            content='长时间施法的反制结算完成。' + ('原施法已中断。' if record.phase == 'interrupted' else '原施法继续。'),
            dice_result={'type': 'long_casting_counterspell', 'casting_id': record.id, 'events': events},
            visibility={'scope': 'characters', 'character_ids': [str(caster.id)]}))
    return record


def _orphan(session, combat, record):
    _clear_prompts(combat, record.id)
    record.counter_window = None
    if record.phase in ACTIVE:
        record.phase, record.interruption_reason = 'interrupted', 'missing_caster'
    _save(session, record)
    return record


def _finish_counter(window, result):
    finished = window.stack.pop()
    parent = window.stack[-1]
    window.events.append({'kind': 'resolved', 'caster_id': finished.caster_id, 'frame_id': finished.id,
                          'target_frame_id': parent.id, **result})
    if result['success']:
        parent.countered = True


def _cancelled_check():
    return {'success': False, 'cancelled': True, 'reason': 'participant_or_range_changed'}


def _open_check_prompt(session, combat, actors, record, actor_id):
    window = record.counter_window
    window.reactor_id, window.reaction_id = actor_id, str(uuid4())
    state = get_turn_state(combat, actor_id)
    state['pending_spell_reaction'] = _prompt(record, window.stack[-1], actors[actor_id], window.reaction_id,
        session=session, combat=combat, actors=actors)
    save_turn_state(combat, actor_id, state)
    _save(session, record)


async def _paid_check_valid(db, session, combat, actors, record, checker):
    from services.long_casting_service import _concentrating
    from services.long_spell_execution_service import execution_error

    root = actors.get(record.caster_id)
    return (record.phase in ACTIVE and root and context_matches(session, combat, record.counter_window)
        and _concentrating(root, record) and not await execution_error(db, session, root, record)
        and not _paid_check_invalid(session, combat, checker, record.counter_window, actors))


async def resolve_long_counterspell_check(db, session, combat, actor, record, req):
    """Settle the same paid check, leaving the caller's original casting action in place."""
    from services.counterspell_bardic_service import resolve_bardic_counterspell_check
    window = record.counter_window
    if (not window or not window.check or window.reactor_id != str(actor.id)
            or window.reaction_id != req.pending_reaction_id
            or req.reaction_type not in {CHOICE, 'decline'}
            or req.target_id != window.stack[-2].caster_id or req.spell_slot_level is not None):
        raise HTTPException(409, '所选诗人激励与原反制检定不一致，请刷新。')
    actors = await _actors(db, session)
    valid = await _paid_check_valid(db, session, combat, actors, record, actor)
    use = req.reaction_type == CHOICE
    if use and not valid:
        raise HTTPException(409, '原反制检定已失效，可结束旧选择。')
    result = (resolve_bardic_counterspell_check(actor, _check_data(window), use=use, roll_dice_func=roll_dice)
        if valid else _cancelled_check())
    _clear_prompts(combat, record.id)
    window.check = None
    window.reactor_id = window.reaction_id = None
    _finish_counter(window, result)
    return result


async def resolve_long_counterspell_cutting_words(db, session, combat, actor, record, req):
    """Record one private check modifier and retain its original paid frames."""
    from services.counterspell_cutting_words_service import (
        counterspell_check_result, current_counterspell_check, resolve_counterspell_check_choice,
        skip_absent_counterspell_participants,
    )

    window = record.counter_window
    check = window.cutting_words_check if window else None
    if (not check or window.reaction_id != req.pending_reaction_id or window.reactor_id != str(actor.id)
            or req.target_id != long_counterspell_choice_target(window) or req.spell_slot_level is not None
            or req.reaction_type not in {long_counterspell_choice_kind(window), 'decline'}):
        raise HTTPException(409, '选择必须对应原反制检定和当前参与者。')
    actors = await _actors(db, session)
    if await _paid_check_valid(db, session, combat, actors, record, actors.get(check.caster_id)):
        resolve_counterspell_check_choice(session, combat, actors, check, actor=actor, choice=req.reaction_type,
            target_id=req.target_id, roll_dice_func=roll_dice)
        skip_absent_counterspell_participants(actors, check)
        current = current_counterspell_check(check)
        while current and is_ai_controlled(session, actors[current.actor_id]):
            resolve_counterspell_check_choice(session, combat, actors, check, actor=actors[current.actor_id],
                choice='decline', target_id=check.caster_id, roll_dice_func=roll_dice)
            skip_absent_counterspell_participants(actors, check)
            current = current_counterspell_check(check)
        result = counterspell_check_result(check)
    elif req.reaction_type == 'decline':
        result = _cancelled_check()
    else:
        raise HTTPException(409, '原反制检定已失效，可结束旧选择。')
    _clear_prompts(combat, record.id)
    if result is None:
        _open_check_prompt(session, combat, actors, record, current.actor_id)
    else:
        window.cutting_words_check = None
        window.reactor_id = window.reaction_id = None
        _finish_counter(window, result)
    return result


async def _advance(db, session, combat, caster, record):
    window = record.counter_window
    actors = await _actors(db, session)
    if record.phase not in ACTIVE or not context_matches(session, combat, window):
        return _close(db, session, combat, caster, record, reason='reaction_context_changed')
    from services.long_spell_execution_service import execution_error
    if await execution_error(db, session, caster, record):
        return _close(db, session, combat, caster, record, reason='spell_state_changed')
    if window.check or window.cutting_words_check:
        return record
    order = [str(row.get('character_id')) for row in combat.turn_order or []]
    identities = sorted(actors, key=lambda identity: (order.index(identity) if identity in order else len(order), identity))
    while window.stack:
        frame = window.stack[-1]
        if frame.countered:
            window.events.append({'kind': 'countered', 'caster_id': frame.caster_id, 'frame_id': frame.id})
            if len(window.stack) == 1:
                return _close(db, session, combat, caster, record, countered=True)
            window.stack.pop()
            continue
        candidate = next((actors[identity] for identity in identities
            if identity not in frame.answered and identity != frame.caster_id
            and (_side(actors[identity]) != frame.side
                or not isinstance(actors[identity], dict) and not is_ai_controlled(session, actors[identity]))
            and not counterspell_reason(session, combat, actors[identity], frame, actors,
                learning_source=record.execution.learning_source if record.execution else None)
            and (not (isinstance(actors[identity], dict) or is_ai_controlled(session, actors[identity]))
                 or (field(actors[identity], 'class_resources', {}) or {}).get('counterspell_policy') != 'never')), None)
        if candidate is not None:
            identity = str(field(candidate, 'id'))
            if not isinstance(candidate, dict) and not is_ai_controlled(session, candidate):
                window.reactor_id, window.reaction_id = identity, str(uuid4())
                state = get_turn_state(combat, identity)
                modes, _ = counterspell_cast_modes(session, combat, candidate, frame, actors,
                    learning_source=record.execution.learning_source if record.execution else None)
                state['pending_spell_reaction'] = _prompt(record, frame, candidate, window.reaction_id, modes=modes)
                save_turn_state(combat, identity, state)
                _save(session, record)
                return record
            frame.answered.append(identity)
            _spend(session, combat, candidate, frame, window)
            continue
        if len(window.stack) == 1:
            return _close(db, session, combat, caster, record)
        finished, parent = window.stack[-1], window.stack[-2]
        finisher = actors.get(finished.caster_id)
        if _visible_in_range(session, combat, finisher, actors.get(parent.caster_id)) or not can_take_reaction(finisher):
            result = _cancelled_check()
        else:
            result = await resolve_counterspell_result(db, session, combat, caster=finisher,
                countered_spell_level=parent.spell_level, counterspell_slot_level=finished.spell_level,
                roll_dice_func=roll_dice)
            from services.counterspell_bardic_service import freeze_bardic_counterspell_check
            from services.counterspell_cutting_words_service import create_counterspell_check, current_counterspell_check

            if check := create_counterspell_check(session, combat, actors, finished, parent, result):
                window.cutting_words_check = check
                _open_check_prompt(session, combat, actors, record, current_counterspell_check(check).actor_id)
                return record
            if check := freeze_bardic_counterspell_check(session, finisher, result):
                window.check = LongCounterCheck(frame_id=finished.id, parent_frame_id=parent.id, **check)
                _open_check_prompt(session, combat, actors, record, finished.caster_id)
                return record
        _finish_counter(window, result)
    raise ValueError('A counterspell stack must retain its root until closed')


async def open_counterspell_window(db, session, combat, caster, record, req):
    # Only audited persisted executors reach this path. Probe callbacks do not.
    if record.counter_window:
        raise HTTPException(409, '请先完成原施法的反制选择。')
    record.counter_window = LongCounterWindow(combat_id=str(combat.id), turn_token=turn_token(combat),
        step_request=req.model_dump(), stack=[LongCounterFrame(id=str(uuid4()), caster_id=str(caster.id),
            side='party', spell_name=record.spell_name, spell_level=record.spell_level)])
    _save(session, record)
    return await _advance(db, session, combat, caster, record)


async def close_counterspell_windows(db, session, combat):
    """Forced combat teardown cannot strand a paid reaction in a deleted board."""
    from services.long_casting_action_service import refresh_long_casting_step_receipt
    for record in read_gameplay_state(session).adjudication.long_castings.values():
        window = record.counter_window
        if window is None or window.combat_id != str(combat.id):
            continue
        caster = await db.get(Character, record.caster_id)
        if caster is not None and str(caster.session_id) == str(session.id):
            record = _close(db, session, combat, caster, record, reason='reaction_combat_ended')
        else:
            record = _orphan(session, combat, record)
        refresh_long_casting_step_receipt(session, window.step_request, record)
        refresh_long_counterspell_receipts(session, window, record)


async def _stage_long_counterspell_choice(db, session, combat, actor, req):
    """Trusted command staging; caller owns authorization, lock and outer commit."""
    from services.combat_reaction_command_service import require_reaction_trigger, reaction_command_payload
    from services.long_casting_action_service import refresh_long_casting_step_receipt
    from services.long_casting_service import finish_long_casting
    from services.database_savepoint_service import transactional_savepoint
    pending, _ = require_reaction_trigger(combat, actor.id, req, get_turn_state(combat, actor.id))
    record = read_gameplay_state(session).adjudication.long_castings.get(pending.get('long_casting_id'))
    window = record.counter_window if record else None
    if (not window or window.reaction_id != req.pending_reaction_id or window.reactor_id != str(actor.id)
            or window.stack[-1].id != pending.get('long_counter_frame_id') or window.combat_id != str(combat.id)):
        raise HTTPException(409, '反制事件已改变，请刷新当前状态。')
    choice_kind = long_counterspell_choice_kind(window)
    check_choice = choice_kind != 'counterspell'
    if req.reaction_type not in (choice_kind, 'decline') or req.pending_spell_id:
        raise HTTPException(409, '所选反应与当前反制阶段不一致。')
    if check_choice and (req.target_id != long_counterspell_choice_target(window) or req.spell_slot_level is not None):
        raise HTTPException(409, '所选反应与原反制检定不一致，请刷新。')
    caster = await db.get(Character, record.caster_id)
    orphan = caster is None or str(caster.session_id) != str(session.id)
    if orphan and req.reaction_type != 'decline':
        raise HTTPException(409, '原施法角色不在此战役，可放弃以结束旧反应。')
    async with transactional_savepoint(db):
        if not orphan:
            record = reconcile_long_casting(session, caster, record.id)
        frame = window.stack[-1]
        check_result = None
        record.counter_window = window
        if window.cutting_words_check is not None and not orphan:
            check_result = await resolve_long_counterspell_cutting_words(db, session, combat, actor, record, req)
        elif window.check is not None and not orphan:
            check_result = await resolve_long_counterspell_check(db, session, combat, actor, record, req)
        elif req.reaction_type == 'counterspell':
            projected = await project_long_counterspell(db, session, combat, actor, pending)
            metamagic = getattr(req, 'metamagic', None)
            if not counterspell_option_matches(projected['options'], slot_level=req.spell_slot_level, metamagic=metamagic):
                raise HTTPException(409, projected['context'] if not projected['options']
                    else '所选反制法术位或超魔已不可用；未消耗反应。')
            _spend(session, combat, actor, frame, window, slot_level=req.spell_slot_level, metamagic=metamagic)
        else:
            state = get_turn_state(combat, actor.id)
            state.pop('pending_spell_reaction', None)
            save_turn_state(combat, actor.id, state)
        if not check_choice:
            frame.answered.append(str(actor.id))
            window.reactor_id = window.reaction_id = None
        record = _orphan(session, combat, record) if orphan else await _advance(db, session, combat, caster, record)
        effect = None
        if record.phase == 'ready' and record.counter_window is None:
            from services.long_spell_execution_service import resolve_long_spell
            effect = await finish_long_casting(db, session, caster, record.id, resolve=resolve_long_spell)
            record = reconcile_long_casting(session, caster, record.id)
        # Replace the original paid action's waiting receipt without spending it again.
        refresh_long_casting_step_receipt(session, window.step_request, record, result=effect)
        refresh_long_counterspell_receipts(session, window, record)
        response = {'success': True, 'action': 'long_casting_reaction', 'reaction_type': req.reaction_type,
            'casting_id': record.id, 'phase': record.phase, 'credited_rounds': record.credited_rounds,
            'awaiting_reaction': record.counter_window is not None,
            'narration': '反制选择已保存；施法中断。' if record.phase == 'interrupted' else '反制选择已保存。',
            'actor_state': {'id': str(actor.id), 'spell_slots': deepcopy(actor.spell_slots or {})}}
        if req.reaction_type == 'counterspell' and getattr(req, 'metamagic', None) == 'subtle':
            from services.concentration_identity_service import public_class_resources
            response['actor_state']['class_resources'] = public_class_resources(actor)
            response.update(metamagic='subtle', sorcery_points_paid=1)
        if check_result is not None:
            response['counterspell_check'] = check_result
        remember_long_counterspell_choice(session, record, key=f'reaction:{req.pending_reaction_id}',
            combat_id=str(combat.id), actor_id=str(actor.id), payload=reaction_command_payload(req), response=response)
    return response


async def resume_ai_long_counterspells(db, session, combat):
    """Resolve already-offered choices after an authorized control change.

    Reuse the same trigger, resource plan and receipt as a human choice. This
    never advances a turn or creates another casting action. Caller commits the
    control change and these effects together; reads never invoke this function.
    """
    from api.combat.schemas import ReactionRequest
    changed = False
    for record in list(read_gameplay_state(session).adjudication.long_castings.values()):
        window = record.counter_window
        if not window or window.combat_id != str(combat.id) or not window.reactor_id:
            continue
        actor = await db.get(Character, window.reactor_id)
        if not actor or str(actor.session_id) != str(session.id) or not is_ai_controlled(session, actor):
            continue
        pending = get_turn_state(combat, actor.id).get('pending_spell_reaction') or {}
        if pending.get('pending_reaction_id') != window.reaction_id:
            raise HTTPException(409, '待选反制与保存的施法事件不一致，未切换控制或消耗资源。')
        choice = None
        frame = window.stack[-1]
        if long_counterspell_choice_kind(window) == 'counterspell' and _side(actor) != frame.side:
            projected = await project_long_counterspell(db, session, combat, actor, pending)
            decline = not projected['options'] or (actor.class_resources or {}).get('counterspell_policy') == 'never'
            if not decline:
                choice = choose_counterspell_slot(actor.spell_slots or {}, frame.spell_level)
        req = ReactionRequest(character_id=str(actor.id), combat_id=str(combat.id),
            pending_reaction_id=window.reaction_id, target_id=pending['caster_id'],
            reaction_type='counterspell' if choice else 'decline', spell_slot_level=choice[1] if choice else None)
        await _stage_long_counterspell_choice(db, session, combat, actor, req)
        changed = True
    return changed


async def resolve_long_counterspell(db, session, combat, actor, req, *, user_id):
    """Existing reaction HTTP route delegates after current-controller checks."""
    from api.deps import assert_can_act
    await assert_can_act(session, user_id, actor.id, db, require_current_turn=False, allow_incapacitated=True)
    response = await _stage_long_counterspell_choice(db, session, combat, actor, req)
    from services.state_revision_service import commit_revisioned
    await commit_revisioned(db, session, session_changed=True, combat_changed=True)
    from api.combat._shared import _broadcast_combat
    from schemas.ws_events import CombatUpdate
    await _broadcast_combat(session, combat, CombatUpdate(action='reaction', actor_id=str(actor.id),
        actor_name=actor.name, reaction_type=req.reaction_type, reaction_resolved=True), db=db)
    return response
