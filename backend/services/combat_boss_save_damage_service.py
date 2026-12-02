"""Resolve a paid legendary or lair save action through its original boss window."""
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy.orm.attributes import flag_modified

from services.combat_command_service import combat_command_fingerprint, combat_receipt, remember_combat_response
from services.combat_death_save_service import turn_token
from services.state_revision_service import atomic_combat_batch, combat_revision_after_commit, commit_revisioned


FRAME = 'pending_boss_save_damage'
BOSS_ABSORB = 'boss_save_absorb'


def _fingerprint(frame):
    saved = {key: frame[key] for key in (
        'id', 'combat_id', 'turn_token', 'kind', 'source_id', 'source', 'request', 'spent',
        'damage_roll', 'base_damage', 'ability', 'damage_dice', 'damage_type', 'half_on_save')}
    saved['targets'] = [{key: row[key] for key in (
        'target_id', 'target_type', 'damage_type', 'damage', 'save_result', 'target_snapshot')}
        for row in frame['targets']]
    return combat_command_fingerprint(saved)


def get_boss_frame(combat):
    frames = [state[FRAME] for state in (combat.turn_states or {}).values() if state.get(FRAME)]
    if len(frames) > 1:
        raise HTTPException(409, '存在冲突的原传奇或巢穴伤害，请刷新。')
    return frames[0] if frames else None


def require_boss_frame(combat):
    frame = get_boss_frame(combat)
    try:
        valid = (frame and frame['version'] == 1 and frame['kind'] in {'legendary', 'lair'}
            and frame['combat_id'] == str(combat.id) and frame['turn_token'] == turn_token(combat)
            and (combat.turn_states.get(frame['source_id']) or {}).get(FRAME) is frame
            and frame['phase'] in {'defenses', 'injuries', 'aftermath', 'finish'}
            and type(frame['target_index']) is int and 0 <= frame['target_index'] <= len(frame['targets'])
            and frame['targets'] and frame['fingerprint'] == _fingerprint(frame))
    except (IndexError, KeyError, TypeError):
        valid = False
    if not valid:
        raise HTTPException(409, '原传奇或巢穴伤害的回合、目标或保存骰已变化，请刷新。')
    return frame


def save_boss_frame(combat, frame, *, remove=False):
    states = dict(combat.turn_states or {})
    owner = frame['source_id']
    state = dict(states.get(owner) or {})
    if remove:
        state.pop(FRAME, None)
    else:
        state[FRAME] = frame
    states[owner] = state
    combat.turn_states = states
    flag_modified(combat, 'turn_states')


def receipt_key(frame):
    request = frame['request']
    return f"boss-window:{frame['combat_id']}:{frame['kind']}:{request['window_id']}"


def require_boss_receipt(session, frame, pending_id):
    record = combat_receipt(session, receipt_key(frame))
    payload = {'kind': frame['kind'], 'skip': False, **frame['request']}
    response = record.response if record else None
    if (not response or record.combat_id != frame['combat_id'] or record.actor_character_id != frame['source_id']
            or record.fingerprint != combat_command_fingerprint(payload)
            or (response.get('reaction_prompt') or {}).get('pending_reaction_id') != pending_id):
        raise HTTPException(409, '原传奇或巢穴动作的回执已改变，请刷新。')
    return record


async def _waiting(db, session, combat, frame, prompt, *, settled=None):
    from api.combat._shared import _build_combat_snapshot

    from services.combat_hazard_control_save_service import is_hazard_control_prompt

    control = is_hazard_control_prompt(prompt)
    countering = bool(prompt.get('instant_spell_id'))
    falling = prompt.get('trigger') == 'fall_damage' or bool(prompt.get('boss_feather_fall_counterspell'))
    concentration = frame['phase'] == 'aftermath' and not (falling or control)
    kind = frame['kind']
    actor = frame['source']
    label = '传奇动作' if kind == 'legendary' else '巢穴动作'
    name = frame['ability'].get('name') or label
    summary = {'type': f'{kind}_action', 'action_id': frame['ability'].get('id'), 'action_name': name,
        'actor_id': frame['source_id'], 'actor_name': actor.get('name'), 'resolution': 'save',
        'damage_roll': deepcopy(frame['damage_roll']), 'target_ids': [row['target_id'] for row in frame['targets']],
        'awaiting_reaction': True}
    if kind == 'legendary':
        summary.update(cost=frame['spent'].get('cost'),
            remaining=actor.get('legendary_action_uses_remaining'))
    else:
        summary.update(source_id=frame['source_id'], round_number=frame['spent']['round_number'])
    if falling:
        narration = f'{name}：原豁免和位移已结算，等待坠落反应。'
    elif control:
        narration = f'{name}：坠落伤害已结算，等待受伤豁免选择。'
    elif concentration:
        narration = f'{name}：伤害已结算，等待专注豁免选择。'
    else:
        narration = f'{name}：原豁免与伤害骰已保存，等待伤害防御选择。'
    revision = combat_revision_after_commit(db, session)
    snapshot = await _build_combat_snapshot(db, session, combat, viewer_character_id=set())
    snapshot['combat_revision'] = revision
    result = {'action': f'{kind}_action', 'actor_id': frame['source_id'], 'actor_name': actor.get('name'),
        'window_id': frame['request']['window_id'], 'combat_id': str(combat.id), 'combat_revision': revision,
        'combat': snapshot, 'combat_over': False, 'outcome': None, 'narration': narration,
        'resolution': 'save', 'damage_roll': summary['damage_roll'], 'special_action': summary,
        'dice_result': summary, f'{kind}_action': summary, 'damage_type': frame['damage_type'],
        'pending_save': not falling, 'pending_defense': not (concentration or control),
        'pending_damage': not (concentration or control), 'pending_after_damage': control,
        'pending_concentration': concentration, 'pending_counterspell': countering,
        'awaiting_reaction': True, 'player_can_react': True, 'reaction_prompt': prompt}
    if settled:
        for key in ('target_id', 'target_name', 'target_state', 'target_new_hp'):
            result[key] = settled.get(key)
        facts = settled['response']
        for key in ('damage', 'total_damage', 'save', 'target_results', 'aoe_results', 'forced_movement',
                    'concentration_check', 'concentration_checks', 'concentration_effect_updates'):
            if key in facts:
                result[key] = deepcopy(facts[key])
    remember_combat_response(session, key=receipt_key(frame), combat_id=frame['combat_id'],
        actor_id=frame['source_id'], payload={'kind': kind, 'skip': False, **frame['request']},
        response=result)
    return result


async def resume(db, session, combat, user_id=None):
    from api.combat.lair_actions import LairActionRequest, _finish_lair_action
    from api.combat.legendary_actions import (
        LegendaryActionRequest, _finish_legendary_action, settle_boss_save_damage,
    )
    from services.combat_recharge_absorb_service import offer_recharge_absorb

    frame = require_boss_frame(combat)
    if frame['phase'] == 'defenses':
        while frame['target_index'] < len(frame['targets']):
            target = frame['targets'][frame['target_index']]
            if not target.get('defense_resolved'):
                save_boss_frame(combat, frame)
                prompt = await offer_recharge_absorb(db, session, combat, frame, target)
                if prompt:
                    return await _waiting(db, session, combat, frame, prompt)
                target['defense_resolved'] = True
            frame['target_index'] += 1
        frame.update(phase='injuries', target_index=0)
        save_boss_frame(combat, frame)

    effect = await settle_boss_save_damage(db, session=session, combat=combat, frame=frame)
    if prompt := effect.get('response', {}).get('reaction_prompt'):
        return await _waiting(db, session, combat, frame, prompt, settled=effect)

    save_boss_frame(combat, frame, remove=True)
    actor = next((row for row in (session.game_state or {}).get('enemies', [])
        if str(row.get('id')) == frame['source_id']), frame['source'])
    request, finish = ((LairActionRequest, _finish_lair_action) if frame['kind'] == 'lair'
        else (LegendaryActionRequest, _finish_legendary_action))
    await finish(db, session=session, combat=combat, req=request(**frame['request']),
        actor=actor, spent=frame['spent'], effect=effect, user_id=user_id)
    return combat_receipt(session, receipt_key(frame)).response


async def publish(db, session, combat, result, user_id, *, response=None):
    from api.combat._shared import _broadcast_combat, _project_combat_event_for_user
    from schemas.ws_events import CombatUpdate

    await _broadcast_combat(session, None if result.get('combat_over') else combat,
        CombatUpdate(**result), db=db)
    return await _project_combat_event_for_user(db, session, user_id, result if response is None else response)


async def begin(db, *, session, combat, req, actor, spent, target_ids, kind, user_id):
    from api.combat._shared import _clear_active_ai_control_prompt
    from api.combat.legendary_actions import capture_boss_save_damage

    targets = await capture_boss_save_damage(db, session=session, combat=combat, actor=actor,
        enemies=list((session.game_state or {}).get('enemies', [])), action=spent['action'], target_ids=target_ids)
    if targets is None:
        return None
    frame = {**targets, 'id': str(uuid4()), 'version': 1, 'combat_id': str(combat.id),
        'turn_token': turn_token(combat), 'kind': kind, 'request': req.model_dump(),
        'source_id': str(actor['id']), 'source_name': actor.get('name'),
        'source': deepcopy(actor), 'spent': deepcopy(spent), 'phase': 'defenses', 'target_index': 0}
    frame['fingerprint'] = _fingerprint(frame)
    _clear_active_ai_control_prompt(session)
    save_boss_frame(combat, frame)
    try:
        with atomic_combat_batch(db):
            result = await resume(db, session, combat, user_id)
        await commit_revisioned(db, session, session_changed=True, combat_changed=True)
    except BaseException:
        await db.rollback()
        raise
    return await publish(db, session, combat, result, user_id)


async def remember_boss_choice(db, session, combat, frame, actor, req, response):
    from services.combat_move_continuation_service import public_move_state
    from services.combat_reaction_command_service import reaction_command_payload
    from services.combat_turn_state_service import get_turn_state
    from services.instant_counterspell_service import replay_following_spell

    result = combat_receipt(session, receipt_key(frame)).response
    response = {**response, 'reaction_type': req.reaction_type, 'reaction_resolved': True,
        'pending_reaction_id': req.pending_reaction_id, 'remaining_slots': dict(actor.spell_slots or {}),
        'turn_state': public_move_state(get_turn_state(combat, actor.id))}
    key = f'reaction:{req.pending_reaction_id}'
    follow = receipt_key(frame) if result.get('reaction_prompt') else None
    remember_combat_response(session, key=key, combat_id=str(combat.id), actor_id=str(actor.id),
        payload=reaction_command_payload(req), response=response, follow_spell_receipt=follow)
    if follow:
        return await replay_following_spell(db, session, combat_receipt(session, key), response)
    return response


async def resolve_reaction(db, session, combat, actor, req, incoming, user_id, *, control_prompt=None):
    frame = require_boss_frame(combat)
    require_boss_receipt(session, frame, req.pending_reaction_id)
    try:
        with atomic_combat_batch(db):
            if control_prompt:
                from services.combat_hazard_control_save_service import resolve_hazard_control_save
                response = await resolve_hazard_control_save(db, session=session, combat=combat, character=actor,
                    req=req, prompt=control_prompt, user_id=user_id)
            elif incoming.get(BOSS_ABSORB):
                from services.combat_recharge_absorb_service import resolve
                response = await resolve(db, session, combat, actor, req, incoming)
            elif incoming.get('boss_fall'):
                from services.combat_boss_feather_fall_counterspell_service import resolve_boss_fall
                response = await resolve_boss_fall(db, session, combat, actor, req, incoming)
            else:
                from services.combat_indomitable_decision_service import resolve_indomitable_decision
                response = await resolve_indomitable_decision(
                    db, session=session, combat=combat, character=actor, req=req, user_id=user_id)
            result = combat_receipt(session, receipt_key(frame)).response
            response = await remember_boss_choice(db, session, combat, frame, actor, req, response)
        await commit_revisioned(db, session, session_changed=True, combat_changed=True)
    except BaseException:
        await db.rollback()
        raise
    return await publish(db, session, combat, result, user_id, response=response)
