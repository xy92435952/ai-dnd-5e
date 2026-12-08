"""One explicit fall event, saved individual consequences and one chosen spell.

The ordinary exploration consequence queue owns ordering and the transaction.
Neither a party membership nor a later model response can add a falling target.
"""
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy.orm.attributes import flag_modified

from models import Character, GameLog
from services.combat_command_service import combat_command_fingerprint
from services.exploration_reaction_service import (
    clear_pending_exploration_reaction, pending_exploration_reaction,
    persist_pending_exploration_reaction, project_exploration_reaction_prompt,
    project_saved_exploration_response, feather_fall_choice_rows,
)

KEY = '_feather_fall_groups'
PARENT = '_feather_fall_group'


def _motion(function, *args, **kwargs):
    from services.feather_fall_service import FeatherFallError
    try:
        return function(*args, **kwargs)
    except FeatherFallError as exc:
        raise HTTPException(409, str(exc)) from exc


def _stamp(frame):
    return combat_command_fingerprint({key: frame.get(key) for key in
        ('id', 'session_id', 'trap', 'snapshot', 'target_ids', 'originals', 'actor_user_id')})


def _paid_stamp(frame):
    return combat_command_fingerprint({key: frame.get(key) for key in
        ('stamp', 'selected_ids', 'paid_fall_rows', 'effect')})


def _save(session, frame):
    groups = deepcopy((session.game_state or {}).get(KEY) or {})
    groups[frame['id']] = deepcopy(frame)
    session.game_state = {**(session.game_state or {}), KEY: groups}
    flag_modified(session, 'game_state')


def _require(session, pending):
    frame = deepcopy(((session.game_state or {}).get(KEY) or {}).get(pending.get(PARENT)))
    if (not isinstance(frame, dict) or frame.get('version') != 1
            or frame.get('session_id') != str(session.id) or frame.get('stamp') != _stamp(frame)
            or frame.get('waiting_prompt_id') != pending.get('id')
            or frame.get('phase') not in {'saves', 'choice', 'counterspell', 'aftermath'}):
        raise HTTPException(409, '原坠落事件或保存的选择已改变，请恢复原请求。')
    from services.gameplay_domain import read_gameplay_state
    parent = read_gameplay_state(session).adjudication.exploration_consequences
    if parent is None or parent.waiting_prompt_id != pending['id']:
        raise HTTPException(409, '原坠落事件的探索父命令缺失。')
    if frame['phase'] == 'counterspell' and frame.get('paid_stamp') != _paid_stamp(frame):
        raise HTTPException(409, '已付羽落术的原目标或后果已改变。')
    return frame


def _bind(session, frame, prompt):
    saved = pending_exploration_reaction(session)
    raw = saved if saved and saved['id'] == prompt['id'] else prompt
    raw = {**deepcopy(raw), PARENT: frame['id']}
    persist_pending_exploration_reaction(session, raw)
    frame['waiting_prompt_id'] = raw['id']
    _save(session, frame)
    return project_exploration_reaction_prompt(raw,
        viewer_character_id=raw['reactor_character_id'], viewer_user_id=raw.get('reactor_user_id'))


async def begin_feather_fall_group(applicator, session, delta, characters, ar, *, actor_user_id,
                                  allow_implicit_target=False):
    from services.feather_fall_motion_service import prepare_fall_targets
    from services.feather_fall_service import is_fall_damage_event
    from services.exploration_rules_service import resolve_trap_trigger
    ids = delta.get('target_character_ids')
    char_map = {str(character.id): character for character in characters}
    trap = deepcopy(delta.get('trap') if isinstance(delta.get('trap'), dict) else delta)
    if (not isinstance(ids, list) or not ids or any(not isinstance(value, str) for value in ids)
            or len(set(ids)) != len(ids) or any(value not in char_map for value in ids)
            or not is_fall_damage_event(trap)):
        raise HTTPException(409, '同时坠落事件必须明确列出不同的在场角色与真实坠落来源。')
    trap_id = str(trap.get('id') or trap.get('trap_id') or '')
    if ((session.game_state or {}).get('trap_states') or {}).get(trap_id, {}).get('disarmed'):
        return
    targets = [char_map[value] for value in ids]
    snapshot = _motion(prepare_fall_targets, session, trap, targets)
    if allow_implicit_target and len(ids) == 1:
        snapshot['implicit_target_id'] = ids[0]
    originals = [resolve_trap_trigger(trap, target) for target in targets]
    frame = {'version': 1, 'id': str(uuid4()), 'session_id': str(session.id),
        'actor_user_id': actor_user_id, 'trap': trap, 'snapshot': snapshot, 'target_ids': ids,
        'originals': originals, 'resolutions': deepcopy(originals), 'phase': 'saves',
        'index': 0, 'results': [], 'selected_ids': [], 'reaction_ids': [],
        'answered_casters': [], 'protections': {}, 'cast_effects': {}}
    frame['stamp'] = _stamp(frame)
    _save(session, frame)
    await _advance(applicator, session, frame, characters, ar)


async def _offer(session, frame, characters, operators):
    from services.feather_fall_motion_service import validate_feather_fall_targets
    from services.feather_fall_service import build_feather_fall_reaction_options
    from services.banishment_world_service import present_in_scene
    candidates = [character for character in characters if present_in_scene(character, session)]
    remaining = [identity for identity in frame['target_ids'] if identity not in frame.get('protections', {})]
    for caster in candidates:
        caster_id = str(caster.id)
        operator = operators.get(caster_id)
        if not operator or caster_id in frame.get('answered_casters', []):
            continue
        rows = []
        for identity in remaining:
            try:
                rows.extend(_motion(validate_feather_fall_targets, session, caster, frame['snapshot'], [identity],
                    target_entities=candidates))
            except HTTPException:
                continue
        if not rows:
            continue
        ids = [row['target_id'] for row in rows]
        targets = [character for character in candidates if str(character.id) in ids]
        options = build_feather_fall_reaction_options(caster, frame['trap'], targets=targets[:5],
            component_others=[*characters, *((session.game_state or {}).get('enemies') or [])], session=session)
        if not options:
            continue
        first = targets[0]
        prompt = {'id': f'explore:fall-group:{uuid4()}', 'type': 'feather_fall', 'trigger': 'fall_damage',
            'reactor_character_id': str(caster.id), 'reactor_character_name': caster.name,
            'reactor_user_id': operator, 'target_character_id': str(first.id), 'target_character_name': first.name,
            'trigger_actor_user_id': frame['actor_user_id'], 'trap_id': frame['originals'][0]['trap_id'],
            'trap_name': frame['originals'][0]['name'], 'can_decline': True, 'max_targets': 5,
            'falling_targets': [{'id': row['target_id'], 'name': row['name']} for row in rows],
            'context': '同一坠落事件：选择距离内的1至5名坠落生物，并选择可用的施法资源。',
            'options': feather_fall_choice_rows(options, group=True), 'available_reactions': options, PARENT: frame['id']}
        persist_pending_exploration_reaction(session, prompt)
        return _bind(session, frame, prompt)
    return None


def _settle_paid_group(session, frame, payment, outcome, cast_prompt_id):
    from services.feather_fall_motion_service import apply_feather_fall_motion

    effect = frame['effect']
    if outcome == 'resolved':
        cast_id = f"{frame['id']}:{cast_prompt_id}"
        effect['targets'] = _motion(apply_feather_fall_motion, session, cast_id,
            payment['caster_id'], frame['paid_fall_rows'], snapshot=frame['snapshot'])
        protections = frame.setdefault('protections', {})
        for identity in frame['selected_ids']:
            protections[identity] = cast_prompt_id
    else:
        effect.update(counterspelled=outcome == 'countered', cancelled=outcome == 'cancelled')
    frame.setdefault('cast_effects', {})[cast_prompt_id] = deepcopy(effect)
    frame.setdefault('answered_casters', []).append(payment['caster_id'])
    frame.pop('paid_fall_rows')
    frame.pop('paid_stamp')
    frame.update(phase='choice', selected_ids=[], index=0)
    clear_pending_exploration_reaction(session)


async def _advance(applicator, session, frame, characters, ar):
    from services.character_control_service import character_operator
    from services.exploration_indomitable_service import prepare_exploration_save, maybe_create_indomitable_prompt
    from services.exploration_rules_service import apply_trap_resolution_to_target
    from services.exploration_concentration_service import check_exploration_damage, concentration_dice
    from services.feather_fall_motion_service import land_unprotected_fall_target
    char_map = {str(character.id): character for character in characters}
    if any(identity not in char_map for identity in frame['target_ids']):
        raise HTTPException(409, '原坠落角色记录缺失，不能替换原目标。')
    operators = {str(character.id): await character_operator(applicator.db, session, character)
                 for character in characters}
    if frame['phase'] == 'saves':
        while frame['index'] < len(frame['target_ids']):
            index = frame['index']
            target = char_map[frame['target_ids'][index]]
            resolution = prepare_exploration_save(session, target, frame['resolutions'][index])
            frame['resolutions'][index] = resolution
            prompt = maybe_create_indomitable_prompt(session=session, target=target, trap=frame['trap'],
                resolution=resolution, operator_user_ids=operators, trigger_actor_user_id=frame['actor_user_id'])
            if prompt:
                ar.exploration_reaction_prompt = _bind(session, frame, prompt)
                return
            frame['index'] += 1
        frame.update(phase='choice', index=0)
        _save(session, frame)
    if frame['phase'] == 'choice':
        if prompt := await _offer(session, frame, characters, operators):
            ar.exploration_reaction_prompt = prompt
            return
        frame['phase'] = 'injuries'
    if frame['phase'] == 'injuries':
        protections = frame.get('protections', {})
        cast_effects = frame.get('cast_effects', {})
        for identity, resolution in zip(frame['target_ids'], frame['resolutions']):
            target = char_map[identity]
            if identity in protections:
                result = {**deepcopy(resolution), 'final_damage': 0, 'mutates_hp': False,
                    'protected': True, 'hp_before': target.hp_current, 'hp_after': target.hp_current,
                    'feather_fall': deepcopy(cast_effects[protections[identity]]), 'conditions_added': []}
            else:
                _motion(land_unprotected_fall_target, session, frame['snapshot'], identity)
                result = apply_trap_resolution_to_target(resolution, target, trap=frame['trap'])
            frame['results'].append(result)
            applicator._record_trap_trigger_state(session, result)
            displayed = applicator._trap_dice_display(result)
            # A protected creature is still in the air. Its saved future injury
            # is not a zero-damage event that has just happened.
            ar.dice_display.extend(displayed[:1] if result.get('protected') else displayed)
        for effect in cast_effects.values():
            if effect.get('targets'):
                ar.dice_display.append({'kind': 'reaction', 'label': '羽落术：保护并缓慢下降',
                    'reaction_type': 'feather_fall', **deepcopy(effect)})
        frame.update(phase='aftermath', index=0)
        _save(session, frame)
    if frame['phase'] == 'aftermath':
        while frame['index'] < len(frame['results']):
            result = frame['results'][frame['index']]
            damage = (result.get('damage_application') or {}).get('damage', result['final_damage'])
            prompt, log = await check_exploration_damage(applicator.db, session, char_map[result['target_id']],
                damage, actor_user_id=frame['actor_user_id'])
            frame['index'] += 1  # The injury and CON roll are already saved before a choice.
            if log:
                applicator.db.add(log)
                ar.dice_display.append(concentration_dice(log))
            if prompt:
                ar.exploration_reaction_prompt = _bind(session, frame, prompt)
                return
        frame['phase'] = 'completed'
        frame.pop('waiting_prompt_id', None)
        _save(session, frame)


async def resolve_feather_fall_group_reaction(db, session, reactor, pending, req, user_id, *,
                                              before_commit=None, automatic=False):
    from api.deps import char_brief
    from services.character_roster import CharacterRoster
    from services.state_applicator import StateApplicator
    from services.state_apply_result import ApplyResult
    from services.gameplay_domain import read_gameplay_state, write_gameplay_state
    from services.exploration_consequence_service import (
        _require_action_receipt, continue_exploration_consequences, refresh_exploration_action_receipt,
    )
    from services.state_revision_service import commit_revisioned
    from services.exploration_feather_fall_counterspell import (
        MARKER as COUNTER, begin_feather_counterspell, resolve_feather_counterspell,
    )
    frame = _require(session, pending)
    if req.prompt_id != pending['id'] or str(reactor.id) != pending['reactor_character_id']:
        raise HTTPException(409, '请恢复原坠落事件的反应者和选择。')
    parent = read_gameplay_state(session).adjudication.exploration_consequences
    original_response = _require_action_receipt(session, parent)
    action_receipt = (parent.action_receipt, original_response) if original_response is not None else None
    characters = await CharacterRoster(db, session).party()
    kind = pending['type']
    cast_prompt_id = None
    reaction_effect = None
    if req.reaction_type not in {kind, 'decline'} or (kind != 'feather_fall' and req.target_ids is not None):
        raise HTTPException(409, '当前选择与原坠落阶段不一致。')
    if frame['phase'] == 'choice':
        if kind != 'feather_fall':
            raise HTTPException(409, '原羽落选择阶段已改变。')
        if req.reaction_type == 'feather_fall':
            from services.feather_fall_motion_service import validate_feather_fall_targets
            from services.feather_fall_service import resolve_feather_fall_reaction, FeatherFallError
            from services.spell_component_service import session_component_others
            selected_ids = req.target_ids
            implicit_target = frame['snapshot'].get('implicit_target_id')
            if selected_ids is None and implicit_target:
                selected_ids = [implicit_target]
            offered = {row['id'] for row in pending.get('falling_targets', [])}
            if selected_ids is not None and not set(selected_ids) <= offered - frame.get('protections', {}).keys():
                raise HTTPException(409, '只能选择当前尚未受保护的原坠落目标。')
            rows = _motion(validate_feather_fall_targets, session, reactor, frame['snapshot'], selected_ids,
                target_entities=characters)
            frame['selected_ids'] = [row['target_id'] for row in rows]
            selected = [character for character in characters if str(character.id) in frame['selected_ids']]
            try:
                effect = resolve_feather_fall_reaction(caster=reactor, fall_event=frame['trap'], targets=selected,
                    reaction_state={}, component_others=await session_component_others(db, session), session=session,
                    metamagic=getattr(req, 'metamagic', None), feather_fall_source=req.feather_fall_source,
                    spell_slot_level=req.spell_slot_level)
            except FeatherFallError as exc:
                raise HTTPException(409, str(exc)) from exc
            for row in rows:
                row['original_trap_resolution'] = deepcopy(frame['resolutions'][frame['target_ids'].index(row['target_id'])])
            frame['effect'] = {key: deepcopy(value) for key, value in effect.items()
                               if key not in {'material_cost', 'spell_slots', 'damage_before', 'damage_after', 'damage_prevented'}}
            cast_prompt_id = pending['id']
            reaction_effect = frame['effect']
            frame.update(phase='counterspell', paid_fall_rows=rows)
            frame['paid_stamp'] = _paid_stamp(frame)
            outcome, prompt = await begin_feather_counterspell(db, session, reactor, pending, req, effect)
            if prompt:
                _bind(session, frame, prompt)
            else:
                _settle_paid_group(session, frame, effect, outcome, cast_prompt_id)
        elif req.target_ids is not None:
            raise HTTPException(409, '放弃羽落术不接受另选目标。')
        else:
            frame.setdefault('answered_casters', []).append(str(reactor.id))
            clear_pending_exploration_reaction(session)
    elif frame['phase'] == 'counterspell':
        if not pending.get(COUNTER):
            raise HTTPException(409, '原羽落反制阶段已改变。')
        outcome, prompt, original, payment = await resolve_feather_counterspell(
            db, session, reactor, pending, req, automatic=automatic)
        if original.get(PARENT) != frame['id'] or set(payment['target_ids']) != set(frame['selected_ids']):
            raise HTTPException(409, '原羽落术的付款或选择目标已改变。')
        cast_prompt_id = original['id']
        reaction_effect = frame['effect']
        if prompt:
            _bind(session, frame, prompt)
        else:
            _settle_paid_group(session, frame, payment, outcome, cast_prompt_id)
    elif frame['phase'] == 'saves':
        index = frame['index']
        if pending['target_character_id'] != frame['target_ids'][index]:
            raise HTTPException(409, '原坠落豁免目标已改变。')
        if req.reaction_type == 'indomitable':
            from services.indomitable_service import reroll_failed_save
            from services.exploration_indomitable_service import with_trap_save
            frame['resolutions'][index] = with_trap_save(frame['resolutions'][index],
                reroll_failed_save(reactor, frame['resolutions'][index]['save'], reroll_die=req.indomitable_die))
        clear_pending_exploration_reaction(session)
        frame['index'] += 1
    else:
        from services.exploration_concentration_service import resolve_exploration_concentration
        db.add(await resolve_exploration_concentration(db, session, reactor, pending, req))
        reaction_effect = frame.get('effect')
    applicator, ar = StateApplicator(db), ApplyResult()
    await _advance(applicator, session, frame, characters, ar)
    current = pending_exploration_reaction(session)
    continued = await continue_exploration_consequences(applicator, session,
        prompt_id=pending['id'], next_prompt=current)
    if continued:
        ar.dice_display.extend(continued.dice_display)
        current = pending_exploration_reaction(session)
        if continued.combat_triggered:
            from services.game_combat_setup_service import init_combat
            from models import Module
            await init_combat(session=session, initial_enemies=continued.initial_enemies, characters=characters,
                module=await db.get(Module, session.module_id), db=db)
    if action_receipt:
        refresh_exploration_action_receipt(session, action_receipt, dice=ar.dice_display,
            continued=continued, next_prompt=current)
    results = []
    for result in frame['results']:
        public = ({key: deepcopy(result[key]) for key in
            ('target_id', 'target_name', 'save', 'saved', 'save_ability', 'save_dc', 'protected')}
            if result.get('protected') else deepcopy(result))
        public['target_state'] = char_brief(next(character for character in characters
            if str(character.id) == result['target_id']))
        results.append(public)
    narrative = '原坠落事件已保存，等待后续选择。' if current else '原坠落事件已结算；羽落术保护的目标沿原时钟下降。'
    if continued and continued.narrative:
        narrative += continued.narrative
    response = {'type': 'exploration_reaction', 'action': 'reaction' if req.reaction_type == kind else 'reaction_declined',
        'reaction_type': kind, 'narrative': narrative, 'dice_display': ar.dice_display,
        'reaction_effect': deepcopy(reaction_effect), 'target_results': results,
        'target_state': results[0]['target_state'] if results else None, 'caster_state': char_brief(reactor),
        'exploration_reaction_prompt': deepcopy(current), 'player_choices': continued.player_choices if continued else [],
        'needs_check': {'required': False}, 'combat_triggered': bool(continued and continued.combat_triggered),
        'pending_damage': frame['phase'] in {'saves', 'choice', 'counterspell'},
        'pending_concentration': bool(current and current.get('save_kind') == 'concentration'),
        **({'skill_whispers': continued.skill_whispers} if continued and continued.skill_whispers else {})}
    db.add(GameLog(session_id=session.id, role='system', log_type='narrative', content=narrative,
        dice_result={'type': 'feather_fall_group', 'target_results': results,
                     'feather_fall': deepcopy(reaction_effect), 'dice_display': ar.dice_display}))
    frame['reaction_ids'].append(pending['id'])
    _save(session, frame)
    state = read_gameplay_state(session)
    state.adjudication.reactions[pending['id']] = {'character_id': str(reactor.id),
        'reaction_type': req.reaction_type, 'indomitable_die': req.indomitable_die,
        'spell_slot_level': req.spell_slot_level, 'target_ids': deepcopy(req.target_ids), 'response': deepcopy(response),
        **({'feather_fall_cast_prompt_id': cast_prompt_id} if cast_prompt_id else {}),
        **({'choice_payload': req.model_dump()}
            if pending.get(COUNTER) or getattr(req, 'metamagic', None) or req.feather_fall_source
            or req.spell_slot_level is not None else {})}
    for identity in frame['reaction_ids']:
        receipt = state.adjudication.reactions.get(identity)
        if receipt:
            for field in ('target_results', 'target_state', 'exploration_reaction_prompt', 'pending_damage', 'pending_concentration'):
                receipt['response'][field] = deepcopy(response[field])
            original_cast = receipt.get('feather_fall_cast_prompt_id', identity)
            if original_cast in frame.get('cast_effects', {}):
                receipt['response']['reaction_effect'] = deepcopy(frame['cast_effects'][original_cast])
            owner = next((character for character in characters if str(character.id) == receipt['character_id']), None)
            if owner is not None:
                receipt['response']['caster_state'] = char_brief(owner)
    for takeover in state.adjudication.takeovers.values():
        if takeover.get('pending_reaction_id') in frame['reaction_ids']:
            takeover.update(phase='pending' if current else 'completed', response=deepcopy(response),
                pending_reaction_id=current['id'] if current else None)
    write_gameplay_state(session, state)
    next_user = None
    if session.is_multiplayer and not current and not session.combat_active:
        from api.ws import _advance_speaker
        next_user = await _advance_speaker(db, session.id, str(frame['actor_user_id'] or user_id), commit=False)
    projected = project_saved_exploration_response(session, response, viewer_user_id=user_id)
    if automatic:
        return projected
    if before_commit:
        await before_commit(projected)
    revision = await commit_revisioned(db, session, session_changed=True, combat_changed=response['combat_triggered'])
    if session.is_multiplayer:
        from services.passive_whisper_service import notify_passive_whisper_recipients
        await notify_passive_whisper_recipients(session, response.get('skill_whispers', []), actor_user_id=user_id)
        from api.game_routes.exploration_reactions import _broadcast_exploration_reaction_result
        await _broadcast_exploration_reaction_result(db=db, session=session, actor_user_id=user_id,
            next_user=next_user, session_revision=revision.session_revision, narrative=narrative,
            dice_display=ar.dice_display, combat_triggered=response['combat_triggered'])
        if current:
            from services.game_exploration_service import _send_exploration_reaction_prompt
            public = project_exploration_reaction_prompt(current, viewer_user_id=current.get('reactor_user_id'))
            await _send_exploration_reaction_prompt(session=session, prompt=public)
    return projected
